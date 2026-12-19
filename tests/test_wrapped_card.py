"""Tests for the Wrapped card and the two cards it opens.

The card is posted for the whole channel, so the tests care about what it shows and that no one it names
is pinged, and that the cards it opens stay true to the stored data: a member who stopped being featured
since is not shown, and nothing is fetched or read for them.
"""

import contextlib
import datetime
import json
import threading
import types
import unittest
from unittest import mock

import discord
import psycopg2.extensions

import hof_wrapped
import wrapped_card
from translations import messages

from tests.fakes import FakeConnection

GUILD_ID = 200
USER_ID = 77
FAN_ID = 88
YEAR = 2026


def wrapped_row(**overrides):
    row = {
        "guild_id": GUILD_ID, "user_id": USER_ID, "year": YEAR, "reaction_count": 12, "hof_message_posts": 6,
        "most_used_channels": json.dumps({"100": 4, "101": 2}), "most_used_emojis": json.dumps({"💀": 9, "🔥": 3}),
        "most_reacted_post_message_id": 4242, "most_reacted_post_channel_id": 100,
        "most_reacted_post_reaction_count": 41, "fan_of_users": json.dumps({"90": 5}),
        "users_fans": json.dumps({str(FAN_ID): 20, "91": 10}),
        "user_ranks": json.dumps({"hallOfFameMessagePosts": 2}), "messages_sent": 1200,
    }
    row.update(overrides)
    return row


TOTALS = {"members": 9, "messages_sent": 30000, "posts": 25}


def summary(**overrides):
    return wrapped_card.build_summary(wrapped_row(**overrides), TOTALS)


def texts(view) -> str:
    """Everything a view shows as text"""
    return "\n".join(item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay))


def buttons(view) -> dict:
    found = {}
    for item in view.walk_children():
        button = getattr(item, "item", item)
        if isinstance(button, discord.ui.Button):
            found[button.label] = item
    return found


def written_on(day: datetime.datetime, sequence: int = 0) -> int:
    """A message ID for a message written at that moment"""
    return discord.utils.time_snowflake(day) + sequence


class FakeInteraction:
    def __init__(self, user_id=USER_ID):
        self.user = types.SimpleNamespace(id=user_id, name="mia", display_name="Mia",
                                          display_avatar=types.SimpleNamespace(url="https://cdn.example/a.png"))
        self.edits = []
        self.sent = []
        self.followups = []
        interaction = self

        class Response:
            async def edit_message(self, **kwargs):
                interaction.edits.append(kwargs)

            async def send_message(self, content=None, **kwargs):
                interaction.sent.append((content, kwargs))

            async def defer(self, **kwargs):
                interaction.deferred = kwargs

        class Followup:
            async def send(self, content=None, **kwargs):
                interaction.followups.append((content, kwargs))

        self.response = Response()
        self.followup = Followup()


class SummaryTests(unittest.TestCase):
    def test_how_much_of_each_ranked_number_the_member_has(self):
        """Worked out like the ranks are, without the member's reactions to their own posts"""
        member = summary(users_fans=json.dumps({str(FAN_ID): 20, "91": 10, str(USER_ID): 7}),
                         fan_of_users=json.dumps({"90": 5, str(USER_ID): 7}))

        self.assertEqual({"hallOfFameMessagePosts": 6, "usersFans": 30, "fanOfUsers": 5, "mostUsedChannels": 2},
                         member.rank_values)

    def test_no_rank_line_for_any_number_the_member_has_none_of(self):
        """Ranked last in all five, with none of any of them"""
        ranks = dict.fromkeys(messages.WRAPPED_RANK_LABELS, 2)
        member = summary(hof_message_posts=0, users_fans=json.dumps({str(USER_ID): 3}),
                         fan_of_users=json.dumps({str(USER_ID): 3}), most_used_emojis="{}", most_used_channels="{}",
                         user_ranks=json.dumps(ranks))

        self.assertEqual(dict.fromkeys(messages.WRAPPED_RANK_LABELS, 0), member.rank_values)
        self.assertEqual([], wrapped_card.rank_lines(member, wrapped_card.Walk()))
        for key in messages.WRAPPED_RANK_LABELS:
            with self.subTest(key):
                member.rank_values[key] = 1
                self.assertEqual(1, len(wrapped_card.rank_lines(member, wrapped_card.Walk())))
                member.rank_values[key] = 0

    def test_reads_the_stored_wrapped(self):
        member = summary()

        self.assertEqual(6, member.posts)
        self.assertEqual(30, member.reactions_received)
        self.assertEqual((FAN_ID, 20), member.top_fan)
        self.assertEqual(("💀", 9), member.top_emoji)
        self.assertEqual((100, 4), member.top_channel)
        self.assertEqual(2, member.rank)
        self.assertEqual(9, member.members)

    def test_fame_rate_is_messages_per_post(self):
        self.assertEqual(200, wrapped_card.member_fame_rate(summary()))
        self.assertEqual(1200, wrapped_card.server_fame_rate(summary()))

    def test_no_fame_rate_without_a_count(self):
        """A Wrapped made before messages were counted, or a search that gave no answer."""
        self.assertIsNone(wrapped_card.member_fame_rate(summary(messages_sent=None)))
        self.assertIsNone(wrapped_card.fame_rate(0, 500))

    def test_more_posts_than_counted_messages_gives_no_rate(self):
        """Discord's search had not indexed the whole server, so no rate would be true."""
        self.assertIsNone(wrapped_card.fame_rate(10, 3))
        self.assertIsNone(wrapped_card.fame_text(10, 3))

    def test_most_members_see_one_in_so_many(self):
        self.assertEqual("1 in 214", wrapped_card.fame_text(38, 8132))

    def test_members_featured_most_of_the_time_see_a_share(self):
        """81 of 105 messages would round to "1 in 1", which says nothing."""
        self.assertEqual("77%", wrapped_card.fame_text(81, 105))

    def test_a_member_is_not_their_own_fan(self):
        member = summary(users_fans=json.dumps({str(USER_ID): 81, str(FAN_ID): 4}),
                         fan_of_users=json.dumps({str(USER_ID): 81, "90": 2}))

        self.assertEqual([(FAN_ID, 4)], member.top_fans)
        self.assertEqual([(90, 2)], member.fans_of)
        self.assertEqual(4, member.reactions_received)

    def test_lists_keep_the_top_few(self):
        emojis = json.dumps({emoji: count for count, emoji in enumerate("abcdefg", start=1)})
        member = summary(most_used_emojis=emojis)

        self.assertEqual([("g", 7), ("f", 6), ("e", 5), ("d", 4), ("c", 3)], member.top_emojis)


class TitleTests(unittest.TestCase):
    def title(self, **overrides):
        return wrapped_card.title_for(summary(**overrides))[0]

    def test_the_most_featured_member_headlines(self):
        self.assertEqual("The Headliner", self.title(user_ranks=json.dumps({"hallOfFameMessagePosts": 1})))

    def test_a_high_fame_rate_is_a_sharpshooter(self):
        self.assertEqual("The Sharpshooter", self.title(messages_sent=600))

    def test_many_posts_is_a_regular(self):
        self.assertEqual("The Regular", self.title(hof_message_posts=30, messages_sent=None))

    def test_giving_more_than_getting_is_the_hype_crew(self):
        self.assertEqual("The Hype Crew", self.title(messages_sent=None, fan_of_users=json.dumps({"90": 100})))

    def test_many_channels_is_an_explorer(self):
        channels = json.dumps({str(channel): 1 for channel in range(5)})
        self.assertEqual("The Explorer", self.title(messages_sent=None, most_used_channels=channels))

    def test_everyone_else_is_a_rising_star(self):
        self.assertEqual("The Rising Star", self.title(messages_sent=None))


def board_post(day: datetime.datetime, minutes_to_board=None, reactions=5, sequence=0) -> dict:
    """A stored board post written at that moment, featured that many minutes later"""
    featured = None
    if minutes_to_board is not None:
        featured = (day + datetime.timedelta(minutes=minutes_to_board)).replace(tzinfo=None)
    return {"message_id": written_on(day, sequence), "channel_id": 100, "reaction_count": reactions,
            "featured_at": featured}


def at(month, day, hour=20, year=YEAR):
    return datetime.datetime(year, month, day, hour, tzinfo=datetime.timezone.utc)


