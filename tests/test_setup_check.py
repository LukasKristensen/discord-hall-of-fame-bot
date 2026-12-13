"""Tests for the setup check behind /troubleshoot, the welcome message button and the report on join.

The check exists because a board that never posts looks the same as a server where nobody reacts. So
the tests are about telling apart the channels the bot is wrongly locked out of from the staff channels
it is left out of on purpose, naming the role that fixes it, and flagging the settings that make
posting impossible. Channels Discord hides from the bot cannot be told apart, so they are counted on
their own instead of being judged by the stand-in permissions Discord sends for them.
"""

import datetime
import types
import unittest
from datetime import timezone

import discord

import commands
import setup_check
from enums import calculation_method_type, command_refs
from translations import messages

GUILD_ID = 1
BOARD_ID = 999
NOW = datetime.datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)


def perms(view=True, history=True, **others):
    values = dict(view_channel=view, read_message_history=history, send_messages=True, embed_links=True,
                  manage_messages=True)
    values.update(others)
    return types.SimpleNamespace(**values)


class FakeRole:
    def __init__(self, role_id, name="role", position=1, managed=False, **permissions):
        self.id = role_id
        self.name = name
        self.position = position
        self.managed = managed
        self.permissions = types.SimpleNamespace(**permissions)
        self.mention = f"<@&{role_id}>"

    def __hash__(self):
        return hash(self.id)

    def __eq__(self, other):
        return isinstance(other, FakeRole) and other.id == self.id


class FakeChannel:
    """A channel with permissions per target. Anything not named reads the channel."""

    def __init__(self, channel_id, kind=discord.ChannelType.text, bot=None, everyone=None, roles=None,
                 obfuscated=False, nsfw=False):
        self.id = channel_id
        self.type = kind
        self.mention = f"<#{channel_id}>"
        self.bot = bot or perms()
        self.everyone = everyone or perms()
        self.roles = roles or {}
        self.flags = types.SimpleNamespace(value=setup_check.CHANNEL_OBFUSCATED if obfuscated else 0)
        self.nsfw = nsfw

    def is_nsfw(self):
        return self.nsfw

    def overwrites_for(self, role):
        """An overwrite allowing View Channel for each role given its own permissions here"""
        granted = role.id in self.roles and self.roles[role.id].view_channel
        return types.SimpleNamespace(view_channel=True if granted else None)

    def permissions_for(self, target):
        if target == "bot":
            return self.bot
        if isinstance(target, FakeRole):
            if target.id == GUILD_ID:
                return self.everyone
            return self.roles.get(target.id, self.everyone)
        raise AssertionError(f"Unexpected permission target {target}")


class FakeGuild:
    def __init__(self, channels=(), roles=(), member_count=50, joined_at=None, features=()):
        self.id = GUILD_ID
        self.features = list(features)
        self.default_role = FakeRole(GUILD_ID, "@everyone", position=0)
        self.roles = [self.default_role, *roles]
        self.channels = list(channels)
        self.member_count = member_count
        self.me = "bot"
        if joined_at is not None:
            self.me = BotMember(joined_at)


class BotMember(str):
    """The bot's member, compared as "bot" by the fakes, with a join date."""

    def __new__(cls, joined_at):
        member = super().__new__(cls, "bot")
        member.joined_at = joined_at
        return member


def server_config(**overrides):
    values = dict(allow_messages_in_hof_channel=False, custom_emoji_check_logic=False, whitelisted_emojis=[],
                  reaction_threshold=5, include_author_in_reaction_calculation=True,
                  reaction_count_calculation_method=calculation_method_type.MOST_REACTIONS_ON_EMOJI)
    values.update(overrides)
    return types.SimpleNamespace(**values)


HIDDEN = perms(view=False)


def obfuscated_channel(channel_id, roles=None):
    """A channel the bot cannot view, as Discord sends it: flagged, with only an @everyone deny"""
    return FakeChannel(channel_id, bot=HIDDEN, everyone=HIDDEN, roles=roles, obfuscated=True)


