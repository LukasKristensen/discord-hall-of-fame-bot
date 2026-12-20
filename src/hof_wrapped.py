import asyncio
import collections
import contextlib
import discord as discord
import message_reactions
import datetime
from repositories import opt_out_repo, hof_wrapped_repo, hall_of_fame_message_repo, server_config_repo, hof_wrapped_guild_status_repo
import psycopg2
import os
import sys
import json
import traceback
import environment
import utils
from constants import version
from enums import command_refs
from translations import messages
# Named apart from discord.ext.commands, the name discord.py's own commands go by
import commands as commands_module
import wrapped_card

class WrappedIncomplete(Exception):
    """Some of a server's posts that year could not be read, so its numbers would be short or its year look empty"""


class ServerWrapped:
    """
    One server's Wrapped while it is made. Several servers are made at once, so each keeps its own members and
    counts here
    """

    def __init__(self, guild_id: int):
        self.guild_id = guild_id
        self.users = {}
        # The members with a post on the server's board, in any year. Everyone else in users reacted to a post that year
        self.authors = set()
        # The members left out before the posts were read, because they asked not to be featured
        self.left_out = set()
        # The year's posts Discord did not hand over for a reason a later run may not meet, such as an outage
        self.posts_not_read = 0
        self.rankings = None
        # How the server counts reactions, read once for all its posts. None reads it for each post
        self.reaction_config = None
        # The channels and threads already found, so an archived thread is asked of Discord once, not once per post
        self.channels = {}
        # How many of the year's posts were left out, by why, for the log
        self.skipped = collections.Counter()


class User:
    def __init__(self, user_id):
        self.reactionCount = 0  # Only reactions on HOF messages
        self.hallOfFameMessagePosts = 0
        self.fanOfUsers = {}
        self.usersFans = {}
        self.mostUsedChannels = {}
        self.mostReactedPost = {"post": None, "reaction_count": 0}
        self.mostUsedEmojis = {}
        # Every message the member sent in the server that year, for the fame rate. None when not counted
        self.messagesSent = None
        # The posts counted for this member, so Wrapped can tell when they deleted their data while it ran
        self.credited_posts = []
        self.id = user_id

    def get_hof_status(self):
        if self.hallOfFameMessagePosts > 50:
            return "🏆 Hall of Fame Superstar!"
        elif self.hallOfFameMessagePosts > 25:
            return "🏆 Hall of Fame All-Star!"
        elif self.hallOfFameMessagePosts > 10:
            return "🏆 Hall of Fame Legend!"
        elif self.hallOfFameMessagePosts > 0:
            return "🎉 Hall of Fame Member!"
        else:
            return "No Hall of Fame posts yet. Participate to get featured!"


def initialize_users(run: ServerWrapped, connection):
    for user_id in hall_of_fame_message_repo.find_members_for_guild(connection, run.guild_id):
        run.users[user_id] = User(user_id)
        run.authors.add(user_id)


def leave_out_members_who_are_gone(run: ServerWrapped, still_members):
    """
    Drop the members who deleted their data while Wrapped was being prepared or asked not to be
    featured, and take them out of everyone else's fan lists, so nothing is saved about them
    :param run: The server's Wrapped
    :param still_members: The IDs that are still the author of a post in the server
    """
    users = run.users
    gone = set(users) - set(still_members)
    for user_id in gone:
        del users[user_id]
    for user in users.values():
        for fans in (user.usersFans, user.fanOfUsers):
            for user_id in gone:
                fans.pop(user_id, None)


async def read_reactors(message: discord.Message) -> dict:
    """
    Who put each of a post's reactions on, by emoji. Read from Discord once and used both for the post's reaction
    count and for who reacted to whom, since each list costs a request per hundred users
    """
    return {reaction.emoji: [user async for user in reaction.users()] for reaction in message.reactions}


async def process_message_reactions(run: ServerWrapped, message: discord.Message, connection):
    users = run.users
    user_author = users[message.author.id]
    users_reacted = []

    reactors = await read_reactors(message)
    highest_reaction_count = await message_reactions.reaction_count(message, connection, run.reaction_config,
                                                                    reactors=reactors)
    user_author.hallOfFameMessagePosts += 1

    if highest_reaction_count > user_author.mostReactedPost["reaction_count"]:
        user_author.mostReactedPost["post"] = message
        user_author.mostReactedPost["reaction_count"] = highest_reaction_count

    for reaction in message.reactions:
        for reactor in reactors[reaction.emoji]:
            if getattr(reactor, "bot", False):
                continue
            user_id = reactor.id
            # Everyone who reacted is one of the author's fans, members without a featured post of their own
            # included. Members who asked not to be featured are taken out of the fan lists when they are saved
            if user_id not in users_reacted:
                users_reacted.append(user_id)
            if user_id in run.left_out:
                continue
            # A member who reacted gets a Wrapped of their own, whether or not they were ever featured
            if user_id not in users:
                users[user_id] = User(user_id)

            user_reactor = users[user_id]

            # Feature: Reaction count. One for each emoji a member put on the post, and nothing more per post
            user_reactor.reactionCount += 1

            # Feature: Most used emojis
            if reaction.emoji not in user_reactor.mostUsedEmojis:
                user_reactor.mostUsedEmojis[reaction.emoji] = 1
            else:
                user_reactor.mostUsedEmojis[reaction.emoji] += 1

    for user_id in users_reacted:
        # A member's reactions to their own posts are kept too: the server's setting for the author's own reaction
        # decides whether they count, and the card never names a member as their own fan
        # Feature: User's fans, one for each of the author's posts they reacted to
        user_author.usersFans[user_id] = user_author.usersFans.get(user_id, 0) + 1

        # Feature: Fan of users, for a reactor with a Wrapped of their own
        user_reactor = users.get(user_id)
        if user_reactor is None:
            continue
        if user_author.id not in user_reactor.fanOfUsers:
            user_reactor.fanOfUsers[user_author.id] = 1
        else:
            user_reactor.fanOfUsers[user_author.id] += 1