# Mia's posts: her first, the star laid in 2024, and three days running in March of the Wrapped's year
WALK_POSTS = [board_post(at(1, 4, year=2024), 30), board_post(at(3, 6), 47, reactions=41),
              board_post(at(3, 7), 10), board_post(at(3, 8), 120)]
BEST_POST_ID = WALK_POSTS[1]["message_id"]


def walk(**overrides):
    values = {"posts": list(WALK_POSTS), "last_year_posts": 4, "last_year_rank": 7, "board_posts": 100,
              "rival": (55, 9, 1), "behind": (56, 4, 3)}
    values.update(overrides)
    return wrapped_card.Walk(**values)


def timestamp(moment: datetime.datetime, style: str) -> str:
    return f"<t:{int(moment.timestamp())}:{style}>"


class WalkCardTests(unittest.TestCase):
    """The card as a star on the Hall of Fame walk, drawn in Discord's own markdown."""

    def card(self, walk_value=None, avatar="https://cdn.example/a.png", best_post=None, **overrides):
        overrides.setdefault("most_reacted_post_message_id", BEST_POST_ID)
        return wrapped_card.wrapped_view(summary(**overrides), "Mia", avatar, best_post, walk_value)

    def test_sets_the_name_in_the_star_with_the_rank_on_the_walk(self):
        text = texts(self.card(walk()))

        self.assertIn(messages.WRAPPED_WALK_KICKER_RANKED.format(rank=2, members=9, year=YEAR), text)
        self.assertIn(f"# {wrapped_card.STAR} Mia", text)

    def test_says_when_the_star_was_laid_in_each_readers_own_calendar(self):
        text = texts(self.card(walk()))

        self.assertIn(f"star laid {timestamp(at(1, 4, year=2024), 'D')} · third year on the walk", text)

    def test_a_first_year_on_the_walk(self):
        text = texts(self.card(walk(posts=WALK_POSTS[1:])))

        self.assertIn(f"star laid {timestamp(at(3, 6), 'D')} · first year on the walk", text)

    def test_ends_by_asking_for_a_review_right_above_the_buttons(self):
        """Asked once, in small text, with the link in it; a member's card keeps its buttons about the member"""
        for walk_value in (walk(), None):
            with self.subTest(walk=walk_value is not None):
                container = self.card(walk_value).children[0]
                items = list(container.children)

                self.assertEqual(messages.WRAPPED_REVIEW_ASK, items[-2].content)
                self.assertIsInstance(items[-1], discord.ui.ActionRow)
                self.assertNotIn(messages.REVIEW_BUTTON, buttons(self.card(walk_value)))
                self.assertEqual(1, texts(self.card(walk_value)).count(messages.REVIEW_URL))

    def test_without_a_walk_the_card_still_has_the_wrapped(self):
        """Before main lends a database connection, or for a card made without one"""
        text = texts(self.card())

        self.assertIn(f"# {wrapped_card.STAR} Mia", text)
        self.assertNotIn("star laid", text)
        self.assertIn(messages.WRAPPED_WALK_FANS, text)
        self.assertIn("`6` posts featured  `30` reactions received  `5` reactions given", text)
        self.assertNotIn(messages.WRAPPED_WALK_LIGHTS, text)

    def test_an_unranked_member_has_no_star_number(self):
        text = texts(self.card(walk(), user_ranks=json.dumps({})))

        self.assertIn(messages.WRAPPED_WALK_KICKER.format(year=YEAR), text)

    def test_escapes_a_name_that_looks_like_formatting(self):
        view = wrapped_card.wrapped_view(summary(), "*Mia*", None, None, walk())

        self.assertIn(f"# {wrapped_card.STAR} \\*Mia\\*", texts(view))

    def test_the_fame_rate_against_the_servers(self):
        """1 in 200 against the server's 1 in 1,200: six times as often, so the server's bar is a sixth as long"""
        text = texts(self.card(walk()))

        self.assertIn("## 1 in 200\n-# of Mia's 1,200 messages reached the board\n"
                      "`▰▰▰▰▰▰▰▰▰▰` **1 in 200** Mia\n"
                      "`▰▰▱▱▱▱▱▱▱▱` 1 in 1,200 server\n"
                      "-# 6 times the server's rate", text)

    def test_a_rate_close_to_the_servers_says_no_times(self):
        text = texts(self.card(walk(), messages_sent=6000))

        self.assertIn("1 in 1,000", text)
        self.assertNotIn("times the server's rate", text)

    def test_without_a_count_the_rate_is_left_out(self):
        text = texts(self.card(walk(), messages_sent=None))

        self.assertNotIn("1 in", text)
        self.assertNotIn("reached the board", text)

    def test_the_other_numbers_as_chips(self):
        text = texts(self.card(walk()))

        self.assertIn(messages.WRAPPED_NUMBERS_HEADING + "\n"
                      "`6` posts featured  `30` reactions received  `5` reactions given\n"
                      "`6.0%` of the server's featured posts  `47 min` typical time to get featured  "
                      "`▲ 5` ranks since last year\n"
                      "-# 2 more posts than 2025 · up 5 ranks since 2025", text)

    def test_biggest_fans_and_favourites_as_bar_charts(self):
        text = texts(self.card(walk()))

        self.assertIn("### Biggest fans\n"
                      "-# who reacted most to Mia's posts\n"
                      f"`▰▰▰▰▰▰▰▰▰▰` 20 <@{FAN_ID}>\n"
                      "`▰▰▰▰▰▱▱▱▱▱` 10 <@91>\n"
                      "-# 2 fans reacted to 3 or more of Mia's posts\n\n"
                      "### Mia's favourites\n"
                      "-# whose posts Mia reacted to most\n"
                      "`▰▰▰▰▰▰▰▰▰▰` 5 <@90>", text)

    def test_one_fan_who_came_back(self):
        text = texts(self.card(walk(), users_fans=json.dumps({"90": 7, "91": 1})))

        self.assertIn("-# 1 fan reacted to 3 or more of Mia's posts", text)

    def test_names_a_co_star(self):
        text = texts(self.card(walk(), users_fans=json.dumps({"90": 7}), fan_of_users=json.dumps({"90": 5})))

        self.assertIn("-# <@90> is a mutual fan: 7 reactions to Mia, 5 back", text)

    def test_places_and_emojis(self):
        text = texts(self.card(walk()))

        self.assertIn(messages.WRAPPED_WALK_CHANNELS.format(count=2, channels="<#100> 4 · <#101> 2"), text)
        self.assertIn(messages.WRAPPED_WALK_EMOJIS.format(emojis="💀 9 · 🔥 3"), text)

    def test_ranks_one_line_each_then_the_ladder(self):
        """#2 of 9 in the server is the top 23%; the ladder follows after a blank line"""
        text = texts(self.card(walk(), user_ranks=json.dumps({"hallOfFameMessagePosts": 2, "usersFans": 1})))

        self.assertIn("### Ranks\n"
                      "`#2` posts · top 23% here\n"
                      "`#1` received · top 12% here\n"
                      "\n"
                      "`#1` <@55> 9 posts · rival, 3 posts ahead\n"
                      "`#2` **Mia · 6 posts**\n"
                      "`#3` <@56> 4 posts", text)

    def test_each_rank_has_its_top_percentage_here_and_worldwide(self):
        text = texts(self.card(walk(fame_place=(1, 7), global_places={"fameRate": (10, 1000),
                                                                      "hallOfFameMessagePosts": (4, 1000)})))

        self.assertIn("### Ranks\n"
                      "`#1` fame rate · top 15% here · top 1% worldwide\n"
                      "`#2` posts · top 23% here · top 0.4% worldwide\n", text)

    def test_no_top_percentage_from_the_bottom_half(self):
        text = texts(self.card(walk(global_places={"hallOfFameMessagePosts": (900, 1000)}),
                               user_ranks=json.dumps({"hallOfFameMessagePosts": 8})))

        self.assertIn("`#8` posts\n", text)
        self.assertNotIn("top ", text)

    def test_no_rank_for_a_number_the_member_has_none_of(self):
        """Reactions to their own posts are not reactions received, so this member received none"""
        text = texts(self.card(walk(), users_fans=json.dumps({str(USER_ID): 4}),
                               user_ranks=json.dumps({"hallOfFameMessagePosts": 1, "usersFans": 2})))

        self.assertIn("`#1` posts", text)
        self.assertNotIn("received ·", text)
        self.assertNotIn("`#2` received", text)

    def test_a_rank_in_the_bottom_half_here_keeps_its_worldwide_percentage(self):
        text = texts(self.card(walk(global_places={"hallOfFameMessagePosts": (4, 1000)}),
                               user_ranks=json.dumps({"hallOfFameMessagePosts": 8})))

        self.assertIn("`#8` posts · top 0.4% worldwide\n", text)
        self.assertNotIn("here", text)

    def test_a_rank_past_the_servers_member_count_shows_no_percentage_here(self):
        """A rank stored before the member count was, so the two disagree, is not turned into a percentage"""
        text = texts(self.card(walk(), user_ranks=json.dumps({"hallOfFameMessagePosts": 12})))

        self.assertIn("`#12` posts\n", text)

    def test_every_chip_on_the_card_is_closed_on_its_own_line(self):
        """An odd backtick would run a chip on into the text after it, in Discord as in any markdown"""
        text = texts(self.card(walk(fame_place=(1, 7), global_places={"fameRate": (10, 1000)})))

        for line in text.split("\n"):
            self.assertEqual(0, line.count("`") % 2, line)

    def test_the_card_draws_no_column_blocks(self):
        """The block characters are seldom in Discord's code font, so they come from a wider one and drift"""
        text = texts(self.card(walk()))

        self.assertFalse(set(text) & set("▁▂▃▄▅▆▇█"))

    def test_a_neighbour_stored_without_a_rank_has_an_arrow(self):
        text = texts(self.card(walk(rival=(55, 7, None), behind=(56, 1, None))))

        self.assertIn("`▲` <@55> 7 posts · rival, 1 post ahead", text)
        self.assertIn("`▼` <@56> 1 post", text)

    def test_a_rival_level_on_posts(self):
        """Ranked just ahead only by the order ranks were given in"""
        text = texts(self.card(walk(rival=(55, 6, 1))))

        self.assertIn("`#1` <@55> 6 posts" + messages.WRAPPED_WALK_RIVAL_LEVEL, text)

    def test_the_top_member_has_nobody_ahead(self):
        text = texts(self.card(walk(rival=None), user_ranks=json.dumps({"hallOfFameMessagePosts": 1})))

        self.assertIn("`#1` **Mia · 6 posts**\n`#3` <@56> 4 posts", text)
        self.assertNotIn("rival", text)

    def test_when_the_lights_are_on(self):
        """Three posts in March of the year, at 20:00 UTC; the 2024 post is not counted"""
        text = texts(self.card(walk()))

        self.assertIn("\n`Mar ▰▰▰▰▰▰▰▰ 3`  `Sep ▱▱▱▱▱▱▱▱  `\n", text)
        self.assertIn(messages.WRAPPED_WALK_LIGHTS + "\n`Jan ", text)
        self.assertIn(" · ".join([messages.WRAPPED_WALK_BUSIEST.format(month="March", posts=3), "Fridays",
                                  messages.WRAPPED_WALK_HOUR.format(time=wrapped_card.hour_timestamp(20, YEAR)),
                                  messages.WRAPPED_WALK_RUN.format(days="3 days")]), text)

    def test_the_brightest_moment_says_how_fast_it_reached_the_board(self):
        text = texts(self.card(walk()))

        self.assertIn(messages.WRAPPED_WALK_BEST.format(reactions="41 reactions") + " · "
                      + messages.WRAPPED_WALK_BEST_SPEED.format(time="47 minutes"), text)

    def test_a_best_post_with_one_reaction_says_reaction(self):
        text = texts(self.card(walk(), most_reacted_post_reaction_count=1))

        self.assertIn("**1 reaction**", text)
        self.assertNotIn("1 reactions", text)

    def test_has_the_cards_a_jump_link_and_an_invite(self):
        labels = buttons(self.card(walk()))

        for label in (messages.WRAPPED_SQUARES_BUTTON, messages.WRAPPED_TOP_BUTTON, messages.WRAPPED_MINE_BUTTON,
                      messages.WRAPPED_JUMP):
            self.assertIn(label, labels)

    def best_post(self, nsfw=False, content_type=None):
        attachments = []
        if content_type:
            extension = "mp4" if content_type.startswith("video/") else "png"
            attachments = [types.SimpleNamespace(url=f"https://cdn.example/cat.{extension}", content_type=content_type,
                                                 is_spoiler=lambda: False, flags=discord.AttachmentFlags._from_value(0))]
        return types.SimpleNamespace(content="no because why did the cat file my taxes", attachments=attachments,
                                     embeds=[], channel=types.SimpleNamespace(is_nsfw=lambda: nsfw))

    def test_quotes_the_best_post(self):
        self.assertIn(">>> no because why did the cat file my taxes",
                      texts(self.card(walk(), avatar=None, best_post=self.best_post())))

    def test_leaves_out_the_words_of_an_age_restricted_best_post(self):
        self.assertNotIn("taxes", texts(self.card(walk(), avatar=None, best_post=self.best_post(nsfw=True))))

    def test_the_best_posts_picture_sits_beside_it(self):
        view = self.card(walk(), avatar=None, best_post=self.best_post(content_type="image/png"))

        [thumbnail] = self.thumbnails(view)
        self.assertEqual("https://cdn.example/cat.png", thumbnail.media.url)
        self.assertFalse(any(isinstance(item, discord.ui.MediaGallery) for item in view.walk_children()))

    def test_a_video_plays_full_width_below_it(self):
        """A thumbnail cannot play a video"""
        view = self.card(walk(), avatar=None, best_post=self.best_post(content_type="video/mp4"))

        self.assertEqual([], self.thumbnails(view))
        self.assertTrue(any(isinstance(item, discord.ui.MediaGallery) for item in view.walk_children()))

    @staticmethod
    def thumbnails(view) -> list:
        """The thumbnails beside the card's sections; without an avatar, only the best post's"""
        return [item.accessory for item in view.walk_children()
                if isinstance(item, discord.ui.Section) and isinstance(item.accessory, discord.ui.Thumbnail)]

    def test_stays_within_discords_text_limit_with_full_lists(self):
        """Five fans, five stars visited and five channels, all with long IDs"""
        many = {str(10 ** 18 + index): 50 - index for index in range(10)}
        view = self.card(walk(), users_fans=json.dumps(many), fan_of_users=json.dumps(many),
                         most_used_channels=json.dumps(many))

        self.assertLessEqual(len(texts(view)), 4000)


