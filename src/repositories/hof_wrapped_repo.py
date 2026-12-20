import json


def create_hof_wrapped_table(connection):
    cursor = connection.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS hof_wrapped (
            id SERIAL PRIMARY KEY,
            guild_id BIGINT NOT NULL,
            user_id BIGINT NOT NULL,
            year INTEGER NOT NULL,
            reaction_count INTEGER,
            hof_message_posts INTEGER,
            most_used_channels TEXT,
            most_used_emojis TEXT,
            most_reacted_post_message_id BIGINT,
            most_reacted_post_channel_id BIGINT,
            most_reacted_post_reaction_count INTEGER,
            fan_of_users TEXT,
            users_fans TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(guild_id, user_id, year),
            user_ranks TEXT
        )
    """)
    # The unique key starts with the guild, so looking a member up across guilds (/my_data and
    # deleting a member's data) would otherwise scan the whole table
    cursor.execute("CREATE INDEX IF NOT EXISTS hof_wrapped_user_idx ON hof_wrapped (user_id)")
    # How many messages the member sent in the server that year, as Discord's message search counts them,
    # for the fame rate. Null for a Wrapped made before it existed, or when the search gave no answer
    cursor.execute("ALTER TABLE hof_wrapped ADD COLUMN IF NOT EXISTS messages_sent INTEGER")
    # When a member last deleted their data. Their reactions stay on Discord without a date, so Wrapped leaves
    # them out of every year up to and including the year they deleted, rather than build them again from those
    # reactions. Kept until the end of the year after, when no Wrapped they could be in is still made
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS wrapped_deleted_member (
            user_id BIGINT PRIMARY KEY,
            deleted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    connection.commit()
    cursor.close()


def remember_deletion(connection, user_id, commit: bool = True):
    """
    Record that a member deleted their data, so Wrapped does not build them again from their reactions on
    Discord. Part of deleting their data, a choice the member makes about themselves
    :param commit: False to leave the commit to the caller, as part of the deletion's transaction
    """
    cursor = connection.cursor()
    cursor.execute("""
        INSERT INTO wrapped_deleted_member (user_id) VALUES (%s)
        ON CONFLICT (user_id) DO UPDATE SET deleted_at = CURRENT_TIMESTAMP
    """, (user_id,))
    cursor.close()
    if commit:
        connection.commit()


def deleted_since(connection, user_id):
    """When a member last deleted their data, for /my_data, or None when there is no record of it"""
    cursor = connection.cursor()
    cursor.execute("SELECT deleted_at FROM wrapped_deleted_member WHERE user_id = %s", (user_id,))
    row = cursor.fetchone()
    cursor.close()
    return row[0] if row else None


def find_deleted_for_year(connection, year) -> set:
    """The members who deleted their data during the year or after it, and so are left out of its Wrapped"""
    cursor = connection.cursor()
    cursor.execute("SELECT user_id FROM wrapped_deleted_member WHERE deleted_at >= make_date(%s, 1, 1)", (year,))
    deleted = {row[0] for row in cursor.fetchall()}
    cursor.close()
    return deleted


def forget_old_deletions(connection) -> int:
    """
    Delete the records of deletions before last year. Wrapped for a year is made in its December, and those
    members are left out only of Wrapped up to the year they deleted
    :return: How many records were deleted
    """
    cursor = connection.cursor()
    cursor.execute("DELETE FROM wrapped_deleted_member "
                   "WHERE deleted_at < date_trunc('year', CURRENT_TIMESTAMP - INTERVAL '1 year')")
    forgotten = cursor.rowcount
    connection.commit()
    cursor.close()
    return forgotten

# Taken by every transaction that writes a Wrapped row or takes a member out of the fan lists, so the two
# never interleave. Without it, a Wrapped saved while a member opts out could read the opt-out list before
# the opt-out commits and write the member back after the cleanup ran
FAN_LISTS_LOCK = 482917334001


def lock_fan_lists(cursor):
    """Wait for, then hold until the transaction ends, the lock every Wrapped and fan-list write takes"""
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (FAN_LISTS_LOCK,))


# A Wrapped row's columns as they are saved, with their types
WRAPPED_ROW_COLUMNS = (
    ("guild_id", "BIGINT"), ("user_id", "BIGINT"), ("year", "INTEGER"), ("reaction_count", "INTEGER"),
    ("hof_message_posts", "INTEGER"), ("most_used_channels", "TEXT"), ("most_used_emojis", "TEXT"),
    ("most_reacted_post_message_id", "BIGINT"), ("most_reacted_post_channel_id", "BIGINT"),
    ("most_reacted_post_reaction_count", "INTEGER"), ("fan_of_users", "TEXT"), ("users_fans", "TEXT"),
    ("user_ranks", "TEXT"), ("messages_sent", "INTEGER"),
)


def insert_hof_wrapped_rows(connection, rows: list[dict], commit: bool = True):
    """
    Save members' Wrapped, every row in one statement. Nothing is saved for a member who asked not to be
    featured or deleted their data that year, and they are taken out of the fan lists, whoever calls this,
    since a Wrapped records whose posts members reacted to. The fan lists lock is taken right before the
    statement, so a whole server's rows hold it for as long as one statement takes rather than one per member,
    and the opt-out list is read after the lock is held, so an opt-out that commits while this waits is seen
    :param rows: One dict per member, with every column in WRAPPED_ROW_COLUMNS
    :param commit: False to leave the commit to the caller
    """
    if not rows:
        return
    names = [name for name, _ in WRAPPED_ROW_COLUMNS]
    record = ", ".join(f"{name} {kind}" for name, kind in WRAPPED_ROW_COLUMNS)
    cursor = connection.cursor()
    lock_fan_lists(cursor)
    cursor.execute(f"""
        INSERT INTO hof_wrapped (
            guild_id, user_id, year, reaction_count, hof_message_posts, most_used_channels, most_used_emojis, most_reacted_post_message_id, most_reacted_post_channel_id, most_reacted_post_reaction_count, fan_of_users, users_fans, user_ranks, messages_sent
        )
        SELECT v.guild_id, v.user_id, v.year, v.reaction_count, v.hof_message_posts,
               v.most_used_channels, v.most_used_emojis, v.most_reacted_post_message_id,
               v.most_reacted_post_channel_id, v.most_reacted_post_reaction_count,
               (v.fan_of_users::jsonb - ARRAY(SELECT user_id::text FROM opted_out_member)
                                      - ARRAY(SELECT user_id::text FROM wrapped_deleted_member
                                              WHERE deleted_at >= make_date(v.year, 1, 1)))::text,
               (v.users_fans::jsonb - ARRAY(SELECT user_id::text FROM opted_out_member)
                                    - ARRAY(SELECT user_id::text FROM wrapped_deleted_member
                                            WHERE deleted_at >= make_date(v.year, 1, 1)))::text,
               v.user_ranks, v.messages_sent
        FROM jsonb_to_recordset(%(rows)s::jsonb) AS v({record})
        WHERE NOT EXISTS (SELECT 1 FROM opted_out_member WHERE user_id = v.user_id)
          AND NOT EXISTS (SELECT 1 FROM wrapped_deleted_member
                          WHERE user_id = v.user_id AND deleted_at >= make_date(v.year, 1, 1))
        ON CONFLICT (guild_id, user_id, year) DO UPDATE SET
            reaction_count=EXCLUDED.reaction_count,
            hof_message_posts=EXCLUDED.hof_message_posts,
            most_used_channels=EXCLUDED.most_used_channels,
            most_used_emojis=EXCLUDED.most_used_emojis,
            most_reacted_post_message_id=EXCLUDED.most_reacted_post_message_id,
            most_reacted_post_channel_id=EXCLUDED.most_reacted_post_channel_id,
            most_reacted_post_reaction_count=EXCLUDED.most_reacted_post_reaction_count,
            fan_of_users=EXCLUDED.fan_of_users,
            users_fans=EXCLUDED.users_fans,
            user_ranks=EXCLUDED.user_ranks,
            messages_sent=EXCLUDED.messages_sent,
            created_at=CURRENT_TIMESTAMP
    """, {"rows": json.dumps([{name: row.get(name) for name in names} for row in rows])})
    if commit:
        connection.commit()
    cursor.close()


def insert_hof_wrapped(connection, guild_id, user_id, year, reaction_count, hof_message_posts, most_used_channels, most_used_emojis, most_reacted_post_message_id, most_reacted_post_channel_id, most_reacted_post_reaction_count, fan_of_users, users_fans, user_ranks, messages_sent=None, commit: bool = True):
    """Save one member's Wrapped for a guild and year, as insert_hof_wrapped_rows saves it"""
    insert_hof_wrapped_rows(connection, [{
        "guild_id": guild_id, "user_id": user_id, "year": year, "reaction_count": reaction_count,
        "hof_message_posts": hof_message_posts, "most_used_channels": most_used_channels,
        "most_used_emojis": most_used_emojis, "most_reacted_post_message_id": most_reacted_post_message_id,
        "most_reacted_post_channel_id": most_reacted_post_channel_id,
        "most_reacted_post_reaction_count": most_reacted_post_reaction_count, "fan_of_users": fan_of_users,
        "users_fans": users_fans, "user_ranks": user_ranks, "messages_sent": messages_sent}], commit)


