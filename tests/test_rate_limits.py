"""Discord rate limits that last longer than the bot will wait.

The bot sets max_ratelimit_timeout, so discord.py raises discord.RateLimited instead of sleeping out a
long rate limit. RateLimited is not an HTTPException, so every place
that falls back on an HTTPException has to name it too, a command has to say what happened, and the
reaction path has to log it once per server rather than once per reaction.
"""

import asyncio
import types
import unittest
from unittest import mock

import discord

import board_post
import events
import main
import utils
import wrapped_card
from caches import ExpiringSet
from enums import log_type
from translations import messages

from tests.fakes import FakeBot, FakeConnection, FakeLogGuild, FakePermissions, FakePermissionWarningStore
from tests.test_hall_of_fame_posting import (PostingTestCase, FakeBot as PostingBot, FakeSourceMessage,
                                              FakeTargetChannel, TARGET_CHANNEL_ID)
from tests.test_main import CommandTestCase, FakeInteraction, FakePool, MainTestCase, GUILD_ID
from tests.test_server_class import build_server
from tests.test_flagged_media import TakeDownTestCase, board_post as flagged_board_post
from tests.test_validate_message import FakeAttachment, GateTestCase, database_row

ERROR_CHANNEL_ID = 1344070396575617085


def rate_limited(seconds=41.5):
    return discord.RateLimited(seconds)


class DiscordPyBehaviourTests(unittest.IsolatedAsyncioTestCase):
    """What the fix relies on in discord.py 2.7.1, checked against the installed package."""

    def test_rate_limited_is_not_an_http_exception(self):
        self.assertFalse(issubclass(discord.RateLimited, discord.HTTPException))

    def test_the_bot_gives_up_on_long_rate_limits(self):
        self.assertEqual(main.discord_rate_limit_wait_seconds, main.bot.http.max_ratelimit_timeout)

    def test_a_reaction_never_waits_on_discord_longer_than_others_wait_for_a_connection(self):
        self.assertLessEqual(main.discord_rate_limit_wait_seconds, main.connection_wait_timeout_seconds)

    async def test_anything_under_thirty_seconds_is_raised_to_thirty(self):
        client = discord.http.HTTPClient(asyncio.get_running_loop(), max_ratelimit_timeout=5)
        self.assertEqual(30.0, client.max_ratelimit_timeout)

    async def test_a_bucket_that_resets_too_late_fails_at_once(self):
        """Raised before the request is even sent, which is why RateLimited cannot be an HTTPException."""
        bucket = discord.http.Ratelimit(main.discord_rate_limit_wait_seconds)
        bucket.expires = asyncio.get_running_loop().time() + 60
        with self.assertRaises(discord.RateLimited):
            await asyncio.wait_for(bucket.acquire(), 1)


class ReactionPathTests(MainTestCase):
    """A rate-limited reaction is dropped and logged once per server, and gives its connection back."""

    def setUp(self):
        super().setUp()
        self.set_server_classes([GUILD_ID, 201])
        self.pool = FakePool()
        self.patch(main, "connection_pool", self.pool)
        self.patch(main, "bot", None)
        self.patch(main, "connection_slots", asyncio.Semaphore(3))
        self.patch(main, "message_locks", main.concurrency.KeyedLocks())
        self.patch(main, "server_reaction_slots", main.concurrency.KeyedSlots(2))
        self.calls = []

        async def record_log(_bot, message, *args, **kwargs):
            self.logged.append(str(message))
            self.calls.append((str(message), args, kwargs))

        self.patch(utils, "logging", record_log)
        self.waits = iter([41.5, 57.25, 33.0])

        async def validate(*_args, **_kwargs):
            raise rate_limited(next(self.waits))

        self.patch(utils, "validate_message", validate)

    @staticmethod
    def payload(guild_id, message_id):
        return types.SimpleNamespace(guild_id=guild_id, message_id=message_id, channel_id=1, user_id=2,
                                     member=None)

    async def react(self, guild_id=GUILD_ID, message_id=10):
        await main.handle_raw_reaction(self.payload(guild_id, message_id), "on_raw_reaction_add")

    async def test_logs_the_same_line_whatever_the_wait(self):
        await self.react(message_id=10)
        await self.react(message_id=11)

        self.assertEqual([events.RATE_LIMITED_REACTION_LOG] * 2, self.logged)
        for _message, args, kwargs in self.calls:
            self.assertEqual(GUILD_ID, args[0])
            self.assertTrue(kwargs["validate_for_duplicates"])

    async def test_is_not_a_blank_or_generic_error_line(self):
        await self.react()

        self.assertFalse(any(entry.startswith("Error") for entry in self.logged))
        self.assertTrue(all(entry.strip() for entry in self.logged))

    async def test_gives_the_connection_and_the_share_back(self):
        await self.react()

        self.assertEqual(self.pool.handed_out, self.pool.returned)
        self.assertEqual(0, main.server_reaction_slots.active_keys())
        self.assertFalse(main.connection_slots.locked())