def counted(count, singular: str, plural: str = None) -> str:
    """A count with its word, singular for one: 1 post, 3 posts, 1 time"""
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


# How often a run says how far it has come, so a large server is not taken for stuck
progress_every_posts = 25
progress_every_members = 5


def print_progress(run: ServerWrapped, step: str, done: int, total: int, every: int, started: datetime.datetime):
    """
    Print how far a step has come every few items and at the end, with the time it has taken so far. Named by
    server, since several are made at once
    """
    if done == total or done % every == 0:
        elapsed = (datetime.datetime.now() - started).total_seconds()
        print(f"  [{run.guild_id}] {step}: {done}/{total} ({elapsed:.0f}s)", flush=True)


async def find_channel(run: ServerWrapped, guild: discord.Guild, channel_id: int):
    """Where a post was written, asked of Discord once per channel, as wrapped_card.find_channel finds it"""
    if channel_id not in run.channels:
        run.channels[channel_id] = await wrapped_card.find_channel(guild, channel_id)
    return run.channels[channel_id]


async def process_hof_messages_from_db(run: ServerWrapped, guild: discord.Guild, connection):
    users = run.users
    # Only posts featured this year or later, so the earlier years' posts are not fetched from Discord one by one
    messages = hall_of_fame_message_repo.get_hall_of_fame_messages_for_guild_since_year(
        connection, guild.id, version.WRAPPED_YEAR)
    print(f"[{guild.id}] Reading {len(messages)} posts from Discord", flush=True)
    started = datetime.datetime.now()

    for index, message in enumerate(messages, start=1):
        print_progress(run, "Posts read", index, len(messages), progress_every_posts, started)
        # A post whose author was removed by deleting their data on /my_data is credited to nobody,
        # even though Discord still knows who wrote it
        if message['author_id'] == hall_of_fame_message_repo.NO_AUTHOR_ID:
            run.skipped[SKIPPED_NO_AUTHOR] += 1
            continue
        # Not fetched at all for a member who is left out, such as one who asked not to be featured
        if message['author_id'] not in users:
            run.skipped[SKIPPED_LEFT_OUT] += 1
            continue
        channel_id = message['channel_id']
        message_id = message['message_id']
        try:
            channel = await find_channel(run, guild, channel_id)
        except Exception:
            # Discord could not be reached or answered with an error, which a later run may not meet
            run.posts_not_read += 1
            continue
        if channel is None:
            run.skipped[SKIPPED_NO_CHANNEL] += 1
            continue
        try:
            message = await channel.fetch_message(message_id)
        except (discord.NotFound, discord.Forbidden):
            # Deleted since, or out of the bot's reach: a later run would not read it either
            run.skipped[SKIPPED_GONE] += 1
            continue
        except Exception:
            # Discord could not be reached or answered with an error, which a later run may not meet
            run.posts_not_read += 1
            continue
        if message.author.bot:
            run.skipped[SKIPPED_BOT] += 1
            continue
        if message.author.id not in users:
            run.skipped[SKIPPED_LEFT_OUT] += 1
            continue
        if message.created_at.year != version.WRAPPED_YEAR:
            run.skipped[SKIPPED_OTHER_YEAR] += 1
            continue
        user = users[message.author.id]
        user.credited_posts.append(message_id)
        await process_message_reactions(run, message, connection)
        # Most used channels. A post in a thread counts for the channel the thread is in, such as a forum, rather
        # than for the thread, which is often one conversation
        place = channel.parent_id if isinstance(channel, discord.Thread) and channel.parent_id else channel.id
        user.mostUsedChannels[place] = user.mostUsedChannels.get(place, 0) + 1
    print(f"[{guild.id}] {posts_read_line(run, len(messages))}", flush=True)
    posters = sum(1 for user in users.values() if user.hallOfFameMessagePosts)
    print(f"[{guild.id}] {posters} members with posts this year", flush=True)
    return users


# Why a post featured that year is left out of Wrapped, as the log says it
SKIPPED_NO_AUTHOR = "credited to nobody"
SKIPPED_LEFT_OUT = "by members left out"
SKIPPED_NO_CHANNEL = "in channels the bot cannot find"
SKIPPED_GONE = "deleted or out of the bot's reach"
SKIPPED_BOT = "by bots"
SKIPPED_OTHER_YEAR = "written in another year"


def posts_read_line(run: ServerWrapped, fetched: int) -> str:
    """How many of the posts read were counted, and why the others were not, so an empty year can be explained"""
    counted = fetched - sum(run.skipped.values()) - run.posts_not_read
    line = f"{counted} of {fetched} posts counted"
    reasons = [f"{count} {reason}" for reason, count in run.skipped.most_common()]
    if run.posts_not_read:
        reasons.append(f"{run.posts_not_read} not read from Discord")
    return f"{line}, left out: {', '.join(reasons)}" if reasons else line


