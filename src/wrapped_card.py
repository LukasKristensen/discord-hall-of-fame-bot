"""
Hall of Fame Wrapped as one card, and the two cards it opens.

/hof_wrapped posts the member's Wrapped in the channel as a single card: a star on the Hall of Fame walk, with
the member's name set in it, their fame rate drawn against the server's, their other numbers as chips, their fans
as bar charts, then their ranks, places, hours and best moment. Everything is drawn with Discord's own markdown, so
the card needs no image. It has buttons any member can press:
Year in squares and Top 10 open those cards privately for whoever pressed, and Get my Wrapped posts the
presser's own. They are DynamicItems keyed by the server, member and year in their custom_id, so they keep
working on cards posted before a restart.

Everything shown comes from the member's stored Wrapped and their stored board posts. The fame rate uses
the messages the member sent that year, counted by Discord's message search when Wrapped was made. The search
also returns one of those messages, which is dropped unread; only the count is kept. When a post was written
comes from its message ID, so no message is fetched for the cards either. What the card compares against, last
year's Wrapped, the server's board and the members just ahead and behind, is read from stored Wrapped rows when it is posted,
so nothing new is stored for it.
"""
import asyncio
import bisect
import calendar
import datetime
import json
import math
import re
import statistics
import threading
import time
from collections import Counter
from dataclasses import dataclass, field

import discord
import psycopg2.extensions

import board_post
import setup_check
import utils
from repositories import global_profile_repo, hall_of_fame_message_repo, hof_wrapped_repo, opt_out_repo
from translations import messages

# Set by main at startup: lends a database connection, and opens a member's own Wrapped
connect = None
open_wrapped_handler = None

# A fame rate at or under this earns The Sharpshooter
SHARPSHOOTER_RATE = 150
REGULAR_POSTS = 25
EXPLORER_CHANNELS = 5
TOP_POSTS = 10
# How many fans, members they were a fan of and channels the card lists, and how many emojis
LIST_LENGTH = 5
EMOJI_LIST_LENGTH = 5
# A member featured more often than once in this many messages sees their fame rate as a share instead
PERCENT_BELOW_RATE = 10
BEST_POST_QUOTE_LIMIT = 200
SQUARE_SHADES = "·▒▓█"
WEEKDAYS = ("Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays")
# The star the member's name is set in, at heading size. To be swapped for the bot's own gold star once it is
# uploaded as an application emoji, which the development and live bots each have their own copy of
STAR = "⭐"
# A fan who reacted to at least this many of the member's posts came back, and is counted as loyal
LOYAL_VISITS = 3
# The bars the card draws in inline code: this many pieces, filled and empty
BAR_WIDTH = 10
BAR_FILLED, BAR_EMPTY = "▰", "▱"
# The month chart's bars are shorter, so two months fit side by side on a phone
MONTH_BAR_WIDTH = 8
# Pads inside a month's chip: a no-break space, which Discord never collapses or trims
PAD = " "
# The fame rate's bars say how many times the server's rate it is from this many on
FAME_TIMES_FROM = 2
# A member is told their top percentage only up to this, since being in the bottom half is nothing to share
TOP_PERCENT_UP_TO = 50
# Everyone's totals across servers change only when Wrapped is made, so they are read once in this many seconds
# rather than for every card. A change of who is counted forgets them sooner: see forget_global_totals
GLOBAL_TOTALS_SECONDS = 3600
# The key the fame rate is ranked under, next to the keys of user_ranks
FAME_RATE = "fameRate"
# The year, when the totals were read on the monotonic clock, and each number's totals, smallest first
_global_totals: dict[int, tuple[float, dict[str, list]]] = {}
# Counts every time the kept totals were forgotten, so totals read across a change of who is counted are not kept
_global_totals_generation = 0
# One card reads everyone's totals at a time; the others wait for them rather than each reading them too
_global_totals_lock = threading.Lock()
# The longest any one read for the card may run before the database cancels it, everyone's totals included
WALK_STATEMENT_TIMEOUT_MS = 20_000


@dataclass
class Summary:
    """One member's Wrapped, as the card and the cards it opens read it"""
    guild_id: int
    user_id: int
    year: int
    posts: int
    reactions_received: int
    reactions_given: int
    messages_sent: int | None
    rank: int | None
    members: int
    server_messages_sent: int
    server_posts: int
    top_fans: list[tuple[int, int]]
    fans_of: list[tuple[int, int]]
    top_emojis: list[tuple[str, int]]
    top_channels: list[tuple[int, int]]
    ranks: dict
    channels_used: int
    best_post_channel_id: int | None
    best_post_message_id: int | None
    best_post_reactions: int
    # Fans who reacted to at least LOYAL_VISITS of the member's posts
    loyal_fans: int = 0
    # The member both most fond of the member and most liked by them: their ID, reactions in, reactions out
    co_star: tuple[int, int, int] | None = None
    # How much of each ranked number the member has, by the keys of user_ranks
    rank_values: dict = field(default_factory=dict)

    @property
    def top_fan(self):
        return self.top_fans[0] if self.top_fans else None

    @property
    def top_emoji(self):
        return self.top_emojis[0] if self.top_emojis else None

    @property
    def top_channel(self):
        return self.top_channels[0] if self.top_channels else None


def _ranked(counts: dict, limit: int) -> list:
    """The entries with the highest counts first, as stored in JSON, up to limit"""
    return sorted(counts.items(), key=lambda item: item[1], reverse=True)[:limit]


def reaction_total(counts: dict, own_id, counts_own_reactions: bool) -> int:
    """
    A member's reactions received or given, from the list of the members on the other side of them. Their
    reactions to their own posts count where the server counts the author's own reaction toward its threshold
    """
    own_id = str(own_id)
    return sum(count for member, count in counts.items()
               if counts_own_reactions or str(member) != own_id)