def get_hof_wrapped(connection, guild_id, user_id, year):
    cursor = connection.cursor()
    cursor.execute("""
        SELECT * FROM hof_wrapped WHERE guild_id = %s AND user_id = %s AND year = %s
    """, (guild_id, user_id, year))
    row = cursor.fetchone()
    if row is None:
        cursor.close()
        return None
    columns = [desc[0] for desc in cursor.description]
    result = dict(zip(columns, row))
    cursor.close()
    return result

def get_guild_wrapped_totals(connection, guild_id, year) -> dict:
    """
    What a member's Wrapped is measured against: how many members have one, and the messages sent and posts
    featured of those whose messages were counted, for the server's average fame rate. Members who asked not
    to be featured are left out, as everywhere in the server's Wrapped
    """
    cursor = connection.cursor()
    cursor.execute("""
        SELECT COUNT(*),
               COALESCE(SUM(messages_sent) FILTER (WHERE messages_sent IS NOT NULL AND hof_message_posts > 0), 0),
               COALESCE(SUM(hof_message_posts) FILTER (WHERE messages_sent IS NOT NULL AND hof_message_posts > 0), 0)
        FROM hof_wrapped
        WHERE guild_id = %s AND year = %s
          AND NOT EXISTS (SELECT 1 FROM opted_out_member WHERE opted_out_member.user_id = hof_wrapped.user_id)
    """, (guild_id, year))
    members, messages_sent, posts = cursor.fetchone()
    cursor.close()
    return {"members": members, "messages_sent": messages_sent, "posts": posts}