async def create_embed(discord_user, data_for_user_wrapped, bot):
    user_wrapped = User(discord_user.id)
    user_wrapped.reactionCount = data_for_user_wrapped['reaction_count']
    user_wrapped.hallOfFameMessagePosts = data_for_user_wrapped['hof_message_posts']
    user_wrapped.fanOfUsers = json.loads(data_for_user_wrapped['fan_of_users'])
    user_wrapped.usersFans = json.loads(data_for_user_wrapped['users_fans'])
    user_wrapped.mostUsedChannels = json.loads(data_for_user_wrapped['most_used_channels'])
    user_wrapped.mostUsedEmojis = json.loads(data_for_user_wrapped['most_used_emojis'])
    user_wrapped.userRanks = json.loads(data_for_user_wrapped['user_ranks'])
    if data_for_user_wrapped['most_reacted_post_message_id'] and data_for_user_wrapped['most_reacted_post_channel_id']:
        try:
            channel = bot.get_channel(data_for_user_wrapped['most_reacted_post_channel_id'])
            if isinstance(channel, discord.TextChannel):
                message = await channel.fetch_message(data_for_user_wrapped['most_reacted_post_message_id'])
                user_wrapped.mostReactedPost["post"] = message
        except Exception:
            user_wrapped.mostReactedPost["post"] = None
    user_wrapped.mostReactedPost["reaction_count"] = data_for_user_wrapped['most_reacted_post_reaction_count']

    embed = discord.Embed(
        title=f"✨ Hall Of Fame Wrapped {version.WRAPPED_YEAR} ✨",
        description=(
            f"📅 **User:** {discord_user.mention}\n"
        ),
        color=discord.Color.gold()
    )
    # The avatar the member shows in this server, falling back to their own and then Discord's default
    embed.set_thumbnail(url=discord_user.display_avatar.url)

    if user_wrapped.hallOfFameMessagePosts > 0:
        embed.description += f"\n{user_wrapped.get_hof_status()}\n"
        embed.add_field(name="🏅 Hall of Fame Posts", value=counted(user_wrapped.hallOfFameMessagePosts, "post"), inline=True)
        embed.add_field(name="🎉 You gave", value=f"{counted(user_wrapped.reactionCount, 'reaction')} on HOF posts", inline=True)
        embed.add_field(name="🎊 Reactions Received", value=f"{counted(sum(user_wrapped.usersFans.values()), 'reaction')} on your HOF posts", inline=True)

        # Most Used Channels Section
        most_used_channel_names = sorted(user_wrapped.mostUsedChannels.items(), key=lambda x: x[1], reverse=True)[:5]
        channel_list = "\n".join(
            f"**<#{channel[0]}>**: {counted(channel[1], 'time')}"
            for channel in most_used_channel_names
        )
        embed.add_field(
            name="📢 Most Used Channels (HOF)",
            value=channel_list if channel_list else "No channels yet.",
            inline=False
        )
        embed.add_field(
            name="🧠 Total HOF Channels Used",
            value=f"Your HOF posts were from across **{len(user_wrapped.mostUsedChannels)}** different channels!",
            inline=True
        )

    # Most Used Emojis Section
    most_used_emojis = sorted(user_wrapped.mostUsedEmojis.items(), key=lambda x: x[1], reverse=True)[:5]
    emoji_list = "\n".join(f"{emoji[0]}: {counted(emoji[1], 'time')}" for emoji in most_used_emojis)
    embed.add_field(
        name="😄 Most Used Emojis (HOF)",
        value=emoji_list if emoji_list else "No emojis yet.",
        inline=False
    )

    # Fans and Fan Of
    top_fans = sorted(user_wrapped.usersFans.items(), key=lambda x: x[1], reverse=True)[:5]
    fans_list = "\n".join(
        f"**<@{fan[0]}>**: {counted(fan[1], 'reaction')}"
        for fan in top_fans
    )
    embed.add_field(
        name="👥 Your Top Fans (HOF)",
        value=fans_list if fans_list else "No fans yet.",
        inline=False
    )

    top_user_fans = sorted(user_wrapped.fanOfUsers.items(), key=lambda x: x[1], reverse=True)[:5]
    fan_of_list = "\n".join(
        f"**<@{fan[0]}>**: {counted(fan[1], 'reaction')}"
        for fan in top_user_fans
    )
    embed.add_field(
        name="💖 You Were a Fan Of (HOF)",
        value=fan_of_list if fan_of_list else "No fan-of data yet.",
        inline=False
    )

    embed = add_rankings(embed, user_wrapped.userRanks)

    if user_wrapped.mostReactedPost["post"] is not None:
        # Most Reacted Post Section
        post = user_wrapped.mostReactedPost["post"]
        if post is not None and hasattr(post, 'content'):
            most_reacted_post = user_wrapped.mostReactedPost
            heading = f"**Reactions:** {most_reacted_post['reaction_count']} 🎉\n**Content:** "
            # A message can be longer than an embed field, and Discord rejects the whole card over one
            # field that is too long, so the text is cut to what fits after the reactions line
            content = (utils.truncate_content(post.content, commands_module.embed_field_value_limit - len(heading))
                       if post.content else '*No text content*')
            embed.add_field(
                name="🔥 Most Reacted HOF Post",
                value=heading + content,
                inline=False
            )
            if hasattr(post, 'attachments') and post.attachments:
                embed.set_image(url=post.attachments[0].url)
            if hasattr(post, 'jump_url'):
                embed.add_field(
                    name="🔗 Post Link",
                    value=f"[Jump to post]({post.jump_url})",
                    inline=False
                )

    embed.set_footer(text=messages.INVITE_FOOTER)
    return embed


