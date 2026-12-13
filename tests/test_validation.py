"""Tests for the checks on what members type into commands.

The whitelist is compared against ``str(reaction.emoji)`` on every reaction, so an entry that is not
exactly how Discord writes an emoji never matches anything, and the server quietly stops counting.
/whitelist_emoji therefore turns shortcodes such as :fire: into the emoji, splits several emojis typed
at once, and refuses anything that is not an emoji.
"""

import unittest

import emoji_shortcodes
import validation

def emojis(raw, custom_emojis=None):
    return [piece.emoji for piece in validation.parse_emojis(raw, custom_emojis)]


def problems(raw, custom_emojis=None):
    return [(piece.typed, piece.problem) for piece in validation.parse_emojis(raw, custom_emojis)
            if piece.problem is not None]


class NormalizeEmojiTests(unittest.TestCase):
    def test_trims_surrounding_whitespace(self):
        self.assertEqual("🔥", validation.normalize_emoji("  🔥 "))

    def test_refuses_nothing(self):
        self.assertIsNone(validation.normalize_emoji("   "))

    def test_refuses_none(self):
        self.assertIsNone(validation.normalize_emoji(None))


class ParseEmojisTests(unittest.TestCase):
    def test_keeps_a_standard_emoji(self):
        self.assertEqual(["🔥"], emojis("  🔥 "))

    def test_keeps_a_custom_emoji_tag(self):
        self.assertEqual(["<:pepe:123456789012345678>", "<a:dance:123456789012345679>"],
                         emojis("<:pepe:123456789012345678> <a:dance:123456789012345679>"))

    def test_turns_a_shortcode_into_its_emoji(self):
        self.assertEqual(["🔥"], emojis(":fire:"))

    def test_shortcodes_ignore_case(self):
        self.assertEqual(["👍"], emojis(":ThumbsUp:"))

    def test_gives_text_style_emojis_the_variation_selector_discord_sends(self):
        """Discord reports ❤️ as U+2764 U+FE0F on a reaction, so the bare U+2764 would never match."""
        self.assertEqual(["\u2764\ufe0f"], emojis(":heart:"))

    def test_splits_several_shortcodes_typed_at_once(self):
        """Stored as one entry, this text would match no reaction."""
        self.assertEqual(["⭐", "🔥", "💀"], emojis(":star: :fire: :skull:"))

    def test_splits_shortcodes_typed_without_spaces(self):
        self.assertEqual(["⭐", "🔥"], emojis(":star::fire:"))

    def test_splits_emojis_typed_without_spaces(self):
        self.assertEqual(["🔥", "😂", "<:pepe:123456789012345678>"], emojis("🔥😂<:pepe:123456789012345678>"))

    def test_splits_on_commas(self):
        self.assertEqual(["🔥", "😂"], emojis("🔥, 😂"))

    def test_keeps_joined_emojis_flags_keycaps_and_skin_tones_whole(self):
        typed = ["\u2764\ufe0f\u200d🔥", "🇩🇰", "1\ufe0f\u20e3", "👍🏽", "👨\u200d👩\u200d👧",
                 "🏴\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f"]
        self.assertEqual(typed, emojis(" ".join(typed)))
        self.assertEqual(typed, emojis("".join(typed)))

    def test_refuses_text_that_is_not_an_emoji(self):
        self.assertEqual([("fire", validation.NOT_AN_EMOJI)], problems("fire"))

    def test_refuses_a_broken_custom_emoji_tag_whole(self):
        self.assertEqual([("<:pepe:>", validation.NOT_AN_EMOJI)], problems("<:pepe:>"))

    def test_keeps_the_emojis_around_text_that_is_not_one(self):
        self.assertEqual(["🔥", None, "😂"], emojis("🔥 hello 😂"))

    def test_marks_an_unknown_shortcode(self):
        self.assertEqual([(":not_a_real_emoji:", validation.UNKNOWN_SHORTCODE)], problems(":not_a_real_emoji:"))

    def test_marks_a_custom_emoji_typed_without_its_id(self):
        """The ID is what a reaction carries, and a typed :name: does not have it."""
        self.assertEqual([(":pepe:", validation.UNKNOWN_SHORTCODE)], problems(":pepe:"))

    def test_finds_a_custom_emoji_of_the_server_typed_by_name(self):
        self.assertEqual(["<:pepe:123456789012345678>"],
                         emojis(":pepe:", {"pepe": "<:pepe:123456789012345678>"}))

    def test_a_standard_shortcode_wins_over_a_custom_emoji_of_the_same_name(self):
        self.assertEqual(["🔥"], emojis(":fire:", {"fire": "<:fire:123456789012345678>"}))

    def test_nothing_typed_is_nothing_parsed(self):
        self.assertEqual([], validation.parse_emojis("  "))
        self.assertEqual([], validation.parse_emojis(None))


class ShortcodeTableTests(unittest.TestCase):
    def test_every_shortcode_is_one_emoji(self):
        for name, emoji in emoji_shortcodes.SHORTCODES.items():
            with self.subTest(name=name):
                self.assertTrue(validation.is_single_emoji(emoji))
                self.assertEqual([emoji], emojis(f":{name}:"))

    def test_names_are_lowercase(self):
        """Lookups lower the typed name, so a capital letter here could never be found."""
        for name in emoji_shortcodes.SHORTCODES:
            self.assertEqual(name.lower(), name)

