"""Tests for the embeds the slash commands reply with.

These are what a member actually sees, and they are built from database rows that may be missing,
partial, or point at members who have since left the server. The tests here are mostly about those
edges: a member with no history, a leaderboard entry whose member is gone, and the ranks and totals
landing in the reply rather than being quietly dropped.
"""

import datetime
import json
import types
import unittest
from unittest import mock

import discord

import commands
import hof_wrapped
from constants import version
from enums import command_refs
from repositories import server_config_repo, server_user_repo, hall_of_fame_message_repo
from translations import messages

MONTH_EMOJI = "<:month:1>"
ALL_TIME_EMOJI = "<:all_time:2>"


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.views = []
        self.deferred = False

    async def send_message(self, content=None, embed=None, ephemeral=False, view=None):
        self.messages.append(embed if embed is not None else content)
        self.views.append(view)

    async def defer(self):
        self.deferred = True


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, embed=None):
        self.messages.append(embed if embed is not None else content)


class FakeMember:
    def __init__(self, user_id, name):
        self.id = user_id
        self.name = name
        self.display_avatar = types.SimpleNamespace(url=f"https://cdn.example/{user_id}.png")


class FakeGuild:
    def __init__(self, members=None, guild_id=200, name="Test Server"):
        self.id = guild_id
        self.name = name
        self.members = members if members is not None else {}

    async def fetch_member(self, user_id):
        if user_id not in self.members:
            raise discord.NotFound(types.SimpleNamespace(status=404, reason="Not Found"), "Unknown Member")
        return self.members[user_id]


class FakeInteraction:
    def __init__(self, guild=None):
        self.guild = guild if guild is not None else FakeGuild()
        self.guild_id = self.guild.id
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.user = FakeMember(77, "Author")


def field_named(embed, fragment):
    """The first field whose name contains the fragment, so tests do not depend on ordering."""
    for field in embed.fields:
        if fragment in (field.name or ""):
            return field
    return None


class GetHelpTests(unittest.IsolatedAsyncioTestCase):
    async def test_replies_with_an_embed(self):
        interaction = FakeInteraction()
        await commands.get_help(interaction)

        self.assertEqual(1, len(interaction.response.messages))
        self.assertIsInstance(interaction.response.messages[0], discord.Embed)

    async def test_names_the_version_it_is_running(self):
        interaction = FakeInteraction()
        await commands.get_help(interaction)

        self.assertIn(version.VERSION, interaction.response.messages[0].footer.text)

    async def test_lists_the_recognition_commands(self):
        """The commands that make the bot more than a board are the ones worth discovering."""
        interaction = FakeInteraction()
        await commands.get_help(interaction)

        listed = field_named(interaction.response.messages[0], "For everyone").value
        for command in ("leaderboard", "user_profile", "hof_wrapped", "server_hof_wrapped"):
            with self.subTest(command=command):
                self.assertIn(command, listed)

    async def test_lists_every_setting_command(self):
        """Both ways to change a setting: the /config form and each setting's own command."""
        embed = commands.build_help_embed()

        listed = embed.description + " ".join(field.value for field in embed.fields)
        self.assertIn(command_refs.CONFIG, listed)
        for command in ("set_hall_of_fame_channel", "set_reaction_threshold", "calculation_method",
                        "set_post_due_date", "include_authors_reaction", "ignore_bot_messages",
                        "require_image_or_video", "allow_messages_in_hof_channel", "hide_hof_post_below_threshold",
                        "count_in_global_profiles", "custom_emoji_check_logic", "troubleshoot", "whitelist_emoji",
                        "unwhitelist_emoji", "clear_whitelist", "feedback"):
            with self.subTest(command=command):
                self.assertIn(f"</{command}:", listed)

    async def test_fits_within_discords_embed_limits(self):
        embed = commands.build_help_embed()

        self.assertLessEqual(len(embed), 6000)
        for field in embed.fields:
            with self.subTest(field=field.name):
                self.assertLessEqual(len(field.value), 1024)

    async def test_points_at_the_support_server(self):
        interaction = FakeInteraction()
        await commands.get_help(interaction)

        values = " ".join(field.value or "" for field in interaction.response.messages[0].fields)
        self.assertIn("discord.gg", values)

    async def test_offers_invite_vote_and_support_buttons(self):
        interaction = FakeInteraction()
        await commands.get_help(interaction)

        self.assertEqual([messages.INVITE_URL, messages.VOTE_URL, messages.SUPPORT_SERVER_URL],
                         [button.url for button in interaction.response.views[0].children])


class InviteUrlTests(unittest.TestCase):
    """The install link everything shares. Without scopes and permissions it relied on portal defaults."""

    def test_asks_for_exactly_the_permissions_the_bot_uses(self):
        expected = discord.Permissions(view_channel=True, send_messages=True, read_message_history=True,
                                       embed_links=True, use_external_emojis=True, manage_messages=True,
                                       manage_channels=True, manage_roles=True, attach_files=True,
                                       add_reactions=True, send_messages_in_threads=True)
        self.assertEqual(expected.value, messages.INVITE_PERMISSIONS)
        self.assertIn(f"permissions={expected.value}", messages.INVITE_URL)

    def test_installs_the_bot_and_its_commands_to_a_server(self):
        self.assertIn("scope=bot+applications.commands", messages.INVITE_URL)
        self.assertIn("integration_type=0", messages.INVITE_URL)
        self.assertIn("client_id=1177041673352663070", messages.INVITE_URL)

    def test_the_account_link_adds_only_the_commands_to_the_member(self):
        """A user install has no bot member, so it takes no bot scope and no permissions."""
        self.assertIn("integration_type=1", messages.USER_INSTALL_URL)
        self.assertIn("scope=applications.commands", messages.USER_INSTALL_URL)
        self.assertNotIn("bot", messages.USER_INSTALL_URL.split("scope=")[1])
        self.assertNotIn("permissions=", messages.USER_INSTALL_URL)
        self.assertIn("client_id=1177041673352663070", messages.USER_INSTALL_URL)