def next_wrapped_year(now: datetime.datetime = None) -> int:
    """
    The year the next Wrapped is made for. Wrapped is made each December for the year then ending, so the
    next one is this year's until WRAPPED_YEAR moves on to it, and next year's from then on
    :param now: The current time, taken from the clock when not supplied
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return max(now.year, version.WRAPPED_YEAR + 1)


def guilds_to_process(guilds, requested_ids: list[str]) -> list:
    """
    The servers a run of this script makes Wrapped for: every server the bot is in, or only those named on
    the command line, such as a few test servers on the development bot
    :param guilds: The servers the bot is in
    :param requested_ids: Server IDs given as arguments, none for every server
    :return: The servers to process, in the bot's order
    """
    if not requested_ids:
        return list(guilds)
    wanted = {int(guild_id) for guild_id in requested_ids}
    return [guild for guild in guilds if guild.id in wanted]


def missing_wrapped_text(server_has_wrapped: bool, opted_out: bool = False, now: datetime.datetime = None) -> str:
    """
    What /hof_wrapped and /server_hof_wrapped answer when there is no Wrapped to show, and why
    :param server_has_wrapped: Whether the server has a Wrapped for WRAPPED_YEAR at all
    :param opted_out: Whether the member asking chose not to be featured, which leaves them out of every Wrapped
    :param now: The current time, for tests
    """
    if opted_out:
        return messages.WRAPPED_NONE_OPTED_OUT.format(command=command_refs.MY_DATA)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if (now.year, now.month) < (version.WRAPPED_YEAR, 12):
        return messages.WRAPPED_NOT_OUT_YET.format(year=version.WRAPPED_YEAR)
    template = messages.WRAPPED_NONE_FOR_MEMBER if server_has_wrapped else messages.WRAPPED_NONE_FOR_SERVER
    return template.format(year=version.WRAPPED_YEAR, next_year=next_wrapped_year(now))


def rank_stats(users: dict, counts_own_reactions: bool = False):
    rankings = {
        "hallOfFameMessagePosts": [],
        "mostUsedChannels": [],
        "mostUsedEmojis": [],
        "fanOfUsers": [],
        "usersFans": [],
    }
    for user in users.values():
        rankings["hallOfFameMessagePosts"].append((user.id, user.hallOfFameMessagePosts))
        rankings["mostUsedChannels"].append((user.id, len(user.mostUsedChannels)))
        rankings["mostUsedEmojis"].append((user.id, sum(user.mostUsedEmojis.values())))
        rankings["fanOfUsers"].append((user.id, reactions_given(user, counts_own_reactions)))
        rankings["usersFans"].append((user.id, reactions_received(user, counts_own_reactions)))
    for key in rankings.keys():
        rankings[key].sort(key=lambda x: x[1], reverse=True)
    return rankings


def add_rankings(embed, user_ranks: dict):
    embed.add_field(
        name="📊 Your Rankings (HOF):",
        value=(
            f"**Hall of Fame Posts:** #{user_ranks['hallOfFameMessagePosts']}\n"
            f"**Most Used Channels:** #{user_ranks['mostUsedChannels']}\n"
            f"**Most Used Emojis:** #{user_ranks['mostUsedEmojis']}\n"
            f"**Received the Most Reactions:** #{user_ranks['usersFans']}\n"
            f"**Gave the Most Reactions:** #{user_ranks['fanOfUsers']}\n"
        ),
        inline=False
    )
    return embed


def get_user_rank(rankings: dict, user: User):
    user_ranks = {}
    for stat, ranked_list in rankings.items():
        user_rank = next((i + 1 for i, (member, _) in enumerate(ranked_list) if member == user.id), None)
        user_ranks[stat] = user_rank
    return user_ranks


@contextlib.contextmanager
def transaction(connection):
    """
    Run the block as one transaction, committed at its end and rolled back if it fails. A server's connection
    otherwise commits each statement on its own, so it holds no locks while Discord is read for its posts, which
    would keep the bot from changing a table when it starts
    """
    autocommit = getattr(connection, "autocommit", False)
    if autocommit:
        connection.autocommit = False
    try:
        yield
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        if autocommit:
            connection.autocommit = True


def save_server_wrapped(connection, guild_id, users, year, rankings: dict = None):
    """
    Save every member's Wrapped for a server, on the server's own connection and in one statement, so a server is
    saved whole or not at all and a member's card never compares them with a server saved halfway. The rows are
    made ready first, so the fan lists lock, which the bot's opt-out and data deletion wait for, is held only for
    the statement that writes them
    """
    rows = []
    for user in users:
        user_ranks = get_user_rank(rankings, user) if rankings is not None else {}
        post = user.mostReactedPost["post"]
        rows.append({
            "guild_id": guild_id,
            "user_id": user.id,
            "year": year,
            "reaction_count": user.reactionCount,
            "hof_message_posts": user.hallOfFameMessagePosts,
            "most_used_channels": json.dumps(user.mostUsedChannels),
            "most_used_emojis": json.dumps({str(k): v for k, v in user.mostUsedEmojis.items()}),
            "most_reacted_post_message_id": post.id if post and hasattr(post, 'id') else None,
            "most_reacted_post_channel_id": post.channel.id if post and hasattr(post, 'channel') else None,
            "most_reacted_post_reaction_count": user.mostReactedPost["reaction_count"],
            "fan_of_users": json.dumps(user.fanOfUsers),
            "users_fans": json.dumps(user.usersFans),
            "user_ranks": json.dumps(user_ranks),
            "messages_sent": user.messagesSent,
        })
    with transaction(connection):
        hof_wrapped_repo.insert_hof_wrapped_rows(connection, rows, commit=False)


async def main(guild_id: int, bot: discord.Client, connection) -> int:
    """
    Make and save the server's Wrapped for WRAPPED_YEAR
    :return: The posts saved in the server's Wrapped, 0 when nothing was saved
    :raises WrappedIncomplete: When any of the year's posts could not be read for a reason a later run may not
        meet. Nothing is saved
    """
    run = ServerWrapped(guild_id)
    users = run.users

    print(f"[{guild_id}] Hall Of Fame Wrapped {version.WRAPPED_YEAR} is being prepared... 🎁")
    guild = bot.get_guild(guild_id)

    initialize_users(run, connection)
    run.reaction_config = server_config_repo.get_reaction_config(connection, guild_id)
    # A member who asked not to be featured is left out before anything is read from Discord, so their posts are
    # not fetched and their reactions are not counted. Asking while Wrapped runs is caught again below
    # So is a member who deleted their data that year or since, whose reactions would otherwise bring them back
    for user_id in (opt_out_repo.find_opted_out(connection, users)
                    | hof_wrapped_repo.find_deleted_for_year(connection, version.WRAPPED_YEAR)):
        users.pop(user_id, None)
        run.left_out.add(user_id)
    await process_hof_messages_from_db(run, guild, connection)
    # The bot was removed while the posts were read. Its posts are gone with the server, which says nothing
    # about the members, so nothing is saved rather than treating every one of them as having left
    if not server_config_repo.check_if_guild_exists(connection, guild_id):
        print(f"[{guild_id}] The server left while its Wrapped was prepared, so none was saved")
        return 0
    # A post Discord did not hand over would be missing from its author's and its fans' numbers, and an outage
    # would look like an empty year. discord.py already retries server errors and rate limits within each
    # request, so a post still unread is worth stopping for: nothing is saved, and a later run tries again
    if run.posts_not_read:
        raise WrappedIncomplete(f"{run.posts_not_read} of the year's posts could not be read from Discord")
    # A member who deleted their data while the posts were read is left out. A member who asked not to be
    # featured keeps their earlier posts, but Wrapped records whose posts they reacted to, which is new data
    # about them, so they are left out too, whether they posted or only reacted. Checked after the posts were
    # read, so asking while Wrapped runs counts
    reactors = set(users) - run.authors
    leave_out_members_who_are_gone(run, (members_still_credited(run, connection) | reactors)
                                   - opt_out_repo.find_opted_out(connection, users)
                                   - hof_wrapped_repo.find_deleted_for_year(connection, version.WRAPPED_YEAR))

    # Every member ever featured is read in, so a year without posts would still save a row for each of them,
    # all without a post. That year has no Wrapped, so nothing is saved and the server's is not announced.
    # Counted after the members who are gone were left out, whose posts no longer count
    if not any(user.hallOfFameMessagePosts for user in users.values()):
        print(f"[{guild_id}] No posts were featured in {version.WRAPPED_YEAR}, so no Wrapped was saved")
        return 0

    run.rankings = rank_stats(users, counts_own_reactions(connection, guild_id))

    # A fame rate needs a post that year. Every member ever featured in the server is read in, and with
    # thousands of members across the servers, searching for those without one would only spend Discord's
    # strict limit on its message search
    posters = [user for user in users.values() if user.hallOfFameMessagePosts]
    print(f"[{guild_id}] Counting the messages of {len(posters)} members for the fame rate", flush=True)
    started = datetime.datetime.now()
    for index, user in enumerate(posters, start=1):
        # Asked again before each search, which reads from Discord, so a member who opts out while Wrapped runs
        # is not searched for. Their row is then left out when it is saved
        if not opt_out_repo.is_opted_out(connection, user.id):
            user.messagesSent = await count_messages_sent(bot, guild_id, user.id, version.WRAPPED_YEAR)
        print_progress(run, "Members counted", index, len(posters), progress_every_members, started)
    save_server_wrapped(connection, guild.id, list(users.values()), version.WRAPPED_YEAR, run.rankings)
    forget_members_who_deleted_meanwhile(run, connection)
    # What was saved, after members who deleted their data or asked not to be featured meanwhile were left out,
    # so a server whose posters all left is not announced
    return hof_wrapped_repo.count_wrapped_posts(connection, guild_id, version.WRAPPED_YEAR)


# Discord's message search, which counts a member's messages. It also sends the one result asked for, which is
# never used, since the search allows no fewer
SEARCH_ROUTE = "/guilds/{guild_id}/messages/search"
# How often a server that is not indexed yet is asked again, and the longest wait between the tries
search_attempts = 3
search_wait_limit_seconds = 10


async def count_messages_sent(bot, guild_id: int, user_id: int, year: int) -> int | None:
    """
    How many messages a member sent in a server during a year, for the fame rate. Discord's message search
    answers with the count and the one result asked for, the fewest it allows; only the count is read, and the
    result is dropped. discord.py does not have the endpoint, so it is called directly
    :return: The count, or None when Discord gave no answer, which leaves the fame rate out
    """
    start = datetime.datetime(year, 1, 1, tzinfo=datetime.timezone.utc)
    end = datetime.datetime(year + 1, 1, 1, tzinfo=datetime.timezone.utc)
    params = {"author_id": user_id, "min_id": discord.utils.time_snowflake(start),
              "max_id": discord.utils.time_snowflake(end), "limit": 1}
    route = discord.http.Route("GET", SEARCH_ROUTE, guild_id=guild_id)
    for _ in range(search_attempts):
        try:
            data = await bot.http.request(route, params=params)
        except discord.HTTPException:
            return None
        if isinstance(data, dict) and isinstance(data.get("total_results"), int):
            return data["total_results"]
        # A server Discord has not indexed yet is answered with how long to wait instead
        retry_after = data.get("retry_after") if isinstance(data, dict) else None
        await asyncio.sleep(min(float(retry_after or 2), search_wait_limit_seconds))
    return None


def members_still_credited(run: ServerWrapped, connection) -> set:
    """
    The members whose posts are still theirs. Deleting data credits a member's posts to nobody, so a
    member is gone when any post counted for them now has another author, even if a post featured after
    the deletion makes them an author here again. A member none of whose posts were counted this year is
    gone when they are no longer an author here at all
    :param run: The server's Wrapped
    :param connection: The database connection
    :return: The IDs of the members still credited
    """
    users, guild_id = run.users, run.guild_id
    authors = set(hall_of_fame_message_repo.find_members_for_guild(connection, guild_id))
    counted = [message_id for user in users.values() for message_id in user.credited_posts]
    current = hall_of_fame_message_repo.get_authors_of_messages(connection, guild_id, counted)
    # A post no longer stored has nobody to compare with, so it says nothing on its own
    detached = {user.id for user in users.values()
                if any(current.get(message_id, user.id) != user.id for message_id in user.credited_posts)}
    return authors - detached


def forget_members_who_deleted_meanwhile(run: ServerWrapped, connection):
    """
    Delete the Wrapped of members who deleted their data while Wrapped ran, which would otherwise give them
    their own row and their place in other members' fan lists back. Checked once every row is saved: a
    deletion before this check is finished here, and one after it removes the saved rows itself. Members
    who asked not to be featured were left out of users before saving.

    Only this server's Wrapped for the year is touched: the deletion itself removed the member everywhere
    else, and a member missing here for another reason has data in other servers that must stay
    :param run: The Wrapped just saved
    :param connection: The database connection
    """
    users, guild_id = run.users, run.guild_id
    if not server_config_repo.check_if_guild_exists(connection, guild_id):
        # The bot was removed while the rows were saved, after the server's data was deleted, so the rows
        # saved since are this server's alone and go the same way
        with transaction(connection):
            hof_wrapped_repo.delete_hof_wrapped_for_guild(connection, guild_id, commit=False)
        return
    # A member with a post is found by their posts' author changing, and anyone by the record of their deletion
    deleted = ((set(users) & run.authors) - members_still_credited(run, connection)) | (
        set(users) & hof_wrapped_repo.find_deleted_for_year(connection, version.WRAPPED_YEAR))
    # One transaction for each member, so the fan lists lock, which the bot's opt-out and data deletion wait for,
    # is held for one member's cleanup at a time
    for user_id in deleted:
        with transaction(connection):
            hof_wrapped_repo.delete_hof_wrapped_for_user_in_guild(connection, user_id, guild_id,
                                                                  version.WRAPPED_YEAR, commit=False)

def most_reacted_post(users) -> tuple[int, int, int] | None:
    """The server's post with the most reactions that year: its channel, message and reactions. None without one"""
    best = None
    for user in users:
        count = user.get('most_reacted_post_reaction_count', 0)
        channel_id = user.get('most_reacted_post_channel_id')
        message_id = user.get('most_reacted_post_message_id')
        if count and channel_id and message_id and (best is None or count > best[2]):
            best = (channel_id, message_id, count)
    return best


