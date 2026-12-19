"""Tests for the command entry points and the guards in front of them.

Every configuration command in the bot begins the same way: check the bot has finished loading,
then check the member is allowed to change the server's settings. Those two guards are the whole
authorisation story of the bot, and they run before every write to a server's configuration.

Importing ``main`` is what these tests need, and it is only possible because the connection pool is
opened when the bot starts rather than when the module loads.
"""

import asyncio
import datetime
import io
import types
import unittest
from unittest import mock
import discord

import main
import utils
from constants import version
from enums import command_refs, log_type, calculation_method_type
from caches import ExpiringSet
from translations import messages

from tests.fakes import FakeConnection, FakePermissions
from tests.test_server_class import build_server

GUILD_ID = 200


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.contents = []
        self.ephemeral = []
        self.views = []
        self.files = []
        self.allowed_mentions = []
        self.edits = []
        self.deferred = False
        self.deferred_ephemeral = False

    async def send_message(self, content=None, embed=None, ephemeral=False, view=None, files=None,
                           allowed_mentions=None):
        self.allowed_mentions.append(allowed_mentions)
        self.messages.append(embed if embed is not None else content)
        self.contents.append(content)
        self.ephemeral.append(ephemeral)
        self.views.append(view)
        self.files.append(list(files or []))

    async def edit_message(self, content=None, view=None):
        self.edits.append((content, view))

    async def defer(self, ephemeral=False, thinking=False):
        self.deferred = True
        self.deferred_ephemeral = ephemeral

    def is_done(self):
        return self.deferred or bool(self.messages)


class FakeFollowup:
    def __init__(self):
        self.messages = []
        self.ephemeral = []
        self.files = []
        self.attachments = []
        self.views = []

    async def send(self, content=None, embed=None, ephemeral=False, file=None, files=None, view=None):
        self.messages.append(embed if embed is not None else content)
        self.ephemeral.append(ephemeral)
        self.files.append(file)
        # Every file of the message, however it was passed
        self.attachments.append(list(files or []) + ([file] if file is not None else []))
        self.views.append(view)


class FakeUser:
    def __init__(self, manage_guild=True, name="Member", user_id=77, bot=False):
        self.id = user_id
        self.name = name
        self.bot = bot
        self.mention = f"<@{user_id}>"
        self.guild_permissions = types.SimpleNamespace(manage_guild=manage_guild)


class FakeGuild:
    def __init__(self, guild_id=GUILD_ID, name="Test Server", emojis=()):
        self.id = guild_id
        self.name = name
        self.emojis = list(emojis)
        self.me = FakeUser(user_id=1, bot=True)


class FakeInteraction:
    def __init__(self, manage_guild=True, guild_id=GUILD_ID):
        self.guild = FakeGuild(guild_id=guild_id)
        self.guild_id = guild_id
        self.user = FakeUser(manage_guild=manage_guild)
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.command = types.SimpleNamespace(name="test_command")
        self.original_edits = []
        self.deleted_original = False
        # Reached through the server's own install of the bot, rather than a member's user install
        self.guild_install = True

    async def edit_original_response(self, content=None, view=None):
        self.original_edits.append((content, view))

    async def original_response(self):
        """The deferred "thinking..." message, still loading until the first followup replaces it"""
        loading = self.response.deferred and not self.followup.messages and not self.deleted_original
        return types.SimpleNamespace(flags=types.SimpleNamespace(loading=loading,
                                                                 ephemeral=self.response.deferred_ephemeral))

    async def delete_original_response(self):
        self.deleted_original = True

    def is_guild_integration(self):
        return self.guild_install

    @property
    def replies(self):
        """Everything sent back, whether as the response or as a followup"""
        return self.response.messages + self.followup.messages


class SendErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_error_after_a_public_defer_stays_private(self):
        """The first followup would replace the public "thinking..." and be public whatever it asks."""
        interaction = FakeInteraction()
        await interaction.response.defer()
        await main.send_error(interaction, "no")

        self.assertTrue(interaction.deleted_original)
        self.assertEqual(["no"], interaction.followup.messages)
        self.assertEqual([True], interaction.followup.ephemeral)

    async def test_an_error_after_a_private_defer_keeps_the_message(self):
        interaction = FakeInteraction()
        await interaction.response.defer(ephemeral=True)
        await main.send_error(interaction, "no")

        self.assertFalse(interaction.deleted_original)
        self.assertEqual(["no"], interaction.followup.messages)

    async def test_an_error_after_the_answer_was_sent_deletes_nothing(self):
        interaction = FakeInteraction()
        await interaction.response.defer()
        await interaction.followup.send("the card")
        await main.send_error(interaction, "no")

        self.assertFalse(interaction.deleted_original)


class FakePool:
    """Hands out one connection, in the shape the pool the bot runs on does."""

    def __init__(self, connection=None):
        self.connection = connection if connection is not None else FakeConnection()
        self.handed_out = 0
        self.returned = 0

    def getconn(self):
        self.handed_out += 1
        return self.connection

    def putconn(self, _connection):
        self.returned += 1


class MainTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.logged = []

        async def record_log(_bot, message, *args, **kwargs):
            self.logged.append(str(message))

        self.patch(utils, "logging", record_log)

        self.original_cache = utils.recently_logged_messages
        utils.recently_logged_messages = ExpiringSet(ttl_seconds=600)
        self.addCleanup(self.restore_cache)
        # A report of its own per test, so one test's window does not carry into the next
        self.patch(main, "connection_drops", main.concurrency.DropReport(utils.duplicate_log_window_seconds,
                                                                         main.report_connection_drops))

    def restore_cache(self):
        utils.recently_logged_messages = self.original_cache

    def patch(self, target, name, replacement):
        patcher = mock.patch.object(target, name, replacement)
        patcher.start()
        self.addCleanup(patcher.stop)

    def set_server_classes(self, guild_ids):
        self.patch(main, "server_classes", {guild_id: build_server(guild_id=guild_id) for guild_id in guild_ids})


class ManageServerPermissionTests(MainTestCase):
    """The gate every command that changes a server's configuration sits behind."""

    async def test_lets_a_server_manager_through(self):
        self.set_server_classes([GUILD_ID, 201])
        interaction = FakeInteraction(manage_guild=True)

        self.assertTrue(await main.check_if_user_has_manage_server_permission(interaction))

    async def test_turns_away_a_member_without_manage_server(self):
        self.set_server_classes([GUILD_ID, 201])
        interaction = FakeInteraction(manage_guild=False)

        self.assertFalse(await main.check_if_user_has_manage_server_permission(interaction))

    async def test_tells_the_member_why_they_were_turned_away(self):
        self.set_server_classes([GUILD_ID, 201])
        interaction = FakeInteraction(manage_guild=False)
        await main.check_if_user_has_manage_server_permission(interaction)

        self.assertEqual([messages.NOT_AUTHORIZED], interaction.response.messages)

    async def test_records_the_refusal(self):
        self.set_server_classes([GUILD_ID, 201])
        interaction = FakeInteraction(manage_guild=False)
        await main.check_if_user_has_manage_server_permission(interaction)

        self.assertTrue(any("without the Manage Server permission was refused" in entry for entry in self.logged))
        self.assertFalse(any("Member" in entry for entry in self.logged))

    async def test_turns_away_a_server_that_is_not_set_up(self):
        self.set_server_classes([201, 202])
        interaction = FakeInteraction(manage_guild=True, guild_id=GUILD_ID)

        self.assertFalse(await main.check_if_user_has_manage_server_permission(interaction))
        self.assertEqual([messages.ERROR_SERVER_NOT_SETUP], interaction.response.messages)

    async def test_skips_the_setup_check_when_the_caller_is_setting_the_server_up(self):
        """/set_hall_of_fame_channel is how a server gets set up, so it cannot require being set up."""
        self.set_server_classes([201, 202])
        interaction = FakeInteraction(manage_guild=True, guild_id=GUILD_ID)

        self.assertTrue(await main.check_if_user_has_manage_server_permission(
            interaction, check_server_set_up=False))

    async def test_still_refuses_a_member_without_manage_server_when_setting_up(self):
        self.set_server_classes([201, 202])
        interaction = FakeInteraction(manage_guild=False, guild_id=GUILD_ID)

        self.assertFalse(await main.check_if_user_has_manage_server_permission(
            interaction, check_server_set_up=False))

    async def test_a_server_holding_no_configuration_is_treated_as_not_set_up(self):
        self.patch(main, "server_classes", {GUILD_ID: None, 201: build_server(guild_id=201)})
        interaction = FakeInteraction(manage_guild=True, guild_id=GUILD_ID)

        self.assertFalse(await main.check_if_user_has_manage_server_permission(interaction))


class BotLoadingTests(MainTestCase):
    async def test_holds_commands_back_while_the_bot_is_still_starting(self):
        self.patch(main, "bot_loaded", False)
        interaction = FakeInteraction()

        self.assertFalse(await main.ensure_bot_is_loaded(interaction))

    async def test_says_so_rather_than_leaving_the_command_to_time_out(self):
        self.patch(main, "bot_loaded", False)
        interaction = FakeInteraction()
        await main.ensure_bot_is_loaded(interaction)

        self.assertEqual([messages.BOT_LOADING], interaction.response.messages)

    async def test_lets_commands_through_once_the_bot_is_ready(self):
        self.patch(main, "bot_loaded", True)
        interaction = FakeInteraction()

        self.assertTrue(await main.ensure_bot_is_loaded(interaction))
        self.assertEqual([], interaction.response.messages)


class ReconnectTests(MainTestCase):
    """on_ready fires again whenever Discord drops the session, often while the daily task runs."""

    def setUp(self):
        super().setUp()

        async def login(_bot, _tree):
            pass

        self.patch(main.events, "bot_login", login)
        self.patch(main, "bot", types.SimpleNamespace(user="Hall Of Fame", add_view=lambda _view: None))
        self.pool = FakePool()
        self.patch(main, "connection_pool", self.pool)
        self.set_up = []
        self.patch(main, "setup_databases", lambda connection: self.set_up.append(connection))

    async def test_does_not_set_up_the_tables_again_after_a_reconnect(self):
        """Setting them up waits on the daily task's lock while holding the event loop, a hang for good."""
        self.patch(main, "bot_loaded", True)
        await main.on_ready()

        self.assertEqual([], self.set_up)
        self.assertEqual(0, self.pool.handed_out)


class SetupDatabasesTests(unittest.TestCase):
    def test_creates_every_table_the_bot_reads(self):
        connection = FakeConnection()
        main.setup_databases(connection)

        created = [query for query in connection.queries if "CREATE TABLE IF NOT EXISTS" in query]
        self.assertEqual(11, len(created))

    def test_creates_each_table_only_if_it_is_missing(self):
        """This runs on every start, so it must never drop or recreate a table that holds data."""
        connection = FakeConnection()
        main.setup_databases(connection)

        for query in connection.queries:
            with self.subTest(query=query.strip()[:40]):
                self.assertNotIn("DROP TABLE", query)


class LinkCommandTests(MainTestCase):
    """/invite and /vote answer with buttons rather than a bare URL."""

    async def test_invite_replies_with_the_install_button(self):
        interaction = FakeInteraction(manage_guild=False)
        await main.invite.callback(interaction)

        self.assertEqual([messages.INVITE_MESSAGE], interaction.response.messages)
        self.assertIn(messages.INVITE_URL, [button.url for button in interaction.response.views[0].children])

    async def test_vote_replies_with_the_vote_button(self):
        interaction = FakeInteraction(manage_guild=False)
        await main.vote.callback(interaction)

        self.assertEqual([messages.VOTE_MESSAGE], interaction.response.messages)
        self.assertEqual([messages.VOTE_URL], [button.url for button in interaction.response.views[0].children])


class CommandTreeTests(unittest.TestCase):
    def test_registers_every_command(self):
        names = {command.name for command in main.tree.get_commands()}

        for expected in ("help", "leaderboard", "user_profile", "hof_wrapped", "server_hof_wrapped",
                         "set_reaction_threshold", "set_hall_of_fame_channel", "calculation_method",
                         "config", "get_server_config", "feedback", "invite", "vote"):
            with self.subTest(command=expected):
                self.assertIn(expected, names)

    def test_every_command_describes_itself(self):
        """Discord shows the description in the command picker and rejects an empty one. Message commands
        have none, since Discord shows only their name"""
        for command in main.tree.get_commands(type=discord.AppCommandType.chat_input):
            with self.subTest(command=command.name):
                self.assertTrue(command.description)

    def test_every_description_fits_discords_limit(self):
        """Discord refuses the whole command sync when one description is over 100 characters."""
        for command in main.tree.get_commands(type=discord.AppCommandType.chat_input):
            with self.subTest(command=command.name):
                self.assertLessEqual(len(command.description), 100)

    def test_registers_the_message_command(self):
        names = {command.name for command in main.tree.get_commands(type=discord.AppCommandType.message)}

        self.assertEqual({messages.WHY_MENU_NAME}, names)

    def test_no_command_is_registered_twice(self):
        names = [command.name for command in main.tree.get_commands()]

        self.assertEqual(len(names), len(set(names)))


class SetReactionThresholdCommandTests(MainTestCase):
    def setUp(self):
        super().setUp()
        self.set_server_classes([GUILD_ID, 201])
        self.pool = FakePool()
        self.patch(main, "connection_pool", self.pool)
        self.patch(main, "bot_loaded", True)
        self.recorded = []

        self.given_server_configs = []

        async def record(_interaction, threshold, _connection, _method_label, server_config):
            self.recorded.append(threshold)
            self.given_server_configs.append(server_config)

        self.patch(main.commands, "set_reaction_threshold", record)

    async def test_stores_the_threshold_that_was_asked_for(self):
        interaction = FakeInteraction()
        await main.configure_bot.callback(interaction, 7)

        self.assertEqual([7], self.recorded)
        # The command updates the cache itself, before it replies, so it must be given the cached config
        self.assertEqual([main.server_classes[GUILD_ID]], self.given_server_configs)

    async def test_refuses_a_threshold_of_zero(self):
        """
        A threshold of zero would send every message ever posted to the board. It is refused rather
        than quietly raised to one, so the member is not left believing zero was stored.
        """
        interaction = FakeInteraction()
        await main.configure_bot.callback(interaction, 0)

        self.assertEqual([], self.recorded)
        self.assertIn("between 1 and", interaction.response.messages[0])
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_refuses_a_negative_threshold(self):
        interaction = FakeInteraction()
        await main.configure_bot.callback(interaction, -5)

        self.assertEqual([], self.recorded)

    async def test_refuses_a_threshold_above_the_maximum(self):
        interaction = FakeInteraction()
        await main.configure_bot.callback(interaction, main.validation.REACTION_THRESHOLD_MAX + 1)

        self.assertEqual([], self.recorded)

    async def test_says_so_when_the_threshold_is_already_set(self):
        main.server_classes[GUILD_ID].reaction_threshold = 7
        interaction = FakeInteraction()
        await main.configure_bot.callback(interaction, 7)

        self.assertEqual([], self.recorded)
        self.assertIn("already", interaction.response.messages[0])
        self.assertEqual(0, self.pool.handed_out)

    async def test_the_command_picker_enforces_the_bounds(self):
        """Discord refuses an out of range number before it ever reaches the bot."""
        option = main.configure_bot.get_parameter("reaction_threshold")

        self.assertEqual(main.validation.REACTION_THRESHOLD_MIN, option.min_value)
        self.assertEqual(main.validation.REACTION_THRESHOLD_MAX, option.max_value)

    async def test_changes_nothing_for_a_member_without_manage_server(self):
        interaction = FakeInteraction(manage_guild=False)
        await main.configure_bot.callback(interaction, 7)

        self.assertEqual([], self.recorded)

    async def test_returns_the_connection_to_the_pool(self):
        interaction = FakeInteraction()
        await main.configure_bot.callback(interaction, 7)

        self.assertEqual(self.pool.handed_out, self.pool.returned)


