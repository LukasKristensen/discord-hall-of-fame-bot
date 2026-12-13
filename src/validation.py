import re
from dataclasses import dataclass

import emoji_shortcodes

# The bounds a server's settings may take. Discord enforces them in the command picker, and they are
# checked again here because a client is free to send anything
REACTION_THRESHOLD_MIN = 1
REACTION_THRESHOLD_MAX = 1000
POST_DUE_DATE_MIN = 1
POST_DUE_DATE_MAX = 3650

# A whitelist is read on every reaction, and past this it has stopped being a whitelist. 100 also keeps
# /get_server_config and the Why command's list readable. A server already past it keeps its whitelist
# and only cannot add more until it is under the limit again
WHITELIST_MAX_SIZE = 100

custom_emoji_pattern = re.compile(r"^<(a?):([A-Za-z0-9_]{2,32}):([0-9]{15,21})>$")

# A whitelist entry is matched against str(reaction.emoji), so it has to be exactly one emoji written
# the way Discord writes it: a custom emoji tag, or one standard emoji. The pieces below recognise one
# standard emoji, flags, keycaps, skin tones and joined emojis such as ❤️‍🔥 included. They are generous
# on purpose (a symbol that is not quite an emoji passes), since refusing a real emoji is worse than
# letting through a symbol nobody reacts with
_EMOJI_BASE = ("©®‼⁉™ℹ↔-↙↩↪⌚⌛⌨⏏"
               "⏩-⏳⏸-⏺Ⓜ▪▫▶◀◻-◾☀-➿⤴⤵"
               "⬅-⬇⬛⬜⭐⭕〰〽㊗㊙\U0001F000-\U0001FAFF")
# Variation selectors, the keycap mark, skin tones and the tags of subdivision flags such as 🏴󠁧󠁢󠁳󠁣󠁴󠁿
_EMOJI_MODIFIERS = "︎️⃣\U0001F3FB-\U0001F3FF\U000E0020-\U000E007F"
_EMOJI_UNIT = (rf"(?:[\U0001F1E6-\U0001F1FF]{{2}}"  # a flag is a pair of regional indicators
               rf"|[0-9#*]️?⃣"  # keycaps such as 1️⃣
               rf"|[{_EMOJI_BASE}][{_EMOJI_MODIFIERS}]*)")
_EMOJI = rf"{_EMOJI_UNIT}(?:‍{_EMOJI_UNIT})*"
_CUSTOM_EMOJI_TAG = r"<a?:[A-Za-z0-9_]{2,32}:[0-9]{15,21}>"
# Discord's own shortcodes, and the names of custom emojis, only use these
_SHORTCODE = r":([A-Za-z0-9_+\-]{1,32}):"

_emoji_pattern = re.compile(_EMOJI)
_custom_emoji_tag_pattern = re.compile(_CUSTOM_EMOJI_TAG)
_shortcode_pattern = re.compile(_SHORTCODE)
_separator_pattern = re.compile(r"[\s,]+")

# Why a piece of what a member typed was not added
NOT_AN_EMOJI = "not_an_emoji"
UNKNOWN_SHORTCODE = "unknown_shortcode"


@dataclass
class ParsedEmoji:
    """One piece of what a member typed for /whitelist_emoji."""
    # Exactly what they typed for it
    typed: str
    # The emoji to store, or None when it cannot be stored
    emoji: str | None
    # NOT_AN_EMOJI or UNKNOWN_SHORTCODE when emoji is None
    problem: str | None = None


def is_single_emoji(text: str) -> bool:
    """
    :return: True when the text is one standard emoji or one custom emoji tag, the only entries that
             can ever match a reaction
    """
    text = text or ""
    return (_custom_emoji_tag_pattern.fullmatch(text) is not None
            or _emoji_pattern.fullmatch(text) is not None)


def shortcode_to_emoji(name: str, custom_emojis: dict[str, str] | None = None) -> str | None:
    """
    :param name: A shortcode without its colons, such as fire
    :param custom_emojis: The server's own custom emojis, name to tag
    :return: The emoji it stands for, or None when it is not one this bot knows
    """
    standard = emoji_shortcodes.SHORTCODES.get(name.lower())
    if standard is not None:
        return standard
    return (custom_emojis or {}).get(name)


def parse_emojis(raw: str, custom_emojis: dict[str, str] | None = None) -> list[ParsedEmoji]:
    """
    Split what a member typed for /whitelist_emoji into separate emojis, turning shortcodes such as
    :fire: into the emoji itself. Several emojis can be typed in one go, with or without spaces.
    :param raw: The text from the command
    :param custom_emojis: The server's own custom emojis, name to tag, so :name: finds them
    :return: Each piece in the order typed, the ones that cannot be stored marked with why
    """
    text = raw or ""
    parsed = []
    position = 0
    while position < len(text):
        separator = _separator_pattern.match(text, position)
        if separator is not None:
            position = separator.end()
            continue

        custom = _custom_emoji_tag_pattern.match(text, position)
        if custom is not None:
            parsed.append(ParsedEmoji(custom.group(0), custom.group(0)))
            position = custom.end()
            continue

        shortcode = _shortcode_pattern.match(text, position)
        if shortcode is not None:
            emoji = shortcode_to_emoji(shortcode.group(1), custom_emojis)
            parsed.append(ParsedEmoji(shortcode.group(0), emoji, None if emoji else UNKNOWN_SHORTCODE))
            position = shortcode.end()
            continue

        standard = _emoji_pattern.match(text, position)
        if standard is not None:
            parsed.append(ParsedEmoji(standard.group(0), standard.group(0)))
            position = standard.end()
            continue

        # Anything else runs until the next separator or emoji. A shortcode does not end it, so a
        # broken tag such as <:name:> is refused whole rather than read as :name:
        end = position + 1
        while end < len(text) and not (_separator_pattern.match(text, end)
                                       or _custom_emoji_tag_pattern.match(text, end)
                                       or _emoji_pattern.match(text, end)):
            end += 1
        parsed.append(ParsedEmoji(text[position:end], None, NOT_AN_EMOJI))
        position = end
    return parsed