def count_wrapped_posts(connection, guild_id, year) -> int:
    """
    Every post in a server's Wrapped for a year, for a member's share of the board. Members who asked not to be
    featured are left out, as everywhere in the server's Wrapped
    """
    cursor = connection.cursor()
    cursor.execute("""
        SELECT COALESCE(SUM(hof_message_posts), 0) FROM hof_wrapped
        WHERE guild_id = %s AND year = %s
          AND NOT EXISTS (SELECT 1 FROM opted_out_member WHERE opted_out_member.user_id = hof_wrapped.user_id)
    """, (guild_id, year))
    row = cursor.fetchone()
    cursor.close()
    return int(row[0]) if row else 0


def _json_object(column: str) -> str:
    """A Wrapped column holding a JSON object, as jsonb, or an empty object when it holds anything else"""
    return f"(CASE WHEN hof_wrapped.{column} LIKE '{{%%' THEN hof_wrapped.{column}::jsonb ELSE '{{}}'::jsonb END)"


def _reaction_total(column: str) -> str:
    """
    A member's reactions received or given in one server, from its Wrapped column listing the members on the other
    side of them. Their reactions to their own posts count where the server counts the author's own reaction
    toward its threshold, as the card counts them
    """
    return (f"(SELECT SUM(value::numeric) FROM jsonb_each_text({_json_object(column)}) "
            f"WHERE key <> hof_wrapped.user_id::text "
            f"OR COALESCE(server_configs.include_author_in_reaction_calculation, TRUE))")