async def fetch_most_reacted_post(guild, users):
    """The server's most reacted post itself, for its words and picture. None when it is gone or out of reach"""
    best = most_reacted_post(users)
    if best is None:
        return None
    return await wrapped_card.fetch_post(guild, best[0], best[1])


def most_reacted_post_text(post, jump_url: str, count: int) -> str:
    """The post's words quoted, cut short and left out where the card leaves them out, then the jump link"""
    quote = wrapped_card.best_post_quote(post)
    link = f"[Jump to post]({jump_url}) ({count} reactions)"
    if not quote:
        return link
    return "\n".join(f"> {line}" for line in quote.splitlines()) + f"\n{link}"


def counts_own_reactions(connection, guild_id) -> bool:
    """Whether a server counts the author's own reaction toward its threshold, as it does unless turned off"""
    return server_config_repo.get_parameter_value(
        connection, guild_id, "include_author_in_reaction_calculation") is not False


def _reaction_total(user, column: str, attribute: str, counts_own: bool) -> int:
    """One of a member's reaction totals from their list of other members, stored as JSON in a saved row"""
    counts = user.get(column) if isinstance(user, dict) else getattr(user, attribute)
    if isinstance(counts, str):
        counts = json.loads(counts or "{}")
    own_id = user.get('user_id') if isinstance(user, dict) else user.id
    return wrapped_card.reaction_total(counts or {}, own_id, counts_own)


