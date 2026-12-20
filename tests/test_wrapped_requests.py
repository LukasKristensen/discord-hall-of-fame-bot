"""How many requests Wrapped sends Discord, and how it spreads them over servers so each waits on its own rate limits."""

import asyncio
import os
import types
import unittest
from unittest import mock

import hof_wrapped
import message_reactions
from enums import calculation_method_type

from tests.fakes import FakeMessage, FakeReaction, FakeUser

AUTHOR, FRIEND, OTHER = 1, 2, 3


class CountingReaction(FakeReaction):
    """A reaction that counts how often its users are asked of Discord"""

    def __init__(self, emoji, user_ids):
        super().__init__(emoji, user_ids)
        self.asked = 0

    async def users(self):
        self.asked += 1
        for user_id in self.user_ids:
            yield FakeUser(user_id)


def reaction_config(method, include_author=False):
    return {"reaction_count_calculation_method": method, "include_author_in_reaction_calculation": include_author,
            "custom_emoji_check_logic": False, "whitelisted_emojis": None}


class ReactorsReadOnceTests(unittest.IsolatedAsyncioTestCase):
    """A post's reactors are read once and serve both its reaction count and who reacted to whom"""

    async def process(self, config):
        reactions = [CountingReaction("🔥", [AUTHOR, FRIEND]), CountingReaction("😂", [FRIEND, OTHER])]
        message = FakeMessage(AUTHOR, reactions)
        run = hof_wrapped.ServerWrapped(1)
        run.reaction_config = config
        run.users[AUTHOR] = hof_wrapped.User(AUTHOR)
        await hof_wrapped.process_message_reactions(run, message, None)
        return run, reactions

    async def test_each_reaction_is_asked_for_once_whatever_the_counting_method(self):
        for method in (calculation_method_type.UNIQUE_USERS, calculation_method_type.TOTAL_REACTIONS,
                       calculation_method_type.MOST_REACTIONS_ON_EMOJI):
            for include_author in (False, True):
                with self.subTest(method=method, include_author=include_author):
                    _run, reactions = await self.process(reaction_config(method, include_author))

                    self.assertEqual([1, 1], [reaction.asked for reaction in reactions])

    async def test_the_post_counts_as_the_server_counts_it(self):
        for method, include_author, expected in ((calculation_method_type.UNIQUE_USERS, False, 2),
                                                 (calculation_method_type.UNIQUE_USERS, True, 3),
                                                 (calculation_method_type.TOTAL_REACTIONS, False, 3),
                                                 (calculation_method_type.TOTAL_REACTIONS, True, 4),
                                                 (calculation_method_type.MOST_REACTIONS_ON_EMOJI, False, 2)):
            with self.subTest(method=method, include_author=include_author):
                run, _reactions = await self.process(reaction_config(method, include_author))

                self.assertEqual(expected, run.users[AUTHOR].mostReactedPost["reaction_count"])

    async def test_who_reacted_to_whom_is_kept(self):
        run, _reactions = await self.process(reaction_config(calculation_method_type.UNIQUE_USERS))

        self.assertEqual({AUTHOR: 1, FRIEND: 1, OTHER: 1}, run.users[AUTHOR].usersFans)
        self.assertEqual(2, run.users[FRIEND].reactionCount)


class ReactionCountWithReactorsTests(unittest.IsolatedAsyncioTestCase):
    """Counting from reactors already read gives what asking Discord gives, without asking"""

    async def test_every_method_counts_the_same_either_way(self):
        for method in (calculation_method_type.UNIQUE_USERS, calculation_method_type.TOTAL_REACTIONS,
                       calculation_method_type.MOST_REACTIONS_ON_EMOJI):
            for include_author in (False, True):
                with self.subTest(method=method, include_author=include_author):
                    config = reaction_config(method, include_author)
                    reactions = [CountingReaction("🔥", [AUTHOR, FRIEND]), CountingReaction("😂", [FRIEND, OTHER])]
                    message = FakeMessage(AUTHOR, reactions)
                    asked = await message_reactions.reaction_count(message, None, config)
                    reactors = {reaction.emoji: [FakeUser(user_id) for user_id in reaction.user_ids]
                                for reaction in reactions}
                    before = [reaction.asked for reaction in reactions]

                    given = await message_reactions.reaction_count(message, None, config, reactors=reactors)

                    self.assertEqual(asked, given)
                    self.assertEqual(before, [reaction.asked for reaction in reactions])


class ChannelsFoundOnceTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_channel_is_asked_for_once_per_server(self):
        asked = []

        async def find(_guild, channel_id):
            asked.append(channel_id)
            return types.SimpleNamespace(id=channel_id)

        run = hof_wrapped.ServerWrapped(1)
        with mock.patch.object(hof_wrapped.wrapped_card, "find_channel", find):
            for channel_id in (10, 10, 20, 10):
                await hof_wrapped.find_channel(run, None, channel_id)

        self.assertEqual([10, 20], asked)

    async def test_a_channel_that_is_gone_is_not_asked_for_again(self):
        asked = []

        async def find(_guild, channel_id):
            asked.append(channel_id)
            return None

        run = hof_wrapped.ServerWrapped(1)
        with mock.patch.object(hof_wrapped.wrapped_card, "find_channel", find):
            self.assertIsNone(await hof_wrapped.find_channel(run, None, 10))
            self.assertIsNone(await hof_wrapped.find_channel(run, None, 10))

        self.assertEqual([10], asked)


class ServersAtOnceTests(unittest.IsolatedAsyncioTestCase):
    """Servers are made side by side, a few at a time, and one failing leaves the others to finish"""

    async def make(self, guild_ids, at_once, fail=()):
        running, most, made = set(), [0], []

        async def make_one(guild, _bot):
            running.add(guild.id)
            most[0] = max(most[0], len(running))
            await asyncio.sleep(0.01)
            running.discard(guild.id)
            if guild.id in fail:
                raise RuntimeError("Discord went away")
            made.append(guild.id)

        guilds = [types.SimpleNamespace(id=guild_id) for guild_id in guild_ids]
        with mock.patch.object(hof_wrapped, "make_server_wrapped", make_one), \
                mock.patch("builtins.print"), mock.patch.object(hof_wrapped.traceback, "print_exc"):
            await hof_wrapped.make_wrapped_for_servers(guilds, None, at_once)
        return most[0], made

    async def test_no_more_than_the_limit_run_at_once(self):
        most, made = await self.make(range(10), 3)

        self.assertEqual(3, most)
        self.assertEqual(set(range(10)), set(made))

    async def test_one_at_a_time_when_the_limit_is_one(self):
        most, _made = await self.make(range(4), 1)

        self.assertEqual(1, most)

    async def test_a_server_that_fails_leaves_the_others_to_finish(self):
        _most, made = await self.make(range(5), 2, fail={1})

        self.assertEqual({0, 2, 3, 4}, set(made))

    def test_the_number_at_once_can_be_set_for_a_run(self):
        for value, expected in ((None, hof_wrapped.servers_at_once), ("8", 8), ("1", 1), ("0", 1),
                                ("lots", hof_wrapped.servers_at_once)):
            with self.subTest(value=value):
                environment = {} if value is None else {"WRAPPED_SERVERS_AT_ONCE": value}
                with mock.patch.dict(os.environ, environment):
                    if value is None:
                        os.environ.pop("WRAPPED_SERVERS_AT_ONCE", None)
                    self.assertEqual(expected, hof_wrapped.servers_at_once_for_run())