class NumberChipTests(unittest.TestCase):
    def chips(self, walk_value=None, **overrides):
        return dict((label, value) for value, label in
                    wrapped_card.number_chips(summary(**overrides), walk_value or wrapped_card.Walk()))

    def notes(self, walk_value, **overrides):
        return wrapped_card.number_notes(summary(**overrides), walk_value)

    def test_every_chip_with_a_full_walk(self):
        self.assertEqual({"posts featured": "6", "reactions received": "30", "reactions given": "5",
                          "of the server's featured posts": "6.0%", "typical time to get featured": "47 min",
                          "ranks since last year": "▲ 5"}, self.chips(walk()))

    def test_only_the_wrapped_without_a_walk(self):
        self.assertEqual({"posts featured": "6", "reactions received": "30", "reactions given": "5"}, self.chips())

    def test_a_rank_lost_since_last_year(self):
        ranks = json.dumps({"hallOfFameMessagePosts": 4})

        self.assertEqual("▼ 3", self.chips(walk(last_year_rank=1), user_ranks=ranks)["ranks since last year"])
        self.assertIn("down 3 ranks since 2025", self.notes(walk(last_year_rank=1), user_ranks=ranks))

    def test_fewer_posts_than_last_year(self):
        self.assertIn("4 fewer posts than 2025", self.notes(walk(last_year_posts=10)))

    def test_one_more_post_and_the_same_rank(self):
        notes = self.notes(walk(last_year_posts=5, last_year_rank=2))

        self.assertIn("1 more post than 2025", notes)
        self.assertIn("same rank as 2025", notes)

    def test_no_notes_for_a_member_new_this_year_without_times(self):
        self.assertEqual([], self.notes(wrapped_card.Walk()))

    def test_three_chips_to_a_row(self):
        rows = wrapped_card.chip_rows([("6", "posts"), ("30", "received"), ("12", "given"), ("6.0%", "of the board")])

        self.assertEqual(["`6` posts  `30` received  `12` given", "`6.0%` of the board"], rows)


