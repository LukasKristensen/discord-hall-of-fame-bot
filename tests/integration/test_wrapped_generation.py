"""Generating Hall of Fame Wrapped, against a real PostgreSQL database.

hof_wrapped.main reads a server's posts, counts who reacted to whom, and saves a Wrapped row per
member. It is switched off at the moment, so these tests are what says it still works before it is
switched back on for December. Discord is faked; the rows it reads and writes are real.

They need HOF_TEST_DATABASE_URL, see tests/integration/database.py, and are skipped without it.
"""

import datetime
import json
import threading
import time
import types
import unittest
from unittest import mock

import hof_wrapped
import psycopg2
import main
import utils
from constants import version
from repositories import hall_of_fame_message_repo, hof_wrapped_repo, opt_out_repo, server_config_repo

from tests.integration.database import DatabaseTestCase, SingleConnectionPool, database_url, skip_without_database
from tests.integration.discord_world import Author, Bot, Guild, SourceChannel, SourceThread

FIRST, SECOND = 9001, 9002
ALICE, BOB, CAROL, DAVE = Author(101), Author(102), Author(103), Author(104)
IN_THE_YEAR = datetime.datetime(version.WRAPPED_YEAR, 6, 1, 12, 0, tzinfo=datetime.timezone.utc)
YEAR_BEFORE = datetime.datetime(version.WRAPPED_YEAR - 1, 6, 1, 12, 0, tzinfo=datetime.timezone.utc)


@skip_without_database
class WrappedTestCase(DatabaseTestCase):
    """Two servers of fake Discord messages and their posts, with Wrapped writing to this test's schema."""

    def setUp(self):
        super().setUp()
        self.first = Guild(FIRST)
        self.first_channel = SourceChannel(500, self.first)
        self.second = Guild(SECOND)
        self.second_channel = SourceChannel(800, self.second)
        self.bot = Bot(self.first, self.second)
        for guild_id in (FIRST, SECOND):
            server_config_repo.insert_server_config(self.connection, guild_id)

        # FIRST: Alice has two posts, Bob one. Carol reacts but never posts
        self.feature(self.first_channel, 1, ALICE, {"🔥": [BOB.id, CAROL.id]})
        self.feature(self.first_channel, 2, ALICE, {"😂": [BOB.id]})
        self.feature(self.first_channel, 3, BOB, {"🔥": [ALICE.id]})
        # A post from the year before, which this year's Wrapped leaves out
        self.feature(self.first_channel, 4, BOB, {"🔥": [ALICE.id]}, created_at=YEAR_BEFORE)
        # SECOND: only Dave
        self.feature(self.second_channel, 10, DAVE, {"🔥": [ALICE.id]})

        settings = {"dsn": database_url(), "options": f"-c search_path={self.schema} -c TimeZone=UTC"}
        patcher = mock.patch.object(hof_wrapped.environment, "database_settings", lambda: settings)
        patcher.start()
        self.addCleanup(patcher.stop)

    def feature(self, channel, message_id, author, reactions, created_at=IN_THE_YEAR):
        message = channel.add(message_id, author, created_at=created_at)
        for emoji, user_ids in reactions.items():
            message.react(emoji, *user_ids)
        hall_of_fame_message_repo.insert_hall_of_fame_message(
            self.connection, message_id, channel.id, channel.guild.id, 5000 + message_id, 2, author.id,
            created_at.replace(tzinfo=None))

    async def generate(self, guild_id):
        with mock.patch("builtins.print"):
            await hof_wrapped.main(guild_id, self.bot, self.connection)

    def wrapped(self, guild_id, user_id):
        row = hof_wrapped_repo.get_hof_wrapped(self.connection, guild_id, user_id, version.WRAPPED_YEAR)
        if row is None:
            return None
        for column in ("fan_of_users", "users_fans", "most_used_channels", "most_used_emojis", "user_ranks"):
            row[column] = json.loads(row[column])
        return row