class RunStartTests(unittest.IsolatedAsyncioTestCase):
    """The run starts once, and closes the bot however it ends"""

    def bot(self):
        closed = []

        async def close():
            closed.append(True)

        bot = types.SimpleNamespace(user=types.SimpleNamespace(id=1), guilds=[], close=close)
        return bot, closed

    async def start(self, bot, connect, make=None):
        made = []

        async def make_all(guilds, _bot, _at_once):
            made.append(list(guilds))
            if make:
                make()

        with mock.patch.object(hof_wrapped.psycopg2, "connect", connect), \
                mock.patch.object(hof_wrapped.environment, "database_settings", lambda: {}), \
                mock.patch.object(hof_wrapped.hof_wrapped_repo, "create_hof_wrapped_table", lambda _c: None), \
                mock.patch.object(hof_wrapped.hof_wrapped_guild_status_repo, "create_hof_wrapped_progress_table",
                                  lambda _c: None), \
                mock.patch.object(hof_wrapped, "make_wrapped_for_servers", make_all), \
                mock.patch.object(hof_wrapped, "database_waits", ()), \
                mock.patch("builtins.print"):
            await hof_wrapped.run_wrapped(bot, [])
        return made

    async def test_a_database_that_cannot_be_reached_ends_the_run(self):
        """Left logged in, the run would sit with nothing to do, and the guard would stop a later start"""
        bot, closed = self.bot()

        def unreachable(**_settings):
            raise hof_wrapped.psycopg2.OperationalError("could not connect")

        with self.assertRaises(hof_wrapped.psycopg2.OperationalError):
            await self.start(bot, unreachable)

        self.assertEqual([True], closed)

    async def test_the_bot_is_closed_when_the_run_is_done(self):
        bot, closed = self.bot()
        connection = mock.Mock()

        made = await self.start(bot, lambda **_settings: connection)

        self.assertEqual([[]], made)
        self.assertEqual([True], closed)
        connection.close.assert_called_once()

    async def test_ready_again_after_a_reconnect_starts_nothing(self):
        bot, closed = self.bot()
        connection = mock.Mock()

        await self.start(bot, lambda **_settings: connection)
        made = await self.start(bot, lambda **_settings: connection)

        self.assertEqual([], made)
        self.assertEqual([True], closed)