class BarTests(unittest.TestCase):
    def test_in_proportion_to_the_top(self):
        self.assertEqual("▰▰▰▰▰▱▱▱▱▱", wrapped_card.bar(10, 20))
        self.assertEqual("▰▰▰▰▰▰▰▰▰▰", wrapped_card.bar(20, 20))

    def test_anything_above_none_shows(self):
        self.assertEqual("▰▱▱▱▱▱▱▱▱▱", wrapped_card.bar(1, 1000))

    def test_none_is_empty(self):
        self.assertEqual("▱" * wrapped_card.BAR_WIDTH, wrapped_card.bar(0, 5))
        self.assertEqual("▱" * wrapped_card.BAR_WIDTH, wrapped_card.bar(3, 0))

    def test_the_month_chart_is_two_columns_of_half_years(self):
        """January to June down the left, July to December down the right, longer bars for more posts"""
        dated = [{"written": at(month, day)} for month, day in ((1, 1), (1, 2), (1, 3), (1, 4), (6, 1), (12, 1),
                                                                (12, 2))]
        none = "▱" * wrapped_card.MONTH_BAR_WIDTH

        self.assertEqual([f"`Jan ▰▰▰▰▰▰▰▰ 4`  `Jul {none}  `",
                          f"`Feb {none}  `  `Aug {none}  `",
                          f"`Mar {none}  `  `Sep {none}  `",
                          f"`Apr {none}  `  `Oct {none}  `",
                          f"`May {none}  `  `Nov {none}  `",
                          "`Jun ▰▰▱▱▱▱▱▱ 1`  `Dec ▰▰▰▰▱▱▱▱ 2`"],
                         wrapped_card.month_chart(dated).split("\n"))

    def test_every_month_chip_is_as_long_so_the_right_column_starts_level(self):
        """Counts are padded to the widest count, here two digits"""
        dated = [{"written": at(3, 1)}] * 12 + [{"written": at(4, 1)}] * 3
        lines = wrapped_card.month_chart(dated).split("\n")

        self.assertEqual({len(line.split("  ")[0]) for line in lines} | {len(line.split("  ")[1]) for line in lines},
                         {len("`Mar ▰▰▰▰▰▰▰▰ 12`")})
        self.assertIn("`Apr ▰▰▱▱▱▱▱▱  3`", lines[3])

    def test_month_chips_are_padded_with_spaces_discord_keeps(self):
        """
        Markdown drops a plain space from each end of a code chip and Discord can fold a run of them, so the padding
        that keeps the right column level is no-break spaces, and a chip never starts or ends with a plain one
        """
        dated = [{"written": at(3, 1)}] * 120 + [{"written": at(8, 1)}] * 4
        for line in wrapped_card.month_chart(dated).split("\n"):
            left, right = line.split("  ")
            for chip in (left, right):
                inside = chip.strip("`")
                self.assertEqual(f"`{inside}`", chip)
                self.assertNotEqual(" ", inside[0])
                self.assertNotEqual(" ", inside[-1])
                self.assertNotIn("  ", inside)
        self.assertIn("`Aug ▰▱▱▱▱▱▱▱   4`", wrapped_card.month_chart(dated))

    def test_a_month_chart_line_is_as_wide_whatever_the_counts(self):
        """Three-digit counts widen every chip alike, so the columns stay level and the line grows by two"""
        few = wrapped_card.month_chart([{"written": at(month, 1)} for month in range(1, 13)]).split("\n")
        many = wrapped_card.month_chart([{"written": at(3, 1)}] * 999).split("\n")

        self.assertEqual(1, len({len(line) for line in few}))
        self.assertEqual({len(few[0]) + 4}, {len(line) for line in many})

    def test_one_month_with_posts_fills_its_bar_and_leaves_the_rest_empty(self):
        lines = wrapped_card.month_chart([{"written": at(12, 31, hour=23)}]).split("\n")
        none = "▱" * wrapped_card.MONTH_BAR_WIDTH

        self.assertEqual("`Jun " + none + "  `  `Dec ▰▰▰▰▰▰▰▰ 1`", lines[5])
        self.assertEqual(11, sum(line.count(none) for line in lines))

    def test_the_hour_is_a_discord_timestamp(self):
        self.assertEqual(timestamp(datetime.datetime(YEAR, 12, 1, 23, tzinfo=datetime.timezone.utc), "t"),
                         wrapped_card.hour_timestamp(23, YEAR))

class WalkFactTests(unittest.TestCase):
    def test_durations(self):
        self.assertEqual("47 min", wrapped_card.duration_text(47.4, short=True))
        self.assertEqual("1 minute", wrapped_card.duration_text(0.2))
        self.assertEqual("3 h", wrapped_card.duration_text(185, short=True))
        self.assertEqual("3 hours", wrapped_card.duration_text(185))
        self.assertEqual("2 days", wrapped_card.duration_text(3000, short=True))

    def test_the_typical_time_to_the_board_is_the_middle_one(self):
        self.assertEqual(47, wrapped_card.typical_minutes_to_board(WALK_POSTS, YEAR))

    def test_a_stored_time_before_the_message_was_written_is_not_counted(self):
        """Rows from before the time a post was featured was kept"""
        early = board_post(at(5, 1), -600)

        self.assertIsNone(wrapped_card.minutes_to_board(early))
        self.assertIsNone(wrapped_card.minutes_to_board(board_post(at(5, 1))))

    def test_shares_of_the_board(self):
        self.assertEqual("6.1%", wrapped_card.share_text(61, 1000))
        self.assertEqual("23%", wrapped_card.share_text(23, 100))
        self.assertIsNone(wrapped_card.share_text(5, 0))

    def test_ordinals(self):
        self.assertEqual("third", wrapped_card.ordinal(3))
        self.assertEqual("11th", wrapped_card.ordinal(11))
        self.assertEqual("22nd", wrapped_card.ordinal(22))

    def test_loyal_fans_came_back_three_times_or_more(self):
        member = summary(users_fans=json.dumps({"90": 3, "91": 2, str(FAN_ID): 20}))

        self.assertEqual(2, member.loyal_fans)

    def test_the_co_star_has_the_most_reactions_both_ways(self):
        member = summary(users_fans=json.dumps({"90": 7, "91": 9, str(FAN_ID): 20}),
                         fan_of_users=json.dumps({"90": 5, "91": 1, "92": 30}))

        self.assertEqual((90, 7, 5), member.co_star)

    def test_no_co_star_without_someone_both_ways(self):
        self.assertIsNone(summary().co_star)


PLACES = {"hallOfFameMessagePosts": (4, 1000)}


class LoadWalkTests(unittest.TestCase):
    def load(self, last_year=None, **row):
        asked = {}

        def ahead(_connection, guild_id, year, rank):
            asked["ahead"] = (guild_id, year, rank)
            return (55, 9, 1)

        def behind(_connection, guild_id, year, rank):
            asked["behind"] = (guild_id, year, rank)
            return (56, 4, 3)

        with mock.patch.object(wrapped_card.hof_wrapped_repo, "get_hof_wrapped",
                               lambda _connection, _guild, _user, year: last_year if year == YEAR - 1 else None), \
                mock.patch.object(wrapped_card.hall_of_fame_message_repo, "get_member_posts",
                                  lambda *_args: WALK_POSTS), \
                mock.patch.object(wrapped_card.hof_wrapped_repo, "count_wrapped_posts", lambda *_args: 100), \
                mock.patch.object(wrapped_card.hof_wrapped_repo, "find_member_ahead", ahead), \
                mock.patch.object(wrapped_card.hof_wrapped_repo, "find_member_behind", behind), \
                mock.patch.object(wrapped_card, "fame_place", lambda _connection, _row: (3, 7)), \
                mock.patch.object(wrapped_card, "global_places", lambda _connection, _user, _year: PLACES):
            loaded = wrapped_card.load_walk(object(), wrapped_row(**row))
        return loaded, asked

    def test_reads_last_year_the_board_and_the_members_around(self):
        loaded, asked = self.load(last_year={"hof_message_posts": 4,
                                             "user_ranks": json.dumps({"hallOfFameMessagePosts": 7})})

        self.assertEqual(wrapped_card.Walk(posts=WALK_POSTS, last_year_posts=4, last_year_rank=7, board_posts=100,
                                           rival=(55, 9, 1), behind=(56, 4, 3), fame_place=(3, 7),
                                           global_places=PLACES), loaded)
        # By the member's stored rank, so members level on posts stay on the rungs next to them
        self.assertEqual((GUILD_ID, YEAR, 2), asked["ahead"])
        self.assertEqual((GUILD_ID, YEAR, 2), asked["behind"])

    def test_a_member_new_this_year_has_nothing_to_compare(self):
        loaded, _asked = self.load()

        self.assertIsNone(loaded.last_year_posts)
        self.assertIsNone(loaded.last_year_rank)

    def test_ranks_stored_in_another_shape_are_ignored(self):
        loaded, _asked = self.load(last_year={"hof_message_posts": 4, "user_ranks": "1"})

        self.assertIsNone(loaded.last_year_rank)

    def test_nobody_is_asked_about_for_a_member_without_posts_or_a_rank(self):
        for row in ({"hof_message_posts": 0}, {"user_ranks": json.dumps({})}, {"user_ranks": "1"}):
            with self.subTest(row=row):
                loaded, asked = self.load(**row)

                self.assertIsNone(loaded.rival)
                self.assertIsNone(loaded.behind)
                self.assertEqual({}, asked)