def reactions_received(user, counts_own: bool = False) -> int:
    """
    The reactions a member's posts received, one for each member who reacted to each post, from their fan list.
    Their own reactions count where the server counts the author's own reaction
    """
    return _reaction_total(user, 'users_fans', 'usersFans', counts_own)


def reactions_given(user, counts_own: bool = False) -> int:
    """
    The reactions a member gave, one for each post they reacted to, from the list of whose posts they reacted to,
    counted the same way as reactions received
    """
    return _reaction_total(user, 'fan_of_users', 'fanOfUsers', counts_own)


def create_server_embed(guild, users, post=None, counts_own: bool = False):
    """
    The server Wrapped's words, ending on its most reacted post's words and link when the post was read from
    Discord. server_wrapped_view lays them out as the card that is sent, with the post's picture or video
    :param post: The most reacted post's message, from fetch_most_reacted_post, None to show only its link
    :param counts_own: Whether the server counts the author's own reaction toward its threshold, from
                       counts_own_reactions, which decides whether members' reactions to their own posts count
    """
    user_list = list(users)

    # Aggregate totals
    total_posts = sum(user.get('hof_message_posts', 0) if isinstance(user, dict) else user.hallOfFameMessagePosts for user in user_list)
    total_reactions = sum(reactions_received(user, counts_own) for user in user_list)

    # Aggregate most used channels
    channel_counts = {}
    for user in user_list:
        channels = user.get('most_used_channels', '{}') if isinstance(user, dict) else user.mostUsedChannels
        if isinstance(channels, str):
            channels = json.loads(channels)
        for channel_id, count in channels.items():
            channel_counts[channel_id] = channel_counts.get(channel_id, 0) + count
    top_channels = sorted(channel_counts.items(), key=lambda x: x[1], reverse=True)[:5]
    channel_list = "\n".join(f"**<#{channel_id}>**: {counted(count, 'time')}" for channel_id, count in top_channels)

    # Aggregate most used emojis
    emoji_counts = {}
    for user in user_list:
        emojis = user.get('most_used_emojis', '{}') if isinstance(user, dict) else user.mostUsedEmojis
        if isinstance(emojis, str):
            emojis = json.loads(emojis)
        for emoji, count in emojis.items():
            emoji_counts[emoji] = emoji_counts.get(emoji, 0) + count
    top_emojis = sorted(emoji_counts.items(), key=lambda x: x[1], reverse=True)[:5]
    emoji_list = "\n".join(f"{emoji}: {counted(count, 'time')}" for emoji, count in top_emojis)

    # Top HOF members by posts
    top_members = sorted(
        user_list,
        key=lambda u: u.get('hof_message_posts', 0) if isinstance(u, dict) else u.hallOfFameMessagePosts,
        reverse=True
    )[:5]
    member_list = "\n".join(
        f"**<@{member['user_id'] if isinstance(member, dict) else member.id}>**: {counted(member.get('hof_message_posts', 0) if isinstance(member, dict) else member.hallOfFameMessagePosts, 'post')}"
        for member in top_members if (member.get('hof_message_posts', 0) if isinstance(member, dict) else member.hallOfFameMessagePosts) > 0
    )

    # Top fans (users who reacted the most)
    top_fans = sorted(user_list, key=lambda fan: reactions_given(fan, counts_own), reverse=True)[:5]
    fans_list = "\n".join(
        f"**<@{fan['user_id'] if isinstance(fan, dict) else fan.id}>**: "
        f"{counted(reactions_given(fan, counts_own), 'reaction')}"
        for fan in top_fans if reactions_given(fan, counts_own) > 0
    )

    embed = discord.Embed(
        title=f"🎁 Hall Of Fame Wrapped {version.WRAPPED_YEAR} - {guild.name} 🎁",
        description=(
            f"🏆 **Server Hall of Fame Recap**\n"
            f"Total HOF Posts: **{total_posts}**\n"
            f"Total Reactions on HOF Posts: **{total_reactions}**\n"
        ),
        color=discord.Color.purple()
    )
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)

    embed.add_field(
        name="📢 Most Used HOF Channels",
        value=channel_list if channel_list else "No HOF channels yet.",
        inline=False
    )
    embed.add_field(
        name="😄 Most Used HOF Emojis",
        value=emoji_list if emoji_list else "No HOF emojis yet.",
        inline=False
    )
    embed.add_field(
        name="🏅 Top Hall of Fame Members",
        value=member_list if member_list else "No HOF members yet.",
        inline=False
    )
    embed.add_field(
        name="👥 Top Fans (Gave The Most Reactions)",
        value=fans_list if fans_list else "No fans yet.",
        inline=False
    )

    embed.add_field(
        name="🔔 Get Your Own Hall Of Fame Wrapped!",
        value=(f"Use the command {command_refs.HOF_WRAPPED} to get your personal Hall Of Fame Wrapped summary!\n\n"
               f"{messages.REVIEW_ASK}"),
        inline=False
    )

    best = most_reacted_post(user_list)
    if best:
        channel_id, message_id, count = best
        jump_url = f"https://discord.com/channels/{guild.id}/{channel_id}/{message_id}"
        embed.add_field(
            name="🔥 Most Reacted HOF Post",
            value=most_reacted_post_text(post, jump_url, count),
            inline=False
        )
    embed.set_footer(text=messages.SERVER_WRAPPED_FOOTER)
    return embed