# What one Wrapped row adds to each number a member is ranked on, keyed as user_ranks keys the ranks, then the
# posts and messages behind the fame rate, counted only where the messages were
GLOBAL_FIELDS = {
    "hallOfFameMessagePosts": "hof_wrapped.hof_message_posts",
    "usersFans": _reaction_total("users_fans"),
    "fanOfUsers": _reaction_total("fan_of_users"),
    "mostUsedChannels": f"(SELECT COUNT(*) FROM jsonb_object_keys({_json_object('most_used_channels')}))",
    "famePosts": "CASE WHEN hof_wrapped.messages_sent IS NOT NULL THEN hof_wrapped.hof_message_posts END",
    "messagesSent": "hof_wrapped.messages_sent",
}

# Each member's numbers, added up from the Wrapped rows that count across servers: servers whose admins count them in
# totals across servers, and members who neither asked not to be featured nor hid their totals across servers.
# MEMBER narrows it to one member
_GLOBAL_TOTALS = f"""
    SELECT {", ".join(f"COALESCE(SUM({field}), 0)" for field in GLOBAL_FIELDS)}
    FROM (
        SELECT hof_wrapped.user_id, {", ".join(f"{value} AS {field}" for field, value in GLOBAL_FIELDS.items())}
        FROM hof_wrapped
        JOIN server_configs ON server_configs.guild_id = hof_wrapped.guild_id
         AND COALESCE(server_configs.count_in_global_profiles, TRUE)
        WHERE hof_wrapped.year = %(year)s MEMBER
          AND NOT EXISTS (SELECT 1 FROM opted_out_member WHERE opted_out_member.user_id = hof_wrapped.user_id)
          AND NOT EXISTS (SELECT 1 FROM hidden_global_profile
                          WHERE hidden_global_profile.user_id = hof_wrapped.user_id)
    ) AS counted
"""


def get_global_wrapped_totals(connection, year) -> list[tuple[int, ...]]:
    """
    Every member's Wrapped numbers in a year added up across the servers that count, for where a member stands
    among everyone on Hall of Fame. Only the numbers are returned, never who they belong to
    :return: One tuple a member, in the order of GLOBAL_FIELDS
    """
    cursor = connection.cursor()
    cursor.execute(_GLOBAL_TOTALS.replace("MEMBER", "") + " GROUP BY counted.user_id", {"year": year})
    totals = [tuple(int(value) for value in row) for row in cursor.fetchall()]
    cursor.close()
    return totals


def get_member_global_wrapped(connection, user_id, year) -> dict:
    """One member's Wrapped numbers in a year added up across the servers that count, all 0 when none count"""
    cursor = connection.cursor()
    cursor.execute(_GLOBAL_TOTALS.replace("MEMBER", "AND hof_wrapped.user_id = %(user_id)s"),
                   {"year": year, "user_id": user_id})
    row = cursor.fetchone() or ()
    cursor.close()
    return {field: int(row[index]) if index < len(row) and row[index] is not None else 0
            for index, field in enumerate(GLOBAL_FIELDS)}


def get_guild_fame_rates(connection, guild_id, year) -> list[tuple[int, int]]:
    """
    The posts and counted messages of every member in a server's Wrapped whose messages were counted and who has a
    post, for where a member's fame rate stands in the server. Members who asked not to be featured are left out
    """
    cursor = connection.cursor()
    cursor.execute("""
        SELECT hof_message_posts, messages_sent
        FROM hof_wrapped
        WHERE guild_id = %s AND year = %s AND messages_sent IS NOT NULL AND hof_message_posts > 0
          AND NOT EXISTS (SELECT 1 FROM opted_out_member WHERE opted_out_member.user_id = hof_wrapped.user_id)
    """, (guild_id, year))
    rates = [(int(posts), int(messages_sent)) for posts, messages_sent in cursor.fetchall()]
    cursor.close()
    return rates