class TopPercentTests(unittest.TestCase):
    def test_rounded_up_to_whole_percents(self):
        self.assertEqual("2%", wrapped_card.top_percent(2, 184))
        self.assertEqual("1%", wrapped_card.top_percent(10, 1000))
        self.assertEqual("50%", wrapped_card.top_percent(5, 10))

    def test_to_a_tenth_under_one_percent(self):
        """3 in 1,000 is 0.3%, which floating point would round up to 0.4%"""
        self.assertEqual("0.3%", wrapped_card.top_percent(3, 1000))
        self.assertEqual("0.4%", wrapped_card.top_percent(4, 1000))
        self.assertEqual("0.1%", wrapped_card.top_percent(1, 100000))

    def test_nothing_outside_the_top_half_or_without_a_place(self):
        self.assertIsNone(wrapped_card.top_percent(6, 10))
        self.assertIsNone(wrapped_card.top_percent(None, 10))
        self.assertIsNone(wrapped_card.top_percent(1, 0))

    def test_the_first_of_very_many_is_never_shown_as_none(self):
        self.assertEqual("0.1%", wrapped_card.top_percent(1, 1_000_000))

    def test_the_step_from_tenths_to_whole_percents(self):
        self.assertEqual("0.9%", wrapped_card.top_percent(9, 1000))
        self.assertEqual("1%", wrapped_card.top_percent(1, 100))
        self.assertEqual("1%", wrapped_card.top_percent(99, 10000))
        self.assertEqual("2%", wrapped_card.top_percent(101, 10000))

    def test_the_edge_of_the_top_half(self):
        self.assertEqual("50%", wrapped_card.top_percent(50, 100))
        self.assertIsNone(wrapped_card.top_percent(51, 100))
        self.assertEqual("50%", wrapped_card.top_percent(1, 2))
        self.assertIsNone(wrapped_card.top_percent(1, 1), "the only member counted is not top of anything")


class FamePlaceTests(unittest.TestCase):
    def place(self, rates, **row):
        with mock.patch.object(wrapped_card.hof_wrapped_repo, "get_guild_fame_rates", lambda *_args: rates):
            return wrapped_card.fame_place(object(), wrapped_row(**row))

    def test_place_among_the_servers_counted_members(self):
        """Mia's 6 in 1,200 is 1 in 200: behind 1 in 10, level with 1 in 200, ahead of 1 in 1,000"""
        self.assertEqual((2, 4), self.place([(10, 100), (6, 1200), (2, 400), (1, 1000)]))

    def test_none_without_counted_messages(self):
        self.assertIsNone(self.place([(10, 100)], messages_sent=None))
        self.assertIsNone(self.place([(10, 100)], hof_message_posts=0))

    def test_rates_with_no_rate_are_left_out(self):
        """More posts than counted messages has no true rate, as fame_rate says"""
        self.assertEqual((1, 1), self.place([(6, 1200), (50, 10)]))


GLOBAL_ROWS = [
    # posts, received, given, channels, posts with counted messages, messages
    (1, 10, 0, 1, 1, 100),
    (1, 30, 4, 1, 1, 10),
    (2, 20, 8, 2, 0, 0),
    (5, 0, 2, 3, 5, 500),
    (9, 50, 1, 2, 9, 3),
]


class GlobalPlacesTests(unittest.TestCase):
    def setUp(self):
        wrapped_card._global_totals.clear()
        self.addCleanup(wrapped_card._global_totals.clear)
        self.reads = 0

    def places(self, own, hidden=False, now=100.0, year=YEAR, rows=GLOBAL_ROWS):
        def totals(_connection, read_year):
            self.reads += 1
            self.assertEqual(year, read_year)
            return list(rows)

        own = dict(zip(wrapped_card.hof_wrapped_repo.GLOBAL_FIELDS, own))
        with mock.patch.object(wrapped_card.global_profile_repo, "is_hidden", lambda *_args: hidden), \
                mock.patch.object(wrapped_card.hof_wrapped_repo, "get_member_global_wrapped", lambda *_args: own), \
                mock.patch.object(wrapped_card.hof_wrapped_repo, "get_global_wrapped_totals", totals), \
                mock.patch.object(wrapped_card.time, "monotonic", lambda: now):
            return wrapped_card.global_places(object(), USER_ID, year)

    def test_every_number_placed_among_members_with_some_of_it(self):
        """5 posts, 20 received, 2 given, 3 channels, 1 in 10; 9 posts in 3 messages has no rate to rank"""
        self.assertEqual({"hallOfFameMessagePosts": (2, 5), "usersFans": (3, 4), "fanOfUsers": (3, 4),
                          "mostUsedChannels": (1, 5), "fameRate": (1, 3)},
                         self.places((5, 20, 2, 3, 5, 50)))

    def test_members_level_share_the_better_place(self):
        self.assertEqual((4, 5), self.places((1, 10, 0, 1, 1, 100))["hallOfFameMessagePosts"])

    def test_nothing_for_a_number_the_member_has_none_of(self):
        places = self.places((1, 10, 0, 1, 0, 0))

        self.assertNotIn("fanOfUsers", places)
        self.assertNotIn("fameRate", places)

    def test_none_for_a_member_who_hid_their_totals_or_has_nothing_that_counts(self):
        self.assertEqual({}, self.places((5, 1, 1, 1, 5, 50), hidden=True))
        self.assertEqual({}, self.places((0,) * 6))
        self.assertEqual(0, self.reads, "everyone's totals are not read for them")

    def test_a_member_newer_than_the_kept_totals_still_has_a_place(self):
        self.assertEqual((1, 5), self.places((12, 0, 0, 0, 0, 0))["hallOfFameMessagePosts"])

    def test_everyones_totals_are_read_once_an_hour(self):
        own = (5, 1, 1, 1, 5, 50)
        self.places(own, now=100.0)
        self.places(own, now=100.0 + wrapped_card.GLOBAL_TOTALS_SECONDS - 1)
        self.assertEqual(1, self.reads)

        self.places(own, now=100.0 + wrapped_card.GLOBAL_TOTALS_SECONDS)
        self.assertEqual(2, self.reads)

    def test_forgetting_the_totals_reads_them_again(self):
        own = (5, 1, 1, 1, 5, 50)
        self.places(own)
        wrapped_card.forget_global_totals()
        self.places(own)

        self.assertEqual(2, self.reads)

    def test_totals_read_while_they_were_forgotten_are_not_kept(self):
        """A member opted out while everyone's totals were being read, so what was read may still count them"""
        own = (5, 1, 1, 1, 5, 50)
        rows = ForgetWhileReading(GLOBAL_ROWS)
        self.places(own, rows=rows)
        self.places(own, rows=rows)

        self.assertEqual(2, self.reads)

    def test_each_year_has_its_own_totals(self):
        own = (5, 1, 1, 1, 5, 50)
        self.places(own)
        self.places(own, year=YEAR - 1)

        self.assertEqual(2, self.reads)

    def test_hiding_totals_counts_at_once_though_everyones_are_kept(self):
        own = (5, 1, 1, 1, 5, 50)
        self.assertTrue(self.places(own))

        self.assertEqual({}, self.places(own, hidden=True))
        self.assertEqual(1, self.reads)

    def test_the_only_member_counted_gets_no_worldwide_percentage(self):
        """Their totals are newer than the kept ones, which are empty, so they are 1 of 1: top of nothing"""
        places = self.places((5, 1, 0, 1, 5, 50), rows=[])

        self.assertEqual((1, 1), places["hallOfFameMessagePosts"])
        self.assertIsNone(wrapped_card.top_percent(*places["hallOfFameMessagePosts"]))


