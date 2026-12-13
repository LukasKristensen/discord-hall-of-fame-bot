"""Drives the bot's real reaction handler under concurrent load.

This is not a unit test and does not run with the suite. It imports the actual handler from
``main`` and calls it the way the gateway does, with the real ``KeyedLocks`` and the real
``get_db_connection`` context manager in place. Discord and PostgreSQL are replaced with stand-ins
that model the two things that decide how the bot behaves under load:

* A Discord call is slow but does not block the event loop, so it is awaited.
* A database call is fast but *does* block the event loop, because psycopg2 is synchronous, so it
  really sleeps the thread.

The connection pool stand-in reproduces psycopg2's semantics exactly, including the part that
matters most here: ``getconn`` raises ``PoolError`` when every connection is checked out. It does
not queue and it does not wait.

Run it::

    python tests/stress/reaction_storm.py --scenario spread
    python tests/stress/reaction_storm.py --scenario storm --events 2000
    python tests/stress/reaction_storm.py --scenario spread --pool-size 25

Exit code is non-zero when a run breaks one of the invariants it checks.
"""

import argparse
import asyncio
import contextvars
import os
import random
import re
import statistics
import sys
import time
import types
from collections import Counter, defaultdict

SOURCE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "src")
if SOURCE_PATH not in sys.path:
    sys.path.insert(0, SOURCE_PATH)

import concurrency  # noqa: E402
import events  # noqa: E402
import main  # noqa: E402
import board_post  # noqa: E402
import discord  # noqa: E402
import utils  # noqa: E402
from classes.server_class import Server  # noqa: E402
from enums import calculation_method_type  # noqa: E402


# The server whose reaction is being handled, per task. The page about events dropped waiting for a
# connection names no server, and the per-server drop count needs one
current_server = contextvars.ContextVar("current_server", default=None)


class PoolExhausted(Exception):
    """Stands in for psycopg2.pool.PoolError, which is raised rather than waited on."""


class InstrumentedPool:
    """
    A connection pool with psycopg2's exhaustion behaviour and a record of how hard it was pushed.
    """

    def __init__(self, maxconn, db_latency):
        self.maxconn = maxconn
        self.db_latency = db_latency
        self.in_flight = 0
        self.peak_in_flight = 0
        self.exhausted = 0
        self.handed_out = 0
        # How long each connection stayed checked out, which is what decides whether one slow server can
        # starve the others: a connection held across a Discord call is held for the whole round trip
        self.hold_seconds = []

    def getconn(self):
        if self.in_flight >= self.maxconn:
            self.exhausted += 1
            raise PoolExhausted("connection pool exhausted")
        self.in_flight += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        self.handed_out += 1
        return FakeConnection(self.db_latency)

    def putconn(self, connection):
        self.in_flight -= 1
        self.hold_seconds.append(time.perf_counter() - connection.checked_out_at)


class FakeConnection:
    def __init__(self, latency):
        self.latency = latency
        self.checked_out_at = time.perf_counter()

    def commit(self):
        # Blocking on purpose: psycopg2 is synchronous, so a commit stalls the whole event loop
        if self.latency:
            time.sleep(self.latency)

    def rollback(self):
        pass


class MessageStore:
    """The hall of fame message table, in memory, with the latency of a real one."""

    # Stored for a post past a member's post limit, as the real repository does
    NO_AUTHOR_ID = 0

    def __init__(self, latency):
        self.latency = latency
        self.rows = {}
        self.reads = 0
        self.writes = 0

    def _wait(self):
        if self.latency:
            time.sleep(self.latency)

    def find_hall_of_fame_message(self, _connection, guild_id, channel_id, message_id):
        self.reads += 1
        self._wait()
        return self.rows.get((guild_id, channel_id, message_id))

    def guild_message_count_today(self, _connection, _guild_id):
        self.reads += 1
        self._wait()
        return 0

    def count_messages_by_author(self, _connection, author_id):
        """How many posts are credited to a member, read once per new post for the post limit"""
        self.reads += 1
        self._wait()
        return sum(1 for row in self.rows.values() if row["author_id"] == author_id)

    def update_field_for_message(self, _connection, guild_id, channel_id, message_id, field, value):
        self.writes += 1
        self._wait()
        row = self.rows.get((guild_id, channel_id, message_id))
        if row is not None:
            row[field] = value

    def insert_hall_of_fame_message(self, _connection, message_id, channel_id, guild_id,
                                    hall_of_fame_message_id, reaction_count, author_id,
                                    created_at, video_link_message_id=None, author_post_limit=None):
        """Stores the post and returns who it is credited to, as the repository does, past the post limit nobody"""
        self.writes += 1
        self._wait()
        existing = self.rows.get((guild_id, channel_id, message_id))
        if existing is None and author_post_limit is not None and \
                sum(1 for row in self.rows.values() if row["author_id"] == author_id) >= author_post_limit:
            author_id = 0
        self.rows[(guild_id, channel_id, message_id)] = {
            "message_id": message_id,
            "channel_id": channel_id,
            "guild_id": guild_id,
            "hall_of_fame_message_id": hall_of_fame_message_id,
            "reaction_count": reaction_count,
            "author_id": author_id,
            "created_at": created_at,
            "video_link_message_id": video_link_message_id,
        }
        return author_id