class WrappedGenerationTests(WrappedTestCase):
    async def test_saves_a_wrapped_for_every_member_who_was_featured_or_reacted(self):
        await self.generate(FIRST)

        self.assertEqual({ALICE.id, BOB.id, CAROL.id}, {row[0] for row in self.rows(
            "SELECT user_id FROM hof_wrapped WHERE guild_id = %s", (FIRST,))})

    async def test_a_member_who_only_reacted_has_their_reactions_and_favourites(self):
        await self.generate(FIRST)

        carol = self.wrapped(FIRST, CAROL.id)
        self.assertEqual(0, carol["hof_message_posts"])
        self.assertEqual(1, carol["reaction_count"])
        self.assertEqual({str(ALICE.id): 1}, carol["fan_of_users"])
        self.assertEqual({"🔥": 1}, carol["most_used_emojis"])
        self.assertIsNone(carol["messages_sent"], "only members with a post are searched for")

    async def test_a_member_who_only_reacted_and_asked_not_to_be_featured_gets_no_wrapped(self):
        opt_out_repo.set_opted_out(self.connection, CAROL.id, True)
        await self.generate(FIRST)

        self.assertIsNone(self.wrapped(FIRST, CAROL.id))

    async def test_a_member_who_only_reacted_and_opts_out_while_wrapped_runs_gets_no_wrapped(self):
        read_posts = hof_wrapped.process_hof_messages_from_db

        async def read_then_opt_out(run, guild, connection):
            result = await read_posts(run, guild, connection)
            opt_out_repo.set_opted_out(self.connection, CAROL.id, True)
            return result

        with mock.patch.object(hof_wrapped, "process_hof_messages_from_db", read_then_opt_out):
            await self.generate(FIRST)

        self.assertIsNone(self.wrapped(FIRST, CAROL.id))
        self.assertEqual({str(BOB.id): 2}, self.wrapped(FIRST, ALICE.id)["users_fans"])

    async def test_counts_each_members_posts_this_year(self):
        await self.generate(FIRST)

        self.assertEqual(2, self.wrapped(FIRST, ALICE.id)["hof_message_posts"])
        self.assertEqual(1, self.wrapped(FIRST, BOB.id)["hof_message_posts"])

    async def test_records_who_reacted_to_whom(self):
        """Carol never posted, so she has no Wrapped of her own, but she is still Alice's fan."""
        await self.generate(FIRST)

        self.assertEqual({str(BOB.id): 2, str(CAROL.id): 1}, self.wrapped(FIRST, ALICE.id)["users_fans"])
        self.assertEqual({str(BOB.id): 1}, self.wrapped(FIRST, ALICE.id)["fan_of_users"])
        self.assertEqual({str(ALICE.id): 1}, self.wrapped(FIRST, BOB.id)["users_fans"])

    async def test_counts_each_reaction_given_once(self):
        """Bob gave one emoji on each of Alice's two posts. It counted four, one more per post."""
        await self.generate(FIRST)

        self.assertEqual(2, self.wrapped(FIRST, BOB.id)["reaction_count"])
        self.assertEqual(1, self.wrapped(FIRST, ALICE.id)["reaction_count"])

    async def test_says_how_many_of_the_years_posts_it_counted(self):
        """The script posts a server's Wrapped only when this is above 0."""
        with mock.patch("builtins.print"):
            self.assertEqual(3, await hof_wrapped.main(FIRST, self.bot, self.connection))

    async def test_the_log_says_why_posts_featured_that_year_were_left_out(self):
        """A server whose posts are all left out has no Wrapped, and the log says which reason applied"""
        self.feature(self.second_channel, 11, Author(105, bot=True), {"🔥": [ALICE.id]})
        # Written the year before and featured this year
        self.second_channel.add(12, DAVE, created_at=YEAR_BEFORE)
        hall_of_fame_message_repo.insert_hall_of_fame_message(
            self.connection, 12, self.second_channel.id, SECOND, 5012, 2, DAVE.id, IN_THE_YEAR.replace(tzinfo=None))

        with mock.patch("builtins.print") as printed:
            await hof_wrapped.main(SECOND, self.bot, self.connection)

        lines = [call.args[0] for call in printed.call_args_list if call.args]
        self.assertIn(f"[{SECOND}] 1 of 3 posts counted, left out: 1 by bots, 1 written in another year", lines)
        self.assertIn(f"[{SECOND}] 1 members with posts this year", lines)

    async def test_a_server_with_posts_only_from_earlier_years_counts_none(self):
        """It was posted a server Wrapped in December, because it had posts at all."""
        self.feature(self.second_channel, 11, DAVE, {"🔥": [ALICE.id]}, created_at=YEAR_BEFORE)
        self.execute("DELETE FROM hall_of_fame_message WHERE message_id = 10")

        with mock.patch("builtins.print"):
            self.assertEqual(0, await hof_wrapped.main(SECOND, self.bot, self.connection))

    async def test_a_year_without_posts_saves_no_wrapped(self):
        """Every member ever featured was saved without a post, so /server_hof_wrapped found a Wrapped for it."""
        self.feature(self.second_channel, 11, DAVE, {"🔥": [ALICE.id]}, created_at=YEAR_BEFORE)
        self.execute("DELETE FROM hall_of_fame_message WHERE message_id = 10")

        await self.generate(SECOND)

        self.assertEqual([], self.rows("SELECT user_id FROM hof_wrapped WHERE guild_id = %s", (SECOND,)))
        self.assertFalse(hof_wrapped_repo.check_if_guild_wrapped_data_exists(self.connection, SECOND,
                                                                             version.WRAPPED_YEAR))

    async def test_a_server_whose_posts_could_not_be_read_is_tried_again(self):
        """An outage looked like an empty year, and the server was marked done and never made."""
        async def outage(_message_id):
            raise ConnectionError("Discord could not be reached")

        with mock.patch.object(self.second_channel, "fetch_message", outage), \
                self.assertRaises(hof_wrapped.WrappedIncomplete):
            await self.generate(SECOND)

        self.assertEqual([], self.rows("SELECT user_id FROM hof_wrapped WHERE guild_id = %s", (SECOND,)))

    async def test_one_post_that_could_not_be_read_saves_nothing(self):
        """Alice would have been saved with one post of two, and Bob as the fan of one."""
        fetch = self.first_channel.fetch_message

        async def one_fails(message_id):
            if message_id == 2:
                raise ConnectionError("Discord could not be reached")
            return await fetch(message_id)

        with mock.patch.object(self.first_channel, "fetch_message", one_fails), \
                self.assertRaises(hof_wrapped.WrappedIncomplete):
            await self.generate(FIRST)

        self.assertEqual([], self.rows("SELECT user_id FROM hof_wrapped WHERE guild_id = %s", (FIRST,)))

    async def test_a_server_whose_posts_were_deleted_is_done(self):
        """A later run would not find them either, so it is an empty year."""
        del self.second_channel.messages[10]

        with mock.patch("builtins.print"):
            self.assertEqual(0, await hof_wrapped.main(SECOND, self.bot, self.connection))

    async def test_the_earlier_years_posts_are_not_fetched(self):
        """Each would be fetched from Discord only to be dropped for its year."""
        fetched = []
        fetch = self.first_channel.fetch_message

        async def record(message_id):
            fetched.append(message_id)
            return await fetch(message_id)

        with mock.patch.object(self.first_channel, "fetch_message", record):
            await self.generate(FIRST)

        self.assertEqual([1, 2, 3], sorted(fetched))

    async def test_counts_posts_in_threads_archived_ones_included(self):
        """A forum's posts are threads, and threads are often archived by December"""
        self.feature(SourceThread(600, self.first_channel), 20, BOB, {"🔥": [ALICE.id]})
        self.feature(SourceThread(601, self.first_channel, archived=True), 21, BOB, {"😂": [CAROL.id]})
        await self.generate(FIRST)

        bob = self.wrapped(FIRST, BOB.id)
        self.assertEqual(3, bob["hof_message_posts"])
        # Counted for the channel the threads are in, not for each thread
        self.assertEqual({"500": 3}, bob["most_used_channels"])
        self.assertEqual({str(ALICE.id): 2, str(CAROL.id): 1}, bob["users_fans"])

    async def test_a_member_who_asked_not_to_be_featured_is_no_fan_without_a_post(self):
        """Carol never posted, so only the save can leave her out"""
        opt_out_repo.set_opted_out(self.connection, CAROL.id, True)
        await self.generate(FIRST)

        self.assertEqual({str(BOB.id): 2}, self.wrapped(FIRST, ALICE.id)["users_fans"])

    async def test_records_the_channels_posts_came_from(self):
        await self.generate(FIRST)

        self.assertEqual({str(self.first_channel.id): 2}, self.wrapped(FIRST, ALICE.id)["most_used_channels"])

    async def test_ranks_the_members(self):
        await self.generate(FIRST)

        self.assertEqual(1, self.wrapped(FIRST, ALICE.id)["user_ranks"]["hallOfFameMessagePosts"])
        self.assertEqual(2, self.wrapped(FIRST, BOB.id)["user_ranks"]["hallOfFameMessagePosts"])

    async def test_a_second_server_gets_only_its_own_members(self):
        """Wrapped runs server after server in one process, so nothing may carry over between them."""
        await self.generate(FIRST)
        await self.generate(SECOND)

        # Alice reacted to Dave's post there
        self.assertEqual({DAVE.id, ALICE.id}, {row[0] for row in self.rows(
            "SELECT user_id FROM hof_wrapped WHERE guild_id = %s", (SECOND,))})
        self.assertEqual(1, self.wrapped(SECOND, DAVE.id)["hof_message_posts"])

    async def test_the_first_server_is_unchanged_by_the_second(self):
        await self.generate(FIRST)
        before = self.rows("SELECT * FROM hof_wrapped WHERE guild_id = %s ORDER BY user_id", (FIRST,))
        await self.generate(SECOND)

        self.assertEqual(before, self.rows("SELECT * FROM hof_wrapped WHERE guild_id = %s ORDER BY user_id", (FIRST,)))

    async def test_generating_again_replaces_rather_than_duplicates(self):
        await self.generate(FIRST)
        await self.generate(FIRST)

        self.assertEqual([(3,)], self.rows("SELECT COUNT(*) FROM hof_wrapped WHERE guild_id = %s", (FIRST,)))
        self.assertEqual(2, self.wrapped(FIRST, ALICE.id)["hof_message_posts"])

    def delete_data(self, member):
        """What deleting their data on /my_data does to posts and Wrapped"""
        hall_of_fame_message_repo.remove_author(self.connection, member.id)
        hof_wrapped_repo.remember_deletion(self.connection, member.id)
        hof_wrapped_repo.delete_hof_wrapped_for_user(self.connection, member.id)

    async def test_a_deleted_member_is_not_generated_again(self):
        """Their posts have no author, and their reactions on Bob's post would otherwise bring them back."""
        self.delete_data(ALICE)
        await self.generate(FIRST)

        self.assertIsNone(self.wrapped(FIRST, ALICE.id))
        self.assertEqual({}, self.wrapped(FIRST, BOB.id)["users_fans"])

    async def test_a_member_who_only_reacted_and_deleted_is_not_generated_again(self):
        self.delete_data(CAROL)
        await self.generate(FIRST)

        self.assertIsNone(self.wrapped(FIRST, CAROL.id))
        self.assertEqual({str(BOB.id): 2}, self.wrapped(FIRST, ALICE.id)["users_fans"])

    async def test_a_deletion_in_an_earlier_year_leaves_them_in(self):
        """Their reactions this year came after they deleted, so they are new"""
        self.delete_data(CAROL)
        self.execute("UPDATE wrapped_deleted_member SET deleted_at = make_date(%s, 6, 1)",
                     (version.WRAPPED_YEAR - 1,))
        await self.generate(FIRST)

        self.assertIsNotNone(self.wrapped(FIRST, CAROL.id))

    async def only_reactor_keeps_no_row(self, after: bool):
        await self.delete_around_saving(CAROL, after)

        self.assertIsNone(self.wrapped(FIRST, CAROL.id))
        self.assertNotIn(str(CAROL.id), self.wrapped(FIRST, ALICE.id)["users_fans"])

    async def test_a_member_who_only_reacted_and_deletes_just_before_the_save_keeps_no_row(self):
        await self.only_reactor_keeps_no_row(after=False)

    async def test_a_member_who_only_reacted_and_deletes_just_after_the_save_keeps_no_row(self):
        await self.only_reactor_keeps_no_row(after=True)

    async def test_old_deletions_are_forgotten_after_the_year_after(self):
        self.delete_data(ALICE)
        self.delete_data(CAROL)
        self.execute("UPDATE wrapped_deleted_member SET deleted_at = CURRENT_TIMESTAMP - INTERVAL '3 years' "
                     "WHERE user_id = %s", (ALICE.id,))

        self.assertEqual(1, hof_wrapped_repo.forget_old_deletions(self.connection))
        self.assertEqual([(CAROL.id,)], self.rows("SELECT user_id FROM wrapped_deleted_member"))

    async def delete_while_reading(self, member):
        """Run Wrapped with the member deleting their data after the posts were read"""
        read_posts = hof_wrapped.process_hof_messages_from_db

        async def read_then_delete(run, guild, connection):
            result = await read_posts(run, guild, connection)
            self.delete_data(member)
            return result

        with mock.patch.object(hof_wrapped, "process_hof_messages_from_db", read_then_delete):
            await self.generate(FIRST)

    async def test_a_member_who_deletes_while_wrapped_runs_is_not_saved(self):
        await self.delete_while_reading(BOB)

        self.assertIsNone(self.wrapped(FIRST, BOB.id))

    async def test_a_member_who_deletes_while_wrapped_runs_leaves_every_fan_list(self):
        await self.delete_while_reading(BOB)

        alice = self.wrapped(FIRST, ALICE.id)
        self.assertEqual({str(CAROL.id): 1}, alice["users_fans"])
        self.assertEqual({}, alice["fan_of_users"])

    async def delete_around_saving(self, member, after: bool):
        """
        Run Wrapped with the member deleting their data once the posts are read: just before the server's rows
        are saved, or just after. A server's rows are saved together under the fan lists lock, so a deletion
        cannot land among them, and these are the last points it can land before and after them. Before, the
        save itself leaves the member out; after, the check once every row is saved removes them
        """
        save = hof_wrapped.save_server_wrapped
        saved = []

        def save_around_deletion(connection, guild_id, users, year, rankings=None):
            if not after:
                self.delete_data(member)
            save(connection, guild_id, users, year, rankings)
            saved.extend(user.id for user in users)
            if after:
                self.delete_data(member)

        with mock.patch.object(hof_wrapped, "save_server_wrapped", save_around_deletion):
            await self.generate(FIRST)
        self.assertEqual(3, len(saved))

    async def keeps_no_row_and_leaves_every_fan_list(self, after: bool):
        await self.delete_around_saving(BOB, after)

        self.assertIsNone(self.wrapped(FIRST, BOB.id))
        alice = self.wrapped(FIRST, ALICE.id)
        self.assertEqual({str(CAROL.id): 1}, alice["users_fans"])
        self.assertEqual({}, alice["fan_of_users"])

    async def test_a_member_who_deletes_just_before_the_save_keeps_no_row_and_leaves_every_fan_list(self):
        await self.keeps_no_row_and_leaves_every_fan_list(after=False)

    async def test_a_member_who_deletes_just_after_the_save_keeps_no_row_and_leaves_every_fan_list(self):
        await self.keeps_no_row_and_leaves_every_fan_list(after=True)

    async def test_a_server_that_fails_before_its_save_commits_keeps_none_of_its_rows(self):
        """A server is saved whole or not at all, so the next run makes it again rather than finishing it"""
        insert = hof_wrapped_repo.insert_hof_wrapped_rows
        written = []

        def write_then_lose_the_database(connection, rows, commit=True):
            insert(connection, rows, commit)
            written.extend(row["user_id"] for row in rows)
            raise psycopg2.OperationalError("server closed the connection unexpectedly")

        with mock.patch.object(hof_wrapped.hof_wrapped_repo, "insert_hof_wrapped_rows", write_then_lose_the_database):
            with self.assertRaises(psycopg2.OperationalError):
                await self.generate(FIRST)

        self.assertEqual(3, len(written))
        self.assertEqual([], hof_wrapped_repo.get_all_hof_wrapped_for_guild(self.connection, FIRST,
                                                                             version.WRAPPED_YEAR))

    async def test_a_member_who_deletes_is_not_ranked(self):
        """Bob is first with Alice gone, rather than ranked against a member who is not saved."""
        await self.delete_while_reading(ALICE)

        self.assertEqual(1, self.wrapped(FIRST, BOB.id)["user_ranks"]["hallOfFameMessagePosts"])

    async def test_a_member_who_asked_not_to_be_featured_gets_no_wrapped(self):
        """Their earlier posts stay, but a Wrapped would record whose posts they reacted to."""
        opt_out_repo.set_opted_out(self.connection, BOB.id, True)
        await self.generate(FIRST)

        self.assertIsNone(self.wrapped(FIRST, BOB.id))

    async def test_a_member_who_asked_not_to_be_featured_is_in_nobodys_fan_lists(self):
        opt_out_repo.set_opted_out(self.connection, BOB.id, True)
        await self.generate(FIRST)

        alice = self.wrapped(FIRST, ALICE.id)
        self.assertEqual({str(CAROL.id): 1}, alice["users_fans"])
        self.assertEqual({}, alice["fan_of_users"])

    async def test_a_member_who_asked_not_to_be_featured_is_not_ranked(self):
        opt_out_repo.set_opted_out(self.connection, ALICE.id, True)
        await self.generate(FIRST)

        self.assertEqual(1, self.wrapped(FIRST, BOB.id)["user_ranks"]["hallOfFameMessagePosts"])


