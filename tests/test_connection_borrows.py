"""The reaction path borrows a database connection only around its statements, never across a Discord call.

A reaction used to hold one connection from start to end, Discord calls included. When Discord rate-limited a
busy server, discord.py slept out the limit with the connection held, and on 8 December 2026 one server held
all 20 connections for about 17 minutes while every other server's reactions were dropped (#112, #115).

These tests run the real ``validate_message`` and the real posting code. Every Discord call the stand-ins
below receive checks whether a connection is out at that moment, and every statement checks that one is.
"""

import asyncio
import datetime
import types
import unittest
from contextlib import asynccontextmanager
from datetime import timezone
from unittest import mock

import discord

import board_post
import concurrency
import events
import main
import utils
from repositories import hall_of_fame_message_repo, opt_out_repo
from enums import calculation_method_type, log_type

from tests.fakes import FakeConnection
from tests.test_server_class import build_server

GUILD_ID = 200
SOURCE_CHANNEL_ID = 100
BOARD_ID = 999
MESSAGE_ID = 4242
REPLIED_ID = 4241
AUTHOR_ID = 77
REPLIED_AUTHOR_ID = 78
BOT_USER_ID = 1
THRESHOLD = 2


class Ledger:
    """Lends connections and records, for every Discord call, whether one was out when it was made."""

    def __init__(self):
        self.held = 0
        self.borrows = []
        self.discord_calls = []
        self.calls_with_a_connection_out = []
        self.statements_without_a_connection = []
        self.fail_borrows_after_send = False
        self.fail_every_borrow = False
        # Names the Discord calls that time out, as discord.py's HTTP client does with asyncio.TimeoutError
        self.discord_times_out = lambda _name: False

    def borrow(self):
        @asynccontextmanager
        async def lend():
            if self.fail_every_borrow or (self.fail_borrows_after_send and "send" in self.discord_calls):
                # What get_db_connection raises when it waited too long for a free connection
                raise concurrency.ConnectionWaitTimeout()
            statements = []
            self.borrows.append(statements)
            self.held += 1
            try:
                yield types.SimpleNamespace(statements=statements, connection=FakeConnection())
            finally:
                self.held -= 1
        return lend()

    def statement(self, lent, name):
        if self.held == 0 or not hasattr(lent, "statements"):
            self.statements_without_a_connection.append(name)
            return
        lent.statements.append(name)

    async def discord(self, name):
        self.discord_calls.append(name)
        if self.held:
            self.calls_with_a_connection_out.append(name)
        if self.discord_times_out(name):
            raise asyncio.TimeoutError()
        # A real call yields to the event loop, which is what let other work run with the connection held
        await asyncio.sleep(0)