class ConnectDatabaseTests(unittest.IsolatedAsyncioTestCase):
    """A database that drops out for a while is waited for, rather than failing every server made meanwhile"""

    async def connect(self, outcomes, waits):
        tries, slept = [], []

        def connect(**settings):
            tries.append(settings)
            outcome = outcomes[len(tries) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async def sleep(seconds):
            slept.append(seconds)

        with mock.patch.object(hof_wrapped.psycopg2, "connect", connect), \
                mock.patch.object(hof_wrapped.environment, "database_settings", lambda: {"host": "db"}), \
                mock.patch.object(hof_wrapped, "database_waits", waits), \
                mock.patch.object(hof_wrapped.asyncio, "sleep", sleep), \
                mock.patch("builtins.print"):
            connection = await hof_wrapped.connect_database()
        return connection, tries, slept

    async def test_tries_again_after_each_wait_until_the_database_answers(self):
        unreachable = hof_wrapped.psycopg2.OperationalError("could not connect")
        connection, tries, slept = await self.connect([unreachable, unreachable, "connection"], (5, 10, 20))

        self.assertEqual("connection", connection)
        self.assertEqual([5, 10], slept)
        self.assertEqual(3, len(tries))

    async def test_raises_once_every_wait_is_used_up(self):
        unreachable = hof_wrapped.psycopg2.OperationalError("could not connect")
        with self.assertRaises(hof_wrapped.psycopg2.OperationalError):
            await self.connect([unreachable] * 3, (5, 10))

    async def test_a_database_that_does_not_answer_gives_up_within_seconds(self):
        _connection, tries, _slept = await self.connect(["connection"], ())

        self.assertEqual("db", tries[0]["host"])
        self.assertEqual(hof_wrapped.connect_timeout_seconds, tries[0]["connect_timeout"])
        self.assertLessEqual(hof_wrapped.connect_timeout_seconds, 30)
        self.assertEqual(1, tries[0]["keepalives"])

    async def test_connects_without_holding_up_the_bot(self):
        """Connecting runs in a thread, so Discord's heartbeat is answered while a slow database is waited for"""
        threads = []

        async def to_thread(function, *args, **kwargs):
            threads.append(function)
            return function(*args, **kwargs)

        with mock.patch.object(hof_wrapped.asyncio, "to_thread", to_thread):
            await self.connect(["connection"], ())

        self.assertEqual(1, len(threads))


class TransactionTests(unittest.TestCase):
    """A server's connection commits each statement on its own, apart from what must be written together"""

    def connection(self):
        return mock.Mock(autocommit=True)

    def test_commits_once_at_the_end_and_commits_each_statement_again_after(self):
        connection = self.connection()
        with hof_wrapped.transaction(connection):
            self.assertFalse(connection.autocommit)

        connection.commit.assert_called_once()
        connection.rollback.assert_not_called()
        self.assertTrue(connection.autocommit)

    def test_rolls_back_what_was_written_when_it_fails(self):
        connection = self.connection()
        with self.assertRaises(RuntimeError):
            with hof_wrapped.transaction(connection):
                raise RuntimeError("the database went away")

        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()
        self.assertTrue(connection.autocommit)

    def test_leaves_a_connection_already_in_a_transaction_as_it_is(self):
        connection = mock.Mock(autocommit=False)
        with hof_wrapped.transaction(connection):
            pass

        connection.commit.assert_called_once()
        self.assertFalse(connection.autocommit)


class SaveServerWrappedTests(unittest.TestCase):
    """A server's members are saved together, so it is saved whole or not at all"""

    def users(self, *user_ids):
        return [hof_wrapped.User(user_id) for user_id in user_ids]

    def test_every_member_is_saved_in_one_statement(self):
        """So the fan lists lock, which the bot's opt-out and data deletion wait for, is held for one statement"""
        connection = mock.Mock(autocommit=True)
        calls = []

        def insert(_connection, rows, commit=True):
            calls.append(([row["user_id"] for row in rows], commit))

        with mock.patch.object(hof_wrapped.hof_wrapped_repo, "insert_hof_wrapped_rows", insert):
            hof_wrapped.save_server_wrapped(connection, 1, self.users(10, 20, 30), 2026, {})

        self.assertEqual([([10, 20, 30], False)], calls)
        connection.commit.assert_called_once()

    def test_a_failure_saves_none_of_the_server(self):
        connection = mock.Mock(autocommit=True)

        def insert(_connection, _rows, commit=True):
            raise hof_wrapped.psycopg2.OperationalError("server closed the connection unexpectedly")

        with mock.patch.object(hof_wrapped.hof_wrapped_repo, "insert_hof_wrapped_rows", insert):
            with self.assertRaises(hof_wrapped.psycopg2.OperationalError):
                hof_wrapped.save_server_wrapped(connection, 1, self.users(10, 20, 30), 2026, {})

        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()


class PostsReadLineTests(unittest.TestCase):
    """The log says why a server's posts were left out, so a year without a Wrapped can be explained"""

    def test_counts_every_post_when_none_was_left_out(self):
        run = hof_wrapped.ServerWrapped(1)

        self.assertEqual("19 of 19 posts counted", hof_wrapped.posts_read_line(run, 19))

    def test_names_each_reason_with_the_most_first(self):
        run = hof_wrapped.ServerWrapped(1)
        run.skipped[hof_wrapped.SKIPPED_BOT] = 12
        run.skipped[hof_wrapped.SKIPPED_GONE] = 5
        run.skipped[hof_wrapped.SKIPPED_OTHER_YEAR] = 2

        self.assertEqual("0 of 19 posts counted, left out: 12 by bots, 5 deleted or out of the bot's reach, "
                         "2 written in another year", hof_wrapped.posts_read_line(run, 19))

    def test_posts_discord_did_not_hand_over_are_named_too(self):
        run = hof_wrapped.ServerWrapped(1)
        run.posts_not_read = 3

        self.assertEqual("7 of 10 posts counted, left out: 3 not read from Discord",
                         hof_wrapped.posts_read_line(run, 10))


if __name__ == "__main__":
    unittest.main()