class OptedOutFriendTests(WrappedTestCase):
    """
    A member's friends asking not to be featured: Alice and Bob react to each other's posts, and Alice also
    reacts to Dave's post in the second server. Whoever opts out must vanish from the others' Wrapped, from
    the day they ask, including a Wrapped generated before they asked
    """

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(main, "connection_pool", SingleConnectionPool(self.connection))
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def as_member(author):
        return types.SimpleNamespace(id=author.id, mention=f"<@{author.id}>",
                                     display_avatar=types.SimpleNamespace(url=f"https://cdn.example/{author.id}.png"))

    async def shown_to(self, author, guild_id=FIRST):
        """Everything /hof_wrapped shows the member, as one text"""
        row = hof_wrapped_repo.get_hof_wrapped(self.connection, guild_id, author.id, version.WRAPPED_YEAR)
        embed = await hof_wrapped.create_embed(self.as_member(author), row, self.bot)
        return " ".join([embed.description or ""] + [f"{field.name} {field.value}" for field in embed.fields])

    async def test_a_friend_who_opts_out_after_wrapped_vanishes_from_the_stored_fan_lists(self):
        await self.generate(FIRST)
        self.assertIn(str(BOB.id), self.wrapped(FIRST, ALICE.id)["users_fans"])
        await main.stop_featuring_member(BOB.id)

        alice = self.wrapped(FIRST, ALICE.id)
        # Carol, who never posted, is still a fan
        self.assertEqual({str(CAROL.id): 1}, alice["users_fans"])
        self.assertEqual({}, alice["fan_of_users"])

    async def test_a_friend_who_opts_out_after_wrapped_is_not_shown_in_it(self):
        await self.generate(FIRST)
        await main.stop_featuring_member(BOB.id)

        self.assertNotIn(f"<@{BOB.id}>", await self.shown_to(ALICE))

    async def test_their_reactions_no_longer_count_as_received(self):
        await self.generate(FIRST)
        await main.stop_featuring_member(BOB.id)

        # Carol's reaction is all that is left
        self.assertIn("1 reaction on your HOF posts", await self.shown_to(ALICE))

    async def test_their_own_earlier_wrapped_stays_for_them(self):
        """Like the rest of their earlier data, until they delete it."""
        await self.generate(FIRST)
        await main.stop_featuring_member(BOB.id)

        self.assertIsNotNone(self.wrapped(FIRST, BOB.id))

    async def test_the_servers_wrapped_leaves_them_out(self):
        await self.generate(FIRST)
        await main.stop_featuring_member(BOB.id)
        rows = hof_wrapped_repo.get_all_hof_wrapped_for_guild(self.connection, FIRST, version.WRAPPED_YEAR)
        embed = hof_wrapped.create_server_embed(types.SimpleNamespace(id=FIRST, name="First", icon=None), rows)
        shown = " ".join([embed.description or ""] + [f"{field.name} {field.value}" for field in embed.fields])

        self.assertEqual({ALICE.id, CAROL.id}, {row["user_id"] for row in rows})
        self.assertNotIn(f"<@{BOB.id}>", shown)
        self.assertIn(f"<@{ALICE.id}>", shown)

    async def test_a_friend_who_opts_out_while_wrapped_runs_is_left_out(self):
        read_posts = hof_wrapped.process_hof_messages_from_db

        async def read_then_opt_out(run, guild, connection):
            result = await read_posts(run, guild, connection)
            opt_out_repo.set_opted_out(self.connection, BOB.id, True)
            return result

        with mock.patch.object(hof_wrapped, "process_hof_messages_from_db", read_then_opt_out):
            await self.generate(FIRST)

        self.assertIsNone(self.wrapped(FIRST, BOB.id))
        self.assertEqual({str(CAROL.id): 1}, self.wrapped(FIRST, ALICE.id)["users_fans"])

    async def test_a_member_who_opts_out_before_the_message_search_is_not_searched_for(self):
        """The search reads from Discord, which the stored row being left out later cannot undo."""
        rank = hof_wrapped.rank_stats
        searched = []

        def rank_then_opt_out(users, *rest):
            opt_out_repo.set_opted_out(self.connection, BOB.id, True)
            return rank(users, *rest)

        async def count(_bot, _guild_id, user_id, _year):
            searched.append(user_id)
            return 100

        with mock.patch.object(hof_wrapped, "rank_stats", rank_then_opt_out), \
                mock.patch.object(hof_wrapped, "count_messages_sent", count):
            await self.generate(FIRST)

        self.assertNotIn(BOB.id, searched)
        self.assertIn(ALICE.id, searched)
        self.assertIsNone(self.wrapped(FIRST, BOB.id))

    async def test_the_posts_of_a_member_who_opted_out_are_not_fetched(self):
        """Their posts and the reactions on them are not read from Discord at all, not only left out after."""
        opt_out_repo.set_opted_out(self.connection, BOB.id, True)
        fetched = []
        fetch = self.first_channel.fetch_message

        async def record(message_id):
            fetched.append(message_id)
            return await fetch(message_id)

        with mock.patch.object(self.first_channel, "fetch_message", record):
            await self.generate(FIRST)

        self.assertNotIn(3, fetched)
        self.assertNotIn(4, fetched)
        self.assertIn(1, fetched)
        self.assertIsNone(self.wrapped(FIRST, BOB.id))

    async def test_a_friend_who_opted_out_is_left_out_in_every_server(self):
        """Alice reacted to Dave's post in the second server, where she never posted herself."""
        self.feature(self.second_channel, 11, ALICE, {"🔥": [DAVE.id]})
        opt_out_repo.set_opted_out(self.connection, ALICE.id, True)
        await self.generate(SECOND)

        self.assertIsNone(self.wrapped(SECOND, ALICE.id))
        self.assertEqual({}, self.wrapped(SECOND, DAVE.id)["fan_of_users"])
        self.assertEqual({}, self.wrapped(SECOND, DAVE.id)["users_fans"])

    async def test_featuring_again_puts_them_back_in_the_next_wrapped(self):
        await main.stop_featuring_member(BOB.id)
        opt_out_repo.set_opted_out(self.connection, BOB.id, False)
        await self.generate(FIRST)

        self.assertEqual({str(BOB.id): 2, str(CAROL.id): 1}, self.wrapped(FIRST, ALICE.id)["users_fans"])