def build_summary(row: dict, totals: dict) -> Summary:
    """
    :param row: The member's hof_wrapped row
    :param totals: hof_wrapped_repo.get_guild_wrapped_totals for the same server and year, with
                   counts_own_reactions: whether the server counts the author's own reaction toward its threshold
    """
    own_id = str(row["user_id"])
    counts_own = totals.get("counts_own_reactions", False)
    all_fans = json.loads(row.get("users_fans") or "{}")
    all_fan_of = json.loads(row.get("fan_of_users") or "{}")
    # A member is never their own fan or favourite, whatever the server counts
    fans = {member: count for member, count in all_fans.items() if member != own_id}
    fan_of = {member: count for member, count in all_fan_of.items() if member != own_id}
    emojis = json.loads(row.get("most_used_emojis") or "{}")
    channels = json.loads(row.get("most_used_channels") or "{}")
    ranks = json.loads(row.get("user_ranks") or "{}")
    # One for each member who reacted to each of the member's posts, as the fan list counts them
    received = reaction_total(all_fans, own_id, counts_own)
    given = reaction_total(all_fan_of, own_id, counts_own)
    # Everyone who is both a fan and someone the member is a fan of; the one with the most reactions both ways
    both_ways = [member for member in fans if member in fan_of]
    co_star = max(both_ways, key=lambda member: (fans[member] + fan_of[member], -int(member)), default=None)
    return Summary(
        guild_id=row["guild_id"], user_id=row["user_id"], year=row["year"],
        posts=row.get("hof_message_posts") or 0,
        reactions_received=received,
        reactions_given=given,
        messages_sent=row.get("messages_sent"),
        rank=ranks.get("hallOfFameMessagePosts"),
        members=totals["members"],
        server_messages_sent=totals["messages_sent"], server_posts=totals["posts"],
        top_fans=[(int(member), count) for member, count in _ranked(fans, LIST_LENGTH)],
        fans_of=[(int(member), count) for member, count in _ranked(fan_of, LIST_LENGTH)],
        top_emojis=_ranked(emojis, EMOJI_LIST_LENGTH),
        top_channels=[(int(channel), count) for channel, count in _ranked(channels, LIST_LENGTH)],
        ranks=ranks,
        channels_used=len(channels),
        best_post_channel_id=row.get("most_reacted_post_channel_id"),
        best_post_message_id=row.get("most_reacted_post_message_id"),
        best_post_reactions=row.get("most_reacted_post_reaction_count") or 0,
        loyal_fans=sum(1 for count in fans.values() if count >= LOYAL_VISITS),
        co_star=(int(co_star), fans[co_star], fan_of[co_star]) if co_star is not None else None,
        rank_values={"hallOfFameMessagePosts": row.get("hof_message_posts") or 0,
                     "usersFans": received, "fanOfUsers": given,
                     "mostUsedChannels": len(channels)},
    )


@dataclass
class Walk:
    """What the card compares the member's Wrapped with, read when it is posted. Empty, the card leaves it out"""
    # The member's posts in this server, every year, as get_member_posts reads them
    posts: list[dict] = field(default_factory=list)
    last_year_posts: int | None = None
    last_year_rank: int | None = None
    # Every post in the server's Wrapped that year
    board_posts: int = 0
    # The members just ahead and just behind in posts: their ID, posts and stored rank in posts
    rival: tuple[int, int, int | None] | None = None
    behind: tuple[int, int, int | None] | None = None
    # Where the member's fame rate stands in the server: their place and how many members are ranked on it
    fame_place: tuple[int, int] | None = None
    # Where each of the member's numbers stands among everyone on Hall of Fame, keyed as user_ranks keys the ranks,
    # and FAME_RATE: their place and how many are counted
    global_places: dict[str, tuple[int, int]] = field(default_factory=dict)


def load_walk(connection, row: dict) -> Walk:
    """
    Read what the card compares against. Only reads: last year's Wrapped is the member's own, and the board's
    total and the members ahead and behind leave out members who asked not to be featured
    """
    guild_id, user_id, year = row["guild_id"], row["user_id"], row["year"]
    # The ladder needs a post and a rank to stand on; it is found by the stored rank, so members level on posts
    # still sit on the rungs next to each other, in the order the ranks show
    rank = posts_rank(row.get("user_ranks")) if row.get("hof_message_posts") else None
    last_year = hof_wrapped_repo.get_hof_wrapped(connection, guild_id, user_id, year - 1)
    return Walk(
        posts=hall_of_fame_message_repo.get_member_posts(connection, guild_id, user_id),
        last_year_posts=last_year.get("hof_message_posts") if last_year else None,
        last_year_rank=posts_rank((last_year or {}).get("user_ranks")),
        board_posts=hof_wrapped_repo.count_wrapped_posts(connection, guild_id, year),
        rival=hof_wrapped_repo.find_member_ahead(connection, guild_id, year, rank) if rank else None,
        behind=hof_wrapped_repo.find_member_behind(connection, guild_id, year, rank) if rank else None,
        fame_place=fame_place(connection, row),
        global_places=global_places(connection, user_id, year),
    )


def rate(posts: int, messages_sent: int) -> float | None:
    """The share of a member's messages that reached the board, to rank them on, None where fame_rate has none"""
    return posts / messages_sent if fame_rate(posts, messages_sent) is not None else None


def place_among(values: list, own) -> tuple[int, int]:
    """
    Where a value stands among values sorted smallest first: its place, shared with every value level with it, and
    how many are counted. The value need not be among them, since kept totals can be older than the member's own
    """
    place = len(values) - bisect.bisect_right(values, own) + 1
    return place, max(len(values), place)


def fame_place(connection, row: dict) -> tuple[int, int] | None:
    """Where the member's fame rate stands among the server's members whose messages were counted"""
    own = rate(row.get("hof_message_posts") or 0, row.get("messages_sent"))
    if own is None:
        return None
    rates = sorted(value for value in (rate(posts, messages_sent) for posts, messages_sent
                                       in hof_wrapped_repo.get_guild_fame_rates(connection, row["guild_id"], row["year"]))
                   if value is not None)
    return place_among(rates, own)