class ChannelVisibilityTests(unittest.TestCase):
    def test_counts_every_channel_the_bot_reads(self):
        guild = FakeGuild(channels=[FakeChannel(1), FakeChannel(2), FakeChannel(3, discord.ChannelType.voice)])
        visibility = setup_check.channel_visibility(guild, BOARD_ID)

        self.assertEqual(3, len(visibility.readable))
        self.assertEqual(3, visibility.total)
        self.assertEqual([], visibility.blocked)

    def test_leaves_out_the_board_and_channels_nobody_reacts_in(self):
        guild = FakeGuild(channels=[FakeChannel(BOARD_ID), FakeChannel(1),
                                    FakeChannel(2, discord.ChannelType.category)])
        self.assertEqual(1, setup_check.channel_visibility(guild, BOARD_ID).total)

    def test_a_channel_open_to_everyone_but_not_the_bot_is_blocked(self):
        guild = FakeGuild(channels=[FakeChannel(1, bot=HIDDEN)])
        visibility = setup_check.channel_visibility(guild, BOARD_ID)

        self.assertEqual([1], [channel.id for channel in visibility.blocked])

    def test_viewing_without_reading_history_is_not_enough(self):
        """The reaction arrives, but the message it is on cannot be fetched."""
        guild = FakeGuild(channels=[FakeChannel(1, bot=perms(history=False))])
        self.assertEqual(1, len(setup_check.channel_visibility(guild, BOARD_ID).blocked))

    def test_a_channel_behind_a_member_role_is_blocked_and_names_the_role(self):
        member = FakeRole(10, "Member", position=3)
        channels = [FakeChannel(channel_id, bot=HIDDEN, everyone=HIDDEN, roles={10: perms()})
                    for channel_id in (1, 2)]
        visibility = setup_check.channel_visibility(FakeGuild(channels=channels, roles=[member]), BOARD_ID)

        self.assertEqual(2, len(visibility.blocked))
        self.assertEqual(member, visibility.suggested_role)
        self.assertEqual(2, visibility.suggested_role_opens)

    def test_a_staff_only_channel_is_private_rather_than_blocked(self):
        moderator = FakeRole(20, "Mod", position=5, manage_messages=True)
        channel = FakeChannel(1, bot=HIDDEN, everyone=HIDDEN, roles={20: perms()})
        visibility = setup_check.channel_visibility(FakeGuild(channels=[channel], roles=[moderator]), BOARD_ID)

        self.assertEqual([], visibility.blocked)
        self.assertEqual(1, len(visibility.private))
        self.assertIsNone(visibility.suggested_role)

    def test_a_role_without_an_overwrite_is_never_suggested(self):
        """A channel @everyone sees, with the bot shut out, stays shut for any role that has no allow there."""
        member = FakeRole(10, "Member", position=3)
        channel = FakeChannel(1, bot=HIDDEN)
        visibility = setup_check.channel_visibility(FakeGuild(channels=[channel], roles=[member]), BOARD_ID)

        self.assertEqual(1, len(visibility.blocked))
        self.assertIsNone(visibility.suggested_role)

    def test_another_bots_role_is_never_suggested(self):
        other_bot = FakeRole(30, "Other bot", managed=True)
        channel = FakeChannel(1, bot=HIDDEN, everyone=HIDDEN, roles={30: perms()})
        visibility = setup_check.channel_visibility(FakeGuild(channels=[channel], roles=[other_bot]), BOARD_ID)

        self.assertEqual(1, len(visibility.private))

    def test_suggests_the_role_that_opens_the_most_channels(self):
        member = FakeRole(10, "Member", position=2)
        artist = FakeRole(11, "Artist", position=4)
        channels = [FakeChannel(1, bot=HIDDEN, everyone=HIDDEN, roles={10: perms(), 11: perms()}),
                    FakeChannel(2, bot=HIDDEN, everyone=HIDDEN, roles={10: perms()})]
        visibility = setup_check.channel_visibility(FakeGuild(channels=channels, roles=[member, artist]), BOARD_ID)

        self.assertEqual(member, visibility.suggested_role)

    def test_skips_the_role_analysis_on_a_huge_server(self):
        roles = [FakeRole(100 + index, position=index) for index in range(250)]
        channels = [FakeChannel(index, bot=HIDDEN, everyone=HIDDEN, roles={100: perms()}) for index in range(100)]
        visibility = setup_check.channel_visibility(FakeGuild(channels=channels, roles=roles), BOARD_ID)

        self.assertIsNone(visibility.suggested_role)
        self.assertEqual(100, len(visibility.private))

    def test_a_channel_discord_hides_is_counted_apart(self):
        """Its stand-in permissions would make a members' channel look like a staff one."""
        member = FakeRole(10, "Member", position=3)
        visibility = setup_check.channel_visibility(
            FakeGuild(channels=[FakeChannel(1), obfuscated_channel(2)], roles=[member]), BOARD_ID)

        self.assertEqual([2], [channel.id for channel in visibility.hidden])
        self.assertEqual([], visibility.blocked)
        self.assertEqual([], visibility.private)
        self.assertEqual(2, visibility.total)
        self.assertIsNone(visibility.suggested_role)

    def test_a_hidden_channel_is_never_judged_by_its_permissions(self):
        member = FakeRole(10, "Member", position=3)
        channel = obfuscated_channel(1, roles={10: perms()})
        visibility = setup_check.channel_visibility(FakeGuild(channels=[channel], roles=[member]), BOARD_ID)

        self.assertEqual(1, len(visibility.hidden))
        self.assertIsNone(visibility.suggested_role)

    def test_a_channel_the_bot_views_without_history_is_still_judged(self):
        """Discord only hides channels the bot cannot view, so this one keeps its real permissions."""
        member = FakeRole(10, "Member", position=3)
        channels = [obfuscated_channel(1),
                    FakeChannel(2, bot=perms(history=False), everyone=HIDDEN, roles={10: perms()})]
        visibility = setup_check.channel_visibility(FakeGuild(channels=channels, roles=[member]), BOARD_ID)

        self.assertEqual([1], [channel.id for channel in visibility.hidden])
        self.assertEqual([2], [channel.id for channel in visibility.blocked])
        self.assertEqual(member, visibility.suggested_role)
        self.assertEqual(1, visibility.suggested_role_opens)

    def test_a_channel_without_flags_is_never_hidden(self):
        channel = FakeChannel(1, bot=HIDDEN)
        del channel.flags
        self.assertEqual(1, len(setup_check.channel_visibility(FakeGuild(channels=[channel]), BOARD_ID).blocked))