@skip_without_database
class WrappedRacesTests(WrappedTestCase):
    """What can change while Wrapped runs: the server leaving, and a member deleting and posting again."""

    async def generate_with(self, after_reading):
        read_posts = hof_wrapped.process_hof_messages_from_db

        async def read_then(run, guild, connection):
            result = await read_posts(run, guild, connection)
            after_reading()
            return result

        with mock.patch.object(hof_wrapped, "process_hof_messages_from_db", read_then):
            await self.generate(FIRST)

    async def test_a_server_that_leaves_while_wrapped_runs_gets_none_and_others_keep_theirs(self):
        """Its posts go with it, which must not be taken as every member having deleted their data."""
        await self.generate(SECOND)
        dave_before = self.wrapped(SECOND, DAVE.id)
        await self.generate_with(lambda: utils.delete_database_context(FIRST, self.connection))

        self.assertEqual([(0,)], self.rows("SELECT COUNT(*) FROM hof_wrapped WHERE guild_id = %s", (FIRST,)))
        self.assertEqual(dave_before, self.wrapped(SECOND, DAVE.id))

    async def test_deleting_and_then_being_featured_again_does_not_restore_the_old_wrapped(self):
        """The new post makes Bob an author again, but the post counted for him now belongs to nobody."""
        def delete_then_post_again():
            hall_of_fame_message_repo.remove_author(self.connection, BOB.id)
            self.feature(self.first_channel, 20, BOB, {"🔥": [ALICE.id]})

        await self.generate_with(delete_then_post_again)

        self.assertIsNone(self.wrapped(FIRST, BOB.id))
        self.assertNotIn(str(BOB.id), self.wrapped(FIRST, ALICE.id)["users_fans"])

    async def main_with(self, guild_id, after_reading) -> int:
        read_posts = hof_wrapped.process_hof_messages_from_db

        async def read_then(run, guild, connection):
            result = await read_posts(run, guild, connection)
            after_reading()
            return result

        with mock.patch.object(hof_wrapped, "process_hof_messages_from_db", read_then), \
                mock.patch("builtins.print"):
            return await hof_wrapped.main(guild_id, self.bot, self.connection)

    async def test_says_only_the_posts_saved_after_a_member_opts_out(self):
        """Alice's two posts were counted when read, so the server's Wrapped was announced with three."""
        posts = await self.main_with(FIRST, lambda: opt_out_repo.set_opted_out(self.connection, ALICE.id, True))

        self.assertEqual(1, posts)

    async def test_a_server_whose_only_poster_opts_out_is_not_announced(self):
        posts = await self.main_with(SECOND, lambda: opt_out_repo.set_opted_out(self.connection, DAVE.id, True))

        self.assertEqual(0, posts)
        self.assertEqual([], self.rows("SELECT user_id FROM hof_wrapped WHERE guild_id = %s", (SECOND,)))

    async def test_a_server_whose_only_poster_opts_out_afterwards_has_no_wrapped_to_show(self):
        """Dave's row is kept, but /server_hof_wrapped leaves him out, so it showed an empty recap."""
        await self.generate(SECOND)
        opt_out_repo.set_opted_out(self.connection, DAVE.id, True)

        self.assertIsNotNone(self.wrapped(SECOND, DAVE.id))
        self.assertFalse(hof_wrapped_repo.check_if_guild_wrapped_data_exists(self.connection, SECOND,
                                                                             version.WRAPPED_YEAR))