class ForgetWhileReading(list):
    """Everyone's rows, with who is counted changing while they are read"""

    def __iter__(self):
        wrapped_card.forget_global_totals()
        return super().__iter__()


class LoadWalkInTimeTests(unittest.TestCase):
    """The card's reads, cancelled by the database when one runs too long rather than holding up the card"""

    def load(self, outcome):
        limits = []

        @contextlib.contextmanager
        def statement_timeout(_connection, milliseconds):
            limits.append(milliseconds)
            yield

        def load_walk(_connection, _row):
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        with mock.patch.object(wrapped_card.utils, "statement_timeout", statement_timeout), \
                mock.patch.object(wrapped_card, "load_walk", load_walk):
            walk_value = wrapped_card.load_walk_in_time(object(), wrapped_row())
        self.assertEqual([wrapped_card.WALK_STATEMENT_TIMEOUT_MS], limits)
        return walk_value

    def test_reads_under_the_databases_time_limit(self):
        read = walk()
        self.assertIs(read, self.load(read))

    def test_a_cancelled_read_leaves_the_card_without_comparisons(self):
        self.assertEqual(wrapped_card.Walk(), self.load(psycopg2.extensions.QueryCanceledError()))

    def test_any_other_failure_is_not_hidden(self):
        with self.assertRaises(psycopg2.OperationalError):
            self.load(psycopg2.OperationalError())


class ReadWalkTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_off_the_event_loop(self):
        """psycopg2 holds the thread while a query runs, so the bot answers everyone else meanwhile"""
        threads = []

        @contextlib.asynccontextmanager
        async def connect():
            yield object()

        def load(_connection, _row):
            threads.append(threading.current_thread())
            return wrapped_card.Walk()

        with mock.patch.object(wrapped_card, "connect", connect), \
                mock.patch.object(wrapped_card, "load_walk_in_time", load):
            await wrapped_card.read_walk(wrapped_row())

        self.assertEqual(1, len(threads))
        self.assertIsNot(threading.main_thread(), threads[0])


class GlobalTotalsLoadTests(unittest.TestCase):
    """
    Everyone's totals at the size of Hall of Fame, a quarter of a million members, made into places in memory. The
    database's part is timed in tests/integration; this is the bot's own part, done once an hour and for each card
    """

    SECONDS = 15

    def setUp(self):
        wrapped_card._global_totals.clear()
        self.addCleanup(wrapped_card._global_totals.clear)

    def test_a_quarter_of_a_million_members(self):
        import random
        import time as clock

        draw = random.Random(2026)
        rows = [(draw.randint(0, 40), draw.randint(0, 400), draw.randint(0, 400), draw.randint(0, 900),
                 draw.randint(0, 12), draw.randint(0, 40), draw.randint(0, 5000)) for _ in range(260_000)]
        fields = list(wrapped_card.hof_wrapped_repo.GLOBAL_FIELDS)
        members = [dict(zip(fields, row)) for row in rows[:1000]]
        cards = iter(members)

        started = clock.perf_counter()
        with mock.patch.object(wrapped_card.global_profile_repo, "is_hidden", lambda *_args: False), \
                mock.patch.object(wrapped_card.hof_wrapped_repo, "get_member_global_wrapped",
                                  lambda *_args: next(cards)), \
                mock.patch.object(wrapped_card.hof_wrapped_repo, "get_global_wrapped_totals", lambda *_args: rows):
            places = [wrapped_card.global_places(object(), USER_ID, YEAR) for _ in members]
        took = clock.perf_counter() - started

        self.assertLess(took, self.SECONDS, f"everyone's totals and 1,000 cards took {took:.1f}s")
        top = max(range(1000), key=lambda index: members[index]["hallOfFameMessagePosts"])
        place, counted = places[top]["hallOfFameMessagePosts"]
        self.assertEqual(sum(1 for row in rows if row[0] > 0), counted)
        self.assertEqual(1 + sum(1 for row in rows if row[0] > members[top]["hallOfFameMessagePosts"]), place)


async def gone(_channel_id):
    raise discord.NotFound(types.SimpleNamespace(status=404, reason="Not Found"), "Unknown Channel")


class FindChannelTests(unittest.IsolatedAsyncioTestCase):
    """Where a post was written: a channel or a thread, archived threads included, which discord.py does not keep"""

    def guild(self, kept=None, fetched=None, fetch_error=None):
        asked = []

        async def fetch_channel(channel_id):
            asked.append(channel_id)
            if fetch_error is not None:
                raise fetch_error
            if fetched is None:
                await gone(channel_id)
            return fetched

        return types.SimpleNamespace(get_channel_or_thread=lambda _channel_id: kept, fetch_channel=fetch_channel), asked

    async def test_a_channel_or_thread_discord_py_keeps(self):
        thread = types.SimpleNamespace(fetch_message=None)
        guild, asked = self.guild(kept=thread)

        self.assertIs(thread, await wrapped_card.find_channel(guild, 5))
        self.assertEqual([], asked)

    async def test_an_archived_thread_is_asked_for(self):
        thread = types.SimpleNamespace(fetch_message=None)
        guild, asked = self.guild(fetched=thread)

        self.assertIs(thread, await wrapped_card.find_channel(guild, 5))
        self.assertEqual([5], asked)

    async def test_none_when_gone_or_unable_to_hold_messages(self):
        guild, _asked = self.guild()
        self.assertIsNone(await wrapped_card.find_channel(guild, 5))

        forum = types.SimpleNamespace(id=5)
        guild, _asked = self.guild(kept=forum)
        self.assertIsNone(await wrapped_card.find_channel(guild, 5))

    async def test_an_error_from_discord_is_not_hidden(self):
        """Making Wrapped counts it as a post not read, so the server is tried again"""
        error = discord.HTTPException(types.SimpleNamespace(status=500, reason="Server Error"), "down")
        guild, _asked = self.guild(fetch_error=error)

        with self.assertRaises(discord.HTTPException):
            await wrapped_card.find_channel(guild, 5)

    async def test_the_best_post_in_an_archived_thread(self):
        post = types.SimpleNamespace(content="Hul 1")

        async def fetch_message(_message_id):
            return post

        guild, _asked = self.guild(fetched=types.SimpleNamespace(fetch_message=fetch_message))
        self.assertIs(post, await wrapped_card.fetch_post(guild, 5, 6))


class ReactionsReceivedTests(unittest.TestCase):
    """One for each member who reacted to each of the member's posts, from the fan list"""

    def test_every_fan_counts(self):
        summary = wrapped_card.build_summary(wrapped_row(users_fans=json.dumps({"88": 3, "89": 1})), TOTALS)

        self.assertEqual(4, summary.reactions_received)
        self.assertEqual(4, summary.rank_values["usersFans"])

    def test_none_received_has_no_rank_line(self):
        row = wrapped_row(users_fans="{}", user_ranks=json.dumps({"usersFans": 2}))
        summary = wrapped_card.build_summary(row, TOTALS)

        self.assertFalse(any("received" in line for line in wrapped_card.rank_lines(summary, wrapped_card.Walk())))


