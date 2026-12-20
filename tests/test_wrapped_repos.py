"""Tests for the two tables behind Hall of Fame Wrapped.

``hof_wrapped`` holds one finished wrapped per member per year, and ``hof_wrapped_progress`` records
how far the yearly generation got for a guild. The generation walks a guild's whole history, so the
progress table is what lets it be resumed rather than started again, and both tables are keyed by
year so that one year's run cannot overwrite another's.
"""

import json
import unittest

from repositories import hof_wrapped_guild_status_repo, hof_wrapped_repo

from tests.fakes import FakeConnection

WRAPPED_COLUMNS = ["id", "guild_id", "user_id", "year", "reaction_count", "hof_message_posts",
                   "most_used_channels", "most_used_emojis", "most_reacted_post_message_id",
                   "most_reacted_post_channel_id", "most_reacted_post_reaction_count",
                   "fan_of_users", "users_fans", "created_at", "user_ranks"]

WRAPPED_ROW = (1, 200, 77, 2025, 640, 32, "general", "😂", 4242, 100, 55,
               "88", "99", None, "1")


def insert_arguments(**overrides):
    arguments = {
        "guild_id": 200,
        "user_id": 77,
        "year": 2025,
        "reaction_count": 640,
        "hof_message_posts": 32,
        "most_used_channels": "general",
        "most_used_emojis": "😂",
        "most_reacted_post_message_id": 4242,
        "most_reacted_post_channel_id": 100,
        "most_reacted_post_reaction_count": 55,
        "fan_of_users": "88",
        "messages_sent": 8132,
        "users_fans": "99",
        "user_ranks": "1",
    }
    arguments.update(overrides)
    return arguments


class GetHofWrappedTests(unittest.TestCase):
    def test_maps_the_row_to_its_column_names(self):
        connection = FakeConnection(row=WRAPPED_ROW, description=WRAPPED_COLUMNS)
        wrapped = hof_wrapped_repo.get_hof_wrapped(connection, 200, 77, 2025)

        self.assertEqual(640, wrapped["reaction_count"])
        self.assertEqual(32, wrapped["hof_message_posts"])
        self.assertEqual(2025, wrapped["year"])

    def test_returns_nothing_for_a_member_with_no_wrapped_that_year(self):
        connection = FakeConnection(row=None, description=WRAPPED_COLUMNS)
        self.assertIsNone(hof_wrapped_repo.get_hof_wrapped(connection, 200, 77, 2025))

    def test_reads_one_member_in_one_guild_for_one_year(self):
        connection = FakeConnection(row=WRAPPED_ROW, description=WRAPPED_COLUMNS)
        hof_wrapped_repo.get_hof_wrapped(connection, 200, 77, 2025)

        self.assertEqual([(200, 77, 2025)], connection.parameters)

    def test_closes_the_cursor_when_a_wrapped_is_found(self):
        connection = FakeConnection(row=WRAPPED_ROW, description=WRAPPED_COLUMNS)
        hof_wrapped_repo.get_hof_wrapped(connection, 200, 77, 2025)

        self.assertTrue(all(cursor.closed for cursor in connection.cursors))

    def test_closes_the_cursor_when_no_wrapped_is_found(self):
        """A miss is the common case in a fresh guild, so it must not leak a cursor each time."""
        connection = FakeConnection(row=None, description=WRAPPED_COLUMNS)
        hof_wrapped_repo.get_hof_wrapped(connection, 200, 77, 2025)

        self.assertTrue(all(cursor.closed for cursor in connection.cursors))


class GetAllHofWrappedForGuildTests(unittest.TestCase):
    def test_maps_every_member(self):
        connection = FakeConnection(rows=[WRAPPED_ROW, WRAPPED_ROW], description=WRAPPED_COLUMNS)
        wrapped = hof_wrapped_repo.get_all_hof_wrapped_for_guild(connection, 200, 2025)

        self.assertEqual(2, len(wrapped))
        self.assertEqual(640, wrapped[0]["reaction_count"])

    def test_returns_nothing_for_a_guild_with_no_wrapped_that_year(self):
        connection = FakeConnection(rows=[], description=WRAPPED_COLUMNS)
        self.assertEqual([], hof_wrapped_repo.get_all_hof_wrapped_for_guild(connection, 200, 2025))

    def test_reads_one_guild_and_one_year(self):
        connection = FakeConnection(rows=[], description=WRAPPED_COLUMNS)
        hof_wrapped_repo.get_all_hof_wrapped_for_guild(connection, 200, 2025)

        self.assertEqual([(200, 2025)], connection.parameters)