@skip_without_database
class FanListsLockTests(DatabaseTestCase):
    """Two connections at once, as when a member opts out while Wrapped saves: the lock orders them."""

    def setUp(self):
        super().setUp()
        self.other = psycopg2.connect(database_url(), options=f"-c search_path={self.schema} -c TimeZone=UTC")
        self.addCleanup(self.other.close)

    def save_wrapped(self, connection, fans):
        hof_wrapped_repo.insert_hof_wrapped(connection, FIRST, ALICE.id, version.WRAPPED_YEAR, 0, 1, "{}", "{}",
                                            None, None, 0, json.dumps(fans), json.dumps(fans), "{}")

    def fan_list(self):
        return json.loads(self.rows("SELECT users_fans FROM hof_wrapped WHERE user_id = %s", (ALICE.id,))[0][0])

    def run_aside(self, work):
        """Start work on the other connection, and say whether it is still waiting a moment later"""
        thread = threading.Thread(target=work)
        thread.start()
        thread.join(timeout=1)
        return thread

    def test_a_wrapped_saved_while_an_opt_out_commits_leaves_the_member_out(self):
        """The save reads the opt-out list only once it holds the lock, after the opt-out committed."""
        opt_out_repo.set_opted_out(self.connection, BOB.id, True, commit=False)
        hof_wrapped_repo.remove_from_fan_lists(self.connection, BOB.id, commit=False)

        def save():
            self.save_wrapped(self.other, {str(BOB.id): 2})
            self.other.commit()

        thread = self.run_aside(save)
        self.assertTrue(thread.is_alive(), "the save did not wait for the opt-out")
        self.connection.commit()
        thread.join(timeout=10)

        self.assertEqual({}, self.fan_list())

    def test_a_wrapped_saved_between_an_opt_out_and_its_cleanup_is_cleaned(self):
        """The save sees the opt-out list before the opt-out commits, so the cleanup after it must catch it."""
        opt_out_repo.set_opted_out(self.connection, BOB.id, True, commit=False)

        def save():
            self.save_wrapped(self.other, {str(BOB.id): 2})

        thread = self.run_aside(save)
        self.assertFalse(thread.is_alive(), "the save waited although nothing held the lock yet")
        hof_wrapped_repo.remove_from_fan_lists(self.connection, BOB.id, commit=False)
        self.connection.commit()

        self.assertEqual({}, self.fan_list())