def guild_custom_emojis(guild) -> dict[str, str]:
    """
    :return: The server's own custom emojis, name to tag, so :name: finds them. They come from
             Discord's cache, so this costs no API call
    """
    return {custom.name: str(custom) for custom in (getattr(guild, "emojis", None) or [])}


def convert_stored_shortcodes(whitelist, custom_emojis: dict[str, str] | None = None) -> list[str]:
    """
    A stored whitelist with every entry made only of shortcodes, such as :fire: or ":fire: :heart:",
    split into the emojis they name, since a reaction never matches shortcode text. A shortcode that
    names no emoji this bot or the server knows stays as it is, so /troubleshoot and /get_server_config
    flag it. Every other entry is kept as it is, and each entry is kept once, in the order stored.
    :param whitelist: A server's stored whitelist
    :param custom_emojis: The server's own custom emojis, name to tag
    :return: The converted whitelist, equal to the stored one when nothing needs converting
    """
    converted = []
    for entry in whitelist or []:
        entry = str(entry)
        parsed = parse_emojis(entry, custom_emojis)
        only_shortcodes = bool(parsed) and all(_shortcode_pattern.fullmatch(piece.typed) for piece in parsed)
        for piece in ([piece.emoji or piece.typed for piece in parsed] if only_shortcodes else [entry]):
            if piece not in converted:
                converted.append(piece)
    return converted


def dead_whitelist_entries(whitelist) -> list[str]:
    """
    :param whitelist: A server's whitelist
    :return: The entries that are not a single emoji, such as :fire: stored as text, so no
             reaction ever matches them
    """
    return [str(entry) for entry in (whitelist or []) if not is_single_emoji(str(entry))]


def listed(items, quote: bool = False, limit: int = 5) -> str:
    """
    Name a few things in a reply, keeping what a member typed short and unable to mention anyone
    :param items: What to name, in order
    :param quote: Show each as code, for text that is not an emoji, so Discord shows it as typed
    :param limit: How many to name before "and N more"
    """
    items = list(items)
    shown = []
    for item in items[:limit]:
        if quote:
            item = item.replace("`", "'")
            item = f"`{item[:40]}…`" if len(item) > 40 else f"`{item}`"
        shown.append(item)
    text = " ".join(shown)
    if len(items) > limit:
        text += f" and {len(items) - limit} more"
    return text


def normalize_emoji(raw: str) -> str | None:
    """
    Trim what a member typed
    :param raw: The text from the command
    :return: The trimmed text, or None when nothing was given
    """
    text = (raw or "").strip()
    return text or None


def custom_emoji_id(emoji: str) -> str | None:
    """
    :param emoji: An emoji as stored in the whitelist
    :return: Its ID when it is a custom emoji, which survives the emoji being renamed
    """
    match = custom_emoji_pattern.match(emoji or "")
    return match.group(3) if match is not None else None


def find_in_whitelist(whitelist, raw: str, custom_emojis: dict[str, str] | None = None) -> str | None:
    """
    Find the whitelist entry a member means, for taking it off the list
    :param whitelist: The server's whitelist
    :param raw: The text from the command
    :param custom_emojis: The server's own custom emojis, name to tag, so :name: finds them
    :return: The entry exactly as stored, or None when it is not on the list
    """
    text = (raw or "").strip()
    # Exact text first, so an entry that is not a single emoji, such as :fire: stored as text or several
    # emojis in one entry, is removed by typing it the same way
    if text in whitelist:
        return text

    # :fire: means the stored 🔥, and :name: a custom emoji of this server
    parsed = parse_emojis(text, custom_emojis)
    if len(parsed) == 1 and parsed[0].emoji is not None:
        text = parsed[0].emoji
        if text in whitelist:
            return text

    # A custom emoji keeps its ID when it is renamed, so a member can still remove it by pasting the
    # emoji's current tag even though the whitelist stored it under the old name
    emoji_id = custom_emoji_id(text)
    if emoji_id is not None:
        for entry in whitelist:
            if custom_emoji_id(entry) == emoji_id:
                return entry
    return None


def out_of_range_message(label: str, value: int, minimum: int, maximum: int) -> str | None:
    """
    :return: Why the value was refused, or None when it is within the bounds
    """
    if minimum <= value <= maximum:
        return None
    return f"{label} must be between {minimum} and {maximum}, but got {value}."