class SendWrappedTests(unittest.IsolatedAsyncioTestCase):
    async def send(self):
        interaction = FakeInteraction()
        interaction.guild = types.SimpleNamespace(get_channel_or_thread=lambda _channel_id: None,
                                                  fetch_channel=gone)
        await wrapped_card.send_wrapped(interaction, wrapped_row(), TOTALS)
        [(_content, sent)] = interaction.followups
        return interaction, sent

    async def test_posts_the_card_for_the_channel_without_pinging(self):
        # main's startup, run by other tests, lends a connection; this card is made without one
        with mock.patch.object(wrapped_card, "connect", None):
            interaction, sent = await self.send()

        self.assertFalse(interaction.deferred.get("ephemeral", False))
        self.assertNotIn("ephemeral", sent, "the card is for the whole channel")
        self.assertEqual(discord.AllowedMentions.none().to_dict(), sent["allowed_mentions"].to_dict())
        self.assertIn(f"# {wrapped_card.STAR} Mia", texts(sent["view"]))

    async def test_reads_the_walk_when_it_can(self):
        class Lend:
            async def __aenter__(self):
                return FakeConnection()

            async def __aexit__(self, *_args):
                return False

        with mock.patch.object(wrapped_card, "connect", lambda: Lend()), \
                mock.patch.object(wrapped_card, "load_walk", lambda _connection, _row: walk()):
            _interaction, sent = await self.send()

        self.assertIn("third year on the walk", texts(sent["view"]))



class BestPostMediaTests(unittest.TestCase):
    def message(self, flags=0, nsfw=False, attachments=None):
        attachment = types.SimpleNamespace(url="https://cdn.example/cat.png", content_type="image/png",
                                           is_spoiler=lambda: False, flags=discord.AttachmentFlags._from_value(flags))
        channel = types.SimpleNamespace(is_nsfw=lambda: nsfw)
        return types.SimpleNamespace(attachments=[attachment] if attachments is None else attachments, embeds=[],
                                     channel=channel)

    def test_shows_the_first_picture(self):
        self.assertEqual("https://cdn.example/cat.png", wrapped_card.best_post_media(self.message()).media.url)

    def test_leaves_out_media_discord_flagged(self):
        self.assertIsNone(wrapped_card.best_post_media(self.message(flags=1 << 6)))

    def test_leaves_out_media_from_an_age_restricted_channel(self):
        """The card can be posted in any channel."""
        self.assertIsNone(wrapped_card.best_post_media(self.message(nsfw=True)))

    def test_nothing_without_a_post_or_a_picture(self):
        self.assertIsNone(wrapped_card.best_post_media(None))
        self.assertIsNone(wrapped_card.best_post_media(self.message(attachments=[])))


class CardTests(unittest.TestCase):
    def post(self, day, reactions=5, channel_id=100, sequence=0):
        return {"message_id": written_on(day, sequence), "channel_id": channel_id, "reaction_count": reactions}

    def test_only_posts_written_that_year_count(self):
        posts = [self.post(datetime.datetime(YEAR, 3, 1, tzinfo=datetime.timezone.utc)),
                 self.post(datetime.datetime(YEAR - 1, 12, 31, 23, tzinfo=datetime.timezone.utc))]
        self.assertEqual(1, len(wrapped_card.posts_in_year(posts, YEAR)))

    def test_squares_have_a_row_per_month_and_a_square_per_day(self):
        day = datetime.datetime(YEAR, 2, 3, 22, tzinfo=datetime.timezone.utc)
        posts = wrapped_card.posts_in_year([self.post(day, sequence=n) for n in range(3)], YEAR)
        card = wrapped_card.squares_card("<@77>", YEAR, posts)
        rows = card.split("```")[1].strip().splitlines()

        self.assertEqual(12, len(rows))
        self.assertEqual("FEB ··█" + "·" * 25, rows[1])
        self.assertIn(messages.WRAPPED_SQUARES_HOUR.format(hour=22), card)

    def test_the_longest_run_counts_days_in_a_row(self):
        days = [datetime.date(YEAR, 1, 1), datetime.date(YEAR, 1, 2), datetime.date(YEAR, 1, 3),
                datetime.date(YEAR, 1, 9)]
        self.assertEqual(3, wrapped_card.longest_daily_run(days))

    def test_the_top_list_ranks_by_reactions_and_stops_at_ten(self):
        start = datetime.datetime(YEAR, 5, 1, tzinfo=datetime.timezone.utc)
        posts = wrapped_card.posts_in_year(
            [self.post(start + datetime.timedelta(days=n), reactions=n) for n in range(12)], YEAR)
        card = wrapped_card.top_card("<@77>", YEAR, GUILD_ID, posts)
        lines = card.splitlines()

        self.assertEqual(11, len(lines))
        self.assertTrue(lines[1].startswith("**1.** 11 reactions"))
        self.assertIn(f"https://discord.com/channels/{GUILD_ID}/100/", lines[1])


class ShowCardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.row = wrapped_row()
        self.opted_out = False
        self.posts = [{"message_id": written_on(datetime.datetime(YEAR, 4, 1, tzinfo=datetime.timezone.utc)),
                       "channel_id": 100, "reaction_count": 7}]

        class Lend:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *_args):
                return False

        for target, name, value in (
                (wrapped_card, "connect", lambda: Lend()),
                (wrapped_card.hof_wrapped_repo, "get_hof_wrapped", lambda *_args: self.row),
                (wrapped_card.opt_out_repo, "is_opted_out", lambda *_args: self.opted_out),
                (wrapped_card.hall_of_fame_message_repo, "get_member_posts", lambda *_args: self.posts)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def press(self, kind="top"):
        interaction = FakeInteraction(user_id=FAN_ID)
        await wrapped_card.show_card(interaction, GUILD_ID, USER_ID, YEAR, kind)
        [(content, sent)] = interaction.sent
        return content, sent

    async def test_answers_only_whoever_pressed(self):
        _content, sent = await self.press()

        self.assertTrue(sent["ephemeral"])
        self.assertIn("**1.** 7 reactions", texts(sent["view"]))

    async def test_squares(self):
        _content, sent = await self.press("squares")
        self.assertIn("APR ▒", texts(sent["view"]))

    async def test_a_member_who_stopped_being_featured_is_not_shown(self):
        self.opted_out = True
        content, _sent = await self.press()
        self.assertEqual(messages.WRAPPED_CARD_GONE, content)

    async def test_a_deleted_wrapped_is_not_shown(self):
        self.row = None
        content, _sent = await self.press()
        self.assertEqual(messages.WRAPPED_CARD_GONE, content)

    async def test_no_posts_that_year(self):
        self.posts = []
        content, _sent = await self.press()
        self.assertEqual(messages.WRAPPED_CARD_EMPTY.format(year=YEAR), content)


class CardButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_card_buttons_are_rebuilt_from_their_custom_id(self):
        """So a card posted before a restart still answers."""
        for cls, args in ((wrapped_card.SquaresButton, (GUILD_ID, USER_ID, YEAR)),
                          (wrapped_card.TopButton, (GUILD_ID, USER_ID, YEAR)),
                          (wrapped_card.MineButton, (GUILD_ID,))):
            original = cls(*args)
            match = cls.__discord_ui_compiled_template__.fullmatch(original.item.custom_id)
            rebuilt = await cls.from_custom_id(None, original.item, match)
            self.assertEqual(original.item.custom_id, rebuilt.item.custom_id)

    async def test_get_my_wrapped_opens_the_pressers_own(self):
        opened = []

        async def open_wrapped(interaction):
            opened.append(interaction)

        interaction = FakeInteraction(user_id=FAN_ID)
        with mock.patch.object(wrapped_card, "open_wrapped_handler", open_wrapped):
            await wrapped_card.MineButton(GUILD_ID).callback(interaction)
        self.assertEqual([interaction], opened)


class CountMessagesSentTests(unittest.IsolatedAsyncioTestCase):
    def bot(self, *answers):
        asked = []

        async def request(route, params=None, **_kwargs):
            asked.append((route, params))
            answer = answers[len(asked) - 1]
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.asked = asked
        return types.SimpleNamespace(http=types.SimpleNamespace(request=request))

    def setUp(self):
        patcher = mock.patch.object(hof_wrapped.asyncio, "sleep", mock.AsyncMock())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_asks_for_the_count_of_the_members_year_alone(self):
        count = await hof_wrapped.count_messages_sent(self.bot({"total_results": 812}), GUILD_ID, USER_ID, YEAR)

        self.assertEqual(812, count)
        route, params = self.asked[0]
        self.assertEqual(hof_wrapped.SEARCH_ROUTE, route.path)
        self.assertEqual(USER_ID, params["author_id"])
        self.assertEqual(1, params["limit"])
        self.assertEqual(YEAR, discord.utils.snowflake_time(params["min_id"]).year)
        self.assertEqual(YEAR + 1, discord.utils.snowflake_time(params["max_id"]).year)

    async def test_asks_again_while_the_server_is_being_indexed(self):
        indexing = {"message": "Index not yet available. Try again later", "code": 110000, "retry_after": 2}
        count = await hof_wrapped.count_messages_sent(self.bot(indexing, {"total_results": 5}), GUILD_ID, USER_ID,
                                                      YEAR)
        self.assertEqual(5, count)

    async def test_gives_up_after_a_few_tries(self):
        indexing = {"code": 110000, "retry_after": 0}
        bot = self.bot(*[indexing] * hof_wrapped.search_attempts)
        self.assertIsNone(await hof_wrapped.count_messages_sent(bot, GUILD_ID, USER_ID, YEAR))

    async def test_a_refused_search_leaves_the_rate_out(self):
        refused = discord.Forbidden(types.SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
        self.assertIsNone(await hof_wrapped.count_messages_sent(self.bot(refused), GUILD_ID, USER_ID, YEAR))


if __name__ == "__main__":
    unittest.main()


class GuildsToProcessTests(unittest.TestCase):
    """The Wrapped script can be limited to a few servers, such as test servers on the development bot."""

    def setUp(self):
        import types
        self.guilds = [types.SimpleNamespace(id=1), types.SimpleNamespace(id=2), types.SimpleNamespace(id=3)]

    def test_every_server_without_arguments(self):
        import hof_wrapped
        self.assertEqual([1, 2, 3], [guild.id for guild in hof_wrapped.guilds_to_process(self.guilds, [])])

    def test_only_the_servers_named(self):
        import hof_wrapped
        self.assertEqual([1, 3], [guild.id for guild in hof_wrapped.guilds_to_process(self.guilds, ["3", "1", "99"])])


class CountedTests(unittest.TestCase):
    """Wrapped wrote "1 posts" and "1 times"."""

    def test_one_is_singular_and_more_are_plural(self):
        import hof_wrapped
        self.assertEqual("1 post", hof_wrapped.counted(1, "post"))
        self.assertEqual("3 posts", hof_wrapped.counted(3, "post"))
        self.assertEqual("1 time", hof_wrapped.counted(1, "time"))
        self.assertEqual("0 reactions", hof_wrapped.counted(0, "reaction"))


class OwnReactionTests(unittest.IsolatedAsyncioTestCase):
    """
    A member's reactions to their own posts are kept, so the server's setting for the author's own reaction can decide
    whether they count, and the card never names a member as their own fan or favourite
    """

    async def test_a_member_is_not_their_own_fan(self):
        import types
        from unittest import mock
        import hof_wrapped

        class Users:
            def __init__(self, ids):
                self.ids = ids

            def __aiter__(self):
                async def gen():
                    for user_id in self.ids:
                        yield types.SimpleNamespace(id=user_id)
                return gen()

        author, friend = 1, 2
        reaction = types.SimpleNamespace(emoji="🔥", users=lambda: Users([author, friend]))
        message = types.SimpleNamespace(author=types.SimpleNamespace(id=author), reactions=[reaction])

        async def count(*_args, **_kwargs):
            return 2

        with mock.patch.dict(hof_wrapped.users, {author: hof_wrapped.User(author), friend: hof_wrapped.User(friend)},
                             clear=True), mock.patch.object(hof_wrapped.message_reactions, "reaction_count", count):
            await hof_wrapped.process_message_reactions(message, None)
            self.assertEqual({author: 1, friend: 1}, hof_wrapped.users[author].usersFans)
            self.assertEqual({author: 1}, hof_wrapped.users[author].fanOfUsers)
            self.assertEqual({author: 1}, hof_wrapped.users[friend].fanOfUsers)

    def test_the_card_never_names_the_member_and_counts_own_reactions_as_the_server_does(self):
        row = dict(users_fans=json.dumps({str(USER_ID): 7, str(FAN_ID): 20, "91": 10}),
                   fan_of_users=json.dumps({str(USER_ID): 7, "90": 5}))

        for counts_own, received, given in ((False, 30, 5), (True, 37, 12)):
            with self.subTest(counts_own=counts_own):
                member = wrapped_card.build_summary(wrapped_row(**row), dict(TOTALS, counts_own_reactions=counts_own))

                self.assertNotIn(USER_ID, [fan for fan, _count in member.top_fans])
                self.assertNotIn(USER_ID, [favourite for favourite, _count in member.fans_of])
                self.assertEqual((received, given), (member.reactions_received, member.reactions_given))
                self.assertEqual((received, given), (member.rank_values["usersFans"], member.rank_values["fanOfUsers"]))


class ReactorsTests(unittest.IsolatedAsyncioTestCase):
    """Everyone who reacted gets a Wrapped of their own, except bots and members left out before the posts were read"""

    async def react(self, reactors, left_out=()):
        import types
        from unittest import mock
        import hof_wrapped

        class Users:
            def __aiter__(self):
                async def gen():
                    for reactor in reactors:
                        yield reactor
                return gen()

        author = 1
        reaction = types.SimpleNamespace(emoji="🔥", users=lambda: Users())
        message = types.SimpleNamespace(author=types.SimpleNamespace(id=author), reactions=[reaction])

        async def count(*_args, **_kwargs):
            return len(reactors)

        with mock.patch.dict(hof_wrapped.users, {author: hof_wrapped.User(author)}, clear=True), \
                mock.patch.object(hof_wrapped, "left_out", set(left_out)), \
                mock.patch.object(hof_wrapped.message_reactions, "reaction_count", count):
            await hof_wrapped.process_message_reactions(message, None)
            return dict(hof_wrapped.users)

    async def test_a_member_who_only_reacted_is_added_with_their_reaction(self):
        import types
        users = await self.react([types.SimpleNamespace(id=2, bot=False)])

        self.assertEqual({1, 2}, set(users))
        self.assertEqual(1, users[2].reactionCount)
        self.assertEqual({1: 1}, users[2].fanOfUsers)
        self.assertEqual({2: 1}, users[1].usersFans)

    async def test_a_bot_is_no_fan_and_gets_no_wrapped(self):
        import types
        users = await self.react([types.SimpleNamespace(id=2, bot=True)])

        self.assertEqual({1}, set(users))
        self.assertEqual({}, users[1].usersFans)

    async def test_a_member_left_out_is_not_added_back(self):
        """Their reaction still lands in the fan list here; the save takes them out of it"""
        import types
        users = await self.react([types.SimpleNamespace(id=2, bot=False)], left_out=[2])

        self.assertEqual({1}, set(users))


class ReactionsGivenTests(unittest.IsolatedAsyncioTestCase):
    """Reactions given were counted once per emoji and once more per post, so three emojis counted four."""

    async def react(self, emojis_by_member: dict) -> dict:
        import types
        from unittest import mock
        import hof_wrapped

        class Users:
            def __init__(self, ids):
                self.ids = ids

            def __aiter__(self):
                async def gen():
                    for user_id in self.ids:
                        yield types.SimpleNamespace(id=user_id)
                return gen()

        author = 1
        emojis = sorted({emoji for member_emojis in emojis_by_member.values() for emoji in member_emojis})
        reactions = [types.SimpleNamespace(emoji=emoji, users=lambda emoji=emoji: Users(
            [member for member, member_emojis in emojis_by_member.items() if emoji in member_emojis]))
            for emoji in emojis]
        message = types.SimpleNamespace(author=types.SimpleNamespace(id=author), reactions=reactions)

        async def count(*_args, **_kwargs):
            return len(reactions)

        members = {user_id: hof_wrapped.User(user_id) for user_id in {author, *emojis_by_member}}
        with mock.patch.dict(hof_wrapped.users, members, clear=True), \
                mock.patch.object(hof_wrapped.message_reactions, "reaction_count", count):
            await hof_wrapped.process_message_reactions(message, None)
            return {user_id: user.reactionCount for user_id, user in hof_wrapped.users.items()}

    async def test_three_emojis_on_a_post_count_three(self):
        given = await self.react({2: ["🔥", "😂", "👏"]})

        self.assertEqual(3, given[2])

    async def test_one_emoji_counts_one(self):
        given = await self.react({2: ["🔥"], 3: ["🔥", "😂"]})

        self.assertEqual(1, given[2])
        self.assertEqual(2, given[3])
        self.assertEqual(0, given[1])