@skip_without_database
class LadderNeighbourTests(DatabaseTestCase):
    """The card's ranks ladder picks the members ranked next to the member, as Wrapped stored the ranks."""

    def save(self, user_id, posts, rank, user_ranks=None):
        hof_wrapped_repo.insert_hof_wrapped(
            self.connection, guild_id=FIRST, user_id=user_id, year=version.WRAPPED_YEAR, reaction_count=0,
            hof_message_posts=posts, most_used_channels="{}", most_used_emojis="{}",
            most_reacted_post_message_id=None, most_reacted_post_channel_id=None,
            most_reacted_post_reaction_count=0, fan_of_users="{}", users_fans="{}",
            user_ranks=user_ranks or json.dumps({"hallOfFameMessagePosts": rank, "usersFans": 1}))

    def neighbours(self, rank):
        return (hof_wrapped_repo.find_member_ahead(self.connection, FIRST, version.WRAPPED_YEAR, rank),
                hof_wrapped_repo.find_member_behind(self.connection, FIRST, version.WRAPPED_YEAR, rank))

    def test_a_member_level_on_posts_is_still_the_next_rung(self):
        """Ranked 2 and 3 with 6 posts each: a strictly-more query skipped from #3 straight to #1."""
        self.save(ALICE.id, 9, 1)
        self.save(BOB.id, 6, 2)
        self.save(CAROL.id, 6, 3)
        self.save(DAVE.id, 4, 4)

        self.assertEqual(((BOB.id, 6, 2), (DAVE.id, 4, 4)), self.neighbours(3))
        self.assertEqual(((ALICE.id, 9, 1), (CAROL.id, 6, 3)), self.neighbours(2))

    def test_the_top_and_the_last_member_with_a_post(self):
        self.save(ALICE.id, 9, 1)
        self.save(BOB.id, 6, 2)
        self.save(CAROL.id, 0, 3)

        self.assertEqual((None, (BOB.id, 6, 2)), self.neighbours(1))
        self.assertEqual(((ALICE.id, 9, 1), None), self.neighbours(2))

    def test_skips_a_member_who_asked_not_to_be_featured(self):
        self.save(ALICE.id, 9, 1)
        self.save(BOB.id, 6, 2)
        self.save(CAROL.id, 4, 3)
        self.save(DAVE.id, 2, 4)
        opt_out_repo.set_opted_out(self.connection, BOB.id, True)
        opt_out_repo.set_opted_out(self.connection, DAVE.id, True)

        self.assertEqual(((ALICE.id, 9, 1), None), self.neighbours(3))

    def test_ranks_stored_in_another_shape_are_passed_over(self):
        self.save(ALICE.id, 9, None, user_ranks="1")
        self.save(BOB.id, 6, None, user_ranks="{}")
        self.save(CAROL.id, 4, 3)

        self.assertEqual((None, None), self.neighbours(3))