class FakeReaction:
    def __init__(self, emoji, reactors):
        self.emoji = emoji
        self.reactors = reactors

    @property
    def count(self):
        return len(self.reactors)

    async def users(self):
        for user_id in list(self.reactors):
            yield FakeUser(user_id)


class FakeUser:
    def __init__(self, user_id, bot=False):
        self.id = user_id
        self.name = f"member-{user_id}"
        self.bot = bot


class FakeGuild:
    def __init__(self, guild_id):
        self.id = guild_id
        self.name = f"guild-{guild_id}"
        self.me = FakeUser(1)


class TrackedMessage:
    """A message whose reactions change while the handler is reading them."""

    def __init__(self, message_id, channel, guild, author_id, latency):
        self.id = message_id
        self.channel = channel
        self.guild = guild
        self.author = FakeUser(author_id)
        self.attachments = []
        self.embeds = []
        self.content = f"message {message_id}"
        self.latency = latency
        self.reactions = [FakeReaction("🔥", set())]
        self.created_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)

    def add_reactor(self, user_id):
        self.reactions[0].reactors.add(user_id)

    def remove_reactor(self, user_id):
        self.reactions[0].reactors.discard(user_id)

    @property
    def live_count(self):
        return self.reactions[0].count


class FakeChannel:
    """A channel whose every call costs a Discord round trip."""

    def __init__(self, channel_id, guild, latency, stats, rate_limit_wait=0.0):
        self.id = channel_id
        self.guild = guild
        self.latency = latency
        self.stats = stats
        # The longest the bot sleeps for one rate limit (max_ratelimit_timeout). A round trip slower
        # than that fails at once with discord.RateLimited, as discord.py does. 0 sleeps it out
        self.rate_limit_wait = rate_limit_wait
        self.messages = {}
        self.posted = []
        self.next_id = channel_id * 1000

    def permissions_for(self, _member):
        return FakePermissions()

    async def _round_trip(self):
        self.stats["discord_calls"] += 1
        if self.rate_limit_wait and self.latency > self.rate_limit_wait:
            self.stats["rate_limited_calls"] += 1
            raise discord.RateLimited(self.latency)
        await asyncio.sleep(self.latency)

    async def fetch_message(self, message_id):
        await self._round_trip()
        if message_id not in self.messages:
            raise LookupError(f"Unknown Message {message_id}")
        return self.messages[message_id]

    async def send(self, content=None, embed=None, view=None, **_kwargs):
        await self._round_trip()
        self.next_id += 1
        posted = PostedMessage(self.next_id, self, [embed] if embed else [])
        if view is not None:
            posted.show(view)
        self.messages[posted.id] = posted
        self.posted.append(posted)
        return posted

    def history(self, limit=None):
        async def iterator():
            for message in list(self.messages.values())[:limit]:
                yield message

        return iterator()


class PostedMessage:
    def __init__(self, message_id, channel, embeds):
        self.id = message_id
        self.channel = channel
        self.embeds = list(embeds)
        self.content = ""
        self.author = FakeUser(1, bot=True)
        self.edits = 0
        self.flags = types.SimpleNamespace(components_v2=False)
        self.components = []

    def show(self, view):
        """What a Components V2 post shows: the stub's reactions line, or nothing once it is hidden"""
        self.flags.components_v2 = True
        self.components = ([StubContainer([StubText(board_post.POST_REACTIONS_ID, view.reactions)])]
                           if isinstance(view, StubView) else [])

    async def edit(self, **kwargs):
        await self.channel._round_trip()
        self.edits += 1
        if "embed" in kwargs:
            self.embeds = [kwargs["embed"]] if kwargs["embed"] else []
        if "view" in kwargs:
            self.show(kwargs["view"])

    async def delete(self):
        await self.channel._round_trip()
        self.channel.messages.pop(self.id, None)