class ReactionLogDeduplicationTests(unittest.IsolatedAsyncioTestCase):
    """Through the real logging helper: one line per server, however many reactions are dropped."""

    def setUp(self):
        self.guild = FakeLogGuild()
        self.bot = FakeBot(guild=self.guild)
        self.original_cache = utils.recently_logged_messages
        utils.recently_logged_messages = ExpiringSet(ttl_seconds=600)
        self.addCleanup(self.restore_cache)

    def restore_cache(self):
        utils.recently_logged_messages = self.original_cache

    async def react(self, guild_id, wait):
        async def validate(*_args, **_kwargs):
            raise rate_limited(wait)

        with mock.patch.object(utils, "validate_message", validate):
            await events.on_raw_reaction(types.SimpleNamespace(guild_id=guild_id), self.bot,
                                         utils.lend_connection(FakeConnection()), build_server(guild_id=guild_id))

    async def test_one_line_per_server(self):
        for wait in (41.5, 57.25, 33.0):
            await self.react(GUILD_ID, wait)
        await self.react(201, 45.0)

        logged = self.guild.get_channel(ERROR_CHANNEL_ID).sent
        self.assertEqual(2, len(logged))
        self.assertIn(f"[Server ID: {GUILD_ID}]", logged[0])
        self.assertIn("[Server ID: 201]", logged[1])


class PostingTests(PostingTestCase):
    """Counting a new post asks Discord who reacted, after the post is sent."""

    def setUp(self):
        super().setUp()
        self.levels = []

        async def record_log(_bot, message, *args, **kwargs):
            self.logged.append(str(message))
            self.levels.append(kwargs.get("log_level"))

        self.patch(utils, "logging", record_log)
        self.target_channel = FakeTargetChannel()
        self.bot = PostingBot({TARGET_CHANNEL_ID: self.target_channel})

        async def count_reactions(*_args, **_kwargs):
            raise rate_limited()

        self.patch(utils, "reaction_count", count_reactions)
        self.patch_repo()

    async def post(self):
        await utils.post_hall_of_fame_message(FakeSourceMessage(), self.bot, utils.lend_connection(FakeConnection()),
                                            TARGET_CHANNEL_ID, 5)

    async def test_takes_the_post_back_and_leaves_it_to_the_reaction_path(self):
        with self.assertRaises(discord.RateLimited):
            await self.post()

        self.assertTrue(self.target_channel.sent[0].deleted)
        self.assertEqual([], self.inserted)

    async def test_does_not_page_the_developer(self):
        with self.assertRaises(discord.RateLimited):
            await self.post()

        self.assertNotIn(log_type.CRITICAL, self.levels)


class ReplyContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_reply_whose_original_is_rate_limited_is_posted_on_its_own(self):
        async def fetch(_message_id):
            raise rate_limited()

        message = types.SimpleNamespace(
            reference=types.SimpleNamespace(message_id=5, type=discord.MessageReferenceType.default),
            channel=types.SimpleNamespace(fetch_message=fetch))

        self.assertEqual((None, False), await board_post.reply_context(message, utils.lend_connection(FakeConnection())))


class RawComponentsTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_rate_limited_read_is_unknown_rather_than_clean(self):
        """None would read as no flags, so the read raises for the caller to retry."""
        async def get_message(*_args):
            raise rate_limited()

        bot = types.SimpleNamespace(http=types.SimpleNamespace(get_message=get_message))

        with self.assertRaises(discord.RateLimited):
            await utils.fetch_raw_components(bot, 1, 2)

    async def test_a_refused_read_is_still_none(self):
        async def get_message(*_args):
            raise discord.HTTPException(types.SimpleNamespace(status=500, reason="Server Error"), "boom")

        bot = types.SimpleNamespace(http=types.SimpleNamespace(get_message=get_message))

        self.assertIsNone(await utils.fetch_raw_components(bot, 1, 2))


class WrappedCardTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_rate_limited_best_post_leaves_the_card_without_its_picture(self):
        async def fetch(_message_id):
            raise rate_limited()

        channel = types.SimpleNamespace(fetch_message=fetch)
        guild = types.SimpleNamespace(get_channel_or_thread=lambda _id: channel)
        summary = types.SimpleNamespace(best_post_channel_id=1, best_post_message_id=2)

        self.assertIsNone(await wrapped_card.fetch_best_post(guild, summary))


class LogChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_rate_limited_log_channel_does_not_raise_into_the_error_handler(self):
        channel = types.SimpleNamespace()

        async def send(_content):
            raise rate_limited()

        channel.send = send
        bot = FakeBot(guild=FakeLogGuild({ERROR_CHANNEL_ID: channel}))

        with mock.patch("builtins.print"):
            await utils.logging(bot, "something went wrong")


class CommandErrorTests(MainTestCase):
    def setUp(self):
        super().setUp()
        self.calls = []

        async def record_log(_bot, message, *args, **kwargs):
            self.logged.append(str(message))
            self.calls.append(kwargs)

        self.patch(utils, "logging", record_log)

    @staticmethod
    def invoke_error(seconds):
        command = types.SimpleNamespace(name="leaderboard", qualified_name="leaderboard")
        return discord.app_commands.CommandInvokeError(command, rate_limited(seconds))

    async def test_tells_the_member_to_try_again(self):
        interaction = FakeInteraction()
        await main.on_app_command_error(interaction, self.invoke_error(41.5))

        self.assertEqual([messages.COMMAND_RATE_LIMITED], interaction.response.messages)
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_answers_with_a_followup_once_the_command_was_deferred(self):
        interaction = FakeInteraction()
        await interaction.response.defer()
        await main.on_app_command_error(interaction, self.invoke_error(41.5))

        self.assertEqual([messages.COMMAND_RATE_LIMITED], interaction.followup.messages)

    async def test_logs_the_same_line_whatever_the_wait(self):
        await main.on_app_command_error(FakeInteraction(), self.invoke_error(41.5))
        await main.on_app_command_error(FakeInteraction(), self.invoke_error(57.25))

        self.assertEqual(1, len(set(self.logged)))
        self.assertNotIn("41.5", self.logged[0])
        self.assertTrue(all(kwargs["validate_for_duplicates"] for kwargs in self.calls))


class LeaderboardTests(CommandTestCase):
    def setUp(self):
        super().setUp()
        self.calls = []

        async def record_log(_bot, message, *args, **kwargs):
            self.logged.append(str(message))
            self.calls.append(kwargs)

        self.patch(utils, "logging", record_log)
        self.patch(main, "daily_command_cooldowns", {})
        self.waits = iter([41.5, 57.25])

        async def fail(interaction, *_args):
            await interaction.response.defer()
            raise rate_limited(next(self.waits))

        self.patch(main.commands, "server_leaderboard", fail)

    async def test_a_rate_limited_leaderboard_says_so_and_starts_no_cooldown(self):
        interaction = FakeInteraction()
        await main.leaderboard.callback(interaction)

        self.assertEqual([messages.COMMAND_RATE_LIMITED], interaction.followup.messages)
        self.assertFalse(main.on_daily_cooldown(interaction.user.id, "leaderboard"))

    async def test_retries_log_the_same_line_whatever_the_wait(self):
        """No cooldown is started, so a member may retry through a long rate limit."""
        await main.leaderboard.callback(FakeInteraction())
        await main.leaderboard.callback(FakeInteraction())

        errors = [entry for entry in self.logged if "used in a server" not in entry]
        self.assertEqual(2, len(errors))
        self.assertEqual(1, len(set(errors)))
        self.assertNotIn("41.5", errors[0])
        self.assertTrue(all(kwargs.get("validate_for_duplicates") for kwargs, entry in zip(self.calls, self.logged)
                            if entry in errors))