class ChannelFindingTests(unittest.TestCase):
    def test_all_readable_is_fine(self):
        visibility = setup_check.ChannelVisibility(readable=[FakeChannel(1)], blocked=[], private=[])
        [finding] = setup_check.channel_findings(visibility)

        self.assertEqual(setup_check.OK, finding.level)
        self.assertEqual("Reads 1 of 1 channels", finding.title)

    def test_blocked_channels_are_listed_with_the_role_fix(self):
        visibility = setup_check.ChannelVisibility(readable=[FakeChannel(1), FakeChannel(4)], blocked=[FakeChannel(2)],
                                                   private=[FakeChannel(3)], suggested_role=FakeRole(10),
                                                   suggested_role_opens=1)
        [finding] = setup_check.channel_findings(visibility)

        self.assertEqual(setup_check.WARN, finding.level)
        self.assertEqual("Reads 2 of 4 channels", finding.title)
        self.assertIn("<#2>", finding.detail)
        self.assertIn("<@&10>", finding.detail)
        self.assertIn("1 more is hidden", finding.detail)
        self.assertIn("role opens it.", finding.detail)

    def test_a_role_that_opens_some_of_the_channels_says_how_many(self):
        visibility = setup_check.ChannelVisibility(readable=[FakeChannel(n) for n in range(10, 20)],
                                                   blocked=[FakeChannel(2), FakeChannel(3)],
                                                   private=[FakeChannel(4), FakeChannel(5)], suggested_role=FakeRole(10),
                                                   suggested_role_opens=1)
        [finding] = setup_check.channel_findings(visibility)

        self.assertIn("role opens 1 of these 2.", finding.detail)
        self.assertIn("2 more are hidden", finding.detail)

    def test_a_role_that_opens_every_channel_says_all_of_them(self):
        visibility = setup_check.ChannelVisibility(readable=[FakeChannel(1)], blocked=[FakeChannel(2), FakeChannel(3)],
                                                   private=[], suggested_role=FakeRole(10), suggested_role_opens=2)
        [finding] = setup_check.channel_findings(visibility)

        self.assertIn("role opens all of them.", finding.detail)

    def test_a_few_private_channels_are_no_problem(self):
        visibility = setup_check.ChannelVisibility(readable=[FakeChannel(1), FakeChannel(2)], blocked=[],
                                                   private=[FakeChannel(3)])
        [finding] = setup_check.channel_findings(visibility)

        self.assertEqual(setup_check.OK, finding.level)
        self.assertIn("<#3>", finding.detail)

    def test_reading_fewer_than_half_is_a_warning_even_when_they_look_private(self):
        """A new server where only the owner sees the channels looks private, but is rarely meant to be."""
        visibility = setup_check.ChannelVisibility(readable=[FakeChannel(1)], blocked=[],
                                                   private=[FakeChannel(2), FakeChannel(3), FakeChannel(4)])
        [finding] = setup_check.channel_findings(visibility)

        self.assertEqual(setup_check.WARN, finding.level)
        self.assertEqual("Reads 1 of 4 channels", finding.title)
        self.assertIn("<#2> <#3> <#4>", finding.detail)

    def test_half_is_still_fine(self):
        visibility = setup_check.ChannelVisibility(readable=[FakeChannel(1)], blocked=[], private=[FakeChannel(2)])
        self.assertEqual(setup_check.OK, setup_check.channel_findings(visibility)[0].level)

    def test_a_server_without_channels_is_fine(self):
        visibility = setup_check.ChannelVisibility(readable=[], blocked=[], private=[])
        self.assertEqual(setup_check.OK, setup_check.channel_findings(visibility)[0].level)

    def test_a_few_hidden_channels_are_listed_without_a_warning(self):
        visibility = setup_check.ChannelVisibility(readable=[FakeChannel(1), FakeChannel(2)], blocked=[],
                                                   private=[], hidden=[FakeChannel(3)])
        [finding] = setup_check.channel_findings(visibility)

        self.assertEqual(setup_check.OK, finding.level)
        self.assertEqual("Reads 2 of 3 channels", finding.title)
        self.assertIn(messages.CHECK_CHANNELS_HIDDEN.format(channels="<#3>"), finding.detail)

    def test_mostly_hidden_channels_are_a_warning(self):
        visibility = setup_check.ChannelVisibility(readable=[FakeChannel(1)], blocked=[], private=[],
                                                   hidden=[FakeChannel(2), FakeChannel(3), FakeChannel(4)])
        [finding] = setup_check.channel_findings(visibility)

        self.assertEqual(setup_check.WARN, finding.level)
        self.assertEqual("Reads 1 of 4 channels", finding.title)
        self.assertIn(messages.CHECK_CHANNELS_HIDDEN_MOSTLY.format(channels="<#2> <#3> <#4>"), finding.detail)

    def test_a_long_list_is_cut_short(self):
        listed = setup_check.list_channels([FakeChannel(index) for index in range(15)])

        self.assertEqual(10, listed.count("<#"))
        self.assertIn("and 5 more", listed)