@skip_without_database
class GlobalWrappedTotalsTests(DatabaseTestCase):
    """Everyone's Wrapped numbers across servers, for the top percentages on a member's Wrapped."""

    def save(self, guild_id, user_id, posts, messages_sent=None, users_fans="{}", fan_of_users="{}",
             most_used_emojis="{}", most_used_channels="{}"):
        hof_wrapped_repo.insert_hof_wrapped(
            self.connection, guild_id=guild_id, user_id=user_id, year=version.WRAPPED_YEAR, reaction_count=0,
            hof_message_posts=posts, most_used_channels=most_used_channels, most_used_emojis=most_used_emojis,
            most_reacted_post_message_id=None, most_reacted_post_channel_id=None,
            most_reacted_post_reaction_count=0, fan_of_users=fan_of_users, users_fans=users_fans, user_ranks="{}")
        if messages_sent is not None:
            self.execute("UPDATE hof_wrapped SET messages_sent = %s WHERE guild_id = %s AND user_id = %s",
                         (messages_sent, guild_id, user_id))

    def setUp(self):
        super().setUp()
        for guild_id in (FIRST, SECOND):
            server_config_repo.insert_server_config(self.connection, guild_id)
            # Members with nothing, in both servers
            for member in range(10):
                self.save(guild_id, 1000 + member, 0)
        self.save(FIRST, 1, 3, messages_sent=30, users_fans=json.dumps({"7": 4, "8": 2}),
                  fan_of_users=json.dumps({"2": 5}), most_used_emojis=json.dumps({"🔥": 5}),
                  most_used_channels=json.dumps({"500": 3}))
        self.save(SECOND, 1, 2, users_fans=json.dumps({"9": 1}), most_used_channels=json.dumps({"800": 1, "801": 1}))
        # A Wrapped stored before these columns held JSON objects counts as none of them
        self.save(FIRST, 2, 4, messages_sent=8, users_fans="[]", most_used_channels="")

    def totals(self):
        return sorted(hof_wrapped_repo.get_global_wrapped_totals(self.connection, version.WRAPPED_YEAR))

    def test_adds_up_each_members_numbers_across_servers(self):
        # The members with nothing are in both servers, so each is counted once
        self.assertEqual([(0,) * 6] * 10 + [(4, 0, 0, 0, 4, 8), (5, 7, 5, 3, 3, 30)], self.totals())
        self.assertEqual(dict(zip(hof_wrapped_repo.GLOBAL_FIELDS, (5, 7, 5, 3, 3, 30))),
                         hof_wrapped_repo.get_member_global_wrapped(self.connection, 1, version.WRAPPED_YEAR))

    def test_leaves_out_servers_not_counted_in_totals_across_servers(self):
        self.execute("UPDATE server_configs SET count_in_global_profiles = FALSE WHERE guild_id = %s", (SECOND,))

        self.assertIn((3, 6, 5, 1, 3, 30), self.totals())

    def test_counts_a_server_of_one(self):
        self.execute("DELETE FROM hof_wrapped WHERE guild_id = %s AND user_id <> 1", (SECOND,))

        self.assertIn((5, 7, 5, 3, 3, 30), self.totals())

    def test_leaves_out_opted_out_members_and_hidden_totals(self):
        opt_out_repo.set_opted_out(self.connection, 1, True)
        self.assertNotIn(5, [row[0] for row in self.totals()])

        self.execute("INSERT INTO hidden_global_profile (user_id) VALUES (2)")
        self.assertEqual([0], sorted({row[0] for row in self.totals()}))
        self.assertEqual(dict.fromkeys(hof_wrapped_repo.GLOBAL_FIELDS, 0),
                         hof_wrapped_repo.get_member_global_wrapped(self.connection, 2, version.WRAPPED_YEAR))

    def test_counts_reactions_to_own_posts_where_the_server_counts_the_authors_own_reaction(self):
        self.execute("UPDATE hof_wrapped SET users_fans = %s, fan_of_users = %s WHERE guild_id = %s AND user_id = 1",
                     (json.dumps({"1": 9, "7": 4, "8": 2}), json.dumps({"1": 9, "2": 5}), FIRST))

        self.assertEqual(dict(zip(hof_wrapped_repo.GLOBAL_FIELDS, (5, 16, 14, 3, 3, 30))),
                         hof_wrapped_repo.get_member_global_wrapped(self.connection, 1, version.WRAPPED_YEAR))

        self.execute("UPDATE server_configs SET include_author_in_reaction_calculation = FALSE WHERE guild_id = %s",
                     (FIRST,))
        self.assertEqual(dict(zip(hof_wrapped_repo.GLOBAL_FIELDS, (5, 7, 5, 3, 3, 30))),
                         hof_wrapped_repo.get_member_global_wrapped(self.connection, 1, version.WRAPPED_YEAR))

    def test_reads_a_servers_fame_rates(self):
        self.assertEqual([(3, 30), (4, 8)], sorted(hof_wrapped_repo.get_guild_fame_rates(
            self.connection, FIRST, version.WRAPPED_YEAR)))