def global_totals(connection, year: int) -> dict[str, list]:
    """
    Everyone's numbers in the year across servers, each sorted smallest first and leaving out members with none
    of it, read at most once in GLOBAL_TOTALS_SECONDS
    """
    with _global_totals_lock:
        now = time.monotonic()
        cached = _global_totals.get(year)
        if cached is not None and now - cached[0] < GLOBAL_TOTALS_SECONDS:
            return cached[1]
        generation = _global_totals_generation
        totals = read_global_totals(connection, year)
        if generation == _global_totals_generation:
            _global_totals[year] = (now, totals)
        return totals


def forget_global_totals():
    """
    Read everyone's totals again for the next card, once a member opted out, hid their totals or deleted their
    data, or a server stopped or started counting in totals across servers, so nobody is counted for the rest of
    the hour who should not be
    """
    global _global_totals_generation
    _global_totals_generation += 1
    _global_totals.clear()


def read_global_totals(connection, year: int) -> dict[str, list]:
    """Everyone's numbers in the year across servers, each sorted smallest first, without members with none"""
    fields = list(hof_wrapped_repo.GLOBAL_FIELDS)
    rows = hof_wrapped_repo.get_global_wrapped_totals(connection, year)
    totals = {key: sorted(row[index] for row in rows if row[index] > 0)
              for index, key in enumerate(fields) if key in messages.WRAPPED_RANK_LABELS}
    posts, sent = fields.index("famePosts"), fields.index("messagesSent")
    totals[FAME_RATE] = sorted(value for value in (rate(row[posts], row[sent]) for row in rows) if value is not None)
    return totals


def global_places(connection, user_id: int, year: int) -> dict[str, tuple[int, int]]:
    """
    Where each of a member's numbers in the year stands among everyone on Hall of Fame. Empty for a member who hid
    their totals across servers, as their profile is, and without the numbers they have none of
    """
    if global_profile_repo.is_hidden(connection, user_id):
        return {}
    own = hof_wrapped_repo.get_member_global_wrapped(connection, user_id, year)
    if not any(own.values()):
        return {}
    totals = global_totals(connection, year)
    places = {key: place_among(totals[key], own[key]) for key in messages.WRAPPED_RANK_LABELS if own.get(key)}
    own_rate = rate(own["famePosts"], own["messagesSent"])
    if own_rate is not None:
        places[FAME_RATE] = place_among(totals[FAME_RATE], own_rate)
    return places