class BoardTopicTests(unittest.TestCase):
    def test_carries_the_install_link(self):
        self.assertIn(messages.APP_DIRECTORY_URL, messages.HOF_CHANNEL_TOPIC)

    def test_keeps_the_link_short(self):
        # The full OAuth link took up most of the channel header
        self.assertNotIn("oauth2", messages.HOF_CHANNEL_TOPIC)

    def test_fits_in_a_channel_topic(self):
        self.assertLessEqual(len(messages.HOF_CHANNEL_TOPIC), 1024)

    def test_is_not_mistaken_for_an_old_topic(self):
        # Otherwise the daily sweep would rewrite the current topic every day
        self.assertNotIn(messages.HOF_CHANNEL_TOPIC, messages.LEGACY_HOF_CHANNEL_TOPICS)


def link_buttons(view):
    return [(button.label, button.url) for button in view.children]


def gallery_urls(view) -> list[str]:
    """The pictures and videos a card shows in its media galleries"""
    return [item.media.url for child in view.walk_children() if isinstance(child, discord.ui.MediaGallery)
            for item in child.items]


def card_text(view) -> str:
    return "\n".join(child.content for child in view.walk_children() if isinstance(child, discord.ui.TextDisplay))


def card_buttons(view) -> list:
    return [(child.label, child.url) for child in view.walk_children() if isinstance(child, discord.ui.Button)]


class LinkButtonTests(unittest.IsolatedAsyncioTestCase):
    """The buttons under /invite, /vote and /help. Views need a running event loop, hence async tests."""

    async def test_invite_offers_the_install_link_first_then_the_account_link_then_support(self):
        self.assertEqual([(messages.INVITE_BUTTON, messages.INVITE_URL),
                          (messages.USER_INSTALL_BUTTON, messages.USER_INSTALL_URL),
                          (messages.SUPPORT_SERVER_BUTTON, messages.SUPPORT_SERVER_URL)],
                         link_buttons(commands.build_invite_view()))

    async def test_vote_offers_only_the_vote_link(self):
        self.assertEqual([(messages.VOTE_BUTTON, messages.VOTE_URL)], link_buttons(commands.build_vote_view()))

    async def test_server_wrapped_asks_for_an_install_a_vote_and_a_review(self):
        self.assertEqual([(messages.INVITE_BUTTON, messages.INVITE_URL), (messages.VOTE_BUTTON, messages.VOTE_URL),
                          (messages.REVIEW_BUTTON, messages.REVIEW_URL)],
                         link_buttons(commands.build_server_wrapped_buttons()))

    async def test_buttons_are_links_that_never_expire(self):
        """A non-link button would need a callback, and a timeout would grey the buttons out."""
        for view in (commands.build_invite_view(), commands.build_vote_view(), commands.build_help_view()):
            with self.subTest(view=link_buttons(view)):
                self.assertIsNone(view.timeout)
                for button in view.children:
                    self.assertEqual(discord.ButtonStyle.link, button.style)
                    self.assertTrue(button.url.startswith("https://"))

    async def test_labels_fit_discords_button_limit(self):
        for label in (messages.INVITE_BUTTON, messages.USER_INSTALL_BUTTON, messages.VOTE_BUTTON,
                      messages.REVIEW_BUTTON, messages.SUPPORT_SERVER_BUTTON):
            with self.subTest(label=label):
                self.assertLessEqual(len(label), 80)


def server_config(**overrides):
    config = {
        "hall_of_fame_channel_id": 555,
        "reaction_threshold": 7,
        "post_due_date": 30,
        "include_author_in_reaction_calculation": True,
        "allow_messages_in_hof_channel": False,
        "custom_emoji_check_logic": False,
        "whitelisted_emojis": [],
        "ignore_bot_messages": True,
        "reaction_count_calculation_method": "unique_users",
        "hide_hof_post_below_threshold": False,
        "require_image_or_video": False,
        "count_in_global_profiles": True,
    }
    config.update(overrides)
    return types.SimpleNamespace(**config)