class GetServerConfigCommandTests(MainTestCase):
    def setUp(self):
        super().setUp()
        self.patch(main, "bot_loaded", True)

    async def test_reports_the_configuration_of_a_server_that_has_one(self):
        self.set_server_classes([GUILD_ID])
        interaction = FakeInteraction()
        await main.get_server_config.callback(interaction)

        embed = interaction.response.messages[0]
        self.assertIsInstance(embed, discord.Embed)
        self.assertIn("Reactions needed", " ".join(field.value for field in embed.fields))

    async def test_offers_the_troubleshoot_button(self):
        """The settings are most often looked up because something is not working."""
        self.set_server_classes([GUILD_ID])
        interaction = FakeInteraction()
        await main.get_server_config.callback(interaction)

        button, settings = interaction.response.views[0].children
        self.assertEqual(messages.TROUBLESHOOT_BUTTON, button.label)
        self.assertEqual(main.commands.CHECK_SETUP_CUSTOM_ID, button.custom_id)
        self.assertEqual(messages.SETTINGS_BUTTON, settings.label)
        self.assertEqual(main.commands.SETTINGS_CUSTOM_ID, settings.custom_id)

    async def test_says_a_server_is_not_set_up_rather_than_failing(self):
        """Answering a command with an error is worse than answering it with the reason."""
        self.set_server_classes([201])
        interaction = FakeInteraction(guild_id=GUILD_ID)
        await main.get_server_config.callback(interaction)

        self.assertEqual([messages.ERROR_SERVER_NOT_SETUP], interaction.response.messages)

    async def test_lists_the_whitelist_only_when_the_whitelist_is_in_use(self):
        self.patch(main, "server_classes", {
            GUILD_ID: build_server(guild_id=GUILD_ID, custom_emoji_check_logic=True,
                                   whitelisted_emojis=["😂", "🔥"])})
        interaction = FakeInteraction()
        await main.get_server_config.callback(interaction)

        self.assertIn("😂", " ".join(field.value for field in interaction.response.messages[0].fields))

    async def test_config_shows_the_same_settings_without_a_note(self):
        self.set_server_classes([GUILD_ID])
        interaction = FakeInteraction()
        await main.config.callback(interaction)

        self.assertIsInstance(interaction.response.messages[0], discord.Embed)
        self.assertEqual([None], interaction.response.contents)
        self.assertEqual(main.commands.SETTINGS_CUSTOM_ID, interaction.response.views[0].children[1].custom_id)

    async def test_get_server_config_says_it_is_moving_to_config(self):
        self.set_server_classes([GUILD_ID])
        interaction = FakeInteraction()
        await main.get_server_config.callback(interaction)

        self.assertEqual([messages.CONFIG_MOVED_NOTE], interaction.response.contents)


class PostApiBotStatsTests(MainTestCase):
    async def test_says_nothing_to_the_listing_sites_from_the_development_bot(self):
        self.patch(main, "dev_test", True)
        with mock.patch.object(main.topgg_api, "post_bot_stats") as topgg:
            await main.post_api_bot_stats()

        topgg.assert_not_called()

    async def test_reports_the_server_count_to_both_sites(self):
        self.patch(main, "dev_test", False)
        self.patch(main, "bot", types.SimpleNamespace(guilds=[FakeGuild(), FakeGuild(201)]))
        with mock.patch.object(main.topgg_api, "post_bot_stats", return_value=(200, {})) as topgg, \
                mock.patch.object(main.discordbotlist_api, "post_bot_stats", return_value=(200, {})) as dbl:
            await main.post_api_bot_stats()

        self.assertEqual(2, topgg.call_args.args[0])
        self.assertEqual(2, dbl.call_args.args[0])

    async def test_one_unreachable_site_does_not_stop_the_other(self):
        self.patch(main, "dev_test", False)
        self.patch(main, "bot", types.SimpleNamespace(guilds=[FakeGuild()]))
        with mock.patch.object(main.topgg_api, "post_bot_stats", side_effect=RuntimeError("down")), \
                mock.patch.object(main.discordbotlist_api, "post_bot_stats", return_value=(200, {})) as dbl:
            await main.post_api_bot_stats()

        dbl.assert_called_once()

    async def test_logs_nothing_when_both_sites_accept_the_count(self):
        self.patch(main, "dev_test", False)
        self.patch(main, "bot", types.SimpleNamespace(guilds=[FakeGuild()]))
        with mock.patch.object(main.topgg_api, "post_bot_stats", return_value=(200, {})), \
                mock.patch.object(main.discordbotlist_api, "post_bot_stats", return_value=(204, {})):
            await main.post_api_bot_stats()

        self.assertEqual([], self.logged)

    async def test_logs_a_site_that_refuses_the_count(self):
        self.patch(main, "dev_test", False)
        self.patch(main, "bot", types.SimpleNamespace(guilds=[FakeGuild()]))
        with mock.patch.object(main.topgg_api, "post_bot_stats", return_value=(401, {"error": "Unauthorized"})), \
                mock.patch.object(main.discordbotlist_api, "post_bot_stats", return_value=(200, {})):
            await main.post_api_bot_stats()

        self.assertEqual(1, len(self.logged))
        self.assertIn("top.gg: 401", self.logged[0])


class OnMessageMentionTests(MainTestCase):
    """Where a ping is answered relative to the checks that were already in on_message."""

    def setUp(self):
        super().setUp()
        self.answered = []

        async def record_answer(message, _bot_user, server_config):
            self.answered.append((message.channel.id, server_config))
            return True

        self.patch(main.commands, "answer_bot_mention", record_answer)

        self.moderated = []

        async def record_moderation(message, _bot, _server_config):
            self.moderated.append(message.channel.id)

        self.patch(main.events, "on_message", record_moderation)
        self.patch(main, "bot", types.SimpleNamespace(user=FakeUser(user_id=1)))

    def message(self, channel_id=555, mentions_bot=True, content="<@1>", manage_messages=True):
        permissions = FakePermissions(manage_messages=manage_messages)
        guild = FakeGuild()
        guild.me = FakeUser(user_id=1, bot=True)
        return types.SimpleNamespace(
            author=FakeUser(user_id=77),
            guild=guild,
            channel=types.SimpleNamespace(id=channel_id, permissions_for=lambda _member: permissions),
            content=content,
            mentions=[FakeUser(user_id=1)] if mentions_bot else [],
            reference=None,
            type=None)

    async def test_answers_a_ping(self):
        self.set_server_classes([GUILD_ID])
        await main.on_message(self.message())

        self.assertEqual(1, len(self.answered))

    async def test_answers_a_ping_in_a_server_that_is_not_set_up(self):
        """This is the case a ping is most often for, so the usual guard must not swallow it."""
        self.set_server_classes([201])
        await main.on_message(self.message())

        self.assertEqual(1, len(self.answered))
        self.assertIsNone(self.answered[0][1])

    async def test_hands_the_answer_the_configuration_of_the_server(self):
        self.set_server_classes([GUILD_ID])
        await main.on_message(self.message())

        self.assertEqual(GUILD_ID, self.answered[0][1].guild_id)

    async def test_leaves_a_ping_in_a_moderated_board_to_be_deleted(self):
        """Answering there would leave the bot replying to a message that is about to vanish."""
        self.patch(main, "server_classes", {GUILD_ID: build_server(
            guild_id=GUILD_ID, hall_of_fame_channel_id=100, allow_messages_in_hof_channel=False)})
        await main.on_message(self.message(channel_id=100))

        self.assertEqual([], self.answered)
        self.assertEqual([100], self.moderated)

    async def test_answers_a_ping_in_a_board_that_allows_chat(self):
        self.patch(main, "server_classes", {GUILD_ID: build_server(
            guild_id=GUILD_ID, hall_of_fame_channel_id=100, allow_messages_in_hof_channel=True)})
        await main.on_message(self.message(channel_id=100))

        self.assertEqual(1, len(self.answered))

    async def test_answers_a_ping_in_a_closed_board_it_cannot_clear_up_after(self):
        """Without Manage Messages the ping is not deleted either, so silence would just ignore it."""
        self.patch(main, "server_classes", {GUILD_ID: build_server(
            guild_id=GUILD_ID, hall_of_fame_channel_id=100, allow_messages_in_hof_channel=False)})
        await main.on_message(self.message(channel_id=100, manage_messages=False))

        self.assertEqual(1, len(self.answered))
        self.assertEqual([], self.moderated)

    async def test_leaves_an_ordinary_message_alone(self):
        self.set_server_classes([GUILD_ID])
        await main.on_message(self.message(mentions_bot=False, content="just chatting"))

        self.assertEqual([], self.answered)
        self.assertEqual([555], self.moderated)

    async def test_does_not_moderate_the_message_it_answered(self):
        self.set_server_classes([GUILD_ID])
        await main.on_message(self.message())

        self.assertEqual([], self.moderated)

    async def test_a_failure_to_answer_does_not_escape(self):
        async def fail(*_args, **_kwargs):
            raise RuntimeError("discord said no")

        self.patch(main.commands, "answer_bot_mention", fail)
        self.set_server_classes([GUILD_ID])
        await main.on_message(self.message())

        self.assertTrue(any("Error answering a mention" in entry for entry in self.logged))


class ConnectionSlotTests(MainTestCase):
    """
    psycopg2 raises when the pool is empty rather than waiting, so the waiting is done in front of
    it. These pin that a burst queues instead of being dropped, and that a slot is always given back.
    """

    def setUp(self):
        super().setUp()
        self.pool = FakePool()
        self.patch(main, "connection_pool", self.pool)
        self.patch(main, "bot", None)

    def size_the_pool(self, size):
        self.patch(main, "connection_slots", asyncio.Semaphore(size))

    async def borrow(self, hold=0.01, in_flight=None):
        async with main.get_db_connection(self.pool):
            if in_flight is not None:
                in_flight.append(self.pool.handed_out - self.pool.returned)
            await asyncio.sleep(hold)

    async def test_an_error_while_holding_a_connection_is_logged_as_an_ordinary_error(self):
        """Most of what is raised here comes from Discord, so it must not page anyone as a database failure."""
        self.size_the_pool(2)
        calls = []

        async def record_log(_bot, message, *args, **kwargs):
            calls.append((str(message), kwargs))

        self.patch(utils, "logging", record_log)
        with self.assertRaises(RuntimeError):
            async with main.get_db_connection(self.pool):
                raise RuntimeError("404 Not Found (error code: 10008): Unknown Message")

        message, kwargs = calls[0]
        self.assertNotIn("Database error", message)
        self.assertNotEqual(log_type.CRITICAL, kwargs.get("log_level"))
        self.assertTrue(kwargs.get("validate_for_duplicates"))
        self.assertEqual(1, self.pool.returned)

    async def test_rolls_back_before_returning_a_connection_after_an_error(self):
        """An aborted transaction would otherwise fail every command of whoever borrows the connection next."""
        self.size_the_pool(1)
        with self.assertRaises(RuntimeError):
            async with main.get_db_connection(self.pool):
                raise RuntimeError("canceling statement due to statement timeout")

        self.assertEqual(1, self.pool.connection.rollbacks)
        self.assertEqual(1, self.pool.returned)

    async def test_hands_out_a_connection(self):
        self.size_the_pool(2)
        async with main.get_db_connection(self.pool) as connection:
            self.assertIsNotNone(connection)

        self.assertEqual(1, self.pool.handed_out)

    async def test_never_asks_the_pool_for_more_than_it_has(self):
        """This is the condition psycopg2 raises on, so it must never be reached."""
        self.size_the_pool(3)
        in_flight = []
        await asyncio.gather(*(self.borrow(in_flight=in_flight) for _ in range(20)))

        self.assertLessEqual(max(in_flight), 3)

    async def test_serves_every_caller_in_a_burst(self):
        self.size_the_pool(3)
        await asyncio.gather(*(self.borrow() for _ in range(20)))

        self.assertEqual(20, self.pool.handed_out)
        self.assertEqual(20, self.pool.returned)

    async def test_gives_the_slot_back_when_the_body_fails(self):
        self.size_the_pool(1)
        with self.assertRaises(RuntimeError):
            async with main.get_db_connection(self.pool):
                raise RuntimeError("the query failed")

        # A slot that is not returned would take a connection out of circulation permanently
        async with main.get_db_connection(self.pool):
            pass
        self.assertEqual(2, self.pool.returned)

    async def test_gives_the_slot_back_when_the_pool_itself_fails(self):
        self.size_the_pool(1)

        def refuse():
            raise RuntimeError("connection pool exhausted")

        self.pool.getconn = refuse
        with self.assertRaises(RuntimeError):
            async with main.get_db_connection(self.pool):
                pass

        self.assertFalse(main.connection_slots.locked())

    async def test_gives_up_rather_than_waiting_for_ever(self):
        self.size_the_pool(1)
        self.patch(main, "connection_wait_timeout_seconds", 0.02)

        async def hold_it():
            async with main.get_db_connection(self.pool):
                await asyncio.sleep(0.5)

        holder = asyncio.create_task(hold_it())
        await asyncio.sleep(0)
        with self.assertRaises(asyncio.TimeoutError):
            async with main.get_db_connection(self.pool):
                pass
        holder.cancel()

    async def test_reports_giving_up(self):
        self.size_the_pool(1)
        self.patch(main, "connection_wait_timeout_seconds", 0.02)

        async def hold_it():
            async with main.get_db_connection(self.pool):
                await asyncio.sleep(0.5)

        holder = asyncio.create_task(hold_it())
        await asyncio.sleep(0)
        try:
            async with main.get_db_connection(self.pool):
                pass
        except asyncio.TimeoutError:
            pass
        holder.cancel()

        self.assertTrue(any("gave up" in entry for entry in self.logged))

    async def test_gives_up_with_a_timeout_of_its_own(self):
        """So the reaction handler can tell it apart, and callers catching a timeout still do."""
        self.size_the_pool(0)
        self.patch(main, "connection_wait_timeout_seconds", 0.01)
        with self.assertRaises(main.concurrency.ConnectionWaitTimeout) as raised:
            async with main.get_db_connection(self.pool):
                pass

        self.assertIsInstance(raised.exception, asyncio.TimeoutError)

    async def give_up(self, times):
        for _ in range(times):
            with self.assertRaises(asyncio.TimeoutError):
                async with main.get_db_connection(self.pool):
                    pass

    async def test_pages_once_per_window_with_how_many_gave_up(self):
        """One page per window, carrying how many waits gave up since the last page."""
        self.size_the_pool(0)
        self.patch(main, "connection_wait_timeout_seconds", 0.01)
        now = [1000.0]
        self.patch(main, "connection_drops", main.concurrency.DropReport(
            utils.duplicate_log_window_seconds, main.report_connection_drops, clock=lambda: now[0]))
        levels = []

        async def record_log(_bot, message, *_args, **kwargs):
            self.logged.append(str(message))
            levels.append(kwargs.get("log_level"))

        self.patch(utils, "logging", record_log)

        await self.give_up(3)
        self.assertEqual(1, len(self.logged))
        self.assertTrue(self.logged[0].startswith("1 wait for a database connection gave up"))

        now[0] += utils.duplicate_log_window_seconds
        await self.give_up(1)

        self.assertEqual(2, len(self.logged))
        self.assertTrue(self.logged[1].startswith("3 waits for a database connection gave up"))
        self.assertEqual([log_type.CRITICAL, log_type.CRITICAL], levels)

    async def test_the_count_is_sent_when_the_window_ends_without_another_drop(self):
        """A drop held back is still sent when its window ends."""
        self.size_the_pool(0)
        self.patch(main, "connection_wait_timeout_seconds", 0.01)
        self.patch(main, "connection_drops", main.concurrency.DropReport(0.05, main.report_connection_drops))

        await self.give_up(3)
        self.assertEqual(1, len(self.logged))
        await asyncio.sleep(0.1)

        self.assertEqual(2, len(self.logged))
        self.assertTrue(self.logged[1].startswith("2 waits for a database connection gave up"))

    async def test_the_queue_is_sized_to_the_pool_behind_it(self):
        """Longer than the pool and psycopg2 raises again; shorter and connections sit unused."""
        acquired = 0
        try:
            for _ in range(main.database_pool_size):
                await asyncio.wait_for(main.connection_slots.acquire(), 0.1)
                acquired += 1
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(main.connection_slots.acquire(), 0.02)
        finally:
            for _ in range(acquired):
                main.connection_slots.release()

        self.assertEqual(main.database_pool_size, acquired)