def _neighbour(connection, guild_id, year, rank: int, ahead: bool) -> tuple[int, int, int] | None:
    """
    The member next to a rank in posts, as Wrapped stored it. Ranks were given one after another, so members with
    the same number of posts still have ranks next to each other, and the card's ladder matches the ranks it shows.
    A member who asked not to be featured since is skipped, as is a member without a post behind
    """
    comparison, order, posted = ("<", "DESC", "") if ahead else (">", "ASC", "AND hof_message_posts > 0")
    cursor = connection.cursor()
    cursor.execute(f"""
        SELECT user_id, hof_message_posts, rank FROM (
            SELECT user_id, hof_message_posts,
                   (CASE WHEN user_ranks LIKE '{{%%'
                         THEN user_ranks::jsonb ->> 'hallOfFameMessagePosts' END)::int AS rank
            FROM hof_wrapped
            WHERE guild_id = %s AND year = %s {posted}
              AND NOT EXISTS (SELECT 1 FROM opted_out_member WHERE opted_out_member.user_id = hof_wrapped.user_id)
        ) AS ranked
        WHERE rank {comparison} %s
        ORDER BY rank {order}
        LIMIT 1
    """, (guild_id, year, rank))
    row = cursor.fetchone()
    cursor.close()
    return (row[0], row[1], row[2]) if row else None


def find_member_ahead(connection, guild_id, year, rank: int) -> tuple[int, int, int] | None:
    """
    The member a Wrapped names as the rival: the one ranked just above the member in posts. A member who asked not
    to be featured is never named
    :param rank: The member's own rank in posts
    :return: Their user ID, posts and rank in posts, or None for the top member
    """
    return _neighbour(connection, guild_id, year, rank, ahead=True)


def find_member_behind(connection, guild_id, year, rank: int) -> tuple[int, int, int] | None:
    """
    The member just behind on a Wrapped's ranks ladder: the one ranked just below the member in posts, with at
    least one post. A member who asked not to be featured is never named
    :param rank: The member's own rank in posts
    :return: Their user ID, posts and rank in posts, or None when nobody with a post is behind
    """
    return _neighbour(connection, guild_id, year, rank, ahead=False)


def get_all_hof_wrapped_for_guild(connection, guild_id, year):
    """
    Every member's Wrapped in a guild for a year, for the server's Wrapped. Members who asked not to be
    featured are left out, even with a Wrapped from before they asked, so the server's never shows them
    """
    cursor = connection.cursor()
    cursor.execute("""
        SELECT * FROM hof_wrapped
        WHERE guild_id = %s AND year = %s
          AND NOT EXISTS (SELECT 1 FROM opted_out_member WHERE opted_out_member.user_id = hof_wrapped.user_id)
    """, (guild_id, year))
    rows = cursor.fetchall()
    columns = [desc[0] for desc in cursor.description]
    results = [dict(zip(columns, row)) for row in rows]
    cursor.close()
    return results

def delete_hof_wrapped_for_guild(connection, guild_id, commit: bool = True):
    """
    Delete a server's Wrapped, when the bot leaves it. Takes the fan lists lock like every other Wrapped
    write, so a Wrapped being saved for the server finishes first and its rows are deleted here too
    """
    cursor = connection.cursor()
    lock_fan_lists(cursor)
    cursor.execute("""
        DELETE FROM hof_wrapped WHERE guild_id = %s
    """, (guild_id,))
    if commit:
        connection.commit()
    cursor.close()

def get_hof_wrapped_for_user(connection, user_id) -> list[dict]:
    """
    Every Wrapped a member has, across guilds and years, for /my_data
    :param connection: The database connection
    :param user_id: The member's user ID
    :return: One dict per row, without the row's own serial ID
    """
    cursor = connection.cursor()
    cursor.execute("SELECT * FROM hof_wrapped WHERE user_id = %s ORDER BY year, guild_id", (user_id,))
    columns = [desc[0] for desc in cursor.description]
    results = [{key: value for key, value in zip(columns, row) if key != "id"} for row in cursor.fetchall()]
    cursor.close()
    return results

