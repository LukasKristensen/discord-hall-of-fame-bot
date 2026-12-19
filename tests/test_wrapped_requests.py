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


if __name__ == "__main__":
    unittest.main()