class StubField:
    def __init__(self, name, value):
        self.name = name
        self.value = value


class StubEmbed:
    """Enough of an embed for the counter update path, without the cost of building a real one."""

    def __init__(self):
        self.fields = [StubField("Reactions", "0")]

    def set_field_at(self, index, name, value, inline=True):
        self.fields[index] = StubField(name, value)


class StubView:
    """Enough of a board post's Components V2 view for the counter update path: its reactions line."""

    def __init__(self, reactions):
        self.reactions = reactions


class StubContainer:
    type = discord.ComponentType.container

    def __init__(self, children):
        self.children = children


class StubText:
    type = discord.ComponentType.text_display

    def __init__(self, component_id, content):
        self.id = component_id
        self.content = content


class FakePermissions:
    def __init__(self):
        self.read_messages = True
        self.send_messages = True
        self.view_channel = True
        self.read_message_history = True
        self.manage_messages = True


class FakeBot:
    def __init__(self, channels):
        self.channels = channels
        self.user = FakeUser(1, bot=True)
        self.guilds = []

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    def get_guild(self, _guild_id):
        return None


class Payload:
    def __init__(self, guild_id, channel_id, message_id, user_id):
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.message_id = message_id
        self.user_id = user_id
        self.member = None


def build_server(guild_id, channel_id, threshold):
    return Server(
        hall_of_fame_channel_id=channel_id,
        guild_id=guild_id,
        reaction_threshold=threshold,
        post_due_date=1000,
        sweep_limit=1000,
        sweep_limited=False,
        include_author_in_reaction_calculation=True,
        allow_messages_in_hof_channel=False,
        custom_emoji_check_logic=False,
        whitelisted_emojis=[],
        leaderboard_setup=False,
        ignore_bot_messages=True,
        reaction_count_calculation_method=calculation_method_type.MOST_REACTIONS_ON_EMOJI,
        hide_hof_post_below_threshold=True,
        leaderboard_message_ids=[],
        server_member_count=500,
        require_image_or_video=False,
    )