class WalkComparisonTests(unittest.TestCase):
    """What the Walk of Fame card compares a member with: the board's total and the member just ahead."""

    def test_counts_every_post_in_the_years_wrapped(self):
        connection = FakeConnection(row=(412,))

        self.assertEqual(412, hof_wrapped_repo.count_wrapped_posts(connection, 200, 2026))
        self.assertEqual([(200, 2026)], connection.parameters)

    def test_the_board_leaves_out_members_who_asked_not_to_be_featured(self):
        connection = FakeConnection(row=(0,))
        hof_wrapped_repo.count_wrapped_posts(connection, 200, 2026)

        self.assertIn("opted_out_member", connection.queries[0])

    def test_names_the_member_ranked_just_ahead(self):
        """By stored rank, so a member level on posts is still the next rung up"""
        connection = FakeConnection(row=(55, 9, 1))

        self.assertEqual((55, 9, 1), hof_wrapped_repo.find_member_ahead(connection, 200, 2026, 2))
        self.assertEqual([(200, 2026, 2)], connection.parameters)
        query = " ".join(connection.queries[0].split())
        self.assertIn("WHERE rank < %s ORDER BY rank DESC LIMIT 1", query)

    def test_names_the_member_ranked_just_behind_with_a_post(self):
        connection = FakeConnection(row=(56, 4, 3))

        self.assertEqual((56, 4, 3), hof_wrapped_repo.find_member_behind(connection, 200, 2026, 2))
        self.assertEqual([(200, 2026, 2)], connection.parameters)
        query = " ".join(connection.queries[0].split())
        self.assertIn("hof_message_posts > 0", query)
        self.assertIn("WHERE rank > %s ORDER BY rank ASC LIMIT 1", query)

    def test_reads_only_ranks_stored_as_an_object(self):
        """Anything else is passed over rather than failing the cast for the whole card"""
        connection = FakeConnection(row=None)
        hof_wrapped_repo.find_member_ahead(connection, 200, 2026, 2)

        self.assertIn("CASE WHEN user_ranks LIKE '{%%'", connection.queries[0])

    def test_nobody_is_ahead_of_the_top_member_or_behind_the_last(self):
        self.assertIsNone(hof_wrapped_repo.find_member_ahead(FakeConnection(row=None), 200, 2026, 40))
        self.assertIsNone(hof_wrapped_repo.find_member_behind(FakeConnection(row=None), 200, 2026, 1))

    def test_never_names_a_member_who_asked_not_to_be_featured(self):
        for find in (hof_wrapped_repo.find_member_ahead, hof_wrapped_repo.find_member_behind):
            with self.subTest(find=find.__name__):
                connection = FakeConnection(row=None)
                find(connection, 200, 2026, 6)

                self.assertIn("NOT EXISTS (SELECT 1 FROM opted_out_member", connection.queries[0])


class GlobalWrappedTotalsTests(unittest.TestCase):
    """Everyone's Wrapped numbers across servers, for a member's top percentages on Hall of Fame."""

    def test_returns_each_members_numbers_alone(self):
        connection = FakeConnection(rows=[(1, 2, 3, 5, 1, 100), (9, 0, 0, 1, 0, 0)])

        self.assertEqual([(1, 2, 3, 5, 1, 100), (9, 0, 0, 1, 0, 0)],
                         hof_wrapped_repo.get_global_wrapped_totals(connection, 2026))
        query = " ".join(connection.queries[0].split())
        self.assertTrue(query.endswith("GROUP BY counted.user_id"))
        self.assertNotIn("SELECT counted.user_id", query, "never who the numbers belong to")
        self.assertEqual([{"year": 2026}], connection.parameters)

    def test_reads_one_member_by_field(self):
        connection = FakeConnection(row=(7, 20, 3, 2, 7, 700))

        self.assertEqual(dict(zip(hof_wrapped_repo.GLOBAL_FIELDS, (7, 20, 3, 2, 7, 700))),
                         hof_wrapped_repo.get_member_global_wrapped(connection, 77, 2026))
        self.assertIn("AND hof_wrapped.user_id = %(user_id)s", connection.queries[0])

    def test_one_member_with_nothing_that_counts_is_all_zero(self):
        connection = FakeConnection(row=(0, 0, 0, 0, 0, None))

        self.assertEqual(dict.fromkeys(hof_wrapped_repo.GLOBAL_FIELDS, 0),
                         hof_wrapped_repo.get_member_global_wrapped(connection, 77, 2026))

    def test_counts_every_ranked_number_and_the_fame_rate(self):
        self.assertEqual(["hallOfFameMessagePosts", "usersFans", "fanOfUsers", "mostUsedChannels",
                          "famePosts", "messagesSent"], list(hof_wrapped_repo.GLOBAL_FIELDS))

    def test_leaves_out_who_and_what_should_not_count(self):
        """Servers left out of totals across servers, opted-out members and hidden totals"""
        for read in (lambda connection: hof_wrapped_repo.get_global_wrapped_totals(connection, 2026),
                     lambda connection: hof_wrapped_repo.get_member_global_wrapped(connection, 77, 2026)):
            connection = FakeConnection(row=None, rows=[])
            read(connection)
            query = " ".join(connection.queries[0].split())

            self.assertIn("COALESCE(server_configs.count_in_global_profiles, TRUE)", query)
            self.assertIn("NOT EXISTS (SELECT 1 FROM opted_out_member", query)
            self.assertIn("NOT EXISTS (SELECT 1 FROM hidden_global_profile", query)