def server_wrapped_view(guild, users, post=None, counts_own: bool = False) -> discord.ui.LayoutView:
    """
    The server's Wrapped as it is sent: the words of create_server_embed in a card, with the most reacted post's
    picture or video under them. A card rather than an embed, since an embed cannot play a video. The media is
    chosen as on /hof_wrapped, by wrapped_card.best_post_media, so both Wrapped show the same. The card names
    members, so it is sent without pinging anyone
    :param post: The most reacted post's message, from fetch_most_reacted_post, None to show only its link
    :param counts_own: Whether the server counts the author's own reaction, as for create_server_embed
    """
    embed = create_server_embed(guild, users, post, counts_own)
    container = discord.ui.Container(accent_colour=embed.colour)
    heading = f"## {embed.title}\n{embed.description}"
    if embed.thumbnail.url:
        container.add_item(discord.ui.Section(heading, accessory=discord.ui.Thumbnail(embed.thumbnail.url)))
    else:
        container.add_item(discord.ui.TextDisplay(heading))
    for field in embed.fields:
        container.add_item(discord.ui.TextDisplay(f"**{field.name}**\n{field.value}"))
    media = wrapped_card.best_post_media(post) if most_reacted_post(users) else None
    if media is not None:
        container.add_item(discord.ui.MediaGallery(media))
    container.add_item(discord.ui.TextDisplay(f"-# {embed.footer.text}"))
    container.add_item(commands_module.build_server_wrapped_buttons())
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    # Only link buttons, which need no callback. Stopped, so discord.py does not keep it until restart
    view.stop()
    return view

async def post_server_wrapped(guild, connection):
    if guild is None:
        print(f"Guild with ID {guild} not found.")
        return

    hof_wrapped_data = hof_wrapped_repo.get_all_hof_wrapped_for_guild(connection, guild.id, version.WRAPPED_YEAR)
    post = await fetch_most_reacted_post(guild, hof_wrapped_data)
    view = server_wrapped_view(guild, hof_wrapped_data, post, counts_own_reactions(connection, guild.id))

    # hall of fame channel
    hall_of_fame_channel_id = server_config_repo.get_parameter_value(connection, guild.id, "hall_of_fame_channel_id")
    post_channel = guild.get_channel(hall_of_fame_channel_id)

    if post_channel is None or not isinstance(post_channel, discord.TextChannel) or not post_channel.permissions_for(guild.me).send_messages:
        print(f"No suitable channel found to post the Hall Of Fame Wrapped in guild {guild.name} (ID: {guild.id}).")
        return

    await post_channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
    print(f"Posted Hall Of Fame Wrapped for guild {guild.name} (ID: {guild.id}) in channel {post_channel.name}.")

# How many servers' Wrapped are made at once. Discord limits requests for each channel and each server, so servers
# made side by side wait on limits of their own rather than on each other's, and together they stay below the bot's
# limit of 50 requests a second. WRAPPED_SERVERS_AT_ONCE sets another number for a run, 1 making one at a time
servers_at_once = 4