class Harness:
    def __init__(self, options):
        self.options = options
        self.stats = Counter()
        self.errors = Counter()
        self.latencies = []
        self.dropped_by_server = Counter()
        self.queue_depth = defaultdict(int)
        self.peak_queue_depth = defaultdict(int)

        self.store = MessageStore(options.db_latency)
        self.pool = InstrumentedPool(options.pool_size, options.db_latency)
        self.messages = []
        self.channels = {}
        self.server_classes = {}

        for guild_index in range(options.guilds):
            guild_id = 1000 + guild_index
            guild = FakeGuild(guild_id)
            # The first server can be made to wait as if Discord were rate-limiting it
            latency = (options.slow_server_latency if guild_index == 0 and options.slow_server_latency
                       else options.discord_latency)
            source_channel = FakeChannel(2000 + guild_index, guild, latency, self.stats, options.rate_limit_wait)
            target_channel = FakeChannel(3000 + guild_index, guild, latency, self.stats, options.rate_limit_wait)
            self.channels[source_channel.id] = source_channel
            self.channels[target_channel.id] = target_channel
            self.server_classes[guild_id] = build_server(guild_id, target_channel.id, options.threshold)

            per_guild = max(1, options.messages // options.guilds)
            for message_index in range(per_guild):
                message_id = guild_id * 100 + message_index
                message = TrackedMessage(message_id, source_channel, guild, 50 + message_index, latency)
                source_channel.messages[message_id] = message
                self.messages.append(message)

        self.bot = FakeBot(self.channels)

    def install(self):
        """Point the real handler at the stand-ins, leaving its locks and pool handling intact."""
        async def record_log(_bot, message, *args, **_kwargs):
            text = str(message)
            server_id = args[0] if args else None
            self.stats["log_lines"] += 1
            if "exhausted" in text:
                self.errors["pool exhausted"] += 1
                self.dropped_by_server[server_id] += 1
            elif text == events.RATE_LIMITED_REACTION_LOG:
                self.errors["rate-limited past the wait limit"] += 1
                self.dropped_by_server[server_id] += 1
            elif "behind this server's other reactions" in text:
                self.errors["waited behind its own server's share"] += 1
                self.dropped_by_server[server_id] += 1
            elif "for a database connection gave up" in text:
                # One page per window carries how many gave up, and the handler logs nothing more
                dropped = int(re.search(r"(\d+) waits? for a database connection gave up", text).group(1))
                self.errors["waited for a database connection"] += dropped
                self.dropped_by_server[server_id or current_server.get()] += dropped
            elif "Error in" in text or "Database error" in text:
                self.errors[text.split(":")[0][:60]] += 1
                self.dropped_by_server[server_id] += 1

        async def build_embed(*_args, **_kwargs):
            # Embed rendering is covered by the unit suite and is pure formatting, so standing in
            # for it keeps the run measuring what it is here to measure. It still has to carry a
            # Reactions field, because the counter update path reads and rewrites one
            self.stats["embeds_built"] += 1
            return StubEmbed()

        async def build_view(message, _connection, config=None, counted=None, *_args, **_kwargs):
            # The same stand-in for the Components V2 post. It carries the real reactions line, so the
            # update path still skips the edit when a reaction changes nothing
            self.stats["embeds_built"] += 1
            counted = counted if counted is not None else message.live_count
            return StubView(board_post.reactions_line(message, config or {}, counted))

        self.patched = [
            (utils, "logging", utils.logging),
            (utils, "create_embed", utils.create_embed),
            (utils, "create_post_view", utils.create_post_view),
            (utils, "hall_of_fame_message_repo", utils.hall_of_fame_message_repo),
            (events, "hall_of_fame_message_repo", events.hall_of_fame_message_repo),
            (utils, "opt_out_repo", utils.opt_out_repo),
            (main, "connection_drops", main.connection_drops),
        ]
        utils.logging = record_log
        utils.create_embed = build_embed
        utils.create_post_view = build_view
        utils.hall_of_fame_message_repo = self.store
        events.hall_of_fame_message_repo = self.store
        # Nobody in the run asked not to be featured. The real lookup is one indexed read per new post,
        # covered by the integration tests, and would need a real database here
        utils.opt_out_repo = types.SimpleNamespace(is_opted_out=lambda _connection, _user_id: False)

        main.bot = self.bot
        main.server_classes = self.server_classes
        main.connection_pool = self.pool
        main.message_locks = concurrency.KeyedLocks()
        main.server_reaction_slots = concurrency.KeyedSlots(self.options.server_share)
        # The bot waits for a free connection rather than failing, so the thing being sized here is
        # the queue in front of the pool, not just the pool
        main.connection_slots = asyncio.Semaphore(self.options.pool_size)
        main.connection_wait_timeout_seconds = self.options.connection_timeout
        # Reported on every drop rather than once per window, so each lands on the server it came from
        main.connection_drops = concurrency.DropReport(0, main.report_connection_drops)

    def restore(self):
        for module, name, original in self.patched:
            setattr(module, name, original)

    def build_events(self):
        """The sequence of reactions and un-reactions that will be thrown at the bot."""
        random.seed(self.options.seed)
        plan = []
        hot = self.messages[:max(1, len(self.messages) // 10)]
        for _ in range(self.options.events):
            if self.options.scenario == "storm":
                message = random.choice(hot)
            elif self.options.scenario == "spread":
                message = random.choice(self.messages)
            else:
                message = random.choice(hot) if random.random() < 0.5 else random.choice(self.messages)
            user_id = random.randint(100, 100 + self.options.users)
            adding = random.random() < self.options.add_ratio
            plan.append((message, user_id, adding))
        return plan

    async def fire(self, message, user_id, adding):
        if adding:
            message.add_reactor(user_id)
        else:
            message.remove_reactor(user_id)

        payload = Payload(message.guild.id, message.channel.id, message.id, user_id)
        current_server.set(message.guild.id)
        self.queue_depth[message.id] += 1
        self.peak_queue_depth[message.id] = max(self.peak_queue_depth[message.id],
                                                self.queue_depth[message.id])
        started = time.perf_counter()
        try:
            await main.handle_raw_reaction(payload, "stress")
            self.stats["handled"] += 1
        except Exception as error:
            self.errors[f"uncaught {type(error).__name__}"] += 1
        finally:
            self.queue_depth[message.id] -= 1
            self.latencies.append(time.perf_counter() - started)

    async def run(self):
        plan = self.build_events()
        limit = asyncio.Semaphore(self.options.concurrency)

        async def run_one(entry):
            async with limit:
                await self.fire(*entry)

        started = time.perf_counter()
        await asyncio.gather(*(run_one(entry) for entry in plan))
        self.stats["wall_seconds"] = time.perf_counter() - started


def percentile(values, fraction):
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def report(harness):
    options = harness.options
    stats = harness.stats
    print()
    print("=" * 72)
    print(f"  scenario {options.scenario}  |  {options.events} events  |  "
          f"{options.concurrency} concurrent  |  pool {options.pool_size}")
    print("=" * 72)

    wall = stats["wall_seconds"]
    dropped = sum(harness.errors.values())
    # The handler catches its own errors, so an event that was dropped still looks like it returned
    print(f"  events fired            {options.events}")
    print(f"  completed               {stats['handled'] - dropped}")
    print(f"  dropped                 {dropped}")
    print(f"  wall time               {wall:.2f}s  ({options.events / wall:.0f} events/s)")
    print(f"  discord calls           {stats['discord_calls']}  "
          f"({stats['discord_calls'] / max(1, options.events):.1f} per event)")
    if stats["rate_limited_calls"]:
        print(f"  rate-limited, failed fast {stats['rate_limited_calls']}")
    print(f"  database reads/writes   {harness.store.reads} / {harness.store.writes}")
    print()
    print(f"  pool peak in flight     {harness.pool.peak_in_flight} of {options.pool_size}")
    print(f"  pool exhausted          {harness.pool.exhausted}")
    print(f"  connections handed out  {harness.pool.handed_out}  "
          f"({harness.pool.handed_out / max(1, options.events):.1f} borrows per event)")
    holds = harness.pool.hold_seconds
    print(f"  connection held p50     {percentile(holds, 0.50) * 1000:.1f} ms")
    print(f"  connection held p95     {percentile(holds, 0.95) * 1000:.1f} ms")
    print(f"  connection held max     {max(holds, default=0) * 1000:.1f} ms")
    print(f"  connection time total   {sum(holds):.2f}s  ({sum(holds) / max(1, options.events) * 1000:.1f} ms per event)")
    print()
    latencies = harness.latencies
    print(f"  latency p50             {percentile(latencies, 0.50) * 1000:.0f} ms")
    print(f"  latency p95             {percentile(latencies, 0.95) * 1000:.0f} ms")
    print(f"  latency max             {max(latencies) * 1000:.0f} ms" if latencies else "")
    print(f"  deepest lock queue      {max(harness.peak_queue_depth.values(), default=0)} "
          f"events waiting on one message")
    print()

    failures = []

    leaked = main.message_locks.active_keys()
    print(f"  locks still held        {leaked}")
    if leaked:
        failures.append(f"{leaked} message locks were not released")

    leaked_shares = main.server_reaction_slots.active_keys()
    print(f"  server shares held      {leaked_shares}")
    if leaked_shares:
        failures.append(f"{leaked_shares} servers' connection shares were not released")

    # The slow server's own reactions are expected to wait and drop, so what they leave behind is shown
    # but only the other servers can fail the run
    slow_server = 1000 if options.slow_server_latency else None
    if slow_server is not None:
        dropped_elsewhere = sum(count for server, count in harness.dropped_by_server.items()
                                if server != slow_server)
        print(f"  dropped, slow server    {harness.dropped_by_server[slow_server]}")
        print(f"  dropped, other servers  {dropped_elsewhere}")
        if dropped_elsewhere:
            failures.append(f"{dropped_elsewhere} reactions in other servers were dropped while one "
                            f"server was slow, so the slow server's share did not hold")

    if harness.pool.in_flight:
        failures.append(f"{harness.pool.in_flight} connections were never returned to the pool")
    print(f"  connections not returned {harness.pool.in_flight}")

    stale, missed = [], []
    slow_stale, slow_missed = 0, 0
    for message in harness.messages:
        if message.guild.id == slow_server:
            row = harness.store.rows.get((message.guild.id, message.channel.id, message.id))
            if message.live_count >= options.threshold:
                slow_missed += row is None
                slow_stale += row is not None and row["reaction_count"] != message.live_count
            continue
        row = harness.store.rows.get((message.guild.id, message.channel.id, message.id))
        if message.live_count < options.threshold:
            continue
        if row is None:
            # Nothing will ever revisit this message until somebody reacts to it again, so the
            # moment is not late, it is gone
            missed.append((message.id, message.live_count))
        elif row["reaction_count"] != message.live_count:
            stale.append((message.id, row["reaction_count"], message.live_count))
    print(f"  stale counts on board   {len(stale)}")
    print(f"  never reached the board  {len(missed)}")
    if slow_server is not None:
        print(f"  slow server, stale/missed {slow_stale} / {slow_missed}  (expected, not a failure)")
    if stale:
        failures.append(f"{len(stale)} featured messages recorded a count that is not the final one "
                        f"(for example message {stale[0][0]}: stored {stale[0][1]}, actual {stale[0][2]})")
    if missed:
        failures.append(f"{len(missed)} messages passed the threshold and never reached the board "
                        f"(for example message {missed[0][0]}, at {missed[0][1]} reactions)")

    if harness.errors:
        print()
        print("  errors")
        for name, count in harness.errors.most_common():
            print(f"    {count:>6}  {name}")
        if harness.pool.exhausted:
            failures.append(f"the pool was exhausted {harness.pool.exhausted} times, "
                            f"and those reactions were dropped")

    print()
    if failures:
        print("  FAILED")
        for failure in failures:
            print(f"    - {failure}")
    elif slow_server is not None:
        print("  OK - other servers lost nothing, no locks leaked, no connections lost, their counts settled")
    else:
        print("  OK - every event handled, no locks leaked, no connections lost, counts settled")
    print("=" * 72)
    return 1 if failures else 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", choices=("storm", "spread", "mixed"), default="mixed",
                        help="storm: everyone piles onto a few messages. "
                             "spread: reactions land across many messages. mixed: both")
    parser.add_argument("--events", type=int, default=500, help="reaction events to fire")
    parser.add_argument("--concurrency", type=int, default=50,
                        help="events allowed to be in flight at once, as the gateway would deliver them")
    parser.add_argument("--messages", type=int, default=100, help="messages that can be reacted to")
    parser.add_argument("--guilds", type=int, default=5, help="servers the bot is in")
    parser.add_argument("--users", type=int, default=200, help="distinct members reacting")
    parser.add_argument("--pool-size", type=int, default=10,
                        help="connections in the pool, matching maxconn in main.py")
    parser.add_argument("--threshold", type=int, default=3, help="reaction threshold for every server")
    parser.add_argument("--discord-latency", type=float, default=0.05,
                        help="seconds per Discord API round trip, awaited rather than blocking")
    parser.add_argument("--db-latency", type=float, default=0.001,
                        help="seconds per database call, which really blocks the event loop")
    parser.add_argument("--add-ratio", type=float, default=0.7,
                        help="share of events that add a reaction rather than remove one")
    parser.add_argument("--slow-server-latency", type=float, default=0.0,
                        help="seconds per Discord round trip in the first server only, as if Discord "
                             "were rate-limiting it. 0 leaves it like the others")
    parser.add_argument("--server-share", type=int, default=main.reaction_connections_per_server,
                        help="reactions one server may have in flight at once, matching "
                             "reaction_connections_per_server in main.py")
    parser.add_argument("--rate-limit-wait", type=float, default=main.discord_rate_limit_wait_seconds,
                        help="the longest the bot sleeps for one Discord rate limit, matching "
                             "discord_rate_limit_wait_seconds in main.py. A round trip slower than this "
                             "fails at once. 0 sleeps out every one, however long")
    parser.add_argument("--connection-timeout", type=float, default=30.0,
                        help="seconds an event waits for a free connection before giving up")
    parser.add_argument("--seed", type=int, default=1, help="seed, so a run can be repeated")
    return parser.parse_args(argv)


def main_entry(argv=None):
    options = parse_args(argv)
    harness = Harness(options)
    harness.install()
    try:
        asyncio.run(harness.run())
        return report(harness)
    finally:
        harness.restore()


if __name__ == "__main__":
    sys.exit(main_entry())