class BoardFindingTests(unittest.TestCase):
    def test_a_missing_board_fails(self):
        [finding] = setup_check.board_findings(None, "bot", False)

        self.assertEqual(setup_check.FAIL, finding.level)
        self.assertIn(command_refs.SET_HALL_OF_FAME_CHANNEL, finding.detail)

    def test_names_every_missing_permission(self):
        board = FakeChannel(BOARD_ID, bot=perms(embed_links=False, send_messages=False))
        [finding] = setup_check.board_findings(board, "bot", False)

        self.assertEqual(setup_check.FAIL, finding.level)
        self.assertIn("Send Messages, Embed Links", finding.detail)

    def test_warns_when_the_bot_cannot_remove_chat(self):
        board = FakeChannel(BOARD_ID, bot=perms(manage_messages=False))
        levels = [finding.level for finding in setup_check.board_findings(board, "bot", False)]

        self.assertEqual([setup_check.OK, setup_check.WARN], levels)

    def test_manage_messages_is_not_needed_when_chat_is_allowed(self):
        board = FakeChannel(BOARD_ID, bot=perms(manage_messages=False))
        levels = [finding.level for finding in setup_check.board_findings(board, "bot", True)]

        self.assertEqual([setup_check.OK], levels)


class RuleFindingTests(unittest.TestCase):
    def test_an_empty_whitelist_in_whitelist_mode_is_only_worth_knowing(self):
        """Every emoji counts while the whitelist is empty, so nothing is blocked."""
        [finding] = setup_check.rule_findings(server_config(custom_emoji_check_logic=True), 50)
        self.assertEqual(setup_check.INFO, finding.level)
        self.assertIn("every emoji counts", finding.detail)

    def test_a_whitelist_with_emojis_is_fine(self):
        self.assertEqual([], setup_check.rule_findings(
            server_config(custom_emoji_check_logic=True, whitelisted_emojis=["😂"]), 50))

    def test_fails_when_no_whitelist_entry_can_match(self):
        """Shortcodes stored as text match no reaction, so with nothing else listed no reaction counts."""
        config = server_config(custom_emoji_check_logic=True, whitelisted_emojis=[":fire:", ":star: :skull:"])
        [finding] = setup_check.rule_findings(config, 50)

        self.assertEqual(setup_check.FAIL, finding.level)
        self.assertIn("`:fire:`", finding.detail)
        self.assertIn(command_refs.CLEAR_WHITELIST, finding.detail)

    def test_warns_about_some_entries_that_never_match(self):
        config = server_config(custom_emoji_check_logic=True, whitelisted_emojis=["🔥", ":skull:"])
        [finding] = setup_check.rule_findings(config, 50)

        self.assertEqual(setup_check.WARN, finding.level)
        self.assertIn("`:skull:`", finding.detail)
        self.assertNotIn("🔥", finding.detail)

    def test_dead_entries_do_not_matter_while_every_emoji_counts(self):
        config = server_config(custom_emoji_check_logic=False, whitelisted_emojis=[":fire:"])

        self.assertEqual([], setup_check.rule_findings(config, 50))

    def test_warns_about_a_threshold_above_the_member_count(self):
        [finding] = setup_check.rule_findings(server_config(reaction_threshold=12), 8)

        self.assertEqual(setup_check.WARN, finding.level)
        self.assertIn("12", finding.detail)

    def test_total_reactions_can_pass_the_member_count(self):
        config = server_config(reaction_threshold=12,
                               reaction_count_calculation_method=calculation_method_type.TOTAL_REACTIONS)
        self.assertEqual([], setup_check.rule_findings(config, 8))

    def test_an_unknown_member_count_is_not_flagged(self):
        self.assertEqual([], setup_check.rule_findings(server_config(reaction_threshold=12), None))

    def test_a_threshold_of_every_member_can_be_reached_when_the_author_counts(self):
        self.assertEqual([], setup_check.rule_findings(server_config(reaction_threshold=8), 8))

    def test_without_the_authors_reaction_every_member_is_one_too_many(self):
        """The author's own reaction does not count, so the other members are the most a message can get."""
        config = server_config(reaction_threshold=8, include_author_in_reaction_calculation=False)
        [finding] = setup_check.rule_findings(config, 8)

        self.assertEqual(setup_check.WARN, finding.level)
        self.assertIn(command_refs.INCLUDE_AUTHORS_REACTION, finding.detail)

    def test_without_the_authors_reaction_one_below_the_member_count_is_fine(self):
        config = server_config(reaction_threshold=7, include_author_in_reaction_calculation=False)

        self.assertEqual([], setup_check.rule_findings(config, 8))