class ServerReactionShareTests(MainTestCase):
    """
    Each server may have only a share of the connections in use for its reactions, so a server that
    Discord is rate-limiting cannot leave the other servers without one. A reaction borrows a connection
    only around its statements, and the share is a safety net on top of that.
    """

    SLOW_GUILD = GUILD_ID
    QUIET_GUILD = 201

    def setUp(self):
        super().setUp()
        self.set_server_classes([self.SLOW_GUILD, self.QUIET_GUILD])
        self.pool = FakePool()
        self.patch(main, "connection_pool", self.pool)
        self.patch(main, "bot", None)
        self.patch(main, "connection_slots", asyncio.Semaphore(3))
        self.patch(main, "message_locks", main.concurrency.KeyedLocks())
        self.patch(main, "server_reaction_slots", main.concurrency.KeyedSlots(2))
        self.release = asyncio.Event()
        self.in_flight = {}
        self.peak = {}
        self.handled = []
        self.levels = []

        async def handle(payload, _bot, borrow_connection, _server_class):
            guild_id = payload.guild_id
            self.in_flight[guild_id] = self.in_flight.get(guild_id, 0) + 1
            self.peak[guild_id] = max(self.peak.get(guild_id, 0), self.in_flight[guild_id])
            try:
                # The reaction path's statements, on a connection given back before Discord is called
                async with borrow_connection():
                    pass
                if guild_id == self.SLOW_GUILD:
                    # Stands in for discord.py sleeping out a rate limit
                    await self.release.wait()
                self.handled.append(payload.message_id)
            finally:
                self.in_flight[guild_id] -= 1

        self.patch(main.events, "on_raw_reaction", handle)

        async def record_log(_bot, message, *args, **kwargs):
            self.logged.append(str(message))
            self.levels.append(kwargs.get("log_level"))

        self.patch(utils, "logging", record_log)

    @staticmethod
    def payload(guild_id, message_id):
        return types.SimpleNamespace(guild_id=guild_id, message_id=message_id, channel_id=1, user_id=2,
                                     member=None)

    def react(self, guild_id, message_id):
        return asyncio.create_task(main.handle_raw_reaction(self.payload(guild_id, message_id), "on_raw_reaction_add"))

    async def test_a_rate_limited_server_leaves_connections_for_the_others(self):
        slow = [self.react(self.SLOW_GUILD, message_id) for message_id in range(10, 16)]
        await asyncio.sleep(0.01)

        await asyncio.wait_for(main.handle_raw_reaction(self.payload(self.QUIET_GUILD, 99), "on_raw_reaction_add"), 0.5)

        self.assertIn(99, self.handled)
        self.assertEqual(2, self.peak[self.SLOW_GUILD])
        self.release.set()
        await asyncio.gather(*slow)

    async def test_every_reaction_of_the_slow_server_is_handled_once_it_frees_up(self):
        slow = [self.react(self.SLOW_GUILD, message_id) for message_id in range(10, 16)]
        await asyncio.sleep(0.01)
        self.release.set()
        await asyncio.gather(*slow)

        self.assertEqual(sorted(range(10, 16)), sorted(self.handled))
        self.assertEqual(0, main.server_reaction_slots.active_keys())
        self.assertEqual(6, self.pool.returned)

    async def test_waiting_past_the_share_is_an_ordinary_error_for_that_server(self):
        """Only that server is held up, so it must not page anyone about the database."""
        self.patch(main, "connection_wait_timeout_seconds", 0.02)
        slow = [self.react(self.SLOW_GUILD, message_id) for message_id in (10, 11)]
        await asyncio.sleep(0.01)

        await main.handle_raw_reaction(self.payload(self.SLOW_GUILD, 12), "on_raw_reaction_add")

        self.assertNotIn(12, self.handled)
        self.assertTrue(any("behind this server's other reactions" in entry for entry in self.logged))
        self.assertNotIn(log_type.CRITICAL, self.levels)
        self.assertFalse(any(entry.startswith("Error in on_raw_reaction_add") for entry in self.logged))
        self.release.set()
        await asyncio.gather(*slow)

    async def test_a_reaction_dropped_waiting_for_a_connection_is_paged_once_and_not_logged_blank(self):
        """The page covers a reaction that gave up waiting, so no error line is logged for it."""
        self.patch(main, "connection_wait_timeout_seconds", 0.02)
        self.patch(main, "connection_slots", asyncio.Semaphore(0))

        await main.handle_raw_reaction(self.payload(self.QUIET_GUILD, 99), "on_raw_reaction_add")

        self.assertNotIn(99, self.handled)
        self.assertEqual(1, len(self.logged))
        self.assertTrue(self.logged[0].startswith("1 wait for a database connection gave up"))
        self.assertEqual([log_type.CRITICAL], self.levels)

    async def test_an_error_with_no_text_is_logged_by_its_type(self):
        async def fail(*_args):
            raise ValueError()

        self.patch(main.events, "on_raw_reaction", fail)
        await main.handle_raw_reaction(self.payload(self.QUIET_GUILD, 99), "on_raw_reaction_add")

        self.assertIn("Error in on_raw_reaction_add: ValueError", self.logged)

    def test_the_share_leaves_room_for_other_servers(self):
        self.assertLess(main.reaction_connections_per_server, main.database_pool_size)

    async def test_a_server_waiting_on_discord_holds_no_connection(self):
        """Without the share, more of one server's reactions wait on Discord than there are connections."""
        self.patch(main, "server_reaction_slots", main.concurrency.KeyedSlots(100))
        slow = [self.react(self.SLOW_GUILD, message_id) for message_id in range(10, 16)]
        await asyncio.sleep(0.01)

        self.assertEqual(6, self.in_flight[self.SLOW_GUILD])
        self.assertEqual(self.pool.handed_out, self.pool.returned)
        await asyncio.wait_for(main.handle_raw_reaction(self.payload(self.QUIET_GUILD, 99), "on_raw_reaction_add"), 0.5)
        self.assertIn(99, self.handled)
        self.release.set()
        await asyncio.gather(*slow)


class CommandTestCase(MainTestCase):
    """A loaded bot with this server set up and a pool whose writes are recorded rather than run."""

    def setUp(self):
        super().setUp()
        self.set_server_classes([GUILD_ID, 201])
        self.pool = FakePool()
        self.patch(main, "connection_pool", self.pool)
        self.patch(main, "bot_loaded", True)
        self.writes = []

        def record_write(guild_id, parameter, value, _connection):
            self.writes.append((guild_id, parameter, value))

        self.patch(main.server_config_repo, "update_server_config_param", record_write)

    @property
    def server(self):
        return main.server_classes[GUILD_ID]


class UpdateSettingTests(CommandTestCase):
    async def test_stores_and_confirms_a_change(self):
        self.server.ignore_bot_messages = False
        interaction = FakeInteraction()
        changed = await main.update_setting(interaction, "ignore_bot_messages", True, "Ignore messages from bots")

        self.assertTrue(changed)
        self.assertEqual([(GUILD_ID, "ignore_bot_messages", True)], self.writes)
        self.assertTrue(self.server.ignore_bot_messages)
        self.assertEqual(["✅ Ignore messages from bots: **On**"], interaction.response.messages)

    async def test_confirms_a_change_where_the_channel_can_see_it(self):
        """A settings change affects everybody, so it is announced rather than whispered."""
        self.server.ignore_bot_messages = False
        interaction = FakeInteraction()
        await main.update_setting(interaction, "ignore_bot_messages", True, "Ignore messages from bots")

        self.assertEqual([False], interaction.response.ephemeral)

    async def test_says_so_rather_than_writing_a_value_that_is_already_set(self):
        self.server.ignore_bot_messages = True
        interaction = FakeInteraction()
        changed = await main.update_setting(interaction, "ignore_bot_messages", True, "Ignore messages from bots")

        self.assertFalse(changed)
        self.assertEqual([], self.writes)
        self.assertIn("already **On**", interaction.response.messages[0])
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_adds_the_note_to_the_confirmation(self):
        self.server.hide_hof_post_below_threshold = False
        interaction = FakeInteraction()
        await main.hide_hall_of_fame_posts_when_they_are_below_threshold.callback(interaction, True)

        self.assertIn("back above it", interaction.response.messages[0])

    async def test_answers_a_server_that_is_not_set_up(self):
        self.patch(main, "server_classes", {})
        interaction = FakeInteraction()
        changed = await main.update_setting(interaction, "ignore_bot_messages", True, "Ignore messages from bots")

        self.assertFalse(changed)
        self.assertEqual([messages.ERROR_SERVER_NOT_SETUP], interaction.response.messages)
        self.assertIn(command_refs.SET_HALL_OF_FAME_CHANNEL, messages.ERROR_SERVER_NOT_SETUP)
        self.assertIn(command_refs.TROUBLESHOOT, messages.ERROR_SERVER_NOT_SETUP)

    async def test_sends_no_files_unless_given_some(self):
        """Every setting but /calculation_method answers exactly as before the picture was added"""
        self.server.ignore_bot_messages = False
        interaction = FakeInteraction()
        await main.update_setting(interaction, "ignore_bot_messages", True, "Ignore messages from bots")

        self.assertEqual([[]], interaction.response.files)


class CountingMethodsPictureTests(CommandTestCase):
    """
    /calculation_method answers with the picture of the three counting methods: attached when the bot may
    attach files, as an embed of the copy on GitHub when it may only embed links, and not at all otherwise
    """

    TOTAL = discord.app_commands.Choice(name="Total reactions", value="total_reactions")
    MOST = discord.app_commands.Choice(name="Most reactions on an emoji", value="most_reactions_on_emoji")

    async def choose(self, method, attach_files=True, embed_links=True):
        self.server.reaction_count_calculation_method = "most_reactions_on_emoji"
        interaction = FakeInteraction()
        interaction.app_permissions = FakePermissions(attach_files=attach_files, embed_links=embed_links)
        await main.calculation_method.callback(interaction, method)
        for sent in interaction.response.files:
            for file in sent:
                self.addCleanup(file.close)
        return interaction

    async def test_a_change_comes_with_the_picture(self):
        interaction = await self.choose(self.TOTAL)

        self.assertEqual([(GUILD_ID, "reaction_count_calculation_method", "total_reactions")], self.writes)
        [picture] = interaction.response.files[0]
        self.assertEqual("counting-methods.jpg", picture.filename)
        self.assertEqual([False], interaction.response.ephemeral)

    async def test_picking_the_method_already_set_shows_the_picture_too(self):
        """Usually an admin checking what the methods mean, so the picture is the useful part of the answer"""
        interaction = await self.choose(self.MOST)

        self.assertEqual([], self.writes)
        self.assertIn("already", interaction.response.contents[0])
        self.assertEqual(1, len(interaction.response.files[0]))
        self.assertEqual([True], interaction.response.ephemeral)

    def embedded_picture(self, interaction):
        [sent] = interaction.response.messages
        self.assertIsInstance(sent, discord.Embed)
        return sent.image.url

    async def test_without_attach_files_the_picture_is_embedded_from_github(self):
        """Discord would refuse an attachment, after the setting is already saved"""
        interaction = await self.choose(self.TOTAL, attach_files=False)

        self.assertEqual([(GUILD_ID, "reaction_count_calculation_method", "total_reactions")], self.writes)
        self.assertEqual([[]], interaction.response.files)
        self.assertEqual(messages.COUNTING_METHODS_PICTURE_URL, self.embedded_picture(interaction))
        self.assertIn("Total reactions across all emojis", interaction.response.contents[0])

    async def test_the_embedded_picture_is_the_raw_file_on_main(self):
        """The page around a file on GitHub is HTML, which Discord cannot show as an image"""
        self.assertTrue(messages.COUNTING_METHODS_PICTURE_URL.startswith("https://raw.githubusercontent.com/"))
        self.assertIn("/main/Assets/reaction_calculation_methods_wide.jpg", messages.COUNTING_METHODS_PICTURE_URL)

    async def test_without_attach_files_or_embed_links_the_answer_goes_without_it(self):
        interaction = await self.choose(self.TOTAL, attach_files=False, embed_links=False)

        self.assertEqual([[]], interaction.response.files)
        self.assertIn("Total reactions across all emojis", interaction.response.messages[0])

    async def test_a_picture_missing_from_the_checkout_is_embedded_instead(self):
        self.patch(main, "counting_methods_picture_path", "does-not-exist.jpg")
        interaction = await self.choose(self.TOTAL)

        self.assertEqual([[]], interaction.response.files)
        self.assertEqual(messages.COUNTING_METHODS_PICTURE_URL, self.embedded_picture(interaction))

    def test_the_picture_is_found_from_the_folder_the_bot_runs_in(self):
        """The bot runs with src/ as its working directory, and the picture lives in Assets beside it"""
        self.assertTrue(main.os.path.isfile(main.counting_methods_picture_path))