def servers_at_once_for_run() -> int:
    """How many servers this run makes at once: WRAPPED_SERVERS_AT_ONCE when set to a whole number, at least 1"""
    try:
        return max(1, int(os.getenv("WRAPPED_SERVERS_AT_ONCE", servers_at_once)))
    except ValueError:
        return servers_at_once


# How long one try to connect to the database may take, so a database that does not answer fails in seconds
connect_timeout_seconds = 10
# How long to wait before each new try when the database cannot be reached, in seconds. A database that drops out
# for a few minutes is waited for, rather than failing every server made meanwhile
database_waits = (15, 30, 60, 120, 240)


async def connect_database():
    """
    A connection to the database, opened in a thread so the bot keeps answering Discord while it connects. One that
    cannot be reached is tried again after each of database_waits, and its error is raised once they are used up.
    Keepalives notice a connection that went away while Discord was read, rather than waiting on it for minutes
    """
    for wait in (*database_waits, None):
        try:
            return await asyncio.to_thread(
                psycopg2.connect, **environment.database_settings(), connect_timeout=connect_timeout_seconds,
                keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3)
        except psycopg2.OperationalError as error:
            if wait is None:
                raise
            reason = (str(error).strip().splitlines() or ["no reason given"])[0]
            print(f"The database could not be reached, trying again in {wait} seconds: {reason}", flush=True)
            await asyncio.sleep(wait)


async def make_server_wrapped(guild, bot) -> None:
    """
    Make, save and announce one server's Wrapped, and mark it done. On a database connection of its own, since
    several servers are made at once. It commits each statement on its own, apart from saving, so it holds no
    locks while the server's posts are read from Discord, which can take an hour on a large server
    """
    connection = await connect_database()
    connection.autocommit = True
    try:
        if hof_wrapped_guild_status_repo.is_hof_wrapped_processed(connection, guild.id, version.WRAPPED_YEAR):
            print(f"Hall Of Fame Wrapped already processed for guild {guild.id}, skipping...")
            return
        print(f"Processing guild: {guild.name} (ID: {guild.id})")
        start_time = datetime.datetime.now()
        try:
            posts_this_year = await main(guild.id, bot, connection)
        except WrappedIncomplete as error:
            # Left unfinished rather than marked done, so the next run makes this server's Wrapped
            print(f"Hall Of Fame Wrapped not made for guild {guild.id}, it is tried again next run: {error}")
            return
        completion_time = datetime.datetime.now() - start_time
        print(f"Completed Hall Of Fame Wrapped for guild {guild.name} (ID: {guild.id}) in {completion_time.total_seconds()} seconds.")

        # A server whose posts are all from earlier years has no Wrapped this year, so nothing is posted
        if posts_this_year > 0:
            await post_server_wrapped(guild, connection)

        hof_wrapped_guild_status_repo.mark_hof_wrapped_as_processed(connection, guild.id, version.WRAPPED_YEAR, completion_time.total_seconds())
    finally:
        connection.close()


async def make_wrapped_for_servers(guilds, bot, at_once: int) -> None:
    """
    Make the servers' Wrapped, at most at_once of them at a time, in one process so discord.py keeps track of every
    rate limit they share. A server that fails is reported and left unfinished for the next run, and the others go on
    """
    limit = asyncio.Semaphore(at_once)

    async def make(guild):
        async with limit:
            try:
                await make_server_wrapped(guild, bot)
            except Exception:
                print(f"Hall Of Fame Wrapped failed for guild {guild.id}, it is tried again next run", flush=True)
                traceback.print_exc()

    await asyncio.gather(*(make(guild) for guild in guilds))


async def run_wrapped(bot, requested_ids: list[str]) -> None:
    """
    Make this year's Wrapped for the bot's servers, or those requested, once the bot has logged in. Discord can
    report the bot ready again after a reconnect, which starts nothing a second time. The bot is closed however
    the run ends, a failure to prepare the database included, so the process ends rather than staying logged in
    with nothing to do, and running it again starts over
    :param bot: The logged in bot
    :param requested_ids: Server IDs given as arguments, none for every server
    """
    if getattr(bot, "wrapped_started", False):
        return
    bot.wrapped_started = True
    try:
        print(f'Logged in as {bot.user} (ID: {bot.user.id})')
        print('------')

        connection = await connect_database()
        try:
            hof_wrapped_repo.create_hof_wrapped_table(connection)
            hof_wrapped_guild_status_repo.create_hof_wrapped_progress_table(connection)

            selected_guilds = guilds_to_process(bot.guilds, requested_ids)
            at_once = servers_at_once_for_run()
            print(f"Making Wrapped {version.WRAPPED_YEAR} for {len(selected_guilds)} of {len(bot.guilds)} "
                  f"servers, {at_once} at once")

            for guild in selected_guilds:
                message_count = hall_of_fame_message_repo.count_messages_for_guild(connection, guild.id)
                hof_wrapped_guild_status_repo.create_progress_entry(connection, guild.id, version.WRAPPED_YEAR,
                                                                    message_count)
        finally:
            connection.close()

        await make_wrapped_for_servers(selected_guilds, bot, at_once)
    finally:
        await bot.close()


if __name__ == "__main__":
    # Only what Wrapped reads: the servers and their channels, and the text of the posts it fetches. Without the
    # message events, the run is not sent every message the bot can see, and as a plain client it leaves the
    # commands members use to the bot itself
    intents = discord.Intents.none()
    intents.guilds = True
    intents.message_content = True

    bot = discord.Client(intents=intents)

    @bot.event
    async def on_ready():
        # python hof_wrapped.py <server id> <server id> ... makes Wrapped for those servers only
        await run_wrapped(bot, sys.argv[1:])

    print("Logging in the bot...")
    # Decided the same way as for the bot, where an unset flag means production
    bot.token = os.getenv('DEV_KEY') if environment.is_development() else os.getenv('KEY')

    bot.run(bot.token)