class ActivityFindingTests(unittest.TestCase):
    @staticmethod
    def activity(total=0, latest=None, today=0):
        return {"total": total, "latest": latest, "today": today}

    def test_no_posts_shortly_after_joining_is_only_noted(self):
        [finding] = setup_check.activity_findings(self.activity(), 5, NOW - datetime.timedelta(days=2), 100, NOW)
        self.assertEqual(setup_check.INFO, finding.level)

    def test_no_posts_after_a_week_suggests_a_lower_threshold(self):
        [finding] = setup_check.activity_findings(self.activity(), 5, NOW - datetime.timedelta(days=10), 100, NOW)

        self.assertEqual(setup_check.WARN, finding.level)
        self.assertIn(command_refs.SET_REACTION_THRESHOLD, finding.detail)

    def test_shows_the_last_post(self):
        latest = NOW - datetime.timedelta(days=1)
        [finding] = setup_check.activity_findings(self.activity(total=40, latest=latest), 5, None, 100, NOW)

        self.assertEqual(setup_check.INFO, finding.level)
        self.assertIn(f"<t:{int(latest.timestamp())}:R>", finding.detail)
        self.assertIn("40 in total", finding.detail)

    def test_reads_a_stored_time_without_a_zone_as_utc(self):
        latest = datetime.datetime(2026, 10, 17, 12, 0)
        [finding] = setup_check.activity_findings(self.activity(total=1, latest=latest), 5, None, 100, NOW)

        self.assertIn(f"<t:{int(latest.replace(tzinfo=timezone.utc).timestamp())}:R>", finding.detail)

    def test_a_quiet_month_is_a_warning(self):
        latest = NOW - datetime.timedelta(days=45)
        [finding] = setup_check.activity_findings(self.activity(total=3, latest=latest), 5, None, 100, NOW)
        self.assertEqual(setup_check.WARN, finding.level)

    def test_warns_when_the_daily_limit_is_reached(self):
        findings = setup_check.activity_findings(self.activity(total=500, latest=NOW, today=100), 5, None, 100, NOW)
        self.assertEqual(messages.CHECK_DAILY_LIMIT_TITLE, findings[0].title)