class CommandSyncTests(MainTestCase):
    """The commands are synced once a boot, in events.bot_login, where a rate limit is an ordinary error."""

    def setUp(self):
        super().setUp()
        self.levels = []

        async def record_log(_bot, message, *args, **kwargs):
            self.logged.append(str(message))
            self.levels.append(kwargs.get("log_level"))

        self.patch(utils, "logging", record_log)

        async def nothing(*_args, **_kwargs):
            return None

        self.syncs = 0

        async def sync():
            self.syncs += 1
            raise rate_limited()

        self.patch(main, "tree", types.SimpleNamespace(sync=sync))
        self.patch(main.events, "post_wrapped", nothing)
        async def no_new_servers(*_args):
            return {}

        self.patch(main.events, "check_for_new_server_classes", no_new_servers)
        self.patch(main, "bot", types.SimpleNamespace(user="Hall Of Fame", add_view=lambda _view: None,
                                                      add_dynamic_items=lambda *_items: None,
                                                      change_presence=nothing,
                                                      guilds=[types.SimpleNamespace(member_count=40)]))
        self.patch(main, "connection_pool", FakePool())
        self.patch(main, "setup_databases", lambda _connection: None)
        self.patch(main.server_config_repo, "get_server_classes", lambda _connection: {GUILD_ID: build_server()})
        self.patch(main, "bot_loaded", False)
        self.patch(main, "server_classes", {})
        self.patch(main, "daily_task", types.SimpleNamespace(start=lambda: None))
        self.patch(main, "rotate_presence", types.SimpleNamespace(is_running=lambda: True, start=lambda: None))

    async def test_syncs_once_a_boot(self):
        await main.on_ready()

        self.assertEqual(1, self.syncs)

    async def test_a_rate_limited_sync_does_not_page_the_developer(self):
        await main.on_ready()

        self.assertTrue(main.bot_loaded)
        self.assertTrue(any(entry.startswith("Failed to sync commands") for entry in self.logged))
        self.assertNotIn(log_type.CRITICAL, self.levels)


class SetHallOfFameChannelTests(CommandTestCase):
    async def test_still_confirms_the_move_when_the_announcement_is_rate_limited(self):
        self.patch(main.server_config_repo, "check_if_guild_exists", lambda _connection, _guild_id: True)
        granted = FakePermissions()

        async def send(*_args, **_kwargs):
            raise rate_limited()

        channel = types.SimpleNamespace(id=300, mention="<#300>", permissions_for=lambda _member: granted, send=send)
        interaction = FakeInteraction()
        await main.set_hall_of_fame_channel.callback(interaction, channel)

        self.assertEqual(300, self.server.hall_of_fame_channel_id)
        self.assertEqual([messages.HOF_CHANNEL_SET_ANNOUNCEMENT_FAILED.format(channel="<#300>")],
                         interaction.followup.messages)


class FeedbackFormTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_rate_limited_form_says_so_and_does_not_count(self):
        async def send(**_kwargs):
            raise rate_limited()

        channel = types.SimpleNamespace(send=send)
        guild = types.SimpleNamespace(get_channel=lambda _id: channel)
        bot = types.SimpleNamespace(get_guild=lambda _id: guild)
        modals = []

        async def send_modal(modal):
            modals.append(modal)

        interaction = types.SimpleNamespace(response=types.SimpleNamespace(send_modal=send_modal))
        counted, taken_back = [], []
        await utils.create_feedback_form(interaction, bot, on_sent=counted.append, on_unsent=taken_back.append)
        modal = modals[0]
        modal.fb_title._value = "Title"
        modal.message._value = "Body"
        answers = []

        async def answer(content, ephemeral=False):
            answers.append((content, ephemeral))

        submitter = types.SimpleNamespace(
            user=types.SimpleNamespace(id=77, name="Member", avatar=None, mention="<@77>"),
            guild_id=None, response=types.SimpleNamespace(send_message=answer))
        await modal.on_submit(submitter)

        self.assertEqual([(messages.COMMAND_RATE_LIMITED, True)], answers)
        self.assertEqual([77], taken_back)


class DailyTaskTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.original_cache = utils.recently_logged_messages
        utils.recently_logged_messages = ExpiringSet(ttl_seconds=600)
        self.addCleanup(lambda: setattr(utils, "recently_logged_messages", self.original_cache))
        self.logged = []

        async def record_log(_bot, message, *args, **kwargs):
            self.logged.append(str(message))

        patcher = mock.patch.object(utils, "logging", record_log)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_a_rate_limited_board_topic_does_not_skip_the_permission_check(self):
        FakePermissionWarningStore().install(self)
        warned = []
        channel = types.SimpleNamespace(id=1300, topic=None,
                                        permissions_for=lambda _member: FakePermissions(send_messages=False))
        guild = types.SimpleNamespace(id=300, name="Server", me=object(), get_channel=lambda _id: channel)
        bot = types.SimpleNamespace(get_guild=lambda _id: guild)

        async def refresh(*_args):
            raise rate_limited()

        async def send_message(_bot, warned_guild, _content):
            warned.append(warned_guild.id)
            return True

        with mock.patch.object(utils, "refresh_board_topic", refresh), \
                mock.patch.object(utils, "send_message_to_highest_prio_channel", send_message):
            await events.check_write_permissions_to_hall_of_fame_channel(
                bot, {300: build_server(guild_id=300)}, FakeConnection())

        self.assertEqual([300], warned)

    async def test_a_rate_limited_leaderboard_is_tried_again_tomorrow(self):
        server_class = build_server(guild_id=300)
        guild = types.SimpleNamespace(id=300)
        bot = types.SimpleNamespace(guilds=[guild])

        async def update(*_args):
            raise rate_limited()

        class Borrow:
            async def __aenter__(self):
                return FakeConnection()

            async def __aexit__(self, *_args):
                return False

        async def nothing(*_args, **_kwargs):
            return None

        with mock.patch.object(events.server_config_repo, "get_guild_ids_with_leaderboard", lambda _c: {300}), \
                mock.patch.object(utils, "update_leaderboard", update), \
                mock.patch.object(events, "clean_up_departed_guilds", nothing), \
                mock.patch.object(events, "update_user_database", nothing), \
                mock.patch.object(events, "check_write_permissions_to_hall_of_fame_channel", nothing):
            await events.daily_task(bot, FakeConnection(), {300: server_class}, True, Borrow)

        self.assertTrue(any("rate-limited the leaderboard update" in entry for entry in self.logged))



def rate_limited_first(times, then, wait=0.01):
    """An async callable that is rate-limited the first times it is called, then does what then does"""
    calls = []

    async def call(*args, **kwargs):
        calls.append(args)
        if len(calls) <= times:
            raise rate_limited(wait)
        return await then(*args, **kwargs)

    call.calls = calls
    return call


class SafetyRetryMixin:
    """A safety check or take-down Discord rate-limits is retried in the background, never dropped."""

    def start_safety_retries(self):
        patcher = mock.patch.object(utils, "pending_safety_retries", {})
        patcher.start()
        self.addCleanup(patcher.stop)

    async def settle(self):
        await asyncio.gather(*list(utils.pending_safety_retries.values()))