class BuildServerConfigEmbedTests(unittest.TestCase):
    def test_points_to_troubleshooting_and_the_message_command(self):
        embed = commands.build_server_config_embed(FakeGuild(), server_config())
        last = embed.fields[-1].value

        self.assertIn(messages.TROUBLESHOOT_BUTTON, last)
        self.assertIn(messages.WHY_MENU_NAME, last)

    def test_shows_the_board_channel_threshold_and_counting_method(self):
        embed = commands.build_server_config_embed(FakeGuild(), server_config())
        board = field_named(embed, "Board").value

        self.assertIn("<#555>", board)
        self.assertIn("7", board)
        self.assertIn("Unique members who reacted", board)

    def test_marks_each_toggle_on_or_off(self):
        embed = commands.build_server_config_embed(FakeGuild(), server_config())
        qualifies = field_named(embed, "What qualifies").value

        self.assertIn("✅ Author's own reaction counts", qualifies)
        self.assertIn("❌ Only posts with an image or video", qualifies)

    def test_keeps_the_values_in_a_single_column(self):
        """A thumbnail narrows the text and a command link per row wraps the values, so the reply
        reads worse than the plain code block it replaced. Both are deliberately left out."""
        embed = commands.build_server_config_embed(FakeGuild(), server_config())

        self.assertIsNone(embed.thumbnail.url)
        for field in embed.fields[:3]:
            with self.subTest(field=field.name):
                self.assertNotIn("</", field.value)

    def test_says_the_whitelist_is_off_when_every_emoji_counts(self):
        embed = commands.build_server_config_embed(FakeGuild(), server_config(whitelisted_emojis=["😂"]))

        self.assertIsNotNone(field_named(embed, "whitelist · off"))
        self.assertNotIn("😂", field_named(embed, "whitelist").value)

    def test_offers_both_the_form_and_the_command_to_turn_the_whitelist_on(self):
        embed = commands.build_server_config_embed(FakeGuild(), server_config())
        value = field_named(embed, "whitelist · off").value

        self.assertIn(messages.SETTINGS_BUTTON, value)
        self.assertIn(command_refs.CUSTOM_EMOJI_CHECK_LOGIC, value)

    def test_says_each_setting_also_has_its_own_command(self):
        last = commands.build_server_config_embed(FakeGuild(), server_config()).fields[-1].value

        self.assertIn(messages.SETTINGS_BUTTON, last)
        self.assertIn("each with its own command", last)

    def test_lists_the_whitelisted_emojis_when_the_whitelist_is_on(self):
        embed = commands.build_server_config_embed(
            FakeGuild(), server_config(custom_emoji_check_logic=True, whitelisted_emojis=["😂", "🔥"]))

        self.assertIn("😂 🔥", field_named(embed, "whitelist · on").value)

    def test_keeps_a_long_whitelist_within_discords_field_limit(self):
        """Discord rejects the whole reply when one field is too long, so the command would fail."""
        emojis = [f"<:custom_emoji_{index}:{10**17 + index}>" for index in range(100)]
        embed = commands.build_server_config_embed(
            FakeGuild(), server_config(custom_emoji_check_logic=True, whitelisted_emojis=emojis))
        value = field_named(embed, "whitelist").value

        self.assertLessEqual(len(value), 1024)
        self.assertIn("more", value)


    def test_flags_whitelist_entries_that_never_match(self):
        """Entries that are not a single emoji match no reaction, so they quietly stop reactions counting."""
        embed = commands.build_server_config_embed(
            FakeGuild(), server_config(custom_emoji_check_logic=True, whitelisted_emojis=["🔥", ":star: :skull:"]))
        value = field_named(embed, "whitelist · on").value

        self.assertTrue(value.startswith("🔥"))
        self.assertIn("Never matches a reaction", value)
        self.assertIn("`:star: :skull:`", value)
        self.assertIn(command_refs.UNWHITELIST_EMOJI, value)

    def test_keeps_a_long_whitelist_with_dead_entries_within_discords_field_limit(self):
        emojis = [f"<:custom_emoji_{index}:{10**17 + index}>" for index in range(95)]
        emojis += [f":custom_emoji_{index}_with_a_long_name:" for index in range(5)]
        embed = commands.build_server_config_embed(
            FakeGuild(), server_config(custom_emoji_check_logic=True, whitelisted_emojis=emojis))
        value = field_named(embed, "whitelist").value

        self.assertLessEqual(len(value), 1024)
        self.assertIn("Never matches a reaction", value)


class SetReactionThresholdTests(unittest.IsolatedAsyncioTestCase):
    async def test_writes_the_threshold_for_the_server_it_was_used_in(self):
        interaction = FakeInteraction()
        with mock.patch.object(server_config_repo, "update_server_config_param") as update:
            await commands.set_reaction_threshold(interaction, 7, object(), "total reactions",
                                                  types.SimpleNamespace(reaction_threshold=5))

        self.assertEqual((200, "reaction_threshold", 7), update.call_args.args[:3])

    async def test_confirms_the_new_threshold(self):
        interaction = FakeInteraction()
        with mock.patch.object(server_config_repo, "update_server_config_param"):
            await commands.set_reaction_threshold(interaction, 7, object(), "total reactions",
                                                  types.SimpleNamespace(reaction_threshold=5))

        self.assertIn("**7**", interaction.response.messages[0])

    async def test_says_how_the_threshold_is_counted(self):
        """The same number means different things under each calculation method."""
        interaction = FakeInteraction()
        with mock.patch.object(server_config_repo, "update_server_config_param"):
            await commands.set_reaction_threshold(interaction, 7, object(), "total reactions",
                                                  types.SimpleNamespace(reaction_threshold=5))

        self.assertIn("7 reactions, counted as: total reactions", interaction.response.messages[0])

    async def test_points_to_the_counting_command_and_not_a_retirement(self):
        interaction = FakeInteraction()
        with mock.patch.object(server_config_repo, "update_server_config_param"):
            await commands.set_reaction_threshold(interaction, 7, object(), "total reactions",
                                                  types.SimpleNamespace(reaction_threshold=5))

        self.assertIn(command_refs.CALCULATION_METHOD, interaction.response.messages[0])
        self.assertNotIn("retired", interaction.response.messages[0])

    async def test_does_not_pluralise_a_single_reaction(self):
        interaction = FakeInteraction()
        with mock.patch.object(server_config_repo, "update_server_config_param"):
            await commands.set_reaction_threshold(interaction, 1, object(), "total reactions",
                                                  types.SimpleNamespace(reaction_threshold=5))

        self.assertIn("1 reaction,", interaction.response.messages[0])

    async def test_updates_the_cached_threshold_before_replying(self):
        """Reactions handled while the reply is sent, or after it fails, must use the new threshold."""
        server_config = types.SimpleNamespace(reaction_threshold=5)
        interaction = FakeInteraction()
        seen_when_replying = []

        async def reply(*_args, **_kwargs):
            seen_when_replying.append(server_config.reaction_threshold)
            raise RuntimeError("interaction expired")

        interaction.response.send_message = reply
        with mock.patch.object(server_config_repo, "update_server_config_param"):
            with self.assertRaises(RuntimeError):
                await commands.set_reaction_threshold(interaction, 7, object(), "total reactions", server_config)

        self.assertEqual([7], seen_when_replying)
        self.assertEqual(7, server_config.reaction_threshold)


class UserServerProfileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.interaction = FakeInteraction()
        self.user = FakeMember(77, "Champion")
        self.stats = {
            "this_month_hall_of_fame_messages": 4,
            "total_hall_of_fame_messages": 40,
            "this_month_hall_of_fame_message_reactions": 60,
            "total_hall_of_fame_message_reactions": 600,
            "monthly_message_rank": 2,
            "total_message_rank": 1,
            "monthly_reaction_rank": 3,
            "total_reaction_rank": 5,
        }
        # The highlights read the database too; these tests are about the columns and the crowns
        for target, name, replacement in (
                (hall_of_fame_message_repo, "get_member_highlights",
                 lambda *_args: {"best_post": None, "last_featured": None}),
                (hall_of_fame_message_repo, "get_member_badge_facts",
                 lambda *_args: {"posts_by_month": [], "first_featured": None, "biggest_post": 0,
                                 "champion_months": 0}),
                (server_user_repo, "get_stat_at_rank", lambda *_args: None)):
            patcher = mock.patch.object(target, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def patch_top_of_stat(self, monthly=False, all_time=False):
        def is_top(_connection, _user_id, _guild_id, stat):
            if stat == "this_month_hall_of_fame_messages":
                return monthly
            return all_time

        patcher = mock.patch.object(server_user_repo, "check_if_user_is_top_of_stat", is_top)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def run_command(self, stats):
        await commands.user_server_profile(self.interaction, self.user, stats, object(),
                                           MONTH_EMOJI, ALL_TIME_EMOJI)
        # The command defers first, so the card goes out as its followup
        return self.interaction.followup.messages[0]

    async def test_shows_the_totals_and_the_ranks(self):
        self.patch_top_of_stat()
        embed = await self.run_command(self.stats)

        self.assertIn("**40** posts · #1", field_named(embed, "All time").value)

    async def test_shows_the_monthly_standing(self):
        self.patch_top_of_stat()
        embed = await self.run_command(self.stats)

        self.assertIn("**4** posts · #2", field_named(embed, "This month").value)
        self.assertIn("**60** reactions · #3", field_named(embed, "This month").value)

    async def test_shows_no_monthly_rank_for_a_member_with_nothing_this_month(self):
        self.patch_top_of_stat()
        stats = dict(self.stats, this_month_hall_of_fame_messages=0, monthly_message_rank=None,
                     this_month_hall_of_fame_message_reactions=0, monthly_reaction_rank=None)
        embed = await self.run_command(stats)

        self.assertIn("**0** posts · -", field_named(embed, "This month").value)
        self.assertIn("**0** reactions · -", field_named(embed, "This month").value)

    async def test_shows_the_reactions_earned(self):
        self.patch_top_of_stat()
        embed = await self.run_command(self.stats)

        self.assertIn("**600** reactions · #5", field_named(embed, "All time").value)

    async def test_crowns_the_monthly_champion(self):
        self.patch_top_of_stat(monthly=True)
        embed = await self.run_command(self.stats)

        self.assertIsNotNone(field_named(embed, "Monthly Hall of Fame Champion"))

    async def test_crowns_the_all_time_champion(self):
        self.patch_top_of_stat(all_time=True)
        embed = await self.run_command(self.stats)

        self.assertIsNotNone(field_named(embed, "All-Time Hall of Fame Champion"))

    async def test_crowns_nobody_who_is_not_first(self):
        self.patch_top_of_stat(monthly=False, all_time=False)
        embed = await self.run_command(self.stats)

        self.assertIsNone(field_named(embed, "Champion"))

    async def test_shows_zeros_for_a_member_with_no_history(self):
        """A member who has never been featured still gets a profile rather than an error."""
        self.patch_top_of_stat()
        embed = await self.run_command(None)

        self.assertIn("**0** posts", field_named(embed, "All time").value)

    async def test_does_not_crown_a_member_with_no_history(self):
        self.patch_top_of_stat(monthly=True, all_time=True)
        embed = await self.run_command(None)

        self.assertIsNone(field_named(embed, "Champion"))

    async def test_shows_the_member_it_was_asked_about(self):
        self.patch_top_of_stat()
        embed = await self.run_command(self.stats)

        self.assertIn("Champion", embed.title)
        self.assertEqual(self.user.display_avatar.url, embed.thumbnail.url)

    async def test_says_when_the_figures_were_last_worked_out(self):
        self.patch_top_of_stat()
        embed = await self.run_command(self.stats)

        self.assertIn("24 hours", embed.footer.text)

    async def test_points_at_the_invite_command(self):
        self.patch_top_of_stat()
        embed = await self.run_command(self.stats)

        self.assertIn("/invite", embed.footer.text)


class ServerLeaderboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.members = {77: FakeMember(77, "Champion"), 88: FakeMember(88, "Runner Up")}
        self.interaction = FakeInteraction(guild=FakeGuild(members=self.members))

    def patch_top_users(self, rows_by_stat=None):
        rows_by_stat = rows_by_stat if rows_by_stat is not None else {}
        default = [
            {"user_id": 77, "this_month_hall_of_fame_messages": 4, "total_hall_of_fame_messages": 40,
             "this_month_hall_of_fame_message_reactions": 60, "total_hall_of_fame_message_reactions": 600},
            {"user_id": 88, "this_month_hall_of_fame_messages": 2, "total_hall_of_fame_messages": 20,
             "this_month_hall_of_fame_message_reactions": 30, "total_hall_of_fame_message_reactions": 300},
        ]

        def get_top(_connection, _guild_id, stat, limit=10):
            return rows_by_stat.get(stat, default)

        patcher = mock.patch.object(server_user_repo, "get_top_users_by_stat", get_top)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def run_command(self):
        await commands.server_leaderboard(self.interaction, object(), MONTH_EMOJI, ALL_TIME_EMOJI)
        return self.interaction.followup.messages[0]

    async def test_answers_before_building_the_board(self):
        """Fetching members takes long enough that the interaction times out without this."""
        self.patch_top_users()
        await self.run_command()

        self.assertTrue(self.interaction.response.deferred)

    async def test_sends_the_board_as_a_follow_up(self):
        self.patch_top_users()
        embed = await self.run_command()

        self.assertIsInstance(embed, discord.Embed)
        self.assertEqual([], self.interaction.response.messages)

    async def test_ranks_the_members(self):
        self.patch_top_users()
        board = field_named(await self.run_command(), "Leaderboard").value

        self.assertIn("1. Champion: 4 messages", board)
        self.assertIn("2. Runner Up: 2 messages", board)

    async def test_footer_says_when_it_updates_and_points_at_the_invite_command(self):
        self.patch_top_users()
        footer = (await self.run_command()).footer.text

        self.assertIn("24 hours", footer)
        self.assertIn("/invite", footer)

    async def test_shows_all_four_boards(self):
        self.patch_top_users()
        board = field_named(await self.run_command(), "Leaderboard").value

        self.assertIn("Top 5 This Month's Hall of Fame Messages", board)
        self.assertIn("Top 5 All-Time Hall of Fame Messages", board)
        self.assertIn("Top 5 This Month's Reactions", board)
        self.assertIn("Top 5 All-Time Reactions", board)

    async def test_counts_reactions_separately_from_messages(self):
        self.patch_top_users()
        board = field_named(await self.run_command(), "Leaderboard").value

        self.assertIn("600 reactions", board)
        self.assertIn("40 messages", board)

    async def test_keeps_a_member_who_has_left_the_server(self):
        """The standing was earned, so it stays on the board under a placeholder name."""
        self.patch_top_users(rows_by_stat={"this_month_hall_of_fame_messages": [
            {"user_id": 999, "this_month_hall_of_fame_messages": 9}]})
        board = field_named(await self.run_command(), "Leaderboard").value

        self.assertIn("1. Unknown Member: 9 messages", board)

    async def test_builds_an_empty_board_for_a_server_with_no_history(self):
        self.patch_top_users(rows_by_stat={stat: [] for stat in server_user_repo.ALLOWED_STAT_FIELDS})
        board = field_named(await self.run_command(), "Leaderboard").value

        self.assertIn("Top 5 This Month's Hall of Fame Messages", board)

    async def test_names_the_server(self):
        self.patch_top_users()
        embed = await self.run_command()

        self.assertIn("Test Server", embed.title)


if __name__ == "__main__":
    unittest.main()


class HofWrappedEmbedTests(unittest.IsolatedAsyncioTestCase):
    """The card /hof_wrapped answers with, built from a member's precomputed Wrapped row."""

    def wrapped_row(self):
        return {"reaction_count": 12, "hof_message_posts": 3, "fan_of_users": "{}", "users_fans": "{}",
                "most_used_channels": "{}", "most_used_emojis": "{}",
                "user_ranks": '{"hallOfFameMessagePosts": 1, "mostUsedChannels": 2, "mostUsedEmojis": 3, '
                              '"usersFans": 4, "fanOfUsers": 5}',
                "most_reacted_post_message_id": None, "most_reacted_post_channel_id": None,
                "most_reacted_post_reaction_count": 0}

    @staticmethod
    def member():
        return types.SimpleNamespace(id=77, mention="<@77>",
                                     display_avatar=types.SimpleNamespace(url="https://cdn.example/77-server.png"))

    def bot_with_best_post(self, content):
        """A bot that finds the member's best post, with the given text, where the Wrapped row points"""
        post = types.SimpleNamespace(content=content, attachments=[], jump_url="https://discord.com/channels/1/5/6")

        class Channel(discord.TextChannel):
            def __init__(self):
                pass

            async def fetch_message(self, _message_id):
                return post

        channel = Channel()
        return types.SimpleNamespace(get_channel=lambda _channel_id: channel)

    def row_with_best_post(self):
        return dict(self.wrapped_row(), most_reacted_post_message_id=6, most_reacted_post_channel_id=5,
                    most_reacted_post_reaction_count=40)

    async def best_post_field(self, content):
        embed = await hof_wrapped.create_embed(self.member(), self.row_with_best_post(),
                                               self.bot_with_best_post(content))
        return next(field for field in embed.fields if "Most Reacted" in field.name)

    async def test_footer_points_at_the_invite_command(self):
        embed = await hof_wrapped.create_embed(self.member(), self.wrapped_row(), bot=None)

        self.assertEqual(messages.INVITE_FOOTER, embed.footer.text)

    async def test_thumbnail_is_the_avatar_the_member_shows_in_the_server(self):
        embed = await hof_wrapped.create_embed(self.member(), self.wrapped_row(), bot=None)

        self.assertEqual("https://cdn.example/77-server.png", embed.thumbnail.url)

    async def test_a_long_best_post_is_cut_to_fit_the_field(self):
        """Discord rejects the whole card over one field longer than 1024 characters"""
        field = await self.best_post_field("a" * 2000)

        self.assertLessEqual(len(field.value), commands.embed_field_value_limit)
        self.assertTrue(field.value.endswith("..."))
        self.assertIn("**Reactions:** 40", field.value)

    async def test_a_best_post_that_fits_is_shown_whole(self):
        field = await self.best_post_field("when the build finally passes on the first try")

        self.assertTrue(field.value.endswith("when the build finally passes on the first try"))

    async def test_a_best_post_with_no_text_says_so(self):
        field = await self.best_post_field("")

        self.assertIn("*No text content*", field.value)


class MissingWrappedTextTests(unittest.TestCase):
    """What /hof_wrapped and /server_hof_wrapped say when there is no Wrapped, and when the next one comes."""

    def next_year(self, wrapped_year, now):
        with mock.patch.object(hof_wrapped.version, "WRAPPED_YEAR", wrapped_year):
            return hof_wrapped.next_wrapped_year(now)

    def test_the_next_wrapped_is_this_years_until_it_is_made(self):
        self.assertEqual(2026, self.next_year(2025, datetime.datetime(2026, 10, 23, tzinfo=datetime.timezone.utc)))

    def test_the_next_wrapped_is_next_years_once_this_years_is_out(self):
        self.assertEqual(2027, self.next_year(2026, datetime.datetime(2026, 12, 28, tzinfo=datetime.timezone.utc)))
        self.assertEqual(2027, self.next_year(2026, datetime.datetime(2027, 1, 10, tzinfo=datetime.timezone.utc)))

    def test_names_the_year_shown_and_the_next_one(self):
        now = datetime.datetime(2026, 10, 23, tzinfo=datetime.timezone.utc)
        with mock.patch.object(hof_wrapped.version, "WRAPPED_YEAR", 2025):
            for server_has_wrapped in (True, False):
                with self.subTest(server_has_wrapped=server_has_wrapped):
                    text = hof_wrapped.missing_wrapped_text(server_has_wrapped, now=now)
                    self.assertIn("Wrapped 2025", text)
                    self.assertIn("Wrapped 2026 arrives in December 2026", text)

    def test_says_the_wrapped_is_not_out_before_its_december(self):
        """WRAPPED_YEAR moved on early must not say this year's is done and point at next year's"""
        now = datetime.datetime(2026, 11, 2, tzinfo=datetime.timezone.utc)
        with mock.patch.object(hof_wrapped.version, "WRAPPED_YEAR", 2026):
            for server_has_wrapped in (True, False):
                with self.subTest(server_has_wrapped=server_has_wrapped):
                    text = hof_wrapped.missing_wrapped_text(server_has_wrapped, now=now)
                    self.assertEqual(messages.WRAPPED_NOT_OUT_YET.format(year=2026), text)
                    self.assertNotIn("2027", text)

    def test_says_there_is_none_once_its_december_has_come(self):
        now = datetime.datetime(2026, 12, 5, tzinfo=datetime.timezone.utc)
        with mock.patch.object(hof_wrapped.version, "WRAPPED_YEAR", 2026):
            text = hof_wrapped.missing_wrapped_text(server_has_wrapped=False, now=now)

        self.assertIn("This server has no Hall of Fame Wrapped 2026", text)
        self.assertIn("Wrapped 2027 arrives in December 2027", text)

    def test_a_member_who_opted_out_is_pointed_at_my_data(self):
        text = hof_wrapped.missing_wrapped_text(server_has_wrapped=True, opted_out=True)

        self.assertEqual(messages.WRAPPED_NONE_OPTED_OUT.format(command=command_refs.MY_DATA), text)


def wrapped_guild(bot_avatar_url=None):
    avatar = types.SimpleNamespace(url=bot_avatar_url) if bot_avatar_url else None
    return types.SimpleNamespace(id=1, name="Test server", icon=None, me=types.SimpleNamespace(avatar=avatar))


def server_wrapped_row():
    return {"user_id": 77, "hof_message_posts": 3, "reaction_count": 12, "most_used_channels": '{"5": 3}',
            "most_used_emojis": '{"😂": 3}', "most_reacted_post_reaction_count": 9,
            "most_reacted_post_channel_id": 5, "most_reacted_post_message_id": 6}


def best_post_message(content="What a goal\nsecond line", nsfw=False, spoiler=False, content_type="image/png"):
    attachment = types.SimpleNamespace(url="https://cdn.example/cat.png", content_type=content_type,
                                       is_spoiler=lambda: spoiler, flags=discord.AttachmentFlags._from_value(0))
    return types.SimpleNamespace(content=content, attachments=[attachment], embeds=[],
                                 channel=types.SimpleNamespace(is_nsfw=lambda: nsfw))


class ServerReactionsReceivedTests(unittest.TestCase):
    """The server Wrapped's reaction total: one for each member who reacted to each post, from the fan lists"""

    def test_a_saved_row_and_a_member_being_made(self):
        member = hof_wrapped.User(77)
        member.usersFans = {88: 2, 89: 1}

        self.assertEqual(3, hof_wrapped.reactions_received({"users_fans": json.dumps({"88": 2, "89": 1})}))
        self.assertEqual(3, hof_wrapped.reactions_received(member))
        self.assertEqual(0, hof_wrapped.reactions_received({"users_fans": None}))

    def test_reactions_to_own_posts_count_where_the_server_counts_the_authors_own_reaction(self):
        member = hof_wrapped.User(77)
        member.usersFans = {77: 5, 88: 2}
        row = {"user_id": 77, "users_fans": json.dumps({"77": 5, "88": 2})}

        self.assertEqual(2, hof_wrapped.reactions_received(row))
        self.assertEqual(2, hof_wrapped.reactions_received(member))
        self.assertEqual(7, hof_wrapped.reactions_received(row, counts_own=True))
        self.assertEqual(7, hof_wrapped.reactions_received(member, counts_own=True))


class ServerReactionsGivenTests(unittest.TestCase):
    """
    The reactions a member gave, counted like reactions received: one for each other member's post they reacted to,
    from whose posts they reacted to, so a member's own posts and extra emojis on one post add nothing
    """

    def test_a_saved_row_and_a_member_being_made(self):
        member = hof_wrapped.User(77)
        member.fanOfUsers = {88: 2, 89: 1}
        member.reactionCount = 9

        self.assertEqual(3, hof_wrapped.reactions_given({"fan_of_users": json.dumps({"88": 2, "89": 1}),
                                                         "reaction_count": 9}))
        self.assertEqual(3, hof_wrapped.reactions_given(member))
        self.assertEqual(0, hof_wrapped.reactions_given({"fan_of_users": None}))

    def test_reactions_to_own_posts_count_where_the_server_counts_the_authors_own_reaction(self):
        member = hof_wrapped.User(77)
        member.fanOfUsers = {77: 5, 88: 2}
        row = {"user_id": 77, "fan_of_users": json.dumps({"77": 5, "88": 2})}

        self.assertEqual(2, hof_wrapped.reactions_given(row))
        self.assertEqual(2, hof_wrapped.reactions_given(member))
        self.assertEqual(7, hof_wrapped.reactions_given(row, counts_own=True))
        self.assertEqual(7, hof_wrapped.reactions_given(member, counts_own=True))

    def test_the_server_wrapped_follows_the_servers_setting_for_own_reactions(self):
        rows = [dict(server_wrapped_row(), user_id=77, fan_of_users=json.dumps({"77": 9, "88": 1}),
                     users_fans=json.dumps({"77": 9, "88": 3})),
                dict(server_wrapped_row(), user_id=88, fan_of_users=json.dumps({"77": 3}),
                     users_fans=json.dumps({"77": 1}))]

        def top_fans(embed):
            return next(field.value for field in embed.fields if field.name.startswith("👥 Top Fans"))

        others_only = hof_wrapped.create_server_embed(wrapped_guild(), rows)
        self.assertEqual("**<@88>**: 3 reactions\n**<@77>**: 1 reaction", top_fans(others_only))
        self.assertIn("Total Reactions on HOF Posts: **4**", others_only.description)

        own_included = hof_wrapped.create_server_embed(wrapped_guild(), rows, counts_own=True)
        self.assertEqual("**<@77>**: 10 reactions\n**<@88>**: 3 reactions", top_fans(own_included))
        self.assertIn("Total Reactions on HOF Posts: **13**", own_included.description)

    def test_reads_whether_the_server_counts_the_authors_own_reaction(self):
        """A server counts it unless turned off, as the setting's column defaults to it"""
        for stored, counts in ((True, True), (None, True), (False, False)):
            with self.subTest(stored=stored), \
                    mock.patch.object(hof_wrapped.server_config_repo, "get_parameter_value",
                                      lambda _connection, _guild, name, value=stored: value):
                self.assertIs(counts, hof_wrapped.counts_own_reactions(object(), 1))

    def test_the_server_wrappeds_top_fans_by_reactions_given(self):
        rows = [dict(server_wrapped_row(), user_id=77, reaction_count=50, fan_of_users=json.dumps({"88": 2})),
                dict(server_wrapped_row(), user_id=88, reaction_count=1, fan_of_users=json.dumps({"77": 4, "89": 1})),
                dict(server_wrapped_row(), user_id=89, reaction_count=8, fan_of_users="{}")]

        embed = hof_wrapped.create_server_embed(wrapped_guild(), rows)

        fans = next(field.value for field in embed.fields if field.name.startswith("👥 Top Fans"))
        self.assertEqual("**<@88>**: 5 reactions\n**<@77>**: 2 reactions", fans)


class ServerWrappedEmbedTests(unittest.TestCase):
    """The card posted on every board in December, and what /server_hof_wrapped answers with."""

    JUMP = "[Jump to post](https://discord.com/channels/1/5/6) (9 reactions)"

    def test_ends_on_the_most_reacted_post_with_its_words_and_picture(self):
        embed = hof_wrapped.create_server_embed(wrapped_guild(), [server_wrapped_row()], best_post_message())

        last = embed.fields[-1]
        self.assertEqual("🔥 Most Reacted HOF Post", last.name)
        self.assertEqual(f"> What a goal\n> second line\n{self.JUMP}", last.value)
        self.assertEqual(["https://cdn.example/cat.png"], gallery_urls(
            hof_wrapped.server_wrapped_view(wrapped_guild(), [server_wrapped_row()], best_post_message())))
        self.assertIn(command_refs.HOF_WRAPPED, embed.fields[-2].value)

    def test_only_the_link_without_the_post(self):
        """Gone, out of reach, or /server_hof_wrapped could not read it"""
        embed = hof_wrapped.create_server_embed(wrapped_guild(), [server_wrapped_row()])

        self.assertEqual(self.JUMP, embed.fields[-1].value)
        self.assertEqual([], gallery_urls(hof_wrapped.server_wrapped_view(wrapped_guild(), [server_wrapped_row()])))

    def test_neither_words_nor_picture_from_an_age_restricted_channel(self):
        embed = hof_wrapped.create_server_embed(wrapped_guild(), [server_wrapped_row()], best_post_message(nsfw=True))

        self.assertEqual(self.JUMP, embed.fields[-1].value)
        self.assertEqual([], gallery_urls(hof_wrapped.server_wrapped_view(wrapped_guild(), [server_wrapped_row()],
                                                                          best_post_message(nsfw=True))))

    def test_a_post_without_words_shows_its_picture_and_link(self):
        embed = hof_wrapped.create_server_embed(wrapped_guild(), [server_wrapped_row()], best_post_message(content=""))

        self.assertEqual(self.JUMP, embed.fields[-1].value)
        self.assertEqual(["https://cdn.example/cat.png"], gallery_urls(hof_wrapped.server_wrapped_view(
            wrapped_guild(), [server_wrapped_row()], best_post_message(content=""))))

    def test_the_post_with_the_most_reactions_of_any_member(self):
        rows = [server_wrapped_row(), {**server_wrapped_row(), "user_id": 78, "most_reacted_post_reaction_count": 14,
                                       "most_reacted_post_channel_id": 7, "most_reacted_post_message_id": 8},
                {**server_wrapped_row(), "user_id": 79, "most_reacted_post_reaction_count": 30,
                 "most_reacted_post_channel_id": None}]

        self.assertEqual((7, 8, 14), hof_wrapped.most_reacted_post(rows))
        self.assertIsNone(hof_wrapped.most_reacted_post([{**server_wrapped_row(), "most_reacted_post_reaction_count": 0}]))

    def test_footer_carries_the_brand_and_the_invite_ask(self):
        embed = hof_wrapped.create_server_embed(wrapped_guild(), [server_wrapped_row()])

        self.assertEqual(messages.SERVER_WRAPPED_FOOTER, embed.footer.text)
        self.assertIn("/invite", embed.footer.text)

    def test_still_points_members_to_their_own_wrapped(self):
        embed = hof_wrapped.create_server_embed(wrapped_guild(), [server_wrapped_row()])

        self.assertTrue(any(command_refs.HOF_WRAPPED in field.value for field in embed.fields))

    def test_asks_for_a_review_with_its_link_next_to_the_own_wrapped(self):
        embed = hof_wrapped.create_server_embed(wrapped_guild(), [server_wrapped_row()])

        own = next(field.value for field in embed.fields if command_refs.HOF_WRAPPED in field.value)
        self.assertTrue(own.endswith(messages.REVIEW_ASK))
        self.assertIn(f"({messages.REVIEW_URL})", messages.REVIEW_ASK)

    def test_footer_fits_on_one_line(self):
        self.assertLessEqual(len(messages.SERVER_WRAPPED_FOOTER), 60)


class PostServerWrappedTests(unittest.IsolatedAsyncioTestCase):
    """The manual December run that posts the server Wrapped on each board."""

    async def test_posts_the_card_with_the_install_and_vote_buttons(self):
        sent = []

        class Board(discord.TextChannel):
            def __init__(self):
                self.name = "hall-of-fame"

            def permissions_for(self, _member):
                return types.SimpleNamespace(send_messages=True)

            async def send(self, view=None, allowed_mentions=None):
                sent.append((view, allowed_mentions))

        board = Board()
        guild = wrapped_guild()
        guild.get_channel = lambda _channel_id: board
        fetched = []

        async def fetch_post(_guild, channel_id, message_id):
            fetched.append((channel_id, message_id))
            return best_post_message()

        with mock.patch.object(hof_wrapped.hof_wrapped_repo, "get_all_hof_wrapped_for_guild",
                               return_value=[server_wrapped_row()]), \
                mock.patch.object(hof_wrapped.server_config_repo, "get_parameter_value", return_value=10), \
                mock.patch.object(hof_wrapped.wrapped_card, "fetch_post", fetch_post):
            await hof_wrapped.post_server_wrapped(guild, connection=None)

        self.assertEqual(1, len(sent))
        view, allowed_mentions = sent[0]
        self.assertEqual([(5, 6)], fetched, "the most reacted post is read for its words and picture")
        self.assertEqual(["https://cdn.example/cat.png"], gallery_urls(view))
        self.assertIn(messages.SERVER_WRAPPED_FOOTER, card_text(view))
        self.assertEqual(link_buttons(commands.build_server_wrapped_buttons()), card_buttons(view))
        self.assertEqual(discord.AllowedMentions.none().to_dict(), allowed_mentions.to_dict(),
                         "the card names members, who are not pinged")


class SentViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_views_that_are_sent_are_already_stopped(self):
        """discord.py keeps every unfinished view it sends until restart; a stopped one is still drawn."""
        for build in (commands.build_help_view, commands.build_vote_view, commands.build_invite_view,
                      commands.build_check_setup_view, commands.build_welcome_view):
            with self.subTest(view=build.__name__):
                self.assertTrue(build().is_finished())

    async def test_the_registered_troubleshoot_view_is_running(self):
        """The one main registers with bot.add_view answers every press, so it must not be stopped."""
        self.assertFalse(commands.SetupCheckView().is_finished())