class CheckServerTests(unittest.TestCase):
    def test_a_healthy_server_has_no_problems(self):
        guild = FakeGuild(channels=[FakeChannel(1)], joined_at=NOW - datetime.timedelta(days=60))
        findings = setup_check.check_server(guild, FakeChannel(BOARD_ID), server_config(),
                                            {"total": 10, "latest": NOW, "today": 1}, 100, NOW)

        self.assertEqual([], setup_check.problems(findings))

    def test_the_join_check_needs_no_database(self):
        guild = FakeGuild(channels=[FakeChannel(1, bot=HIDDEN)])
        findings = setup_check.join_findings(guild, FakeChannel(BOARD_ID), False)

        self.assertEqual(1, len(setup_check.problems(findings)))

    def test_the_join_check_notes_age_restricted_channels_without_calling_them_a_problem(self):
        guild = FakeGuild(channels=[FakeChannel(1), FakeChannel(2, nsfw=True)])
        findings = setup_check.join_findings(guild, FakeChannel(BOARD_ID), False)

        self.assertIn(messages.CHECK_AGE_RESTRICTED_TITLE, [finding.title for finding in findings])
        self.assertEqual([], setup_check.problems(findings))


class WebPresenceFindingTests(unittest.TestCase):
    """A Discoverable server's public channels can reach the web, and a repost is the bot's message."""

    def test_notes_a_public_board_in_a_discoverable_server(self):
        guild = FakeGuild(features=["DISCOVERABLE", "COMMUNITY"])
        [finding] = setup_check.web_presence_findings(guild, FakeChannel(BOARD_ID))

        self.assertEqual(setup_check.INFO, finding.level)
        self.assertEqual(messages.CHECK_WEB_PRESENCE.format(board=f"<#{BOARD_ID}>"), finding.detail)

    def test_says_nothing_in_a_server_that_is_not_discoverable(self):
        guild = FakeGuild(features=["COMMUNITY"])
        self.assertEqual([], setup_check.web_presence_findings(guild, FakeChannel(BOARD_ID)))

    def test_says_nothing_when_the_board_is_not_public(self):
        """Only channels everyone can see take part."""
        guild = FakeGuild(features=["DISCOVERABLE"])
        board = FakeChannel(BOARD_ID, everyone=HIDDEN)
        self.assertEqual([], setup_check.web_presence_findings(guild, board))

    def test_says_nothing_without_a_board(self):
        self.assertEqual([], setup_check.web_presence_findings(FakeGuild(features=["DISCOVERABLE"]), None))

    def test_a_guild_without_features_is_not_discoverable(self):
        guild = FakeGuild()
        del guild.features
        self.assertEqual([], setup_check.web_presence_findings(guild, FakeChannel(BOARD_ID)))

    def test_troubleshoot_shows_it_without_calling_it_a_problem(self):
        guild = FakeGuild(channels=[FakeChannel(1)], joined_at=NOW - datetime.timedelta(days=60),
                          features=["DISCOVERABLE"])
        findings = setup_check.check_server(guild, FakeChannel(BOARD_ID), server_config(),
                                            {"total": 10, "latest": NOW, "today": 1}, 100, NOW)

        self.assertIn(messages.CHECK_WEB_PRESENCE_TITLE, [finding.title for finding in findings])
        self.assertEqual([], setup_check.problems(findings))

    def test_the_public_note_on_join_leaves_it_out(self):
        """The join note is posted on the board, so it only carries what stops posts."""
        guild = FakeGuild(channels=[FakeChannel(1)], features=["DISCOVERABLE"])
        findings = setup_check.join_findings(guild, FakeChannel(BOARD_ID), False)
        self.assertNotIn(messages.CHECK_WEB_PRESENCE_TITLE, [finding.title for finding in findings])