class RefusalsAreEphemeralTests(CommandTestCase):
    async def test_a_member_without_manage_server_is_told_privately(self):
        interaction = FakeInteraction(manage_guild=False)
        await main.include_author_own_reaction_in_threshold.callback(interaction, True)

        self.assertEqual([messages.NOT_AUTHORIZED], interaction.response.messages)
        self.assertEqual([True], interaction.response.ephemeral)
        self.assertEqual([], self.writes)

    async def test_the_leaderboard_cooldown_is_told_privately(self):
        self.patch(main, "daily_command_cooldowns", {77: ["leaderboard"]})
        interaction = FakeInteraction()
        await main.leaderboard.callback(interaction)

        self.assertEqual([messages.COMMAND_ON_COOLDOWN], interaction.response.messages)
        self.assertEqual([True], interaction.response.ephemeral)


class PostDueDateCommandTests(CommandTestCase):
    async def test_stores_a_due_date_within_the_bounds(self):
        interaction = FakeInteraction()
        await main.set_post_due_date.callback(interaction, 14)

        self.assertEqual([(GUILD_ID, "post_due_date", 14)], self.writes)
        self.assertIn("14 days", interaction.response.messages[0])

    async def test_refuses_a_due_date_of_zero(self):
        """Zero days would stop every message from ever reaching the board."""
        interaction = FakeInteraction()
        await main.set_post_due_date.callback(interaction, 0)

        self.assertEqual([], self.writes)
        self.assertIn("between", interaction.response.messages[0])

    async def test_refuses_a_negative_due_date(self):
        interaction = FakeInteraction()
        await main.set_post_due_date.callback(interaction, -3)

        self.assertEqual([], self.writes)

    async def test_the_command_picker_enforces_the_bounds(self):
        option = main.set_post_due_date.get_parameter("post_due_date")

        self.assertEqual(main.validation.POST_DUE_DATE_MIN, option.min_value)
        self.assertEqual(main.validation.POST_DUE_DATE_MAX, option.max_value)


class WhitelistCommandTests(CommandTestCase):
    def setUp(self):
        super().setUp()
        self.server.custom_emoji_check_logic = True
        self.stored_whitelist = []
        self.patch(main.server_config_repo, "get_parameter_value",
                   lambda _connection, _guild_id, _parameter: list(self.stored_whitelist))

    async def test_adds_a_valid_emoji(self):
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "❤️")

        self.assertEqual([(GUILD_ID, "whitelisted_emojis", ["❤️"])], self.writes)
        self.assertEqual(["❤️"], self.server.whitelisted_emojis)
        self.assertIn("1 in total", interaction.response.messages[0])

    async def test_refuses_a_standard_shortcode(self):
        """A reaction is matched on the emoji itself, so :fire: stored as text would never match."""
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, ":fire:")

        self.assertEqual([], self.writes)
        self.assertIn("`:fire:`", interaction.response.messages[0])
        self.assertIn("emoji picker", interaction.response.messages[0])

    async def test_adds_several_emojis_typed_together_one_by_one(self):
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "⭐ 🔥 💀")

        self.assertEqual([(GUILD_ID, "whitelisted_emojis", ["⭐", "🔥", "💀"])], self.writes)
        self.assertIn("⭐ 🔥 💀", interaction.response.messages[0])
        self.assertIn("3 in total", interaction.response.messages[0])
        self.assertEqual([False], interaction.response.ephemeral)

    async def test_adds_emojis_typed_without_spaces_one_by_one(self):
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "🔥😂")

        self.assertEqual([(GUILD_ID, "whitelisted_emojis", ["🔥", "😂"])], self.writes)

    async def test_refuses_text_that_is_not_an_emoji(self):
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "fire")

        self.assertEqual([], self.writes)
        self.assertIn("`fire`", interaction.response.messages[0])
        self.assertIn("emoji picker", interaction.response.messages[0])
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_refuses_an_unknown_shortcode(self):
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, ":not_a_real_emoji:")

        self.assertEqual([], self.writes)
        self.assertIn("`:not_a_real_emoji:`", interaction.response.messages[0])
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_points_to_the_emoji_picker_for_a_custom_emoji_of_another_server(self):
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, ":pepe:")

        self.assertEqual([], self.writes)
        self.assertIn("emoji picker", interaction.response.messages[0])

    async def test_finds_a_custom_emoji_of_this_server_typed_by_name(self):
        class Emoji:
            name = "pepe"

            def __str__(self):
                return "<:pepe:123456789012345678>"

        interaction = FakeInteraction()
        interaction.guild.emojis = [Emoji()]
        await main.whitelist_emoji.callback(interaction, ":pepe:")

        self.assertEqual([(GUILD_ID, "whitelisted_emojis", ["<:pepe:123456789012345678>"])], self.writes)

    async def test_adds_what_it_can_and_says_what_it_left_out(self):
        self.stored_whitelist = ["⭐"]
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "⭐ 🔥 @everyone")

        self.assertEqual([(GUILD_ID, "whitelisted_emojis", ["⭐", "🔥"])], self.writes)
        reply = interaction.response.messages[0]
        self.assertIn("🔥 added", reply)
        self.assertIn("Already in the whitelist: ⭐", reply)
        # Quoted, so the typed text cannot mention anyone
        self.assertIn("`@everyone`", reply)

    async def test_keeps_the_reply_within_discords_message_limit(self):
        """The emojis are stored before the reply, so a reply Discord refuses would look like a failure."""
        # The longest tags Discord makes: a 32 character name and a 21 digit ID
        tags = [f"<a:{'x' * 30}{index:02d}:{10**20 + index}>" for index in range(60)]
        typed = " ".join(tags) + " " + " ".join(f":unknown_{'y' * 20}_{index}:" for index in range(10))
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, typed)

        self.assertEqual(60, len(self.writes[0][2]))
        self.assertLessEqual(len(interaction.response.messages[0]), 2000)
        self.assertIn("and 50 more", interaction.response.messages[0])

    async def test_adds_up_to_the_limit_and_names_the_rest(self):
        self.patch(main.validation, "WHITELIST_MAX_SIZE", 2)
        self.stored_whitelist = ["⭐"]
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "🔥 😂")

        self.assertEqual([(GUILD_ID, "whitelisted_emojis", ["⭐", "🔥"])], self.writes)
        self.assertIn("full at 2 emojis: 😂", interaction.response.messages[0])

    async def test_refuses_empty_input(self):
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "   ")

        self.assertEqual([], self.writes)
        self.assertIn("No emoji was given", interaction.response.messages[0])
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_says_so_when_the_emoji_is_already_listed(self):
        self.stored_whitelist = ["🔥"]
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "🔥")

        self.assertEqual([], self.writes)
        self.assertIn("already", interaction.response.messages[0])

    async def test_refuses_to_grow_past_the_limit(self):
        self.patch(main.validation, "WHITELIST_MAX_SIZE", 2)
        self.stored_whitelist = ["🔥", "😂"]
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "👍")

        self.assertEqual([], self.writes)
        self.assertIn("full", interaction.response.messages[0])
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_names_every_emoji_left_out_when_the_whitelist_is_already_full(self):
        self.patch(main.validation, "WHITELIST_MAX_SIZE", 2)
        self.stored_whitelist = ["🔥", "😂"]
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "👍 ⭐ 🔥")

        self.assertEqual([], self.writes)
        reply = interaction.response.messages[0]
        self.assertIn("full at 2 emojis: 👍 ⭐", reply)
        self.assertIn("🔥 is already in the whitelist", reply)

    async def test_points_to_the_setting_when_the_whitelist_is_off(self):
        self.server.custom_emoji_check_logic = False
        interaction = FakeInteraction()
        await main.whitelist_emoji.callback(interaction, "🔥")

        self.assertEqual([messages.CUSTOM_EMOJI_CHECK_DISABLED], interaction.response.messages)
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_removes_a_renamed_custom_emoji(self):
        self.stored_whitelist = ["<:old:123456789012345678>", "🔥"]
        interaction = FakeInteraction()
        await main.unwhitelist_emoji.callback(interaction, "<:new:123456789012345678>")

        self.assertEqual([(GUILD_ID, "whitelisted_emojis", ["🔥"])], self.writes)
        self.assertIn("1 left", interaction.response.messages[0])

    async def test_removes_an_entry_that_is_not_an_emoji_by_typing_it_the_same_way(self):
        self.stored_whitelist = [":star: :fire: :skull:", "🔥"]
        interaction = FakeInteraction()
        await main.unwhitelist_emoji.callback(interaction, ":star: :fire: :skull:")

        self.assertEqual([(GUILD_ID, "whitelisted_emojis", ["🔥"])], self.writes)

    async def test_says_every_emoji_counts_once_the_last_one_is_removed(self):
        """An empty whitelist filters nothing out, which is easy to not expect."""
        self.stored_whitelist = ["🔥"]
        interaction = FakeInteraction()
        await main.unwhitelist_emoji.callback(interaction, "🔥")

        self.assertIn("every emoji counts", interaction.response.messages[0])

    async def test_says_so_when_removing_an_emoji_that_is_not_listed(self):
        self.stored_whitelist = ["🔥"]
        interaction = FakeInteraction()
        await main.unwhitelist_emoji.callback(interaction, "😂")

        self.assertEqual([], self.writes)
        self.assertIn("not in the whitelist", interaction.response.messages[0])
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_clearing_an_empty_whitelist_writes_nothing(self):
        self.server.whitelisted_emojis = []
        interaction = FakeInteraction()
        await main.clear_whitelist.callback(interaction)

        self.assertEqual([], self.writes)
        self.assertEqual([messages.WHITELIST_ALREADY_EMPTY], interaction.response.messages)

    async def test_turning_the_whitelist_on_warns_when_it_is_empty(self):
        self.server.custom_emoji_check_logic = False
        self.server.whitelisted_emojis = []
        interaction = FakeInteraction()
        option = types.SimpleNamespace(name="Only whitelisted emojis", value="whitelisted_emojis")
        await main.custom_emoji_check_logic.callback(interaction, option)

        self.assertEqual([(GUILD_ID, "custom_emoji_check_logic", True)], self.writes)
        self.assertIn("every emoji counts", interaction.response.messages[0])