class SafetyTakeDownTests(SafetyRetryMixin, TakeDownTestCase):
    def setUp(self):
        super().setUp()
        self.start_safety_retries()
        self.levels = []

        async def record_log(_bot, message, server_id=None, *args, **kwargs):
            self.logged.append((str(message), server_id))
            self.levels.append(kwargs.get("log_level"))

        self.patch_log = mock.patch.object(utils, "logging", record_log)
        self.patch_log.start()
        self.addCleanup(self.patch_log.stop)
        self.post = flagged_board_post(flags=utils.GORE_CONTENT)
        self.edit = self.post.edit

    async def test_a_rate_limited_take_down_is_retried_until_it_goes_through(self):
        self.post.edit = rate_limited_first(2, self.edit)
        self.assertFalse(await utils.take_down_flagged_post(self.post, self.board, self.bot, GUILD_ID))
        self.assertEqual([], self.post.edits)

        await self.settle()

        self.assertEqual(1, len(self.post.edits))
        self.assertTrue(any("Took down" in entry for entry, _ in self.logged))
        self.assertEqual({}, utils.pending_safety_retries)

    async def test_a_post_is_retried_once_at_a_time(self):
        self.post.edit = rate_limited_first(2, self.edit)
        await utils.take_down_flagged_post(self.post, self.board, self.bot, GUILD_ID)
        await utils.take_down_flagged_post(self.post, self.board, self.bot, GUILD_ID)
        self.assertEqual(1, len(utils.pending_safety_retries))

        await self.settle()

        self.assertEqual(1, len(self.post.edits))

    async def test_pages_the_developer_once_the_waits_pass_the_limit(self):
        self.post.edit = rate_limited_first(100, self.edit, wait=0.03)
        with mock.patch.object(utils, "safety_retry_limit_seconds", 0.05):
            await utils.take_down_flagged_post(self.post, self.board, self.bot, GUILD_ID)
            await self.settle()

        self.assertEqual([], self.post.edits)
        self.assertIn(log_type.CRITICAL, self.levels)
        self.assertTrue(any(f"board post {self.post.id}" in entry for entry, _ in self.logged))

    async def test_a_post_deleted_meanwhile_needs_nothing_more(self):
        async def gone(**_kwargs):
            raise discord.NotFound(types.SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")

        self.post.edit = rate_limited_first(1, gone)
        await utils.take_down_flagged_post(self.post, self.board, self.bot, GUILD_ID)
        await self.settle()

        self.assertEqual([], self.logged)

    async def test_the_retry_holds_no_database_connection(self):
        """In the reaction path, no connection is out while the retry waits."""
        main_patches = [
            mock.patch.object(main, "server_classes", {GUILD_ID: build_server(guild_id=GUILD_ID)}),
            mock.patch.object(main, "connection_pool", FakePool()),
            mock.patch.object(main, "bot", None),
            mock.patch.object(main, "connection_slots", asyncio.Semaphore(1)),
            mock.patch.object(main, "message_locks", main.concurrency.KeyedLocks()),
            mock.patch.object(main, "server_reaction_slots", main.concurrency.KeyedSlots(1)),
        ]
        for patcher in main_patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.post.edit = rate_limited_first(1, self.edit, wait=0.05)

        async def validate(*_args, **_kwargs):
            await utils.take_down_flagged_post(self.post, self.board, self.bot, GUILD_ID)

        with mock.patch.object(utils, "validate_message", validate):
            await main.handle_raw_reaction(types.SimpleNamespace(guild_id=GUILD_ID, message_id=10, channel_id=1,
                                                                 user_id=2, member=None), "on_raw_reaction_add")

        self.assertEqual(main.connection_pool.handed_out, main.connection_pool.returned)
        self.assertFalse(main.connection_slots.locked())
        self.assertEqual([], self.post.edits, "still waiting on Discord")
        await self.settle()
        self.assertEqual(1, len(self.post.edits))


class NewPostScanTests(SafetyRetryMixin, PostingTestCase):
    """A new post's scan results are read back, and a rate-limited read is unknown rather than clean."""

    def setUp(self):
        super().setUp()
        self.start_safety_retries()
        self.target_channel = FakeTargetChannel()
        self.bot = PostingBot({TARGET_CHANNEL_ID: self.target_channel})
        self.patch_repo()

        async def flagged(_channel_id, _message_id):
            return {"components": [{"type": 17, "components": [{"type": 12, "items": [
                {"media": {"url": "https://cdn.example/a.png", "content_scan_metadata": {"flags": 1 << 1}}}]}]}]}

        self.get_message = rate_limited_first(1, flagged)
        self.bot.http = types.SimpleNamespace(get_message=self.get_message)

    async def test_a_rate_limited_read_is_retried_and_the_flagged_post_taken_down(self):
        await utils.post_hall_of_fame_message(FakeSourceMessage(), self.bot, utils.lend_connection(FakeConnection()),
                                            TARGET_CHANNEL_ID, 5)
        posted = self.target_channel.sent[0]
        self.assertEqual([], posted.edits)
        self.assertEqual(1, len(self.inserted), "the post is recorded, so it can be restored")

        await self.settle()

        self.assertEqual(2, len(self.get_message.calls))
        self.assertEqual(1, len(posted.edits), "the flagged post is blanked")


class SafetyHideTests(SafetyRetryMixin, GateTestCase):
    """A post whose source message was flagged since is hidden, even through a rate limit."""

    def setUp(self):
        super().setUp()
        self.start_safety_retries()
        self.hidden = []

        async def hide(*args, **kwargs):
            self.hidden.append(kwargs)

        self.remove_embed = rate_limited_first(1, hide)
        patcher = mock.patch.object(utils, "remove_embed", self.remove_embed)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_a_rate_limited_safety_hide_is_retried(self):
        self.build(attachments=[FakeAttachment(flags=utils.GORE_CONTENT)], db_message=database_row())
        await self.run_gate()
        self.assertEqual([], self.hidden)

        await self.settle()

        self.assertEqual([{"guild_id": GUILD_ID, "always": True}], self.hidden)
        self.assertFalse(self.update_counter.called)


class FirstSetupTests(CommandTestCase):
    """Setting the board up with the command tells the member to try again, not that setup failed."""

    def setUp(self):
        super().setUp()
        self.patch(main, "server_classes", {201: build_server(guild_id=201)})
        self.notices = []

        async def create(*_args, **_kwargs):
            raise rate_limited()

        async def notice(_bot, guild, content):
            self.notices.append(content)
            return True

        self.patch(main.events.utils, "create_database_context", create)
        self.patch(main.events.utils, "send_message_to_highest_prio_channel", notice)
        self.patch(main.events, "recent_setup_failure_notices", ExpiringSet(ttl_seconds=60))

    def channel(self):
        granted = FakePermissions()
        return types.SimpleNamespace(id=300, mention="<#300>", permissions_for=lambda _member: granted, sent=[])

    async def test_the_command_hears_it_was_rate_limited(self):
        interaction = FakeInteraction()
        with self.assertRaises(discord.RateLimited) as raised:
            await main.set_hall_of_fame_channel.callback(interaction, self.channel())
        await main.on_app_command_error(interaction, discord.app_commands.CommandInvokeError(
            types.SimpleNamespace(name="set_hall_of_fame_channel", qualified_name="set_hall_of_fame_channel"),
            raised.exception))

        self.assertEqual([messages.COMMAND_RATE_LIMITED], interaction.followup.messages)
        self.assertEqual([], self.notices, "no public notice that setup failed")
        self.assertNotIn(GUILD_ID, main.server_classes)

    async def test_the_join_event_still_records_the_join(self):
        """Raising there would roll back the join row, so it keeps answering None and posting the notice."""
        guild = types.SimpleNamespace(id=GUILD_ID, name="Test Server")
        self.assertIsNone(await main.events.guild_join(guild, FakeConnection(), None))
        self.assertEqual(1, len(self.notices))


class CleanupFailureTests(PostingTestCase):
    """A post sent but not stored is taken back, and a failed take-back must not hide why."""

    def setUp(self):
        super().setUp()
        self.levels = []

        async def record_log(_bot, message, *args, **kwargs):
            self.logged.append(str(message))
            self.levels.append(kwargs.get("log_level"))

        self.patch(utils, "logging", record_log)
        self.target_channel = FakeTargetChannel()
        self.bot = PostingBot({TARGET_CHANNEL_ID: self.target_channel})
        self.patch_repo()
        original_send = self.target_channel.send

        async def send(*args, **kwargs):
            posted = await original_send(*args, **kwargs)

            async def delete():
                raise rate_limited()

            posted.delete = delete
            return posted

        self.target_channel.send = send

    async def post(self):
        await utils.post_hall_of_fame_message(FakeSourceMessage(), self.bot, utils.lend_connection(FakeConnection()),
                                            TARGET_CHANNEL_ID, 5)

    async def test_the_original_error_is_still_logged(self):
        async def count_fails(*_args, **_kwargs):
            raise RuntimeError("count failed")

        self.patch(utils, "reaction_count", count_fails)
        await self.post()

        self.assertTrue(any("count failed" in entry for entry in self.logged))
        self.assertTrue(any("Could not take back" in entry for entry in self.logged))

    async def test_a_rate_limit_still_reaches_the_reaction_path(self):
        async def count_rate_limited(*_args, **_kwargs):
            raise rate_limited(41.5)

        self.patch(utils, "reaction_count", count_rate_limited)
        with self.assertRaises(discord.RateLimited) as raised:
            await self.post()

        self.assertEqual(41.5, raised.exception.retry_after, "the count's rate limit, not the take-back's")
        self.assertEqual([log_type.CRITICAL], self.levels, "the post left up with no row is paged")


if __name__ == "__main__":
    unittest.main()