class AgeRestrictedFindingTests(unittest.TestCase):
    """Messages there stay off a board that is not age-restricted, which an admin may not expect."""

    def visibility(self, *channels):
        return setup_check.ChannelVisibility(readable=list(channels), blocked=[], private=[])

    def test_lists_the_age_restricted_channels_the_board_leaves_out(self):
        visibility = self.visibility(FakeChannel(1, nsfw=True), FakeChannel(2))
        [finding] = setup_check.age_restricted_findings(visibility, FakeChannel(BOARD_ID))

        self.assertEqual(setup_check.INFO, finding.level)
        self.assertEqual(messages.CHECK_AGE_RESTRICTED.format(channels="<#1>", board=f"<#{BOARD_ID}>"),
                         finding.detail)

    def test_says_nothing_when_the_board_is_age_restricted_too(self):
        visibility = self.visibility(FakeChannel(1, nsfw=True))
        self.assertEqual([], setup_check.age_restricted_findings(visibility, FakeChannel(BOARD_ID, nsfw=True)))

    def test_says_nothing_without_age_restricted_channels(self):
        self.assertEqual([], setup_check.age_restricted_findings(self.visibility(FakeChannel(1)), FakeChannel(BOARD_ID)))

    def test_says_nothing_without_a_board(self):
        """The missing board is the finding that matters then."""
        visibility = self.visibility(FakeChannel(1, nsfw=True))
        self.assertEqual([], setup_check.age_restricted_findings(visibility, None))

    def test_a_channel_without_the_check_is_not_age_restricted(self):
        self.assertFalse(setup_check.is_age_restricted(types.SimpleNamespace()))
        self.assertFalse(setup_check.is_age_restricted(None))