def top_percent(place: int | None, count: int) -> str | None:
    """
    A place as a top percentage, rounded up so it never flatters: "2%", or to a tenth under one percent, such as
    "0.4%". None outside the top half, or without a place
    """
    if not place or not count or 100 * place > TOP_PERCENT_UP_TO * count:
        return None
    # In whole numbers, so 3 in 1,000 stays 0.3% rather than gaining a tenth in floating point
    tenths = -(-1000 * place // count)
    if tenths < 10:
        return f"0.{tenths}%"
    return f"{-(-100 * place // count)}%"


def rank_line(rank: int, label: str, members: int, worldwide: tuple[int, int] | None) -> str:
    """One number's rank, then its top percentage in the server and worldwide, each left out outside the top half"""
    parts = [messages.WRAPPED_RANK_LINE.format(rank=rank, label=label)]
    here = top_percent(rank, members)
    if here is not None:
        parts.append(messages.WRAPPED_RANK_HERE.format(percent=here))
    everyone = top_percent(*worldwide) if worldwide else None
    if everyone is not None:
        parts.append(messages.WRAPPED_RANK_WORLDWIDE.format(percent=everyone))
    return " · ".join(parts)


def rank_lines(summary: Summary, walk: Walk) -> list[str]:
    """
    The fame rate's rank, then every rank the member holds, one line each. Every member of the server's Wrapped is
    ranked in every number, so a number the member has none of is left out rather than ranked at the bottom
    """
    lines = []
    if walk.fame_place:
        place, ranked = walk.fame_place
        lines.append(rank_line(place, messages.WRAPPED_RANK_FAME, ranked, walk.global_places.get(FAME_RATE)))
    for key, label in messages.WRAPPED_RANK_LABELS.items():
        if summary.ranks.get(key) and summary.rank_values.get(key, 1):
            lines.append(rank_line(summary.ranks[key], label, summary.members, walk.global_places.get(key)))
    return lines


def posts_rank(user_ranks) -> int | None:
    """A member's stored rank in posts, None when it is missing or stored in another shape"""
    try:
        ranks = json.loads(user_ranks or "{}")
    except (TypeError, ValueError):
        return None
    rank = ranks.get("hallOfFameMessagePosts") if isinstance(ranks, dict) else None
    return rank if isinstance(rank, int) else None


def fame_rate(posts: int, messages_sent: int | None) -> int | None:
    """
    One in how many messages reached the board, or None when the messages were not counted. Also None when
    more posts were featured than messages counted, which happens when Discord's search has not indexed all
    of a server, since no rate drawn from that would be true
    """
    if not posts or not messages_sent or posts > messages_sent:
        return None
    return max(1, round(messages_sent / posts))


def fame_text(posts: int, messages_sent: int | None) -> str | None:
    """
    The fame rate as the card shows it: "1 in 214" for most members, and a share such as "77%" for those who
    get most of their messages featured, where "1 in 1" would say nothing
    """
    rate = fame_rate(posts, messages_sent)
    if rate is None:
        return None
    if messages_sent / posts < PERCENT_BELOW_RATE:
        return f"{round(100 * posts / messages_sent)}%"
    return f"1 in {rate:,}"


def member_fame_rate(summary: Summary) -> int | None:
    return fame_rate(summary.posts, summary.messages_sent)


def server_fame_rate(summary: Summary) -> int | None:
    return fame_rate(summary.server_posts, summary.server_messages_sent)


def title_for(summary: Summary) -> tuple[str, str]:
    """The member's title and why they earned it: the first that fits"""
    rate = member_fame_rate(summary)
    if summary.rank == 1 and summary.posts:
        name, reason = messages.WRAPPED_TITLE_HEADLINER
    elif rate is not None and rate <= SHARPSHOOTER_RATE:
        name, reason = messages.WRAPPED_TITLE_SHARPSHOOTER
    elif summary.posts >= REGULAR_POSTS:
        name, reason = messages.WRAPPED_TITLE_REGULAR
    elif summary.reactions_given > summary.reactions_received:
        name, reason = messages.WRAPPED_TITLE_HYPE
    elif summary.channels_used >= EXPLORER_CHANNELS:
        name, reason = messages.WRAPPED_TITLE_EXPLORER
    else:
        name, reason = messages.WRAPPED_TITLE_RISING
    return name, reason.format(fame=fame_text(summary.posts, summary.messages_sent), posts=summary.posts,
                               channels=summary.channels_used)


def post_link(guild_id: int, channel_id: int, message_id: int) -> str:
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


def best_post_link(summary: Summary) -> str | None:
    if not (summary.best_post_channel_id and summary.best_post_message_id):
        return None
    return post_link(summary.guild_id, summary.best_post_channel_id, summary.best_post_message_id)


# A link written inside a spoiler, ||like this||, whose preview Discord hides behind the spoiler too
SPOILERED_LINK = re.compile(r"\|\|[^|]*https?://[^|]*\|\|")


def best_post_shown(message) -> tuple[discord.MediaGalleryItem, bool] | None:
    """
    The first picture or video of the best post, and whether it is a video. Taken as a board post takes it: from
    the attachments, then the stickers, then the link previews, such as a GIF, a picture or a link straight to a
    video file. Left out when Discord flagged it, when it comes from an age-restricted channel, since the card can
    be posted in any channel, or when there is none
    """
    if message is None or board_post.content_scan_flags(message):
        return None
    if setup_check.is_age_restricted(getattr(message, "channel", None)):
        return None
    for attachment in getattr(message, "attachments", None) or []:
        if board_post.is_media_attachment(attachment):
            return (discord.MediaGalleryItem(board_post.ascii_url(attachment.url),
                                             spoiler=board_post.attachment_is_spoiler(attachment)),
                    board_post.is_video_attachment(attachment))
    for sticker in getattr(message, "stickers", None) or []:
        # Animated Lottie stickers are JSON, which a gallery cannot show
        if getattr(sticker, "format", None) != discord.StickerFormatType.lottie:
            return discord.MediaGalleryItem(board_post.ascii_url(sticker.url)), False
    links, _kinds = board_post.preview_media(message)
    if links:
        spoiler = bool(SPOILERED_LINK.search(getattr(message, "content", None) or ""))
        return (discord.MediaGalleryItem(board_post.ascii_url(links[0]), spoiler=spoiler),
                board_post.has_extension(links[0], board_post.VIDEO_EXTENSIONS))
    return None


def best_post_media(message) -> discord.MediaGalleryItem | None:
    """The first picture or video of the best post, as best_post_shown finds it, to show with it"""
    shown = best_post_shown(message)
    return shown[0] if shown else None


def best_post_image(message) -> discord.MediaGalleryItem | None:
    """The best post's picture. None for a video, and wherever best_post_shown leaves the media out"""
    shown = best_post_shown(message)
    if shown is None or shown[1]:
        return None
    return shown[0]


def best_post_picture(message) -> discord.ui.Thumbnail | None:
    """
    The best post's picture as a thumbnail beside its brightest moment. None for a video, which a thumbnail
    cannot play and the card shows full width instead, and wherever best_post_media leaves the media out
    """
    item = best_post_image(message)
    if item is None:
        return None
    return discord.ui.Thumbnail(item.media.url, spoiler=item.spoiler)


def best_post_quote(message) -> str:
    """
    The best post's words, cut short, read from Discord when the card is made and never stored. Left out
    from an age-restricted channel, as its picture is, and for a message that is only a previewed link
    """
    if message is None or setup_check.is_age_restricted(getattr(message, "channel", None)):
        return ""
    # A message that is only a link to a GIF, a picture or a video shows that in place of the link, as Discord
    # and the board do, so the link is not quoted above it
    if board_post.message_media(message)[2]:
        return ""
    return board_post.truncate_content(getattr(message, "content", None) or "", BEST_POST_QUOTE_LIMIT)


async def fetch_best_post(guild, summary: Summary):
    """The best post itself, for its picture. None when it is gone or out of reach"""
    return await fetch_post(guild, summary.best_post_channel_id, summary.best_post_message_id)


async def find_channel(guild, channel_id: int):
    """
    Where a post was written: a text channel, a voice or stage channel's chat, or a thread, a forum's posts
    included. Threads that were archived are not kept by discord.py, so they are asked for. None when the channel is
    gone or out of the bot's reach, or cannot hold messages
    :raises discord.HTTPException: When Discord could not be asked, which a later try may not meet
    """
    channel = guild.get_channel_or_thread(channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden):
            return None
    return channel if hasattr(channel, "fetch_message") else None


async def fetch_post(guild, channel_id: int | None, message_id: int | None):
    """A post's message, read from Discord. None when it is gone or out of reach"""
    if not channel_id or not message_id:
        return None
    try:
        channel = await find_channel(guild, channel_id)
        if channel is None:
            return None
        return await channel.fetch_message(message_id)
    except (discord.HTTPException, discord.RateLimited):
        return None


def written_at(post: dict) -> datetime.datetime:
    """When a post's message was written, from its message ID"""
    return discord.utils.snowflake_time(post["message_id"])


def minutes_to_board(post: dict) -> float | None:
    """
    How long a post took from being written to reaching the board, in minutes. None when it is not known, or
    when the stored time is before the message was written, as for rows from before that time was kept
    """
    featured = post.get("featured_at")
    if featured is None:
        return None
    if featured.tzinfo is None:
        featured = featured.replace(tzinfo=datetime.timezone.utc)
    minutes = (featured - written_at(post)).total_seconds() / 60
    return minutes if minutes >= 0 else None


def typical_minutes_to_board(posts: list[dict], year: int) -> float | None:
    """The median time the year's posts took to reach the board, so one late post does not skew it"""
    times = [minutes for minutes in (minutes_to_board(post) for post in posts_in_year(posts, year))
             if minutes is not None]
    return statistics.median(times) if times else None


def duration_text(minutes: float, short: bool = False) -> str:
    """A time, short for a tile (47 min, 3 h, 2 days) or in words for a sentence (47 minutes, 3 hours)"""
    if minutes < 60:
        count, unit, abbreviation = max(1, round(minutes)), "minute", "min"
    elif minutes < 48 * 60:
        count, unit, abbreviation = round(minutes / 60), "hour", "h"
    else:
        count, unit, abbreviation = round(minutes / (24 * 60)), "day", None
    if short and abbreviation:
        return f"{count} {abbreviation}"
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"


def first_written(posts: list[dict]) -> datetime.datetime | None:
    """
    When the member's first post here was written: when their star was laid. From the message ID rather than the
    stored time, which older rows did not keep as when the post was featured
    """
    return min((written_at(post) for post in posts), default=None)


def ordinal(number: int) -> str:
    if 1 <= number <= len(messages.WRAPPED_WALK_ORDINALS):
        return messages.WRAPPED_WALK_ORDINALS[number - 1]
    suffix = "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def share_text(posts: int, board_posts: int) -> str | None:
    """The member's share of the year's board: "6.1%" under ten percent, "23%" above"""
    if not posts or not board_posts or posts > board_posts:
        return None
    share = 100 * posts / board_posts
    return f"{share:.1f}%" if share < 10 else f"{round(share)}%"


def rank_change_text(change: int) -> str:
    if change > 0:
        return f"▲ {change}"
    if change < 0:
        return f"▼ {-change}"
    return "="


def counted(count: int, noun: str) -> str:
    """A count with its noun: 1 post, 12 posts"""
    return f"{count:,} {noun}" if count == 1 else f"{count:,} {noun}s"


def bar(value: float, top: float, width: int = BAR_WIDTH) -> str:
    """A bar of width pieces filled in proportion to the top value, with at least one for anything above none"""
    filled = 0
    if value > 0 and top > 0:
        filled = min(width, max(1, round(width * value / top)))
    return BAR_FILLED * filled + BAR_EMPTY * (width - filled)


def fame_lines(summary: Summary, name: str) -> list[str]:
    """
    The fame rate as a heading, the messages it is out of, and bars comparing it with the server's. Nothing
    without a count, since no rate drawn without one would be true
    """
    fame = fame_text(summary.posts, summary.messages_sent)
    if fame is None:
        return []
    lines = [messages.WRAPPED_FAME_HEADING.format(fame=fame),
             messages.WRAPPED_FAME_MESSAGES.format(name=name, messages=f"{summary.messages_sent:,}")]
    server = fame_text(summary.server_posts, summary.server_messages_sent)
    if server is None:
        return lines
    # How often a message reached the board, so the more often, the longer the bar
    own_share = summary.posts / summary.messages_sent
    server_share = summary.server_posts / summary.server_messages_sent
    top = max(own_share, server_share)
    lines.append(messages.WRAPPED_FAME_MEMBER.format(bar=bar(own_share, top), fame=fame, name=name))
    lines.append(messages.WRAPPED_FAME_SERVER.format(bar=bar(server_share, top), fame=server))
    times = own_share / server_share
    if times >= FAME_TIMES_FROM:
        lines.append(messages.WRAPPED_FAME_TIMES.format(times=f"{round(times):,}"))
    return lines


def rank_change(summary: Summary, walk: Walk) -> int | None:
    """Ranks climbed since last year, negative for ranks lost. None without a rank both years"""
    if not (summary.rank and walk.last_year_rank):
        return None
    return walk.last_year_rank - summary.rank


def number_chips(summary: Summary, walk: Walk) -> list[tuple[str, str]]:
    """
    The headline numbers besides the fame rate, as value and label, in the order the card shows them. One that
    cannot be worked out, such as a share without the board's total or a change for a member with no Wrapped
    last year, is left out
    """
    chips = [(f"{summary.posts:,}", messages.WRAPPED_TILE_POSTS),
             (f"{summary.reactions_received:,}", messages.WRAPPED_TILE_RECEIVED),
             (f"{summary.reactions_given:,}", messages.WRAPPED_TILE_GIVEN)]
    share = share_text(summary.posts, walk.board_posts)
    if share is not None:
        chips.append((share, messages.WRAPPED_TILE_SHARE))
    speed = typical_minutes_to_board(walk.posts, summary.year)
    if speed is not None:
        chips.append((duration_text(speed, short=True), messages.WRAPPED_TILE_TO_BOARD))
    change = rank_change(summary, walk)
    if change is not None:
        chips.append((rank_change_text(change), messages.WRAPPED_TILE_RANKS))
    return chips


def number_notes(summary: Summary, walk: Walk) -> list[str]:
    """What the chips are compared with: last year's posts and rank"""
    last_year = summary.year - 1
    notes = []
    if walk.last_year_posts is not None:
        change = summary.posts - walk.last_year_posts
        if change:
            template = messages.WRAPPED_NOTE_MORE_POSTS if change > 0 else messages.WRAPPED_NOTE_FEWER_POSTS
            notes.append(template.format(count=f"{abs(change):,}", posts="post" if abs(change) == 1 else "posts",
                                         year=last_year))
        else:
            notes.append(messages.WRAPPED_NOTE_SAME_POSTS.format(year=last_year))
    change = rank_change(summary, walk)
    if change:
        template = messages.WRAPPED_NOTE_RANKS_UP if change > 0 else messages.WRAPPED_NOTE_RANKS_DOWN
        notes.append(template.format(count=abs(change), ranks="rank" if abs(change) == 1 else "ranks",
                                     year=last_year))
    elif change == 0:
        notes.append(messages.WRAPPED_NOTE_SAME_RANK.format(year=last_year))
    return notes


def chip_rows(chips: list[tuple[str, str]]) -> list[str]:
    """The chips three to a row, each value in inline code before its label"""
    return ["  ".join(f"`{value}` {label}" for value, label in chips[index:index + 3])
            for index in range(0, len(chips), 3)]


def numbers_lines(summary: Summary, walk: Walk) -> list[str]:
    lines = [messages.WRAPPED_NUMBERS_HEADING, *chip_rows(number_chips(summary, walk))]
    notes = number_notes(summary, walk)
    if notes:
        lines.append("-# " + " · ".join(notes))
    return lines


def bar_lines(members: list[tuple[int, int]]) -> list[str]:
    """A bar for each member, most first, against the first of them"""
    top = members[0][1] if members else 0
    return [messages.WRAPPED_BAR_LINE.format(bar=bar(count, top), count=f"{count:,}", member=f"<@{member}>")
            for member, count in members]


def people_lines(summary: Summary, name: str) -> list[str]:
    """The member's fans and the members they were a fan of, as bar charts"""
    lines = []
    if summary.top_fans:
        lines += [messages.WRAPPED_WALK_FANS, messages.WRAPPED_WALK_FANS_NOTE.format(name=name),
                  *bar_lines(summary.top_fans)]
        if summary.loyal_fans:
            fans = "1 fan" if summary.loyal_fans == 1 else f"{summary.loyal_fans:,} fans"
            lines.append(messages.WRAPPED_WALK_LOYAL.format(count=fans, name=name))
    if summary.fans_of:
        if lines:
            lines.append("")
        lines += [messages.WRAPPED_WALK_FAN_OF.format(name=name), messages.WRAPPED_WALK_FAN_OF_NOTE.format(name=name),
                  *bar_lines(summary.fans_of)]
        if summary.co_star:
            member, received, given = summary.co_star
            lines.append(messages.WRAPPED_WALK_CO_STAR.format(
                member=f"<@{member}>", received=received, reactions="reaction" if received == 1 else "reactions",
                given=given, name=name))
    return lines


def ladder_lines(summary: Summary, walk: Walk, name: str) -> list[str]:
    """
    The member between the members just ahead and just behind in posts. Each shows their own stored rank, or an
    arrow for one stored without it
    """
    if not summary.posts or not (walk.rival or walk.behind):
        return []
    lines = []
    if walk.rival:
        member, posts, rank = walk.rival
        lines.append(messages.WRAPPED_LADDER_OTHER.format(rank=f"#{rank}" if rank else "▲", member=f"<@{member}>",
                                                          posts=counted(posts, "post"))
                     + (messages.WRAPPED_WALK_RIVAL.format(ahead=counted(posts - summary.posts, "post"))
                        if posts > summary.posts else messages.WRAPPED_WALK_RIVAL_LEVEL))
    lines.append(messages.WRAPPED_LADDER_OWN.format(rank=f"#{summary.rank}" if summary.rank else "·", name=name,
                                                    posts=counted(summary.posts, "post")))
    if walk.behind:
        member, posts, rank = walk.behind
        lines.append(messages.WRAPPED_LADDER_OTHER.format(rank=f"#{rank}" if rank else "▼", member=f"<@{member}>",
                                                          posts=counted(posts, "post")))
    return lines


def ranks_lines(summary: Summary, walk: Walk, name: str) -> list[str]:
    """
    Every rank the member holds, one line each with its top percentage in the server and worldwide, then where
    they stand among the members around them
    """
    ranks = rank_lines(summary, walk)
    ladder = ladder_lines(summary, walk, name)
    if not ranks and not ladder:
        return []
    lines = [messages.WRAPPED_WALK_RANKS] + ranks
    if ranks and ladder:
        # A blank line, so the ladder's ranks do not run on from the member's own
        lines.append("")
    return lines + ladder


def places_lines(summary: Summary) -> list[str]:
    """The channels the member's posts came from, and the emojis they reacted with most"""
    lines = []
    if summary.top_channels:
        lines.append(messages.WRAPPED_WALK_CHANNELS.format(
            count=summary.channels_used,
            channels=" · ".join(f"<#{channel}> {count}" for channel, count in summary.top_channels)))
    if summary.top_emojis:
        lines.append(messages.WRAPPED_WALK_EMOJIS.format(
            emojis=" · ".join(f"{emoji} {count}" for emoji, count in summary.top_emojis)))
    return lines


def month_chart(dated: list[dict]) -> str:
    """
    The year's posts a bar per month, January to June down the left and July to December down the right. Each
    month is one chip of the same number of characters, its count padded, so the right column starts level on
    every line. Bars, not columns over the months' initials: the column blocks are seldom in Discord's code font,
    so they come from a wider one and drift off their months
    """
    per_month = Counter(post["written"].month for post in dated)
    top = max(per_month.values())
    digits = len(str(top))

    def cell(month: int) -> str:
        count = per_month.get(month, 0)
        return messages.WRAPPED_MONTH_CELL.format(month=calendar.month_abbr[month],
                                                  bar=bar(count, top, MONTH_BAR_WIDTH),
                                                  count=(str(count) if count else "").rjust(digits, PAD))

    return "\n".join(f"{cell(month)}  {cell(month + 6)}" for month in range(1, 7))


def hour_timestamp(hour: int, year: int) -> str:
    """
    An hour of the day, known in UTC, as a Discord timestamp, so each reader sees it in their own time. Set on the
    first of December of the Wrapped's year, the month the card is posted, so daylight saving is as it is then
    """
    moment = datetime.datetime(year, 12, 1, hour, tzinfo=datetime.timezone.utc)
    return f"<t:{int(moment.timestamp())}:t>"


def lights_lines(posts: list[dict], year: int) -> list[str]:
    """When the member's posts were written: a month chart, then the busiest month, day, hour and longest run"""
    dated = posts_in_year(posts, year)
    if not dated:
        return []
    month, count = Counter(post["written"].month for post in dated).most_common(1)[0]
    weekday = Counter(post["written"].weekday() for post in dated).most_common(1)[0][0]
    hour = Counter(post["written"].hour for post in dated).most_common(1)[0][0]
    facts = [messages.WRAPPED_WALK_BUSIEST.format(month=calendar.month_name[month], posts=count),
             WEEKDAYS[weekday], messages.WRAPPED_WALK_HOUR.format(time=hour_timestamp(hour, year))]
    run = longest_daily_run(post["written"].date() for post in dated)
    if run > 1:
        facts.append(messages.WRAPPED_WALK_RUN.format(days=f"{run} days"))
    return [messages.WRAPPED_WALK_LIGHTS, month_chart(dated), " · ".join(facts)]


def wrapped_container(summary: Summary, name: str, avatar_url: str | None, best_post=None,
                      walk: Walk | None = None) -> discord.ui.Container:
    """
    The member's Wrapped on one card, as a star on the Hall of Fame walk: their name set in the star with their
    title and when it was laid, the fame rate against the server's, the other numbers as chips, their people as
    bar charts, their ranks, places and hours, and their brightest moment
    :param best_post: The best post itself, for its words and picture, None when it could not be fetched
    :param walk: What the card compares against, None to leave those parts out
    """
    walk = walk or Walk()
    title, _reason = title_for(summary)
    shown_name = discord.utils.escape_markdown(name)
    container = discord.ui.Container(accent_colour=discord.Colour.gold())
    kicker = (messages.WRAPPED_WALK_KICKER_RANKED.format(rank=summary.rank, members=summary.members, year=summary.year)
              if summary.rank else messages.WRAPPED_WALK_KICKER.format(year=summary.year))
    byline = [title]
    laid = first_written(walk.posts)
    if laid is not None and laid.year <= summary.year:
        byline.append(messages.WRAPPED_WALK_STAR_LAID.format(date=f"<t:{int(laid.timestamp())}:D>"))
        byline.append(messages.WRAPPED_WALK_YEAR_ON_WALK.format(ordinal=ordinal(summary.year - laid.year + 1)))
    heading = f"{kicker}\n# {STAR} {shown_name}\n{' · '.join(byline)}"
    if avatar_url:
        container.add_item(discord.ui.Section(heading, accessory=discord.ui.Thumbnail(avatar_url)))
    else:
        container.add_item(discord.ui.TextDisplay(heading))

    for lines in (fame_lines(summary, shown_name), numbers_lines(summary, walk), people_lines(summary, shown_name),
                  ranks_lines(summary, walk, shown_name), places_lines(summary),
                  lights_lines(walk.posts, summary.year)):
        if lines:
            container.add_item(discord.ui.Separator())
            container.add_item(discord.ui.TextDisplay("\n".join(lines)))

    if summary.best_post_reactions:
        container.add_item(discord.ui.Separator())
        best = messages.WRAPPED_WALK_BEST.format(reactions=counted(summary.best_post_reactions, "reaction"))
        best_row = next((post for post in walk.posts if post["message_id"] == summary.best_post_message_id), None)
        speed = minutes_to_board(best_row) if best_row else None
        if speed is not None:
            best += " · " + messages.WRAPPED_WALK_BEST_SPEED.format(time=duration_text(speed))
        quote = best_post_quote(best_post)
        text = f"{best}\n>>> {quote}" if quote else best
        picture = best_post_picture(best_post)
        if picture is not None:
            container.add_item(discord.ui.Section(text, accessory=picture))
        else:
            container.add_item(discord.ui.TextDisplay(text))
            media = best_post_media(best_post)
            if media is not None:
                container.add_item(discord.ui.MediaGallery(media))

    buttons = [SquaresButton(summary.guild_id, summary.user_id, summary.year),
               TopButton(summary.guild_id, summary.user_id, summary.year)]
    link = best_post_link(summary)
    if link:
        buttons.append(discord.ui.Button(style=discord.ButtonStyle.link, label=messages.WRAPPED_JUMP, url=link))
    buttons.append(MineButton(summary.guild_id))
    container.add_item(discord.ui.TextDisplay(messages.WRAPPED_REVIEW_ASK))
    container.add_item(discord.ui.ActionRow(*buttons))
    return container


def wrapped_view(summary: Summary, name: str, avatar_url: str | None, best_post=None,
                 walk: Walk | None = None) -> discord.ui.LayoutView:
    """The card as posted. Its buttons are DynamicItems, so it needs no timeout"""
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(wrapped_container(summary, name, avatar_url, best_post, walk))
    return view


async def read_walk(row: dict) -> Walk:
    """What the card compares against, or nothing before main has lent a way to the database"""
    if connect is None:
        return Walk()
    async with connect() as connection:
        # Off the event loop, as psycopg2 holds it while a query runs, and reading everyone's totals when they are
        # not kept reads every Wrapped of the year
        return await asyncio.to_thread(load_walk_in_time, connection, row)


def load_walk_in_time(connection, row: dict) -> Walk:
    """
    What the card compares against, with the database cancelling any read that runs too long. A card whose reads
    were cancelled is posted without the comparisons rather than not at all
    """
    try:
        with utils.statement_timeout(connection, WALK_STATEMENT_TIMEOUT_MS):
            return load_walk(connection, row)
    except psycopg2.extensions.QueryCanceledError:
        return Walk()


async def send_wrapped(interaction: discord.Interaction, row: dict, totals: dict):
    """
    Post the member's Wrapped card in the channel. Deferred first, as the best post is fetched for its words
    and picture. No one it names is pinged
    """
    await interaction.response.defer(thinking=True)
    summary = build_summary(row, totals)
    walk = await read_walk(row)
    best_post = await fetch_best_post(interaction.guild, summary)
    member = interaction.user
    avatar = getattr(getattr(member, "display_avatar", None), "url", None)
    view = wrapped_view(summary, getattr(member, "display_name", None) or member.name, avatar, best_post, walk)
    await interaction.followup.send(view=view, allowed_mentions=discord.AllowedMentions.none())


def posts_in_year(posts: list[dict], year: int) -> list[dict]:
    """The posts written in the year, each with when it was written, taken from its message ID"""
    dated = []
    for post in posts:
        written = discord.utils.snowflake_time(post["message_id"])
        if written.year == year:
            dated.append({**post, "written": written})
    return dated


def longest_daily_run(dates) -> int:
    days = sorted(set(dates))
    best = run = 0
    previous = None
    for day in days:
        run = run + 1 if previous is not None and (day - previous).days == 1 else 1
        best = max(best, run)
        previous = day
    return best


def squares_card(member: str, year: int, posts: list[dict]) -> str:
    """
    The year as a grid of characters in a code block, a row per month and a square per day, so it needs no
    image and looks the same on a phone
    """
    per_day = Counter(post["written"].date() for post in posts)
    rows = []
    for month in range(1, 13):
        days = calendar.monthrange(year, month)[1]
        squares = "".join(SQUARE_SHADES[min(per_day.get(datetime.date(year, month, day), 0), 3)]
                          for day in range(1, days + 1))
        rows.append(f"{calendar.month_abbr[month].upper()} {squares}")
    lines = [messages.WRAPPED_SQUARES_TITLE.format(member=member, year=year), "```\n" + "\n".join(rows) + "\n```",
             messages.WRAPPED_SQUARES_LEGEND]
    if posts:
        weekday = Counter(post["written"].weekday() for post in posts).most_common(1)[0][0]
        hour = Counter(post["written"].hour for post in posts).most_common(1)[0][0]
        month = Counter(post["written"].month for post in posts).most_common(1)[0][0]
        run = longest_daily_run(per_day)
        lines += [messages.WRAPPED_SQUARES_STREAK.format(days=f"{run} day" if run == 1 else f"{run} days"),
                  messages.WRAPPED_SQUARES_WEEKDAY.format(weekday=WEEKDAYS[weekday]),
                  messages.WRAPPED_SQUARES_HOUR.format(hour=hour),
                  messages.WRAPPED_SQUARES_MONTH.format(month=calendar.month_name[month])]
    return "\n".join(lines)


def top_card(member: str, year: int, guild_id: int, posts: list[dict]) -> str:
    """The member's most reacted posts of the year, with a link to each. No message text, so nothing is read"""
    best = sorted(posts, key=lambda post: (post["reaction_count"] or 0), reverse=True)[:TOP_POSTS]
    lines = [messages.WRAPPED_TOP_TITLE.format(member=member, count=len(best), year=year)]
    for rank, post in enumerate(best, start=1):
        lines.append(messages.WRAPPED_TOP_LINE.format(
            rank=rank, count=post["reaction_count"] or 0, channel=f"<#{post['channel_id']}>",
            date=f"{calendar.month_abbr[post['written'].month]} {post['written'].day}",
            link=post_link(guild_id, post["channel_id"], post["message_id"])))
    return "\n".join(lines)


async def show_card(interaction: discord.Interaction, guild_id: int, user_id: int, year: int, kind: str):
    """Answer a Wrapped card's Year in squares or Top 10 button, privately for whoever pressed it"""
    async with connect() as connection:
        row = hof_wrapped_repo.get_hof_wrapped(connection, guild_id, user_id, year)
        # A member who asked not to be featured since sharing is not shown, nor one who deleted their data
        available = row is not None and not opt_out_repo.is_opted_out(connection, user_id)
        posts = hall_of_fame_message_repo.get_member_posts(connection, guild_id, user_id) if available else []
    if not available:
        await interaction.response.send_message(messages.WRAPPED_CARD_GONE, ephemeral=True)
        return
    dated = posts_in_year(posts, year)
    if not dated:
        await interaction.response.send_message(messages.WRAPPED_CARD_EMPTY.format(year=year), ephemeral=True)
        return
    member = f"<@{user_id}>"
    text = squares_card(member, year, dated) if kind == "squares" else top_card(member, year, guild_id, dated)
    view = discord.ui.LayoutView()
    container = discord.ui.Container(accent_colour=discord.Colour.gold())
    container.add_item(discord.ui.TextDisplay(text))
    view.add_item(container)
    await interaction.response.send_message(view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


class SquaresButton(discord.ui.DynamicItem[discord.ui.Button],
                    template=r"hofw:sq:(?P<guild>\d+):(?P<user>\d+):(?P<year>\d+)"):
    def __init__(self, guild_id: int, user_id: int, year: int):
        super().__init__(discord.ui.Button(style=discord.ButtonStyle.secondary, label=messages.WRAPPED_SQUARES_BUTTON,
                                           custom_id=f"hofw:sq:{guild_id}:{user_id}:{year}"))
        self.guild_id, self.user_id, self.year = guild_id, user_id, year

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["guild"]), int(match["user"]), int(match["year"]))

    async def callback(self, interaction: discord.Interaction):
        await show_card(interaction, self.guild_id, self.user_id, self.year, "squares")