@skip_without_database
class GlobalWrappedTotalsLoadTests(DatabaseTestCase):
    """
    Everyone's totals read from a year of Wrapped at the scale of Hall of Fame's servers: 600 servers of 40
    members each, every one with fans, emojis and channels stored as JSON. Read once an hour, so the first card in
    each hour waits for it. The bound is loose, to catch a query that grows faster than the rows, not to time the Pi
    """

    SERVERS, MEMBERS, SECONDS = 600, 40, 20

    def setUp(self):
        super().setUp()
        self.execute("INSERT INTO server_configs (guild_id) SELECT guild FROM generate_series(1, %s) AS guild",
                     (self.SERVERS,))
        # Each member is in two servers next to each other, so their numbers are added up across servers
        self.execute(
            """
            INSERT INTO hof_wrapped (guild_id, user_id, year, reaction_count, hof_message_posts, most_used_channels,
                                     most_used_emojis, fan_of_users, users_fans, user_ranks, messages_sent)
            SELECT guild, (guild / 2) * 100 + member, %s, 0, member %% 7,
                   '{"500": 3, "501": 1}', '{"🔥": 5, "💀": 1}', '{"2": 5}', '{"7": 4, "8": 2}', '{}', 100
            FROM generate_series(1, %s) AS guild, generate_series(1, %s) AS member
            """, (version.WRAPPED_YEAR, self.SERVERS, self.MEMBERS))

    def test_everyones_totals_for_hall_of_fames_servers(self):
        started = time.perf_counter()
        totals = hof_wrapped_repo.get_global_wrapped_totals(self.connection, version.WRAPPED_YEAR)
        took = time.perf_counter() - started

        self.assertLess(took, self.SECONDS, f"everyone's totals took {took:.1f}s")
        self.assertEqual((self.SERVERS // 2 + 1) * self.MEMBERS, len(totals))
        # Member 3 of servers 2 and 3: 3 posts, 6 received, 5 given and 2 channels in each, added up
        self.assertEqual(dict(zip(hof_wrapped_repo.GLOBAL_FIELDS, (6, 12, 10, 4, 6, 200))),
                         hof_wrapped_repo.get_member_global_wrapped(self.connection, 103, version.WRAPPED_YEAR))


if __name__ == "__main__":
    unittest.main()