class GuildFameRatesTests(unittest.TestCase):
    def test_reads_counted_members_with_a_post_leaving_out_opted_out_members(self):
        connection = FakeConnection(rows=[(6, 1200), (1, 10)])

        self.assertEqual([(6, 1200), (1, 10)], hof_wrapped_repo.get_guild_fame_rates(connection, 200, 2026))
        query = " ".join(connection.queries[0].split())
        self.assertIn("messages_sent IS NOT NULL AND hof_message_posts > 0", query)
        self.assertIn("NOT EXISTS (SELECT 1 FROM opted_out_member", query)
        self.assertEqual([(200, 2026)], connection.parameters)


class CheckIfGuildWrappedDataExistsTests(unittest.TestCase):
    def test_confirms_a_year_that_has_been_generated(self):
        connection = FakeConnection(row=(1,))
        self.assertTrue(hof_wrapped_repo.check_if_guild_wrapped_data_exists(connection, 200, 2025))

    def test_denies_a_year_that_has_not(self):
        connection = FakeConnection(row=None)
        self.assertFalse(hof_wrapped_repo.check_if_guild_wrapped_data_exists(connection, 200, 2025))

    def test_asks_about_one_guild_and_one_year(self):
        connection = FakeConnection(row=None)
        hof_wrapped_repo.check_if_guild_wrapped_data_exists(connection, 200, 2025)

        self.assertEqual([(200, 2025)], connection.parameters)

    def test_needs_a_member_with_a_post(self):
        """Rows of members who only reacted would otherwise make a year without posts look generated"""
        connection = FakeConnection(row=None)
        hof_wrapped_repo.check_if_guild_wrapped_data_exists(connection, 200, 2025)

        self.assertIn("hof_message_posts > 0", connection.queries[0])

    def test_leaves_out_members_who_asked_not_to_be_featured(self):
        """The server's Wrapped leaves them out, so a server with only them would show an empty recap"""
        connection = FakeConnection(row=None)
        hof_wrapped_repo.check_if_guild_wrapped_data_exists(connection, 200, 2025)

        self.assertIn("NOT EXISTS (SELECT 1 FROM opted_out_member", connection.queries[0])


class InsertHofWrappedTests(unittest.TestCase):
    def test_writes_every_field(self):
        connection = FakeConnection()
        hof_wrapped_repo.insert_hof_wrapped(connection, **insert_arguments())

        self.assertEqual([insert_arguments()], json.loads(connection.parameters[1]["rows"]))

    def test_a_servers_members_are_written_in_one_statement(self):
        """The fan lists lock is held for one statement, however many members the server has"""
        connection = FakeConnection()
        rows = [insert_arguments(user_id=user_id) for user_id in (77, 78, 79)]
        hof_wrapped_repo.insert_hof_wrapped_rows(connection, rows, commit=False)

        self.assertEqual(2, len(connection.queries))
        self.assertIn("pg_advisory_xact_lock", connection.queries[0])
        self.assertEqual([77, 78, 79], [row["user_id"] for row in json.loads(connection.parameters[1]["rows"])])
        self.assertEqual(0, connection.commits)

    def test_nothing_to_save_takes_no_lock(self):
        connection = FakeConnection()
        hof_wrapped_repo.insert_hof_wrapped_rows(connection, [])

        self.assertEqual([], connection.queries)

    def test_takes_the_fan_lists_lock_first(self):
        """So an opt-out committing meanwhile is seen, and its cleanup cannot be overwritten."""
        connection = FakeConnection()
        hof_wrapped_repo.insert_hof_wrapped(connection, **insert_arguments())

        self.assertIn("pg_advisory_xact_lock", connection.queries[0])
        self.assertEqual((hof_wrapped_repo.FAN_LISTS_LOCK,), connection.parameters[0])

    def test_the_member_is_both_looked_up_and_stored(self):
        """Once to check whether they opted out, once whether they deleted their data, once as the row's member."""
        connection = FakeConnection()
        hof_wrapped_repo.insert_hof_wrapped(connection, **insert_arguments())

        self.assertEqual(2, connection.queries[1].count("user_id = v.user_id"))
        self.assertIn("SELECT v.guild_id, v.user_id", connection.queries[1])

    def test_replaces_a_wrapped_that_was_generated_before(self):
        """Generation can be run again for a year, and must not leave two rows for one member."""
        connection = FakeConnection()
        hof_wrapped_repo.insert_hof_wrapped(connection, **insert_arguments())

        self.assertIn("ON CONFLICT (guild_id, user_id, year) DO UPDATE", connection.queries[1])

    def test_commits(self):
        connection = FakeConnection()
        hof_wrapped_repo.insert_hof_wrapped(connection, **insert_arguments())

        self.assertEqual(1, connection.commits)