class BuildEmbedTests(unittest.TestCase):
    def test_says_all_is_well(self):
        embed = setup_check.build_embed([setup_check.Finding(setup_check.OK, "Board", "Posting to #board.")])

        self.assertEqual(messages.CHECK_SUMMARY_OK, embed.description)
        self.assertEqual(discord.Color.green(), embed.color)
        self.assertEqual("✅ Board", embed.fields[0].name)

    def test_counts_the_problems(self):
        embed = setup_check.build_embed([setup_check.Finding(setup_check.WARN, "a", "x"),
                                         setup_check.Finding(setup_check.FAIL, "b", "y")])

        self.assertIn("2 things", embed.description)
        self.assertEqual(discord.Color.red(), embed.color)

    def test_keeps_a_field_within_the_embed_limit(self):
        embed = setup_check.build_embed([setup_check.Finding(setup_check.WARN, "a", "x" * 2000)])
        self.assertEqual(1024, len(embed.fields[0].value))


class SetupCheckViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_welcome_view_survives_a_restart(self):
        """A persistent view is what lets the button keep working on welcome messages from earlier boots."""
        view = commands.build_welcome_view()

        self.assertTrue(view.is_persistent())
        self.assertEqual(commands.CHECK_SETUP_CUSTOM_ID, view.children[0].custom_id)
        self.assertEqual(messages.TROUBLESHOOT_BUTTON, view.children[0].label)

    async def test_the_config_buttons_are_answered_by_the_same_registered_view(self):
        view = commands.build_check_setup_view()

        self.assertTrue(view.is_persistent())
        self.assertEqual([commands.CHECK_SETUP_CUSTOM_ID, commands.SETTINGS_CUSTOM_ID],
                         [button.custom_id for button in view.children])

    async def test_the_join_note_offers_only_troubleshoot(self):
        """It is about what stops posts, which the settings form cannot fix."""
        view = commands.build_check_setup_view(with_settings=False)

        self.assertEqual([commands.CHECK_SETUP_CUSTOM_ID], [button.custom_id for button in view.children])

    async def test_the_registered_view_answers_the_settings_button_on_every_message(self):
        """Presses are matched on the custom_id, so the welcome message's Set up is answered as well."""
        registered = commands.SetupCheckView(commands.SUPPORT_SERVER_LINK, commands.VOTE_LINK)
        welcome = commands.build_welcome_view()

        self.assertIn(commands.SETTINGS_CUSTOM_ID, [item.custom_id for item in registered.children])
        self.assertEqual(messages.SETTINGS_SET_UP_BUTTON, welcome.children[1].label)
        self.assertEqual(commands.SETTINGS_CUSTOM_ID, welcome.children[1].custom_id)

    async def test_a_press_of_the_settings_button_opens_the_registered_form(self):
        opened = []

        async def handler(interaction):
            opened.append(interaction)

        original = commands.settings_form_handler
        commands.settings_form_handler = handler
        self.addCleanup(setattr, commands, "settings_form_handler", original)

        await commands.build_welcome_view().children[1].callback("interaction")
        self.assertEqual(["interaction"], opened)

    async def test_a_press_runs_the_registered_check(self):
        pressed = []

        async def handler(interaction):
            pressed.append(interaction)

        original = commands.setup_check_handler
        commands.setup_check_handler = handler
        self.addCleanup(setattr, commands, "setup_check_handler", original)

        await commands.build_welcome_view().children[0].callback("interaction")
        self.assertEqual(["interaction"], pressed)