def count_hof_wrapped_for_user(connection, user_id) -> int:
    """
    How many Wrapped rows a member has, across guilds and years, for the /my_data summary
    :param connection: The database connection
    :param user_id: The member's user ID
    :return: The number of rows
    """
    cursor = connection.cursor()
    cursor.execute("SELECT COUNT(*) FROM hof_wrapped WHERE user_id = %s", (user_id,))
    row = cursor.fetchone()
    cursor.close()
    return row[0] if row else 0

def delete_hof_wrapped_for_user(connection, user_id, commit: bool = True) -> int:
    """
    Delete a member's own Wrapped rows, and take their ID out of everybody else's fan lists, where
    it is stored as a key of the JSON objects fan_of_users and users_fans
    :param connection: The database connection
    :param user_id: The member's user ID
    :param commit: False to leave the commit to the caller, as part of a larger transaction
    :return: The number of the member's own rows deleted
    """
    cursor = connection.cursor()
    lock_fan_lists(cursor)
    cursor.execute("DELETE FROM hof_wrapped WHERE user_id = %s", (user_id,))
    deleted = cursor.rowcount
    cursor.close()
    remove_from_fan_lists(connection, user_id, commit=False)
    if commit:
        connection.commit()
    return deleted

def remove_from_fan_lists(connection, user_id, commit: bool = True):
    """
    Take a member's ID out of everybody's Wrapped fan lists, where it is stored as a key of the JSON
    objects fan_of_users and users_fans. For deleting a member's data, and for a member who asked not
    to be featured, so other members' Wrapped stop showing them, including Wrapped from before they asked
    :param connection: The database connection
    :param user_id: The member's user ID
    :param commit: False to leave the commit to the caller, as part of a larger transaction
    """
    cursor = connection.cursor()
    lock_fan_lists(cursor)
    key = str(user_id)
    # The LIKE narrows the update to rows that mention the member before any JSON is parsed. json.dumps
    # writes the integer keys as quoted strings, which is the form matched here
    pattern = f'%"{key}"%'
    for column in ("fan_of_users", "users_fans"):
        cursor.execute(f"""
            UPDATE hof_wrapped
            SET {column} = ({column}::jsonb - %s)::text
            WHERE {column} LIKE %s
        """, (key, pattern))
    if commit:
        connection.commit()
    cursor.close()


def delete_hof_wrapped_for_user_in_guild(connection, user_id, guild_id, year, commit: bool = True):
    """
    Delete one member's Wrapped in one guild and year, and take them out of that guild's fan lists for the
    year. For Wrapped's own cleanup of rows it saved for a member who deleted their data while it ran:
    the deletion already removed everything else, so nothing outside this server is touched
    :param connection: The database connection
    :param user_id: The member's user ID
    :param guild_id: The guild Wrapped was generated for
    :param year: The Wrapped year
    :param commit: False to leave the commit to the caller
    """
    cursor = connection.cursor()
    lock_fan_lists(cursor)
    cursor.execute("DELETE FROM hof_wrapped WHERE user_id = %s AND guild_id = %s AND year = %s",
                   (user_id, guild_id, year))
    key = str(user_id)
    for column in ("fan_of_users", "users_fans"):
        cursor.execute(f"""
            UPDATE hof_wrapped
            SET {column} = ({column}::jsonb - %s)::text
            WHERE guild_id = %s AND year = %s AND {column} LIKE %s
        """, (key, guild_id, year, f'%"{key}"%'))
    if commit:
        connection.commit()
    cursor.close()

def check_if_guild_wrapped_data_exists(connection, guild_id, year):
    """
    Whether a server has a Wrapped for a year: a member with a post that year who can still be shown. Rows of
    members who only reacted say nothing about the server's year, and members who asked not to be featured are
    left out of the server's Wrapped, so a server with only those has none to show
    """
    cursor = connection.cursor()
    cursor.execute("""
        SELECT 1 FROM hof_wrapped WHERE guild_id = %s AND year = %s AND hof_message_posts > 0
          AND NOT EXISTS (SELECT 1 FROM opted_out_member WHERE opted_out_member.user_id = hof_wrapped.user_id)
        LIMIT 1
    """, (guild_id, year))
    exists = cursor.fetchone() is not None
    cursor.close()
    return exists