class DeleteHofWrappedForGuildTests(unittest.TestCase):
    def test_removes_every_year_of_one_guild(self):
        connection = FakeConnection()
        hof_wrapped_repo.delete_hof_wrapped_for_guild(connection, 200)

        # After the fan lists lock, like every other Wrapped write
        self.assertIn("pg_advisory_xact_lock", connection.queries[0])
        self.assertIn("WHERE guild_id = %s", connection.queries[1])
        self.assertEqual([(hof_wrapped_repo.FAN_LISTS_LOCK,), (200,)], connection.parameters)


class WrappedProgressTests(unittest.TestCase):
    def test_records_how_much_history_a_guild_has_to_get_through(self):
        connection = FakeConnection()
        hof_wrapped_guild_status_repo.create_progress_entry(connection, 200, 2025, 4200)

        self.assertEqual([(200, 2025, 4200)], connection.parameters)

    def test_does_not_restart_progress_that_is_already_recorded(self):
        """Resuming depends on the first entry surviving a second attempt at the same year."""
        connection = FakeConnection()
        hof_wrapped_guild_status_repo.create_progress_entry(connection, 200, 2025, 4200)

        self.assertIn("ON CONFLICT (guild_id, year) DO NOTHING", connection.queries[0])

    def test_marks_one_guild_and_one_year_as_finished(self):
        connection = FakeConnection()
        hof_wrapped_guild_status_repo.mark_hof_wrapped_as_processed(connection, 200, 2025, 12.5)

        self.assertEqual([(12.5, 200, 2025)], connection.parameters)
        self.assertIn("WHERE guild_id = %s AND year = %s", connection.queries[0])

    def test_reports_a_year_that_has_been_processed(self):
        connection = FakeConnection(row=(True,))
        self.assertTrue(hof_wrapped_guild_status_repo.is_hof_wrapped_processed(connection, 200, 2025))

    def test_reports_a_year_that_was_started_but_not_finished(self):
        connection = FakeConnection(row=(False,))
        self.assertFalse(hof_wrapped_guild_status_repo.is_hof_wrapped_processed(connection, 200, 2025))

    def test_reports_a_year_that_was_never_started(self):
        connection = FakeConnection(row=None)
        self.assertFalse(hof_wrapped_guild_status_repo.is_hof_wrapped_processed(connection, 200, 2025))

    def test_closes_the_cursor(self):
        connection = FakeConnection(row=(True,))
        hof_wrapped_guild_status_repo.is_hof_wrapped_processed(connection, 200, 2025)

        self.assertTrue(all(cursor.closed for cursor in connection.cursors))

    def test_forgets_every_year_of_one_guild(self):
        connection = FakeConnection()
        hof_wrapped_guild_status_repo.delete_progress_for_guild(connection, 200)

        self.assertIn("DELETE FROM hof_wrapped_progress WHERE guild_id = %s", connection.queries[0])
        self.assertEqual([(200,)], connection.parameters)
        self.assertEqual(1, connection.commits)



class RemoveFromFanListsTests(unittest.TestCase):
    def test_commits_when_used_on_its_own(self):
        connection = FakeConnection()
        hof_wrapped_repo.remove_from_fan_lists(connection, 77)

        self.assertEqual(1, connection.commits)
        # The fan lists lock, then one update per list
        self.assertEqual(3, len(connection.queries))
        self.assertIn("pg_advisory_xact_lock", connection.queries[0])

    def test_leaves_the_commit_to_a_larger_transaction(self):
        connection = FakeConnection()
        hof_wrapped_repo.remove_from_fan_lists(connection, 77, commit=False)

        self.assertEqual(0, connection.commits)



if __name__ == "__main__":
    unittest.main()