class ConvertStoredShortcodesTests(unittest.TestCase):
    """A stored whitelist is converted when the bot starts, so shortcode text matches reactions."""

    def test_turns_each_shortcode_entry_into_the_emoji(self):
        self.assertEqual(["\U0001F525", "\u2764\ufe0f"],
                         validation.convert_stored_shortcodes([":fire:", ":heart:"]))

    def test_splits_an_entry_of_several_shortcodes(self):
        self.assertEqual(["\U0001F525", "\u2B50", "\U0001F602"],
                         validation.convert_stored_shortcodes([":fire: :star:,:joy:"]))

    def test_keeps_each_emoji_once_in_the_order_stored(self):
        self.assertEqual(["\U0001F525", "\u2B50"],
                         validation.convert_stored_shortcodes(["\U0001F525", ":star: :fire:", ":star:"]))

    def test_leaves_a_whitelist_of_emojis_as_it_is(self):
        whitelist = ["\U0001F525", "\u2764\ufe0f", "<:pepe:123456789012345678>"]

        self.assertEqual(whitelist, validation.convert_stored_shortcodes(whitelist))

    def test_an_unknown_shortcode_stays_as_it_is(self):
        self.assertEqual([":not_an_emoji_name:", "\U0001F525"],
                         validation.convert_stored_shortcodes([":not_an_emoji_name: :fire:"]))

    def test_a_custom_emoji_by_name_resolves_through_the_server(self):
        custom = {"pepe": "<:pepe:123456789012345678>"}

        self.assertEqual(["<:pepe:123456789012345678>"], validation.convert_stored_shortcodes([":pepe:"], custom))

    def test_entries_that_are_not_only_shortcodes_are_kept(self):
        whitelist = ["fire", ":fire:abc", "\U0001F525\U0001F602"]

        self.assertEqual(whitelist, validation.convert_stored_shortcodes(whitelist))

    def test_converting_twice_changes_nothing(self):
        once = validation.convert_stored_shortcodes([":fire: :heart:", ":unknown_name:"])

        self.assertEqual(once, validation.convert_stored_shortcodes(once))


class DeadWhitelistEntriesTests(unittest.TestCase):
    def test_finds_entries_that_can_never_match(self):
        whitelist = ["🔥", ":fire:", ":star: :fire:", "🔥😂", "fire", "<:pepe:123456789012345678>"]

        self.assertEqual([":fire:", ":star: :fire:", "🔥😂", "fire"], validation.dead_whitelist_entries(whitelist))

    def test_an_empty_whitelist_has_none(self):
        self.assertEqual([], validation.dead_whitelist_entries(None))


class ListedTests(unittest.TestCase):
    def test_quotes_typed_text_so_it_cannot_mention_anyone(self):
        self.assertEqual("`@everyone`", validation.listed(["@everyone"], quote=True))

    def test_keeps_a_backtick_from_breaking_the_quote(self):
        self.assertEqual("`a'b`", validation.listed(["a`b"], quote=True))

    def test_names_a_few_and_counts_the_rest(self):
        self.assertEqual("a b and 3 more", validation.listed("abcde", limit=2))


class FindInWhitelistTests(unittest.TestCase):
    def test_finds_an_exact_entry(self):
        self.assertEqual("🔥", validation.find_in_whitelist(["🔥"], "🔥"))

    def test_finds_an_entry_by_trimming_the_input(self):
        self.assertEqual("fire", validation.find_in_whitelist(["fire"], "  fire  "))

    def test_removes_an_entry_that_is_not_an_emoji_by_typing_it_the_same_way(self):
        """An entry that is not a single emoji is matched as typed, so typing it the same way removes it."""
        self.assertEqual(":fire:", validation.find_in_whitelist([":fire:"], ":fire:"))
        self.assertEqual(":star: :fire: :skull:",
                         validation.find_in_whitelist([":star: :fire: :skull:"], " :star: :fire: :skull: "))

    def test_finds_an_emoji_by_its_shortcode(self):
        self.assertEqual("🔥", validation.find_in_whitelist(["🔥"], ":fire:"))

    def test_finds_a_custom_emoji_of_the_server_by_name(self):
        whitelist = ["<:pepe:123456789012345678>"]

        self.assertEqual(whitelist[0], validation.find_in_whitelist(
            whitelist, ":pepe:", {"pepe": "<:pepe:123456789012345678>"}))

    def test_finds_a_renamed_custom_emoji_by_its_id(self):
        whitelist = ["<:old_name:123456789012345678>"]

        self.assertEqual(whitelist[0], validation.find_in_whitelist(
            whitelist, "<:new_name:123456789012345678>"))

    def test_reports_an_emoji_that_is_not_there(self):
        self.assertIsNone(validation.find_in_whitelist(["🔥"], "😂"))


class WhitelistLimitTests(unittest.TestCase):
    def test_the_whitelist_holds_up_to_100_emojis(self):
        """The README, the landing page and the App Directory listing all promise 100."""
        self.assertEqual(100, validation.WHITELIST_MAX_SIZE)


class OutOfRangeMessageTests(unittest.TestCase):
    def test_accepts_the_bounds_themselves(self):
        self.assertIsNone(validation.out_of_range_message("X", 1, 1, 10))
        self.assertIsNone(validation.out_of_range_message("X", 10, 1, 10))

    def test_names_the_bounds_when_refusing(self):
        self.assertEqual("X must be between 1 and 10, but got 11.",
                         validation.out_of_range_message("X", 11, 1, 10))


if __name__ == "__main__":
    unittest.main()