def not_found():
    return discord.NotFound(types.SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")


def as_components(view):
    """What Discord sends back for a Components V2 view, as discord.py's component objects carry it"""
    def convert(data):
        return types.SimpleNamespace(type=discord.ComponentType(data["type"]), id=data.get("id"),
                                     content=data.get("content"),
                                     children=[convert(child) for child in data.get("components", [])],
                                     accessory=convert(data["accessory"]) if "accessory" in data else None)
    return [convert(data) for data in view.to_components()]


class Reaction:
    def __init__(self, ledger, reactors):
        self.ledger = ledger
        self.emoji = "\U0001F525"
        self.reactors = set(reactors)

    @property
    def count(self):
        return len(self.reactors)

    async def users(self):
        await self.ledger.discord("reaction.users")
        for user_id in sorted(self.reactors):
            yield types.SimpleNamespace(id=user_id)


def author(author_id, name):
    return types.SimpleNamespace(id=author_id, bot=False, name=name.lower(), display_name=name, mention=f"<@{author_id}>",
                                 display_avatar=types.SimpleNamespace(url=f"https://cdn.example/{name}.png"),
                                 avatar=None)


class SourceMessage:
    def __init__(self, message_id, channel, guild, member, content, reactors=(), ledger=None):
        self.id = message_id
        self.channel = channel
        self.guild = guild
        self.author = member
        self.content = content
        self.created_at = datetime.datetime.now(timezone.utc)
        self.attachments = []
        self.stickers = []
        self.embeds = []
        self.flags = types.SimpleNamespace(voice=False)
        self.reference = None
        self.reactions = [Reaction(ledger, reactors)] if ledger is not None else []
        self.jump_url = f"https://discord.com/channels/{GUILD_ID}/{SOURCE_CHANNEL_ID}/{message_id}"


class Channel:
    def __init__(self, ledger, channel_id, guild):
        self.ledger = ledger
        self.id = channel_id
        self.guild = guild
        self.mention = f"<#{channel_id}>"
        self.messages = {}
        self.next_id = channel_id * 1000

    def is_nsfw(self):
        return False

    def permissions_for(self, _member):
        return types.SimpleNamespace(read_messages=True)

    async def fetch_message(self, message_id):
        await self.ledger.discord("fetch_message")
        if message_id not in self.messages:
            raise not_found()
        return self.messages[message_id]

    async def send(self, content=None, embed=None, view=None, **_kwargs):
        await self.ledger.discord("send")
        self.next_id += 1
        post = Post(self.ledger, self.next_id, self)
        post.apply(content=content, embed=embed, view=view)
        self.messages[post.id] = post
        return post


class Post:
    def __init__(self, ledger, post_id, channel):
        self.ledger = ledger
        self.id = post_id
        self.channel = channel
        self.content = ""
        self.embeds = []
        self.components = []
        self.attachments = []
        self.flags = types.SimpleNamespace(components_v2=False)
        self.created_at = datetime.datetime.now(timezone.utc)
        self.author = types.SimpleNamespace(id=BOT_USER_ID, bot=True)

    def apply(self, content=None, embed=None, view=None):
        if view is not None:
            self.flags.components_v2 = True
            self.components = as_components(view)
        if embed is not None:
            self.embeds = [embed]
        if content is not None:
            self.content = content

    async def edit(self, **fields):
        await self.ledger.discord("edit")
        if "embed" in fields and fields["embed"] is None:
            self.embeds = []
        self.apply(content=fields.get("content"), embed=fields.get("embed"), view=fields.get("view"))

    async def delete(self):
        await self.ledger.discord("delete")
        self.channel.messages.pop(self.id, None)


class ReactionPathTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ledger = Ledger()
        self.rows = {}
        self.opted_out = set()
        self.logged = []
        self.levels = []

        self.guild = types.SimpleNamespace(id=GUILD_ID, name="Test Server", me=object())
        self.source_channel = Channel(self.ledger, SOURCE_CHANNEL_ID, self.guild)
        self.board = Channel(self.ledger, BOARD_ID, self.guild)
        channels = {SOURCE_CHANNEL_ID: self.source_channel, BOARD_ID: self.board}

        async def get_message(_channel_id, _message_id):
            await self.ledger.discord("get_message")
            return {"components": []}

        self.bot = types.SimpleNamespace(user=types.SimpleNamespace(id=BOT_USER_ID), get_channel=channels.get,
                                         http=types.SimpleNamespace(get_message=get_message))
        # The author's own reaction is left out, so counting asks Discord who reacted
        self.server = build_server(hall_of_fame_channel_id=BOARD_ID, guild_id=GUILD_ID, reaction_threshold=THRESHOLD,
                                   include_author_in_reaction_calculation=False, hide_hof_post_below_threshold=True,
                                   reaction_count_calculation_method=calculation_method_type.MOST_REACTIONS_ON_EMOJI)

        self.replied = SourceMessage(REPLIED_ID, self.source_channel, self.guild, author(REPLIED_AUTHOR_ID, "Jonas"),
                                     "the question")
        self.message = SourceMessage(MESSAGE_ID, self.source_channel, self.guild, author(AUTHOR_ID, "Mia"),
                                     "the answer", reactors=(AUTHOR_ID, 5, 6), ledger=self.ledger)
        self.message.reference = types.SimpleNamespace(message_id=REPLIED_ID)
        self.source_channel.messages = {MESSAGE_ID: self.message, REPLIED_ID: self.replied}

        self.install()

    def install(self):
        ledger = self.ledger
        rows = self.rows

        def find(lent, guild_id, channel_id, message_id):
            ledger.statement(lent, "find_hall_of_fame_message")
            row = rows.get((guild_id, channel_id, message_id))
            return dict(row) if row is not None else None

        def count_today(lent, _guild_id):
            ledger.statement(lent, "guild_message_count_today")
            return 0

        def update_field(lent, guild_id, channel_id, message_id, field, value):
            ledger.statement(lent, "update_field_for_message")
            rows[(guild_id, channel_id, message_id)][field] = value

        def insert(lent, message_id, channel_id, guild_id, post_id, count, author_id, created_at,
                   video_link_message_id=None, author_post_limit=None):
            ledger.statement(lent, "insert_hall_of_fame_message")
            rows[(guild_id, channel_id, message_id)] = {
                "message_id": message_id, "channel_id": channel_id, "guild_id": guild_id,
                "hall_of_fame_message_id": post_id, "reaction_count": count, "author_id": author_id,
                "created_at": created_at, "video_link_message_id": video_link_message_id}
            return author_id

        def delete(lent, guild_id, channel_id, message_id):
            ledger.statement(lent, "delete_hall_of_fame_message")
            rows.pop((guild_id, channel_id, message_id), None)

        def is_opted_out(lent, member_id):
            ledger.statement(lent, "is_opted_out")
            return member_id in self.opted_out

        async def record_log(_bot, message, *_args, **kwargs):
            self.logged.append(str(message))
            self.levels.append(kwargs.get("log_level"))

        for target, name, replacement in [
            (hall_of_fame_message_repo, "find_hall_of_fame_message", find),
            (hall_of_fame_message_repo, "guild_message_count_today", count_today),
            (hall_of_fame_message_repo, "update_field_for_message", update_field),
            (hall_of_fame_message_repo, "insert_hall_of_fame_message", insert),
            (hall_of_fame_message_repo, "delete_hall_of_fame_message", delete),
            (opt_out_repo, "is_opted_out", is_opted_out),
            (utils, "logging", record_log),
        ]:
            patcher = mock.patch.object(target, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

        # Nothing here should reach the daily limit or log the post limit, and both are per boot
        for name in ("daily_limit_handled_on", "old_message_edits_paused_until"):
            patcher = mock.patch.object(utils, name, {})
            patcher.start()
            self.addCleanup(patcher.stop)

    async def react(self):
        """One reaction event on the message, through the real gate"""
        event = types.SimpleNamespace(guild_id=GUILD_ID, channel_id=SOURCE_CHANNEL_ID, message_id=MESSAGE_ID,
                                      message_author_id=AUTHOR_ID)
        await utils.validate_message(event, self.bot, self.ledger.borrow, self.server)

    def row(self):
        return self.rows.get((GUILD_ID, SOURCE_CHANNEL_ID, MESSAGE_ID))

    def post(self):
        return self.board.messages.get(self.row()["hall_of_fame_message_id"])

    def assert_no_connection_held_across_discord(self):
        self.assertEqual([], self.ledger.calls_with_a_connection_out)
        self.assertEqual([], self.ledger.statements_without_a_connection)
        self.assertEqual(0, self.ledger.held)

    def start_counting(self):
        """Forget what came before, so a test sees only the next reaction's borrows and calls"""
        self.ledger.borrows.clear()
        self.ledger.discord_calls.clear()


class NoConnectionAcrossDiscordTests(ReactionPathTestCase):
    async def test_posting_a_reply_holds_no_connection_while_discord_is_called(self):
        await self.react()

        self.assertIsNotNone(self.row())
        self.assertEqual(2, self.row()["reaction_count"])
        self.assertIn("send", self.ledger.discord_calls)
        self.assertIn("reaction.users", self.ledger.discord_calls)
        self.assertIn("get_message", self.ledger.discord_calls)
        self.assert_no_connection_held_across_discord()

    async def test_updating_a_shown_post_holds_no_connection_while_discord_is_called(self):
        await self.react()
        self.message.reactions[0].reactors.add(7)
        self.start_counting()

        await self.react()

        self.assertEqual(3, self.row()["reaction_count"])
        self.assertIn("edit", self.ledger.discord_calls)
        self.assert_no_connection_held_across_discord()

    async def test_hiding_and_restoring_a_post_holds_no_connection_while_discord_is_called(self):
        await self.react()
        self.message.reactions[0].reactors.discard(6)
        await self.react()
        self.assertFalse(board_post.post_shows(self.post()))

        self.message.reactions[0].reactors.update({6, 7})
        await self.react()

        self.assertTrue(board_post.post_shows(self.post()))
        self.assertEqual(3, self.row()["reaction_count"])
        self.assert_no_connection_held_across_discord()

    async def test_restoring_an_embed_post_from_before_holds_no_connection_while_discord_is_called(self):
        hidden = Post(self.ledger, 9001, self.board)
        hidden.content = "** **"
        self.board.messages[hidden.id] = hidden
        self.rows[(GUILD_ID, SOURCE_CHANNEL_ID, MESSAGE_ID)] = {
            "message_id": MESSAGE_ID, "channel_id": SOURCE_CHANNEL_ID, "guild_id": GUILD_ID,
            "hall_of_fame_message_id": hidden.id, "reaction_count": 1, "author_id": AUTHOR_ID,
            "created_at": datetime.datetime.now(timezone.utc), "video_link_message_id": None}

        await self.react()

        self.assertEqual(1, len(hidden.embeds))
        self.assertEqual(2, self.row()["reaction_count"])
        self.assert_no_connection_held_across_discord()

    async def test_a_deleted_board_post_still_stores_its_count_without_holding_a_connection(self):
        await self.react()
        self.board.messages.clear()
        self.message.reactions[0].reactors.add(7)

        await self.react()

        self.assertEqual(3, self.row()["reaction_count"])
        self.assert_no_connection_held_across_discord()


class BorrowTests(ReactionPathTestCase):
    async def test_the_last_opt_out_check_and_the_store_share_one_borrow(self):
        """Nothing may wait between them, or a member could opt out after the check and still be stored."""
        await self.react()

        self.assertIn(["is_opted_out", "insert_hall_of_fame_message"], self.ledger.borrows)

    async def test_an_opt_out_the_store_waited_on_is_undone_in_the_same_borrow(self):
        """So failing to get another connection cannot leave the repost of a member who opted out."""
        def store_after_their_opt_out(lent, message_id, channel_id, guild_id, *_args, **_kwargs):
            self.ledger.statement(lent, "insert_hall_of_fame_message")
            self.opted_out.add(AUTHOR_ID)
            self.rows[(guild_id, channel_id, message_id)] = {"hall_of_fame_message_id": 1}
            return hall_of_fame_message_repo.NO_AUTHOR_ID
        self.ledger.fail_borrows_after_send = False
        with mock.patch.object(hall_of_fame_message_repo, "insert_hall_of_fame_message", store_after_their_opt_out):
            await self.react()

        self.assertIn(["is_opted_out", "insert_hall_of_fame_message", "is_opted_out", "delete_hall_of_fame_message"],
                      self.ledger.borrows)
        self.assertIsNone(self.row())
        self.assertEqual({}, self.board.messages)
        self.assert_no_connection_held_across_discord()

    async def test_a_member_who_opts_out_while_the_post_is_sent_is_not_stored(self):
        async def opt_out_while_sending(*_args, **_kwargs):
            self.opted_out.add(AUTHOR_ID)
            return await send(*_args, **_kwargs)
        send = self.board.send
        self.board.send = opt_out_while_sending

        await self.react()

        self.assertIsNone(self.row())
        self.assertEqual({}, self.board.messages)
        self.assert_no_connection_held_across_discord()

    async def test_a_post_that_cannot_get_a_connection_to_be_stored_is_taken_down(self):
        """Sent first so no row points at a missing post, and deleted again so no post lacks its row."""
        self.ledger.fail_borrows_after_send = True

        with self.assertRaises(concurrency.ConnectionWaitTimeout):
            await self.react()

        self.assertIsNone(self.row())
        self.assertIn("delete", self.ledger.discord_calls)
        self.assertEqual({}, self.board.messages)
        self.assertEqual(0, self.ledger.held)
        # The wait is handled where every dropped reaction is, not paged as a failure to post
        self.assertEqual([], self.logged)

    async def test_a_reaction_that_only_updates_a_post_borrows_twice(self):
        """Once to read the post and the daily count, once to store the new count."""
        self.message.reference = None
        await self.react()
        self.message.reactions[0].reactors.add(7)
        self.start_counting()

        await self.react()

        self.assertEqual([["find_hall_of_fame_message", "guild_message_count_today"],
                          ["update_field_for_message"]], self.ledger.borrows)

    async def test_a_message_a_rule_stops_reads_nothing_more(self):
        """The daily count is read only when the message may be posted."""
        self.server.ignore_bot_messages = True
        self.message.author.bot = True

        await self.react()

        self.assertEqual([["find_hall_of_fame_message"]], self.ledger.borrows)
        self.assertIsNone(self.row())



class ConnectionWaitTimeoutTests(ReactionPathTestCase):
    """
    A connection a reaction borrows partway through can fail to come free in time. handle_raw_reaction is
    the one place that handles it, so the broad handlers below it must let it through.
    """

    def payload(self):
        return types.SimpleNamespace(guild_id=GUILD_ID, channel_id=SOURCE_CHANNEL_ID, message_id=MESSAGE_ID,
                                     message_author_id=AUTHOR_ID, user_id=5, member=None)

    def install_handler(self):
        for name, value in [("server_classes", {GUILD_ID: self.server}), ("bot", self.bot),
                            ("borrow_connection", self.ledger.borrow),
                            ("message_locks", main.concurrency.KeyedLocks()),
                            ("server_reaction_slots", main.concurrency.KeyedSlots(main.reaction_connections_per_server))]:
            patcher = mock.patch.object(main, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_only_handled_by_handle_raw_reaction(self):
        # This branch's handler logs it as an ordinary error. With #119's except clause it logs nothing,
        # as the wait counts its own drops. Either way no handler below it reports or swallows it
        self.assertTrue(all(entry.startswith("Error in on_raw_reaction_add") for entry in self.logged), self.logged)
        self.assertNotIn(log_type.CRITICAL, self.levels)

    async def test_a_timeout_in_the_reaction_event_is_not_reported_there(self):
        self.ledger.fail_every_borrow = True

        with self.assertRaises(concurrency.ConnectionWaitTimeout):
            await events.on_raw_reaction(self.payload(), self.bot, self.ledger.borrow, self.server)

        self.assertFalse(any(entry.startswith("Error in reaction event") for entry in self.logged))

    async def test_a_discord_timeout_is_still_an_error_in_the_reaction_event(self):
        """Only the wait for a connection goes past it. A Discord request that timed out is reported here."""
        self.ledger.discord_times_out = lambda name: name == "fetch_message"

        await events.on_raw_reaction(self.payload(), self.bot, self.ledger.borrow, self.server)

        self.assertEqual(1, len(self.logged))
        self.assertTrue(self.logged[0].startswith("Error in reaction event"))

    async def test_a_discord_timeout_while_counting_a_new_post_is_an_ordinary_posting_failure(self):
        """
        Handled as before the borrows were split: the post is not stored yet, so it is taken down and the
        failure logged, and nothing reaches handle_raw_reaction as a connection wait
        """
        self.ledger.discord_times_out = lambda name: name == "reaction.users" and "send" in self.ledger.discord_calls

        await self.react()

        self.assertIsNone(self.row())
        self.assertEqual({}, self.board.messages)
        self.assertEqual([log_type.CRITICAL], self.levels)
        self.assertEqual(0, self.ledger.held)

    async def test_a_timeout_reading_the_message_reaches_handle_raw_reaction(self):
        self.install_handler()
        self.ledger.fail_every_borrow = True

        with mock.patch.object(events, "on_raw_reaction", wraps=events.on_raw_reaction) as reaction_event:
            await main.handle_raw_reaction(self.payload(), "on_raw_reaction_add")

        reaction_event.assert_awaited_once()
        self.assert_only_handled_by_handle_raw_reaction()
        self.assertEqual(0, main.server_reaction_slots.active_keys())

    async def test_a_timeout_storing_a_new_post_reaches_handle_raw_reaction(self):
        self.install_handler()
        self.ledger.fail_borrows_after_send = True

        await main.handle_raw_reaction(self.payload(), "on_raw_reaction_add")

        self.assertEqual({}, self.board.messages)
        self.assertIsNone(self.row())
        self.assert_only_handled_by_handle_raw_reaction()
        self.assertEqual(0, self.ledger.held)


if __name__ == "__main__":
    unittest.main()