class SetHallOfFameChannelCommandTests(CommandTestCase):
    def channel(self, channel_id=300, send_fails=False, **permissions):
        granted = FakePermissions(**permissions)
        channel = types.SimpleNamespace(id=channel_id, mention=f"<#{channel_id}>",
                                        permissions_for=lambda _member: granted, sent=[])

        async def send(content=None, **_kwargs):
            if send_fails:
                raise discord.HTTPException(types.SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
            channel.sent.append(content)

        channel.send = send
        return channel

    async def test_names_every_permission_the_bot_is_missing(self):
        interaction = FakeInteraction()
        await main.set_hall_of_fame_channel.callback(
            interaction, self.channel(send_messages=False, embed_links=False))

        self.assertIn("Send Messages, Embed Links", interaction.response.messages[0])
        self.assertEqual([True], interaction.response.ephemeral)
        self.assertEqual([], self.writes)

    async def test_requires_embed_links(self):
        """Posts are embeds, and Discord drops an embed without it rather than failing."""
        interaction = FakeInteraction()
        await main.set_hall_of_fame_channel.callback(interaction, self.channel(embed_links=False))

        self.assertIn("Embed Links", interaction.response.messages[0])

    async def test_says_so_when_the_channel_is_already_the_board(self):
        self.server.hall_of_fame_channel_id = 300
        interaction = FakeInteraction()
        await main.set_hall_of_fame_channel.callback(interaction, self.channel(300))

        self.assertEqual([], self.writes)
        self.assertIn("already", interaction.response.messages[0])

    async def test_moves_the_board_and_confirms(self):
        self.patch(main.server_config_repo, "check_if_guild_exists", lambda _connection, _guild_id: True)
        interaction = FakeInteraction()
        await main.set_hall_of_fame_channel.callback(interaction, self.channel(300))

        self.assertTrue(interaction.response.deferred)
        self.assertEqual([(GUILD_ID, "hall_of_fame_channel_id", 300)], self.writes)
        self.assertEqual([messages.HOF_CHANNEL_SET.format(channel="<#300>")], interaction.followup.messages)
        self.assertEqual(300, self.server.hall_of_fame_channel_id)

    async def test_announces_the_move_in_the_new_channel(self):
        self.patch(main.server_config_repo, "check_if_guild_exists", lambda _connection, _guild_id: True)
        self.server.reaction_threshold = 5
        interaction = FakeInteraction()
        channel = self.channel(300)
        await main.set_hall_of_fame_channel.callback(interaction, channel)

        self.assertEqual(1, len(channel.sent))
        self.assertIn(interaction.user.mention, channel.sent[0])
        self.assertIn("**5**", channel.sent[0])
        self.assertIn(messages.WHY_HINT, channel.sent[0])
        # Both ways to change the threshold: its own command and the /config form
        self.assertIn(command_refs.SET_REACTION_THRESHOLD, channel.sent[0])
        self.assertIn(command_refs.CONFIG, channel.sent[0])

    async def test_still_confirms_the_move_when_the_announcement_cannot_be_posted(self):
        """The board has moved by then, so failing the command would tell the member the opposite."""
        self.patch(main.server_config_repo, "check_if_guild_exists", lambda _connection, _guild_id: True)
        interaction = FakeInteraction()
        await main.set_hall_of_fame_channel.callback(interaction, self.channel(300, send_fails=True))

        self.assertEqual(300, self.server.hall_of_fame_channel_id)
        self.assertEqual([messages.HOF_CHANNEL_SET_ANNOUNCEMENT_FAILED.format(channel="<#300>")],
                         interaction.followup.messages)

    async def test_first_setup_does_not_announce_twice(self):
        """Setting a server up posts its own welcome message in the channel."""
        self.patch(main, "server_classes", {201: build_server(guild_id=201)})

        async def join(*_args, **_kwargs):
            return build_server(guild_id=GUILD_ID)

        self.patch(main.events, "guild_join", join)
        interaction = FakeInteraction()
        channel = self.channel(300)
        await main.set_hall_of_fame_channel.callback(interaction, channel)

        self.assertEqual([], channel.sent)
        self.assertEqual([messages.HOF_CHANNEL_SET.format(channel="<#300>")], interaction.followup.messages)

    async def test_keeps_the_old_channel_cached_when_the_new_one_could_not_be_stored(self):
        """Otherwise reactions post to a channel the saved configuration does not know about."""
        self.patch(main.server_config_repo, "check_if_guild_exists", lambda _connection, _guild_id: True)
        self.server.hall_of_fame_channel_id = 100

        def fail_to_write(*_args):
            raise RuntimeError("database went away")

        self.patch(main.server_config_repo, "update_server_config_param", fail_to_write)
        with self.assertRaises(RuntimeError):
            await main.set_hall_of_fame_channel.callback(FakeInteraction(), self.channel(300))

        self.assertEqual(100, self.server.hall_of_fame_channel_id)

    async def test_answers_when_setting_the_server_up_fails(self):
        """This used to return without a word, leaving the command to time out."""
        self.patch(main, "server_classes", {201: build_server(guild_id=201)})

        async def fail_to_join(*_args, **_kwargs):
            return None

        self.patch(main.events, "guild_join", fail_to_join)
        interaction = FakeInteraction()
        await main.set_hall_of_fame_channel.callback(interaction, self.channel(300))

        self.assertIn("Could not set up", interaction.followup.messages[0])
        self.assertEqual([], self.writes)


class ClosedBoardTests(CommandTestCase):
    """The public cards stay out of a Hall of Fame channel that is closed to chat."""

    def setUp(self):
        super().setUp()
        self.server.hall_of_fame_channel_id = 100
        self.server.allow_messages_in_hof_channel = False
        # The leaderboard goes on a daily cooldown once it is shown, which would leak into later tests
        self.patch(main, "daily_command_cooldowns", {})
        self.shown = []

        async def record(*_args, **_kwargs):
            self.shown.append(True)

        self.patch(main.commands, "server_leaderboard", record)

    def interaction(self, channel_id=100):
        interaction = FakeInteraction()
        interaction.channel_id = channel_id
        return interaction

    async def test_turns_the_public_commands_away_privately(self):
        for command, args in ((main.user_server_profile, (None,)), (main.leaderboard, ()),
                              (main.hof_wrapped_command, ()), (main.server_hof_wrapped_command, ()),
                              (main.get_help, ()), (main.invite, ()), (main.vote, ())):
            with self.subTest(command=command.name):
                interaction = self.interaction()
                await command.callback(interaction, *args)

                self.assertEqual([messages.COMMAND_NOT_IN_CLOSED_BOARD.format(channel="<#100>")],
                                 interaction.response.messages)
                self.assertEqual([True], interaction.response.ephemeral)
        self.assertEqual(0, self.pool.handed_out)

    async def test_works_in_any_other_channel(self):
        await main.leaderboard.callback(self.interaction(channel_id=555))

        self.assertEqual([True], self.shown)

    async def test_works_in_a_board_open_to_chat(self):
        self.server.allow_messages_in_hof_channel = True
        await main.leaderboard.callback(self.interaction())

        self.assertEqual([True], self.shown)


class LeaderboardFailureTests(CommandTestCase):
    async def test_tells_the_member_when_the_leaderboard_fails(self):
        async def fail(interaction, *_args):
            await interaction.response.defer()
            raise RuntimeError("database went away")

        self.patch(main.commands, "server_leaderboard", fail)
        interaction = FakeInteraction()
        await main.leaderboard.callback(interaction)

        self.assertEqual([messages.COMMAND_FAILED], interaction.followup.messages)


class UserProfileCommandTests(CommandTestCase):
    async def test_a_bot_has_no_profile_to_look_up(self):
        interaction = FakeInteraction()
        await main.user_server_profile.callback(interaction, FakeUser(user_id=9, bot=True))

        self.assertEqual([messages.PROFILE_BOT_USER], interaction.response.messages)
        self.assertEqual(0, self.pool.handed_out)


class CommandErrorHandlerTests(MainTestCase):
    def invoke_error(self, message="boom"):
        command = types.SimpleNamespace(name="leaderboard", qualified_name="leaderboard")
        return discord.app_commands.CommandInvokeError(command, RuntimeError(message))

    async def test_answers_a_command_that_raised(self):
        interaction = FakeInteraction()
        await main.on_app_command_error(interaction, self.invoke_error())

        self.assertEqual([messages.COMMAND_FAILED], interaction.response.messages)
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_records_what_went_wrong(self):
        interaction = FakeInteraction()
        await main.on_app_command_error(interaction, self.invoke_error("the query failed"))

        self.assertTrue(any("the query failed" in entry for entry in self.logged))

    async def test_answers_with_a_followup_once_the_command_was_deferred(self):
        interaction = FakeInteraction()
        await interaction.response.defer()
        await main.on_app_command_error(interaction, self.invoke_error())

        self.assertEqual([messages.COMMAND_FAILED], interaction.followup.messages)

    async def test_explains_a_command_used_outside_a_server(self):
        interaction = FakeInteraction()
        await main.on_app_command_error(interaction, discord.app_commands.NoPrivateMessage())

        self.assertEqual([messages.GUILD_ONLY], interaction.response.messages)


class BlankErrorLineTests(MainTestCase):
    """An error with no text, such as a timeout, is logged by its type."""

    @staticmethod
    async def time_out(*_args, **_kwargs):
        raise asyncio.TimeoutError()

    def test_describes_an_error_by_its_text(self):
        self.assertEqual("the query failed", utils.describe_error(RuntimeError("the query failed")))

    def test_describes_an_error_without_text_by_its_type(self):
        self.assertEqual("TimeoutError", utils.describe_error(asyncio.TimeoutError()))

    async def test_on_message(self):
        self.set_server_classes([GUILD_ID])
        self.patch(main, "bot", types.SimpleNamespace(user=FakeUser(user_id=1)))
        self.patch(main.events, "on_message", self.time_out)
        message = types.SimpleNamespace(author=FakeUser(user_id=77), guild=FakeGuild(), content="hello",
                                        mentions=[], reference=None, type=None)

        await main.on_message(message)

        self.assertEqual(["Error in on_message: TimeoutError"], self.logged)

    async def test_on_raw_message_edit(self):
        self.set_server_classes([GUILD_ID])
        self.patch(main.events, "on_raw_message_edit", self.time_out)

        await main.on_raw_message_edit(types.SimpleNamespace(guild_id=GUILD_ID))

        self.assertEqual(["Error in on_raw_message_edit: TimeoutError"], self.logged)

    async def test_a_reaction_event(self):
        self.patch(utils, "validate_message", self.time_out)

        await main.events.on_raw_reaction(types.SimpleNamespace(guild_id=GUILD_ID), None, None, None)

        self.assertEqual(["Error in reaction event: TimeoutError"], self.logged)

    async def test_a_command(self):
        command = types.SimpleNamespace(name="leaderboard", qualified_name="leaderboard")
        error = discord.app_commands.CommandInvokeError(command, asyncio.TimeoutError())

        interaction = FakeInteraction()
        await main.on_app_command_error(interaction, error)

        self.assertEqual([f"Error in /{interaction.command.name}: TimeoutError"], self.logged)

    def test_no_error_line_logs_the_bare_exception(self):
        """Every "Error" log line in src passes its exception through describe_error."""
        import ast
        import pathlib

        for path in sorted((pathlib.Path(__file__).parent.parent / "src").rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "logging"
                        and len(node.args) > 1 and isinstance(node.args[1], ast.JoinedStr)):
                    continue
                text = node.args[1]
                first = text.values[0] if text.values else None
                if not (isinstance(first, ast.Constant) and str(first.value).startswith("Error")):
                    continue
                for part in text.values:
                    if isinstance(part, ast.FormattedValue) and isinstance(part.value, ast.Name):
                        with self.subTest(file=path.name, line=node.lineno):
                            self.assertNotIn(part.value.id, ("e", "error", "original", "exception"))


class CommandContextTests(unittest.TestCase):
    # The commands that need no server set up, or answer without one
    USER_INSTALLABLE = {"help", "feedback", "vote", "invite", "user_profile", "my_data"}

    def test_commands_are_only_offered_in_servers_by_default(self):
        """Most commands read the server they were used in, so in a DM they could only fail."""
        contexts = main.tree.allowed_contexts

        self.assertTrue(contexts.guild)
        self.assertFalse(contexts.dm_channel)
        self.assertFalse(contexts.private_channel)

    def test_commands_are_only_installed_to_servers_by_default(self):
        """Left unset, Discord would offer every setting to user installs once they are on in the portal."""
        installs = main.tree.allowed_installs

        self.assertTrue(installs.guild)
        self.assertFalse(installs.user)
        self.assertEqual([discord.app_commands.AppInstallationType.GUILD], installs.to_array())

    def test_only_the_commands_that_work_anywhere_are_user_installable(self):
        user_installable = set()
        for command in main.tree.get_commands():
            payload = command.to_dict(main.tree)
            if discord.app_commands.AppInstallationType.USER in (payload.get("integration_types") or []):
                user_installable.add(command.name)
                with self.subTest(command=command.name):
                    self.assertIn(discord.app_commands.AppCommandContext.DM_CHANNEL, payload["contexts"])
            else:
                with self.subTest(command=command.name):
                    self.assertEqual([discord.app_commands.AppInstallationType.GUILD],
                                     payload["integration_types"])
                    self.assertEqual([discord.app_commands.AppCommandContext.GUILD], payload["contexts"])

        self.assertEqual(self.USER_INSTALLABLE, user_installable)


class CommandPermissionTests(unittest.TestCase):
    # The commands that need Manage Server, which Discord hides from members without it
    MANAGE_SERVER_ONLY = {"set_reaction_threshold", "include_authors_reaction", "allow_messages_in_hof_channel",
                          "require_image_or_video", "custom_emoji_check_logic", "whitelist_emoji", "unwhitelist_emoji",
                          "clear_whitelist", "troubleshoot", "set_post_due_date", "ignore_bot_messages",
                          "calculation_method", "hide_hof_post_below_threshold", "count_in_global_profiles",
                          "set_hall_of_fame_channel"}
    # What a command calls to turn away a member without Manage Server
    PERMISSION_CHECKS = ("check_if_user_has_manage_server_permission", "get_whitelist_server_class", "run_setup_check")

    def test_only_the_settings_commands_are_hidden_from_members(self):
        """Everything members can use stays in their command picker, the message command included."""
        hidden = set()
        for command in main.tree.get_commands():
            permissions = command.to_dict(main.tree).get("default_member_permissions")
            if permissions is not None:
                hidden.add(command.name)
                with self.subTest(command=command.name):
                    self.assertEqual(discord.Permissions(manage_guild=True).value, permissions)

        self.assertEqual(self.MANAGE_SERVER_ONLY, hidden)

    def test_every_command_that_refuses_members_is_hidden_from_them(self):
        """A new settings command without manage_server_only would be offered to members only to refuse them."""
        import inspect

        for command in main.tree.get_commands(type=discord.AppCommandType.chat_input):
            source = inspect.getsource(command.callback)
            if any(check in source for check in self.PERMISSION_CHECKS):
                with self.subTest(command=command.name):
                    self.assertIn(command.name, self.MANAGE_SERVER_ONLY)


def outside_a_server(interaction, guild_id=None):
    """A user install answers in a DM (no guild) or in a server the bot is not in."""
    interaction.guild_id = guild_id
    interaction.guild = None
    interaction.guild_install = False
    return interaction


class UserInstallLinkCommandTests(MainTestCase):
    """The commands that need no server answer in a DM without reaching for one."""

    async def test_help_vote_and_invite_answer_in_a_dm(self):
        for command in (main.get_help, main.vote, main.invite):
            with self.subTest(command=command.name):
                interaction = outside_a_server(FakeInteraction())
                await command.callback(interaction)

                self.assertEqual(1, len(interaction.response.messages))
                self.assertIn("a DM or a server without the bot", self.logged[-1])



# The topic a member picks on /feedback
BUG_REPORT = discord.app_commands.Choice(name="Bug report", value="bug")


class FeedbackCooldownTests(MainTestCase):
    """/feedback is open to anyone with the bot on their account, so it is capped per member and day."""

    def setUp(self):
        super().setUp()
        self.patch(main, "daily_command_cooldowns", {})
        self.forms = []
        self.refusals = []
        self.topics = []

        async def open_form(interaction, _bot, topic=None, on_sent=None, refusal=None, on_unsent=None):
            self.forms.append(on_sent)
            self.refusals.append(refusal)
            self.topics.append(topic)

        self.patch(utils, "create_feedback_form", open_form)

    async def send(self, interaction):
        """Open the form and submit it, as a member who fills it in would"""
        opened = len(self.forms)
        await main.send_feedback.callback(interaction, BUG_REPORT)
        if len(self.forms) > opened:
            self.forms[-1](interaction.user.id)

    async def test_the_topic_picked_decides_the_form(self):
        await main.send_feedback.callback(FakeInteraction(), discord.app_commands.Choice(name="Question",
                                                                                        value="question"))

        self.assertEqual(["question"], self.topics)

    def test_offers_every_topic_the_forms_know(self):
        offered = {choice.value for choice in main.send_feedback.get_parameter("topic").choices}

        self.assertEqual(set(messages.FEEDBACK_TOPICS), offered)
        self.assertTrue(main.send_feedback.get_parameter("topic").required)

    async def test_refuses_once_the_daily_limit_is_reached(self):
        for _ in range(main.feedback_daily_limit):
            await self.send(FakeInteraction())

        refused = FakeInteraction()
        await self.send(refused)

        self.assertEqual(main.feedback_daily_limit, len(self.forms))
        self.assertEqual([messages.FEEDBACK_ON_COOLDOWN.format(limit=main.feedback_daily_limit)],
                         refused.response.messages)
        self.assertEqual([True], refused.response.ephemeral)

    async def test_the_limit_follows_the_member_into_dms(self):
        """Keyed by member, so a user install cannot be used to get a fresh limit per server or DM."""
        for guild_id in (GUILD_ID, 999, None):
            await self.send(outside_a_server(FakeInteraction(), guild_id=guild_id))

        refused = outside_a_server(FakeInteraction())
        await self.send(refused)

        self.assertEqual([messages.FEEDBACK_ON_COOLDOWN.format(limit=main.feedback_daily_limit)],
                         refused.response.messages)

    async def test_a_closed_form_does_not_count(self):
        for _ in range(main.feedback_daily_limit + 2):
            await main.send_feedback.callback(FakeInteraction(), BUG_REPORT)

        self.assertEqual(main.feedback_daily_limit + 2, len(self.forms))
        self.assertEqual(0, main.daily_uses(77, "feedback"))

    async def test_other_members_keep_their_own_limit(self):
        for _ in range(main.feedback_daily_limit):
            await self.send(FakeInteraction())

        other = FakeInteraction()
        other.user = FakeUser(user_id=78)
        await main.send_feedback.callback(other, BUG_REPORT)

        self.assertEqual(main.feedback_daily_limit + 1, len(self.forms))
        self.assertEqual([], other.response.messages)

    async def test_forms_opened_together_are_checked_again_when_sent(self):
        """Every form passes the check when it opens, so the limit is asked again on submit."""
        for _ in range(main.feedback_daily_limit + 1):
            await main.send_feedback.callback(FakeInteraction(), BUG_REPORT)
        for on_sent, refusal in list(zip(self.forms, self.refusals))[:main.feedback_daily_limit]:
            self.assertIsNone(refusal(77))
            on_sent(77)

        self.assertEqual(messages.FEEDBACK_ON_COOLDOWN.format(limit=main.feedback_daily_limit),
                         self.refusals[-1](77))


def feedback_bot(channel, filesize_limit=10 * 1024 * 1024):
    """A bot whose support server holds the feedback channel, and lets the bot upload files that large"""
    guild = types.SimpleNamespace(get_channel=lambda _id: channel, filesize_limit=filesize_limit)
    return types.SimpleNamespace(get_guild=lambda _id: guild)


class FeedbackFormTests(unittest.IsolatedAsyncioTestCase):
    """The form reports the send back only once the feedback reached the developer channel."""

    async def open_form(self, on_sent, refusal=None, topic="other"):
        modals = []
        interaction = types.SimpleNamespace(response=types.SimpleNamespace())

        async def send_modal(modal):
            modals.append(modal)

        interaction.response.send_modal = send_modal
        await utils.create_feedback_form(interaction, self.bot, topic=topic, on_sent=on_sent, refusal=refusal)
        return modals[0]

    def setUp(self):
        self.posted = []
        self.files = []

        async def post(embed=None, files=()):
            self.posted.append(embed)
            self.files.append(list(files))

        channel = types.SimpleNamespace(send=post)
        self.bot = feedback_bot(channel)

    def submitter(self, guild_id=None):
        async def nothing(*_args, **_kwargs):
            return None

        return types.SimpleNamespace(
            user=types.SimpleNamespace(id=77, name="Member", avatar=None, mention="<@77>"),
            guild_id=guild_id,
            response=types.SimpleNamespace(send_message=nothing),
            delete_original_response=nothing)

    async def test_the_use_is_counted_before_the_send_so_forms_sent_together_cannot_both_pass(self):
        order = []

        async def post(embed=None, files=()):
            order.append("sent")

        channel = types.SimpleNamespace(send=post)
        self.bot = feedback_bot(channel)
        modal = await self.open_form(lambda _user_id: order.append("counted"))
        modal.fb_title._value = "Title"
        modal.message._value = "Body"

        async def no_wait(_seconds):
            return None

        with mock.patch.object(utils.asyncio, "sleep", no_wait):
            await modal.on_submit(self.submitter())

        self.assertEqual(["counted", "sent"], order)

    async def test_a_form_that_could_not_be_sent_does_not_count(self):
        async def broken(embed=None, files=()):
            raise RuntimeError("Discord went away")

        channel = types.SimpleNamespace(send=broken)
        self.bot = feedback_bot(channel)
        counted, taken_back = [], []
        modals = []
        interaction = types.SimpleNamespace(response=types.SimpleNamespace())

        async def send_modal(modal):
            modals.append(modal)

        interaction.response.send_modal = send_modal
        await utils.create_feedback_form(interaction, self.bot, on_sent=counted.append, on_unsent=taken_back.append)
        modal = modals[0]
        modal.fb_title._value = "Title"
        modal.message._value = "Body"

        with self.assertRaises(RuntimeError):
            await modal.on_submit(self.submitter())
        self.assertEqual([77], counted)
        self.assertEqual([77], taken_back)

    async def test_a_sent_form_counts_and_works_from_a_dm(self):
        sent = []
        modal = await self.open_form(sent.append)
        modal.fb_title._value = "Title"
        modal.message._value = "Body"

        async def no_wait(_seconds):
            return None

        with mock.patch.object(utils.asyncio, "sleep", no_wait):
            await modal.on_submit(self.submitter())

        self.assertEqual([77], sent)
        self.assertEqual(1, len(self.posted))
        self.assertIn("user install", [field.value for field in self.posted[0].fields][2])

    async def test_a_form_refused_on_submit_sends_nothing(self):
        sent = []
        modal = await self.open_form(sent.append, refusal=lambda _user_id: "Limit reached")
        modal.fb_title._value = "Title"
        modal.message._value = "Body"
        answers = []
        submitter = self.submitter()

        async def answer(content, ephemeral=False):
            answers.append((content, ephemeral))

        submitter.response.send_message = answer
        await modal.on_submit(submitter)

        self.assertEqual([], self.posted)
        self.assertEqual([], sent)
        self.assertEqual([("Limit reached", True)], answers)

    async def submit(self, topic="bug"):
        """
        Fill in the form for a topic and send it
        :return: The submitter, whose answers hold (content, ephemeral) for each reply
        """
        modal = await self.open_form(None, topic=topic)
        modal.fb_title._value = "Title"
        modal.message._value = "Body"
        submitter = self.submitter()
        submitter.answers = []

        async def answer(content=None, ephemeral=False):
            submitter.answers.append((content, ephemeral))

        submitter.response.send_message = answer
        await modal.on_submit(submitter)
        return submitter

    @staticmethod
    def field(embed, name):
        return {field.name: field.value for field in embed.fields}[name]

    async def test_the_form_asks_for_what_helps_with_the_topic(self):
        modal = await self.open_form(None, topic="bug")

        self.assertEqual("Report a bug", modal.title)
        self.assertEqual("What went wrong?", modal.fb_title_label.text)

    async def test_each_question_is_a_label_around_its_input(self):
        """Discord refuses a text input that carries a label of its own inside a Label."""
        modal = await self.open_form(None, topic="bug")
        components = modal.to_components()

        self.assertEqual([discord.ComponentType.label.value] * 3, [component["type"] for component in components])
        self.assertEqual(["What went wrong?", messages.FEEDBACK_FORMS["bug"][3], messages.FEEDBACK_CONTACT_LABEL],
                         [component["label"] for component in components])
        self.assertTrue(all(component["component"].get("label") is None for component in components))

    async def test_the_form_takes_no_files(self):
        """Anything attached would be reposted into the developer's server by the bot, so nothing can be."""
        modal = await self.open_form(None, topic="bug")

        self.assertNotIn(discord.ComponentType.file_upload.value,
                         [component["component"]["type"] for component in modal.to_components()])

    def test_the_optional_field_fits_discords_limits(self):
        self.assertLessEqual(len(messages.FEEDBACK_CONTACT_LABEL), 45)

    async def send_report(self, may_contact=False):
        """
        Send a bug report
        :return: The submitter, whose answers hold (content, ephemeral) for each reply
        """
        modal = await self.open_form(None, topic="bug")
        modal.fb_title._value = "Title"
        modal.message._value = "Body"
        modal.may_contact._value = may_contact
        submitter = self.submitter()
        submitter.answers = []

        async def answer(content=None, ephemeral=False):
            submitter.answers.append((content, ephemeral))

        submitter.response.send_message = answer
        await modal.on_submit(submitter)
        return submitter

    async def test_feedback_is_sent_as_one_report_and_answered_at_once(self):
        submitter = await self.send_report()

        self.assertEqual([[]], self.files)
        self.assertEqual([(messages.FEEDBACK_SENT, True)], submitter.answers)
        self.assertNotIn("Screenshots", [field.name for field in self.posted[0].fields])

    async def test_the_developer_copy_says_whether_the_member_may_be_contacted(self):
        await self.send_report(may_contact=True)
        await self.send_report()

        self.assertEqual(["Yes", "No"], [self.field(embed, "May contact") for embed in self.posted])

    async def test_an_unknown_topic_gets_the_plain_form(self):
        modal = await self.open_form(None, topic="not a topic")

        self.assertEqual(messages.FEEDBACK_FORMS["other"][0], modal.title)

    def test_every_topic_has_a_form_within_discords_limits(self):
        """Discord refuses a modal whose title or a label is over 45 characters, or a placeholder over 100."""
        self.assertEqual(set(messages.FEEDBACK_TOPICS), set(messages.FEEDBACK_FORMS))
        for topic, (title, short_label, short_hint, long_label, long_hint) in messages.FEEDBACK_FORMS.items():
            with self.subTest(topic=topic):
                for text in (title, short_label, long_label):
                    self.assertLessEqual(len(text), 45)
                for text in (short_hint, long_hint, messages.FEEDBACK_TOPICS[topic]):
                    self.assertLessEqual(len(text), 100)

    async def test_the_thanks_is_private_and_mentions_nobody(self):
        submitter = await self.submit()

        self.assertEqual([(messages.FEEDBACK_SENT, True)], submitter.answers)
        self.assertNotIn("<@77>", messages.FEEDBACK_SENT)

    async def test_the_developer_copy_names_the_topic_and_the_version(self):
        await self.submit(topic="bug")

        [embed] = self.posted
        self.assertIn(messages.FEEDBACK_TOPICS["bug"], embed.title)
        self.assertIn(version.VERSION, embed.footer.text)
        self.assertEqual("Body", self.field(embed, "Details"))



class FirstLoginTests(MainTestCase):
    """The first on_ready of a boot loads every server and starts the background tasks."""

    def setUp(self):
        super().setUp()

        async def nothing(*_args, **_kwargs):
            return None

        self.started = []
        self.patch(main.events, "bot_login", nothing)
        self.patch(main.events, "post_wrapped", nothing)
        self.patch(main.events, "check_for_new_server_classes", lambda *_args: self.new_servers())
        self.patch(main, "bot", types.SimpleNamespace(user="Hall Of Fame", add_view=lambda _view: None,
                                                      add_dynamic_items=lambda *_items: None,
                                                      guilds=[types.SimpleNamespace(id=GUILD_ID, member_count=40, emojis=[])]))
        self.patch(main, "connection_pool", FakePool())
        self.patch(main, "setup_databases", lambda _connection: None)
        self.patch(main.server_config_repo, "get_server_classes", lambda _connection: {GUILD_ID: build_server()})
        self.patch(main, "bot_loaded", False)
        self.patch(main, "server_classes", {})
        self.patch(main, "daily_task", types.SimpleNamespace(start=lambda: self.started.append("daily")))
        self.running = False
        self.patch(main, "rotate_presence", types.SimpleNamespace(is_running=lambda: self.running,
                                                                  start=lambda: self.started.append("presence")))

    async def new_servers(self):
        return {201: build_server(guild_id=201)}

    async def test_loads_every_server_and_starts_the_tasks(self):
        await main.on_ready()

        self.assertTrue(main.bot_loaded)
        self.assertEqual({GUILD_ID, 201}, set(main.server_classes))
        self.assertEqual(40, main.total_member_count)
        self.assertEqual(["presence", "daily"], self.started)

    async def test_does_not_start_the_presence_rotation_twice(self):
        self.running = True
        await main.on_ready()

        self.assertEqual(["daily"], self.started)


class DailyTaskTests(MainTestCase):
    def setUp(self):
        super().setUp()
        self.ran = []

        async def daily(*_args, **_kwargs):
            self.ran.append("daily")

        async def stats():
            self.ran.append("stats")

        self.patch(main.events, "daily_task", daily)
        self.patch(main.monthly_guild_snapshot, "run_monthly_snapshot", lambda *_args: self.ran.append("snapshot"))
        self.patch(main, "post_api_bot_stats", stats)
        self.patch(main, "connection_pool", FakePool())
        self.patch(main, "bot", types.SimpleNamespace(guilds=[types.SimpleNamespace(member_count=7),
                                                              types.SimpleNamespace(member_count=None)]))
        self.patch(main, "daily_command_cooldowns", {77: ["my_data"]})

    async def test_runs_the_day_and_starts_the_counts_over(self):
        await main.daily_task.coro()

        self.assertEqual(["daily", "snapshot", "stats"], self.ran)
        self.assertEqual({}, main.daily_command_cooldowns)
        self.assertEqual(7, main.total_member_count)

    async def test_a_failure_is_logged_and_the_counts_still_start_over(self):
        async def fail(*_args, **_kwargs):
            raise RuntimeError("database went away")

        self.patch(main.events, "daily_task", fail)
        await main.daily_task.coro()

        self.assertTrue(any("Error in daily_task" in entry for entry in self.logged))
        self.assertEqual({}, main.daily_command_cooldowns)


class GuildJoinAndRemoveTests(MainTestCase):
    def setUp(self):
        super().setUp()

        async def nothing(*_args, **_kwargs):
            return None

        self.patch(main, "connection_pool", FakePool())
        self.patch(main, "post_api_bot_stats", nothing)
        self.patch(main.utils, "post_server_perms", nothing)
        self.patch(main.guild_lifecycle_event_repo, "insert_guild_lifecycle_event", lambda *_args, **_kwargs: None)
        self.patch(main.server_config_repo, "insert_server_config", lambda *_args: None)
        self.patch(main, "total_member_count", 100)
        self.set_server_classes([GUILD_ID])
        self.server = types.SimpleNamespace(id=201, name="New Server", member_count=25)

    async def test_a_joined_server_is_set_up_and_its_members_counted(self):
        async def join(server, _connection, _bot):
            return build_server(guild_id=server.id)

        self.patch(main.events, "guild_join", join)
        await main.on_guild_join(self.server)

        self.assertIn(201, main.server_classes)
        self.assertEqual(125, main.total_member_count)

    async def test_a_removed_server_is_deleted_and_its_leave_recorded_in_one_transaction(self):
        """Neither commits on its own, so the data is never gone without its departure recorded."""
        calls = []

        async def remove(_server, _connection, commit=True):
            calls.append(("delete", commit))

        self.patch(main.events, "guild_remove", remove)
        self.patch(main.guild_lifecycle_event_repo, "insert_guild_lifecycle_event",
                   lambda *_args, commit=True: calls.append(("leave", commit)))
        await main.on_guild_remove(types.SimpleNamespace(id=GUILD_ID, name="Test Server", member_count=30))

        self.assertEqual([("delete", False), ("leave", False)], calls)

    async def test_a_removed_server_is_forgotten_and_its_members_taken_off(self):
        async def remove(*_args, **_kwargs):
            return None

        self.patch(main.events, "guild_remove", remove)
        await main.on_guild_remove(types.SimpleNamespace(id=GUILD_ID, name="Test Server", member_count=30))

        self.assertNotIn(GUILD_ID, main.server_classes)
        self.assertEqual(70, main.total_member_count)

    async def test_a_server_whose_setup_failed_is_counted_and_taken_off_alike(self):
        """The daily recount counts every server, so join and leave must agree with it."""
        async def fail(*_args):
            return None

        self.patch(main.events, "guild_join", fail)
        self.patch(main.events, "record_guild_leave", lambda *_args: None)
        await main.on_guild_join(self.server)
        self.assertEqual(125, main.total_member_count)

        await main.on_guild_remove(self.server)
        self.assertEqual(100, main.total_member_count)

    async def test_the_leave_of_a_server_never_set_up_is_still_recorded(self):
        recorded = []
        self.patch(main.events, "record_guild_leave", lambda _connection, guild_id, _when: recorded.append(guild_id))
        await main.on_guild_remove(self.server)

        self.assertEqual([201], recorded)

    async def test_a_failure_recording_that_leave_is_logged(self):
        def fail(*_args):
            raise RuntimeError("database went away")

        self.patch(main.events, "record_guild_leave", fail)
        await main.on_guild_remove(self.server)

        self.assertTrue(any("Error recording the leave" in entry for entry in self.logged))


class TroubleshootButtonFailureTests(CommandTestCase):
    async def test_a_failure_after_reading_the_activity_is_answered(self):
        """A press of the button has no command error handler behind it, so the admin is answered here."""
        self.patch(main.hall_of_fame_message_repo, "get_post_activity",
                   lambda *_args: {"total": 0, "latest": None, "today": 0})

        def broken(*_args):
            raise RuntimeError("boom")

        self.patch(main.setup_check, "check_server", broken)
        interaction = FakeInteraction()
        await main.run_setup_check(interaction)

        self.assertEqual([messages.COMMAND_FAILED], interaction.followup.messages)
        self.assertTrue(any("Error running the setup check" in entry for entry in self.logged))


class SetupCheckCommandTests(CommandTestCase):
    def setUp(self):
        super().setUp()
        self.patch(main.hall_of_fame_message_repo, "get_post_activity",
                   lambda *_args: {"total": 3, "latest": None, "today": 0})
        self.checked = []

        def check(guild, board, server, activity, limit):
            self.checked.append((activity, limit))
            return []

        self.patch(main.setup_check, "check_server", check)
        self.patch(main.setup_check, "build_embed", lambda findings: "embed")
        self.patch(main.setup_check, "problems", lambda findings: [])

    def admin(self):
        interaction = FakeInteraction()
        interaction.guild.get_channel = lambda _channel_id: None
        return interaction

    async def test_answers_the_admin_privately_with_the_findings(self):
        interaction = self.admin()
        await main.troubleshoot.callback(interaction)

        self.assertTrue(interaction.response.deferred_ephemeral)
        self.assertEqual(["embed"], interaction.followup.messages)
        self.assertEqual([True], interaction.followup.ephemeral)
        self.assertEqual([({"total": 3, "latest": None, "today": 0}, utils.daily_post_limit)], self.checked)
        self.assertTrue(any("no problems" in entry for entry in self.logged))

    async def test_offers_the_settings_form_under_the_findings(self):
        """Most fixes are a setting, so the form is one press away, without a second Troubleshoot button."""
        interaction = self.admin()
        await main.troubleshoot.callback(interaction)

        [view] = interaction.followup.views
        self.assertEqual([main.commands.SETTINGS_CUSTOM_ID], [button.custom_id for button in view.children])

    async def test_refuses_a_member_without_manage_server(self):
        interaction = FakeInteraction(manage_guild=False)
        await main.run_setup_check(interaction)

        self.assertEqual([], self.checked)

    async def test_refuses_a_server_that_is_not_set_up(self):
        interaction = self.admin()
        interaction.guild_id = 999
        await main.run_setup_check(interaction)

        self.assertEqual([messages.ERROR_SERVER_NOT_SETUP], interaction.response.messages)
        self.assertEqual([], self.checked)

    async def test_does_nothing_before_the_bot_has_loaded(self):
        self.patch(main, "bot_loaded", False)
        await main.run_setup_check(self.admin())

        self.assertEqual([], self.checked)

    async def test_counts_the_posts_under_a_statement_timeout(self):
        """The count reads every post in the server, so a huge board is cut off rather than stalling the bot."""
        await main.run_setup_check(self.admin())

        self.assertTrue(any(query.startswith("SET statement_timeout") for query in self.pool.connection.queries))

    async def test_a_failure_is_answered_even_from_the_button(self):
        """The Troubleshoot button has no command error handler behind it, so the admin would wait forever."""
        def fail(*_args):
            raise RuntimeError("canceling statement due to statement timeout")

        self.patch(main.hall_of_fame_message_repo, "get_post_activity", fail)
        interaction = self.admin()
        await main.run_setup_check(interaction)

        self.assertEqual([messages.COMMAND_FAILED], interaction.followup.messages)
        self.assertEqual([True], interaction.followup.ephemeral)
        self.assertEqual([], self.checked)
        self.assertTrue(any("Error reading the post activity" in entry for entry in self.logged))


class NotLoadedYetTests(CommandTestCase):
    """Commands added in 3.0 answer nothing more until the bot has loaded its servers."""

    async def test_they_stop_before_doing_anything(self):
        self.patch(main, "bot_loaded", False)
        for name, call in (("my_data", lambda i: main.my_data.callback(i)),
                           ("count_in_global_profiles", lambda i: main.count_in_global_profiles.callback(i, True))):
            with self.subTest(command=name):
                interaction = FakeInteraction()
                await call(interaction)

                self.assertEqual([], interaction.followup.messages)
                self.assertEqual([], self.writes)


class WrappedCommandsOpenBoardTests(CommandTestCase):
    """Outside a closed board the Wrapped commands go on to check the server."""

    async def test_they_refuse_a_server_that_is_not_set_up(self):
        for command in (main.hof_wrapped_command, main.server_hof_wrapped_command):
            with self.subTest(command=command.name):
                interaction = FakeInteraction(guild_id=999)
                await command.callback(interaction)

                self.assertEqual([messages.ERROR_SERVER_NOT_SETUP], interaction.response.messages)


class FeedbackWithoutCounterTests(FeedbackFormTests):
    async def test_sending_without_a_counter_still_posts(self):
        modal = await self.open_form(None)
        modal.fb_title._value = "Title"
        modal.message._value = "Body"

        async def no_wait(_seconds):
            return None

        with mock.patch.object(utils.asyncio, "sleep", no_wait):
            await modal.on_submit(self.submitter())

        self.assertEqual(1, len(self.posted))



class FakeBoardChannel:
    """A channel the board can move to, recording what the bot posts there."""

    def __init__(self, channel_id, can_post=True, fails=False):
        self.id = channel_id
        self.mention = f"<#{channel_id}>"
        self.sent = []
        self.fails = fails
        self.permissions = types.SimpleNamespace(view_channel=True, send_messages=can_post,
                                                 read_message_history=True, embed_links=True)

    def permissions_for(self, _member):
        return self.permissions

    async def send(self, content=None, allowed_mentions=None):
        if self.fails:
            raise discord.HTTPException(types.SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
        self.sent.append((content, allowed_mentions))


class SettingsFormTests(CommandTestCase):
    """One form for every board setting but the whitelist, under /get_server_config and the welcome message."""

    def setUp(self):
        super().setUp()
        self.saved = []

        def record_save(guild_id, values, _connection):
            self.saved.append((guild_id, dict(values)))

        self.patch(main.server_config_repo, "update_server_config_params", record_save)
        self.channels = {100: FakeBoardChannel(100), 300: FakeBoardChannel(300)}

    def interaction(self, manage_guild=True):
        interaction = FakeInteraction(manage_guild=manage_guild)
        interaction.guild.get_channel = self.channels.get
        interaction.modals = []

        async def send_modal(modal):
            interaction.modals.append(modal)

        interaction.response.send_modal = send_modal
        return interaction

    async def open_form(self):
        interaction = self.interaction()
        await main.open_settings_form(interaction)
        [form] = interaction.modals
        return form

    def chosen(self, **overrides):
        """What the form sends when nothing in it was touched, with these values changed"""
        server = self.server
        values = {"hall_of_fame_channel_id": server.hall_of_fame_channel_id,
                  "reaction_threshold": server.reaction_threshold, "post_due_date": server.post_due_date,
                  "reaction_count_calculation_method": server.reaction_count_calculation_method}
        values.update({column: bool(getattr(server, column)) for column in messages.SETTINGS_RULE_OPTIONS})
        values.update(overrides)
        return values

    async def send(self, errors=(), interaction=None, **overrides):
        interaction = interaction or self.interaction()
        await main.save_settings(interaction, self.chosen(**overrides), list(errors))
        return interaction

    async def test_only_settings_that_change_everyones_totals_forget_the_kept_wrapped_totals(self):
        forgotten = []
        self.patch(main.wrapped_card, "forget_global_totals", lambda: forgotten.append(True))
        await self.send(allow_messages_in_hof_channel=not self.server.allow_messages_in_hof_channel)
        self.assertEqual([], forgotten)

        await self.send(count_in_global_profiles=not self.server.count_in_global_profiles)
        self.assertEqual([True], forgotten)

        await self.send(include_author_in_reaction_calculation=not self.server.include_author_in_reaction_calculation)
        self.assertEqual([True, True], forgotten)

    async def test_the_form_holds_five_questions_filled_in_with_the_current_settings(self):
        """Discord allows five components in a form, so the whitelist keeps its own commands."""
        form = await self.open_form()
        components = form.to_components()

        self.assertEqual(messages.SETTINGS_FORM_TITLE, form.title)
        self.assertEqual([discord.ComponentType.label.value] * 5, [component["type"] for component in components])
        channel, threshold, due_date, method, rules = [component["component"] for component in components]
        self.assertEqual(discord.ComponentType.channel_select.value, channel["type"])
        self.assertEqual([{"id": 100, "type": "channel"}], channel["default_values"])
        self.assertEqual([discord.ChannelType.text.value, discord.ChannelType.news.value], channel["channel_types"])
        self.assertEqual("5", threshold["value"])
        self.assertEqual("30", due_date["value"])
        self.assertEqual([calculation_method_type.MOST_REACTIONS_ON_EMOJI],
                         [option["value"] for option in method["options"] if option.get("default")])
        ticked = {option["value"] for option in rules["options"] if option.get("default")}
        self.assertEqual({column for column in messages.SETTINGS_RULE_OPTIONS if getattr(self.server, column)}, ticked)
        self.assertFalse(rules["required"])

    async def test_a_deleted_board_is_not_offered_as_the_current_channel(self):
        self.channels.pop(100)
        form = await self.open_form()

        self.assertEqual([], form.to_components()[0]["component"].get("default_values", []))

    def test_the_form_fits_discords_limits(self):
        """Discord refuses a form with a title, label or option over 45 characters, or a description over 100."""
        for text in (messages.SETTINGS_FORM_TITLE, messages.SETTINGS_CHANNEL_LABEL, messages.SETTINGS_THRESHOLD_LABEL,
                     messages.SETTINGS_DUE_DATE_LABEL, messages.SETTINGS_METHOD_LABEL, messages.SETTINGS_RULES_LABEL,
                     messages.SETTINGS_BUTTON, messages.SETTINGS_SET_UP_BUTTON):
            with self.subTest(text=text):
                self.assertLessEqual(len(text), 45)
        descriptions = [messages.SETTINGS_CHANNEL_DESCRIPTION, messages.SETTINGS_RULES_DESCRIPTION,
                        messages.SETTINGS_THRESHOLD_DESCRIPTION.format(minimum=1, maximum=1000),
                        messages.SETTINGS_DUE_DATE_DESCRIPTION.format(minimum=1, maximum=3650)]
        for label, description in messages.SETTINGS_METHOD_OPTIONS.values():
            self.assertLessEqual(len(label), 45)
            descriptions.append(description)
        for label, _answer in messages.SETTINGS_RULE_OPTIONS.values():
            self.assertLessEqual(len(label), 45)
        for text in descriptions:
            with self.subTest(text=text):
                self.assertLessEqual(len(text), 100)

    def test_the_form_offers_every_counting_method_and_on_off_setting(self):
        self.assertEqual(set(main.commands.calculation_method_labels), set(messages.SETTINGS_METHOD_OPTIONS))
        on_off = {"include_author_in_reaction_calculation", "require_image_or_video", "hide_hof_post_below_threshold",
                  "ignore_bot_messages", "allow_messages_in_hof_channel", "count_in_global_profiles",
                  "custom_emoji_check_logic"}
        self.assertEqual(on_off, set(messages.SETTINGS_RULE_OPTIONS))

    async def test_a_member_without_manage_server_cannot_open_it(self):
        interaction = self.interaction(manage_guild=False)
        await main.open_settings_form(interaction)

        self.assertEqual([], interaction.modals)
        self.assertEqual([messages.NOT_AUTHORIZED], interaction.response.messages)

    async def test_a_server_that_is_not_set_up_is_told_so(self):
        self.patch(main, "server_classes", {})
        interaction = self.interaction()
        await main.open_settings_form(interaction)

        self.assertEqual([], interaction.modals)
        self.assertEqual([messages.ERROR_SERVER_NOT_SETUP], interaction.response.messages)

    async def test_sending_it_stores_only_what_changed_in_one_write(self):
        interaction = await self.send(reaction_threshold=8, ignore_bot_messages=True,
                                      reaction_count_calculation_method=calculation_method_type.UNIQUE_USERS)

        self.assertEqual([(GUILD_ID, {"reaction_threshold": 8, "ignore_bot_messages": True,
                                      "reaction_count_calculation_method": calculation_method_type.UNIQUE_USERS})],
                         self.saved)
        self.assertEqual([], self.writes)
        self.assertEqual(8, self.server.reaction_threshold)
        self.assertTrue(self.server.ignore_bot_messages)
        self.assertEqual(calculation_method_type.UNIQUE_USERS, self.server.reaction_count_calculation_method)
        [answer] = interaction.followup.messages
        self.assertIn("• Reaction threshold: **8**", answer)
        self.assertIn(f"• {messages.SETTING_IGNORE_BOTS}: **On**", answer)
        self.assertIn("Unique members who reacted", answer)
        self.assertNotIn("Post age", answer)

    async def test_the_answer_is_only_for_the_admin(self):
        interaction = await self.send(post_due_date=7)

        self.assertTrue(interaction.response.deferred_ephemeral)
        self.assertEqual([True], interaction.followup.ephemeral)
        self.assertIn(messages.POST_DUE_DATE_NOTE.format(days=7, plural="s"), interaction.followup.messages[0])
        # Named as /config shows it right after
        self.assertIn("• Post age: **7 days**", interaction.followup.messages[0])

    async def test_turning_on_an_empty_whitelist_says_every_emoji_still_counts(self):
        self.server.custom_emoji_check_logic = False
        self.server.whitelisted_emojis = []
        interaction = await self.send(custom_emoji_check_logic=True)

        answer = interaction.followup.messages[0]
        self.assertIn(messages.WHITELIST_ON_NOTE, answer)
        self.assertIn(messages.WHITELIST_EMPTY_NOTE.strip().format(command=command_refs.WHITELIST_EMOJI), answer)

    async def test_turning_on_a_whitelist_that_has_emojis_leaves_out_the_empty_note(self):
        self.server.custom_emoji_check_logic = False
        self.server.whitelisted_emojis = ["🔥"]
        interaction = await self.send(custom_emoji_check_logic=True)

        self.assertNotIn("The whitelist is empty", interaction.followup.messages[0])

    async def test_a_change_carries_the_note_its_command_gives(self):
        self.server.allow_messages_in_hof_channel = True
        interaction = await self.send(allow_messages_in_hof_channel=False, count_in_global_profiles=False)

        self.assertIn(messages.CHAT_IN_BOARD_OFF_NOTE, interaction.followup.messages[0])
        self.assertIn(messages.GLOBAL_PROFILE_COUNTING_OFF_NOTE, interaction.followup.messages[0])

    async def test_sending_it_unchanged_writes_nothing(self):
        interaction = await self.send()

        self.assertEqual([], self.saved)
        self.assertEqual([messages.SETTINGS_NOTHING_CHANGED], interaction.response.messages)
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_a_refused_value_saves_nothing_at_all(self):
        """The other changes in the form are not stored either, so the admin is never left half changed."""
        interaction = await self.send(errors=["The reaction threshold must be between 1 and 1000, but got 0."],
                                      reaction_threshold=None, ignore_bot_messages=True)

        self.assertEqual([], self.saved)
        self.assertFalse(self.server.ignore_bot_messages)
        self.assertIn(messages.SETTINGS_NOT_SAVED, interaction.response.messages[0])
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_an_admin_who_lost_manage_server_while_it_was_open_is_refused(self):
        interaction = await self.send(interaction=self.interaction(manage_guild=False), reaction_threshold=9)

        self.assertEqual([], self.saved)
        self.assertEqual([messages.NOT_AUTHORIZED], interaction.response.messages)

    async def test_moving_the_board_announces_it_there_without_a_ping(self):
        interaction = await self.send(hall_of_fame_channel_id=300, reaction_threshold=4)

        self.assertEqual(300, self.server.hall_of_fame_channel_id)
        [(announcement, mentions)] = self.channels[300].sent
        self.assertIn("**4**", announcement)
        self.assertFalse(mentions.users)
        self.assertIn("• Hall of Fame channel: **<#300>**", interaction.followup.messages[0])

    async def test_a_board_the_bot_cannot_post_in_is_refused_with_everything_else(self):
        self.channels[300] = FakeBoardChannel(300, can_post=False)
        interaction = await self.send(hall_of_fame_channel_id=300, reaction_threshold=4)

        self.assertEqual([], self.saved)
        self.assertEqual(100, self.server.hall_of_fame_channel_id)
        self.assertIn("Send Messages", interaction.response.messages[0])
        self.assertIn(messages.SETTINGS_NOT_SAVED, interaction.response.messages[0])

    async def test_a_failed_announcement_still_saves_and_says_so(self):
        self.channels[300] = FakeBoardChannel(300, fails=True)
        interaction = await self.send(hall_of_fame_channel_id=300)

        self.assertEqual(300, self.server.hall_of_fame_channel_id)
        self.assertIn(messages.SETTINGS_ANNOUNCEMENT_FAILED.format(channel="<#300>"), interaction.followup.messages[0])

    async def test_the_log_names_the_settings_and_not_the_admin(self):
        await self.send(reaction_threshold=8)

        [entry] = [entry for entry in self.logged if "Settings form" in entry]
        self.assertIn("reaction_threshold", entry)
        self.assertNotIn("Member", entry)

    async def test_the_form_hands_what_was_sent_to_main(self):
        form = await self.open_form()
        form.threshold._value = " 12 "
        form.due_date._value = "60"
        form.method._value = calculation_method_type.TOTAL_REACTIONS
        form.rules._values = ["ignore_bot_messages"]
        form.channel._values = [types.SimpleNamespace(id=300)]
        received = []

        async def on_save(interaction, chosen, errors):
            received.append((chosen, errors))

        form.on_save = on_save
        await form.on_submit(self.interaction())

        [(chosen, errors)] = received
        self.assertEqual([], errors)
        self.assertEqual(300, chosen["hall_of_fame_channel_id"])
        self.assertEqual(12, chosen["reaction_threshold"])
        self.assertEqual(60, chosen["post_due_date"])
        self.assertEqual(calculation_method_type.TOTAL_REACTIONS, chosen["reaction_count_calculation_method"])
        self.assertTrue(chosen["ignore_bot_messages"])
        self.assertFalse(chosen["include_author_in_reaction_calculation"])


class SettingsFromFormTests(unittest.TestCase):
    """The form checks numbers the way the commands do, since Discord sends them as text."""

    def read(self, threshold="5", due_date="30", method=calculation_method_type.TOTAL_REACTIONS, rules=()):
        return main.commands.settings_from_form([], threshold, due_date, method, list(rules), build_server())

    def test_numbers_out_of_range_are_refused_with_the_commands_wording(self):
        _chosen, errors = self.read(threshold="0", due_date="4000")

        self.assertEqual([main.validation.out_of_range_message("The reaction threshold", 0, 1, 1000),
                          main.validation.out_of_range_message("The post due date", 4000, 1, 3650)], errors)

    def test_text_that_is_not_a_whole_number_is_refused(self):
        for typed in ("five", "2.5", "-3", "", "٣"):
            with self.subTest(typed=typed):
                _chosen, errors = self.read(threshold=typed)
                self.assertEqual(1, len(errors))
                self.assertIn("whole number", errors[0])

    def test_an_unknown_method_keeps_the_current_one(self):
        chosen, _errors = self.read(method="not a method")

        self.assertEqual(calculation_method_type.MOST_REACTIONS_ON_EMOJI, chosen["reaction_count_calculation_method"])

    def test_unticked_rules_are_off(self):
        chosen, _errors = self.read(rules=["require_image_or_video"])

        self.assertTrue(chosen["require_image_or_video"])
        self.assertFalse(any(chosen[column] for column in messages.SETTINGS_RULE_OPTIONS
                             if column != "require_image_or_video"))

    def test_no_channel_sent_leaves_the_board_where_it_is(self):
        chosen, _errors = self.read()

        self.assertNotIn("hall_of_fame_channel_id", chosen)


class LogPrivacyTests(unittest.TestCase):
    """
    Logs are kept in the developer channels, so they say what happened, with the server's ID, never who
    or the server's name. That also keeps members who asked not to be featured out of them
    """

    # Logs that need to name a member, with why
    NAMES_A_MEMBER = {
        # It exists to check one member for farmed reactions
        ("utils.py", "credited posts, the most allowed"),
    }
    MEMBER_IDENTITY = ("user.name", "user.id", "author.name", "author.id", ".mention", "display_name", "user.global_name")

    def logging_calls(self):
        import ast
        import pathlib

        for path in sorted((pathlib.Path(__file__).parent.parent / "src").rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "logging":
                    yield path.name, " ".join(ast.get_source_segment(source, node).split())

    def test_no_log_names_a_member_unless_it_has_to(self):
        for file_name, call in self.logging_calls():
            if not any(identity in call for identity in self.MEMBER_IDENTITY):
                continue
            with self.subTest(call=call[:120]):
                self.assertTrue(any(file_name == allowed_file and marker in call
                                    for allowed_file, marker in self.NAMES_A_MEMBER))

    def test_no_log_names_a_server_or_channel(self):
        """The server ID is added to the log on its own, and a name can change or be a person's name."""
        for _file_name, call in self.logging_calls():
            with self.subTest(call=call[:120]):
                for name in ("guild.name", "server.name", "guild_name", "channel.name"):
                    self.assertNotIn(name, call)

    def test_where_a_command_was_used_never_says_which_server(self):
        with mock.patch.object(main, "bot", types.SimpleNamespace(get_guild=lambda _guild_id: object())):
            self.assertEqual("a server", main.where_used(FakeInteraction()))
        dm = types.SimpleNamespace(guild=None, guild_id=None)
        self.assertEqual("a DM or a server without the bot", main.where_used(dm))

    def test_a_server_without_the_bot_is_not_a_server_with_it(self):
        """discord.py gives a user install there a partial guild, so interaction.guild is not None."""
        interaction = types.SimpleNamespace(guild=object(), guild_id=999)
        with mock.patch.object(main, "bot", types.SimpleNamespace(get_guild=lambda _guild_id: None)):
            self.assertEqual("a DM or a server without the bot", main.where_used(interaction))



class SettingCommandTests(CommandTestCase):
    """The simple on/off settings: stored for the server and logged without naming anyone."""

    async def test_each_setting_is_stored_and_logged(self):
        method = discord.app_commands.Choice(name="Unique users", value="unique_users")
        for command, value, parameter, stored in (
                (main.include_author_own_reaction_in_threshold, False, "include_author_in_reaction_calculation", False),
                (main.allow_messages_in_hof_channel, True, "allow_messages_in_hof_channel", True),
                (main.require_image_or_video, True, "require_image_or_video", True),
                (main.ignore_bot_messages, True, "ignore_bot_messages", True),
                (main.calculation_method, method, "reaction_count_calculation_method", "unique_users")):
            with self.subTest(command=command.name):
                self.writes.clear()
                self.logged.clear()
                await command.callback(FakeInteraction(), value)

                self.assertEqual([(GUILD_ID, parameter, stored)], self.writes)
                self.assertEqual(1, len([entry for entry in self.logged if "used in a server" in entry]))

    async def test_clearing_the_whitelist(self):
        self.server.whitelisted_emojis = ["🔥"]
        self.server.custom_emoji_check_logic = True
        interaction = FakeInteraction()
        await main.clear_whitelist.callback(interaction)

        self.assertEqual([(GUILD_ID, "whitelisted_emojis", [])], self.writes)
        self.assertEqual([], self.server.whitelisted_emojis)
        self.assertTrue(any("Clear whitelist command used in a server" in entry for entry in self.logged))


class WrappedCommandTests(CommandTestCase):
    async def test_posts_the_members_card(self):
        opened = []

        async def send_wrapped(interaction, row, totals):
            opened.append((interaction, row, totals))

        totals = {"members": 3, "messages_sent": 900, "posts": 6}
        self.patch(main.hof_wrapped_repo, "get_hof_wrapped", lambda *_args: {"user_id": 77})
        self.patch(main.hof_wrapped_repo, "get_guild_wrapped_totals", lambda *_args: totals)
        self.patch(main.wrapped_card, "send_wrapped", send_wrapped)
        interaction = FakeInteraction()
        await main.hof_wrapped_command.callback(interaction)

        self.assertEqual([(interaction, {"user_id": 77}, totals)], opened)
        self.assertTrue(any("HOF Wrapped command used in a server" in entry for entry in self.logged))

    async def test_a_wrapped_made_before_the_member_opted_out_is_not_posted(self):
        """Otherwise their card, with its best post, would be posted after they asked."""
        opened = []

        async def send_wrapped(*args):
            opened.append(args)

        self.patch(main.hof_wrapped_repo, "get_hof_wrapped", lambda *_args: {"user_id": 77})
        self.patch(main.hof_wrapped_repo, "check_if_guild_wrapped_data_exists", lambda *_args: True)
        self.patch(main.opt_out_repo, "is_opted_out", lambda *_args: True)
        self.patch(main.wrapped_card, "send_wrapped", send_wrapped)
        interaction = FakeInteraction()
        await main.hof_wrapped_command.callback(interaction)

        self.assertEqual([], opened)
        self.assertEqual([main.hof_wrapped.missing_wrapped_text(server_has_wrapped=True, opted_out=True)],
                         interaction.response.messages)

    async def ask_without_wrapped(self, server_has_wrapped=True, opted_out=False):
        # Last year's Wrapped is out whatever the date, unlike one whose December has not come yet
        self.patch(main.version, "WRAPPED_YEAR", datetime.datetime.now(datetime.timezone.utc).year - 1)
        self.patch(main.hof_wrapped_repo, "get_hof_wrapped", lambda *_args: None)
        self.patch(main.hof_wrapped_repo, "check_if_guild_wrapped_data_exists", lambda *_args: server_has_wrapped)
        self.patch(main.opt_out_repo, "is_opted_out", lambda *_args: opted_out)
        interaction = FakeInteraction()
        await main.hof_wrapped_command.callback(interaction)
        return interaction

    async def test_says_so_when_the_member_has_no_wrapped(self):
        interaction = await self.ask_without_wrapped()

        self.assertEqual([main.hof_wrapped.missing_wrapped_text(server_has_wrapped=True)],
                         interaction.response.messages)
        self.assertIn("You are not in this server's Hall of Fame Wrapped", interaction.response.messages[0])

    async def test_answers_a_member_without_wrapped_privately(self):
        interaction = await self.ask_without_wrapped()

        self.assertEqual([True], interaction.response.ephemeral)

    async def test_tells_a_member_without_wrapped_when_the_next_one_comes(self):
        interaction = await self.ask_without_wrapped()

        next_year = main.hof_wrapped.next_wrapped_year()
        self.assertIn(f"Wrapped {next_year} arrives in December {next_year}", interaction.response.messages[0])

    async def test_says_the_server_has_none_rather_than_blaming_the_member(self):
        interaction = await self.ask_without_wrapped(server_has_wrapped=False)

        self.assertIn("This server has no Hall of Fame Wrapped", interaction.response.messages[0])

    async def test_tells_a_member_who_opted_out_why_there_is_none(self):
        """Wrapped leaves them out, so they are pointed at the choice instead of promised the next one"""
        interaction = await self.ask_without_wrapped(opted_out=True)

        self.assertIn("You asked not to be featured", interaction.response.messages[0])
        self.assertIn(command_refs.MY_DATA, interaction.response.messages[0])
        self.assertNotIn("arrives in December", interaction.response.messages[0])
        self.assertEqual([True], interaction.response.ephemeral)

    async def test_shows_the_servers_wrapped(self):
        self.patch(main.hof_wrapped_repo, "check_if_guild_wrapped_data_exists", lambda *_args: True)
        self.patch(main.hof_wrapped_repo, "get_all_hof_wrapped_for_guild", lambda *_args: [])
        self.patch(main.hof_wrapped, "server_wrapped_view",
                   lambda guild, rows, post=None, counts_own=False: "server card")
        interaction = FakeInteraction()
        await main.server_hof_wrapped_command.callback(interaction)

        self.assertEqual(["server card"], interaction.response.views)
        self.assertEqual([None], interaction.response.messages, "a card is sent on its own, without an embed")
        self.assertEqual(discord.AllowedMentions.none().to_dict(),
                         interaction.response.allowed_mentions[0].to_dict(), "the card names members without pinging")

    async def test_says_so_when_the_server_has_no_wrapped(self):
        self.patch(main.hof_wrapped_repo, "check_if_guild_wrapped_data_exists", lambda *_args: False)
        interaction = FakeInteraction()
        await main.server_hof_wrapped_command.callback(interaction)

        self.assertEqual([main.hof_wrapped.missing_wrapped_text(server_has_wrapped=False)],
                         interaction.response.messages)
        self.assertEqual([True], interaction.response.ephemeral)



if __name__ == "__main__":
    unittest.main()


class WhyNotOnBoardCommandTests(CommandTestCase):
    def setUp(self):
        super().setUp()
        self.patch(main, "why_cooldown", main.ExpiringSet(ttl_seconds=main.why_cooldown_seconds))
        self.explained = []

        async def explain(message, asked_by_id, _bot, _connection, server):
            self.explained.append((message, asked_by_id, server))
            return main.message_check.Verdict("below_threshold", "the answer")

        self.patch(main.message_check, "explain", explain)
        self.message = types.SimpleNamespace(id=4242)

    async def test_answers_privately_with_the_explanation(self):
        interaction = FakeInteraction(manage_guild=False)
        await main.why_not_on_board.callback(interaction, self.message)

        self.assertTrue(interaction.response.deferred_ephemeral)
        self.assertEqual(["the answer"], interaction.followup.messages)
        self.assertEqual([True], interaction.followup.ephemeral)
        self.assertEqual([(self.message, interaction.user.id, self.server)], self.explained)

    async def test_logs_the_reason_but_not_who_asked(self):
        interaction = FakeInteraction(manage_guild=False)
        await main.why_not_on_board.callback(interaction, self.message)

        [entry] = [entry for entry in self.logged if "Why isn't this on the board" in entry]
        self.assertIn("below_threshold", entry)
        self.assertNotIn(str(interaction.user.id), entry)

    async def test_refuses_a_server_that_is_not_set_up(self):
        interaction = FakeInteraction(guild_id=999)
        await main.why_not_on_board.callback(interaction, self.message)

        self.assertEqual([messages.ERROR_SERVER_NOT_SETUP], interaction.response.messages)
        self.assertEqual([], self.explained)

    async def test_a_member_asking_again_straight_away_waits(self):
        await main.why_not_on_board.callback(FakeInteraction(), self.message)
        interaction = FakeInteraction()
        await main.why_not_on_board.callback(interaction, self.message)

        self.assertEqual([messages.WHY_ON_COOLDOWN], interaction.response.messages)
        self.assertEqual(1, len(self.explained))

    async def test_does_nothing_before_the_bot_has_loaded(self):
        self.patch(main, "bot_loaded", False)
        await main.why_not_on_board.callback(FakeInteraction(), self.message)

        self.assertEqual([], self.explained)