class TopButton(discord.ui.DynamicItem[discord.ui.Button],
                template=r"hofw:top:(?P<guild>\d+):(?P<user>\d+):(?P<year>\d+)"):
    def __init__(self, guild_id: int, user_id: int, year: int):
        super().__init__(discord.ui.Button(style=discord.ButtonStyle.secondary, label=messages.WRAPPED_TOP_BUTTON,
                                           custom_id=f"hofw:top:{guild_id}:{user_id}:{year}"))
        self.guild_id, self.user_id, self.year = guild_id, user_id, year

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["guild"]), int(match["user"]), int(match["year"]))

    async def callback(self, interaction: discord.Interaction):
        await show_card(interaction, self.guild_id, self.user_id, self.year, "top")


class MineButton(discord.ui.DynamicItem[discord.ui.Button], template=r"hofw:me:(?P<guild>\d+)"):
    """Get my Wrapped on someone else's card: the presser's own card, as /hof_wrapped would post it"""

    def __init__(self, guild_id: int):
        super().__init__(discord.ui.Button(style=discord.ButtonStyle.primary, label=messages.WRAPPED_MINE_BUTTON,
                                           custom_id=f"hofw:me:{guild_id}"))
        self.guild_id = guild_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["guild"]))

    async def callback(self, interaction: discord.Interaction):
        if open_wrapped_handler is not None:
            await open_wrapped_handler(interaction)


DYNAMIC_ITEMS = (SquaresButton, TopButton, MineButton)
