"""Tests for the statistics report's calculations.

Only ``stats.metrics`` is exercised here. It is deliberately free of numpy,
matplotlib and psycopg2 so that CI, which installs only ``requirements.txt``,
can still cover the maths behind every figure.
"""

import unittest
from datetime import date, datetime, timezone

from stats import metrics


def make_server(guild_id=1, member_count=100, reaction_threshold=5, joined_at=None,
                hof_channel_configured=True, total_posts=0, posts_last_30d=0,
                first_post_at=None, last_post_at=None, distinct_authors=0,
                calculation_method="most_reactions_on_emoji", **flags):
    return metrics.ServerRow(
        guild_id=guild_id,
        member_count=member_count,
        reaction_threshold=reaction_threshold,
        joined_at=joined_at or datetime(2025, 1, 1, tzinfo=timezone.utc),
        hof_channel_configured=hof_channel_configured,
        total_posts=total_posts,
        posts_last_30d=posts_last_30d,
        first_post_at=first_post_at,
        last_post_at=last_post_at,
        distinct_authors=distinct_authors,
        calculation_method=calculation_method,
        flags=flags,
    )


class TimestampNormalisationTests(unittest.TestCase):
    def test_naive_timestamps_are_read_as_utc(self):
        naive = datetime(2025, 6, 1, 12, 0)
        self.assertEqual(metrics.as_utc(naive).tzinfo, timezone.utc)
        self.assertEqual(metrics.as_utc(naive).hour, 12)

    def test_aware_timestamps_are_converted_not_relabelled(self):
        aware = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(metrics.as_utc(aware), aware)

    def test_dates_become_midnight_utc(self):
        self.assertEqual(
            metrics.as_utc(date(2025, 6, 1)),
            datetime(2025, 6, 1, tzinfo=timezone.utc),
        )

    def test_migration_placeholders_are_rejected(self):
        self.assertFalse(metrics.is_real_timestamp(datetime(1970, 1, 1, tzinfo=timezone.utc)))
        self.assertFalse(metrics.is_real_timestamp(None))
        self.assertTrue(metrics.is_real_timestamp(datetime(2025, 1, 1, tzinfo=timezone.utc)))


class MonthArithmeticTests(unittest.TestCase):
    def test_add_months_crosses_the_year_boundary(self):
        self.assertEqual(metrics.add_months(date(2025, 11, 1), 3), date(2026, 2, 1))
        self.assertEqual(metrics.add_months(date(2025, 1, 1), -1), date(2024, 12, 1))
        self.assertEqual(metrics.add_months(date(2025, 12, 1), 1), date(2026, 1, 1))

    def test_months_between_is_signed(self):
        self.assertEqual(metrics.months_between(date(2025, 1, 1), date(2025, 4, 1)), 3)
        self.assertEqual(metrics.months_between(date(2025, 4, 1), date(2025, 1, 1)), -3)

    def test_month_range_has_no_gaps(self):
        months = metrics.month_range(date(2025, 11, 1), date(2026, 2, 1))
        self.assertEqual(
            months,
            [date(2025, 11, 1), date(2025, 12, 1), date(2026, 1, 1), date(2026, 2, 1)],
        )


class DistributionTests(unittest.TestCase):
    def test_percentile_interpolates_like_numpy(self):
        values = [1, 2, 3, 4]
        self.assertAlmostEqual(metrics.percentile(values, 0), 1.0)
        self.assertAlmostEqual(metrics.percentile(values, 50), 2.5)
        self.assertAlmostEqual(metrics.percentile(values, 100), 4.0)
        self.assertAlmostEqual(metrics.percentile(values, 25), 1.75)

    def test_percentile_of_empty_input_is_zero(self):
        self.assertEqual(metrics.percentile([], 50), 0.0)

    def test_gini_is_zero_when_everything_is_equal(self):
        self.assertAlmostEqual(metrics.gini([5, 5, 5, 5]), 0.0)

    def test_gini_approaches_one_when_one_entry_holds_everything(self):
        self.assertGreater(metrics.gini([0, 0, 0, 0, 0, 0, 0, 0, 0, 100]), 0.85)

    def test_lorenz_curve_starts_at_origin_and_ends_at_100(self):
        population, cumulative = metrics.lorenz_curve([1, 2, 3, 4])
        self.assertEqual((population[0], cumulative[0]), (0.0, 0.0))
        self.assertAlmostEqual(population[-1], 100.0)
        self.assertAlmostEqual(cumulative[-1], 100.0)

    def test_lorenz_curve_of_an_even_distribution_is_the_diagonal(self):
        population, cumulative = metrics.lorenz_curve([4, 4, 4, 4])
        for x, y in zip(population, cumulative):
            self.assertAlmostEqual(x, y)

    def test_top_share_counts_the_largest_entries(self):
        # Ten servers, one holding 100 and nine holding 0.
        values = [100] + [0] * 9
        self.assertAlmostEqual(metrics.top_share(values, 0.1), 100.0)

    def test_top_share_always_takes_at_least_one_entry(self):
        self.assertAlmostEqual(metrics.top_share([10, 10], 0.01), 50.0)

    def test_log_histogram_spreads_values_across_decades(self):
        edges, counts = metrics.log_histogram([1, 10, 100, 1000], bins_per_decade=1)
        self.assertEqual(sum(counts), 4)
        self.assertTrue(all(edges[i] < edges[i + 1] for i in range(len(edges) - 1)))

    def test_log_histogram_ignores_non_positive_values(self):
        _edges, counts = metrics.log_histogram([0, -5, 10, 20], bins_per_decade=1)
        self.assertEqual(sum(counts), 2)

    def test_bin_by_edges_sums_weights_not_occurrences(self):
        totals = metrics.bin_by_edges([(5, 5), (7, 7), (50, 50)], [1, 10, 100])
        self.assertEqual(totals, [12.0, 50.0])


class LifespanTests(unittest.TestCase):
    def test_a_join_with_no_leave_is_still_installed(self):
        events = [(1, "JOIN", datetime(2025, 1, 5, tzinfo=timezone.utc))]
        lifespans = metrics.build_lifespans(events, [make_server(guild_id=1)])
        self.assertEqual(len(lifespans), 1)
        self.assertTrue(lifespans[0].is_alive)

    def test_a_leave_event_closes_the_lifespan(self):
        events = [
            (1, "JOIN", datetime(2025, 1, 5, tzinfo=timezone.utc)),
            (1, "LEAVE", datetime(2025, 4, 5, tzinfo=timezone.utc)),
        ]
        lifespans = metrics.build_lifespans(events, [])
        self.assertEqual(lifespans[0].left_at, datetime(2025, 4, 5, tzinfo=timezone.utc))

    def test_a_guild_with_no_config_row_counts_as_churned(self):
        # Leaving deletes the config row. A JOIN with no matching config and no
        # LEAVE row is a guild that went away without the event being recorded.
        events = [(1, "JOIN", datetime(2025, 1, 5, tzinfo=timezone.utc))]
        lifespans = metrics.build_lifespans(events, servers=[])
        self.assertFalse(lifespans[0].is_alive)

    def test_installed_guilds_without_events_fall_back_to_joined_date(self):
        server = make_server(guild_id=7, joined_at=datetime(2024, 3, 1, tzinfo=timezone.utc))
        lifespans = metrics.build_lifespans([], [server])
        self.assertEqual(len(lifespans), 1)
        self.assertEqual(lifespans[0].guild_id, 7)
        self.assertTrue(lifespans[0].is_alive)

    def test_placeholder_join_dates_are_not_turned_into_lifespans(self):
        server = make_server(guild_id=7, joined_at=datetime(1970, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(metrics.build_lifespans([], [server]), [])

    def test_a_reinvite_starts_a_new_stay_and_keeps_the_earlier_one(self):
        """Keeping only the latest stay would lose the first install and its churn."""
        events = [
            (1, "JOIN", datetime(2024, 1, 1, tzinfo=timezone.utc)),
            (1, "LEAVE", datetime(2024, 6, 1, tzinfo=timezone.utc)),
            (1, "JOIN", datetime(2025, 1, 1, tzinfo=timezone.utc)),
        ]
        lifespans = metrics.build_lifespans(events, [make_server(guild_id=1)])
        self.assertEqual([
            metrics.GuildLifespan(1, datetime(2024, 1, 1, tzinfo=timezone.utc), datetime(2024, 6, 1, tzinfo=timezone.utc)),
            metrics.GuildLifespan(1, datetime(2025, 1, 1, tzinfo=timezone.utc), None),
        ], lifespans)

    def test_a_guild_that_left_twice_has_two_departures(self):
        events = [
            (1, "JOIN", datetime(2024, 1, 1, tzinfo=timezone.utc)),
            (1, "LEAVE", datetime(2024, 2, 1, tzinfo=timezone.utc)),
            (1, "JOIN", datetime(2024, 5, 1, tzinfo=timezone.utc)),
            (1, "LEAVE", datetime(2024, 8, 1, tzinfo=timezone.utc)),
        ]
        lifespans = metrics.build_lifespans(events, [])
        self.assertEqual([datetime(2024, 2, 1, tzinfo=timezone.utc), datetime(2024, 8, 1, tzinfo=timezone.utc)],
                         [lifespan.left_at for lifespan in lifespans])

    def test_a_guild_installed_before_the_log_still_counts_its_departure(self):
        """Its config row is gone, so its join date is unknown, but it did leave."""
        events = [(1, "LEAVE", datetime(2025, 2, 1, tzinfo=timezone.utc))]
        lifespans = metrics.build_lifespans(events, [])
        self.assertEqual([metrics.GuildLifespan(1, None, datetime(2025, 2, 1, tzinfo=timezone.utc))], lifespans)

    def test_a_legacy_guild_that_left_and_came_back_has_both_stays(self):
        events = [
            (1, "LEAVE", datetime(2025, 2, 1, tzinfo=timezone.utc)),
            (1, "JOIN", datetime(2025, 3, 1, tzinfo=timezone.utc)),
        ]
        lifespans = metrics.build_lifespans(events, [make_server(guild_id=1)])
        self.assertEqual([
            metrics.GuildLifespan(1, None, datetime(2025, 2, 1, tzinfo=timezone.utc)),
            metrics.GuildLifespan(1, datetime(2025, 3, 1, tzinfo=timezone.utc), None),
        ], lifespans)

    def test_a_missed_leave_does_not_invent_a_departure(self):
        events = [
            (1, "JOIN", datetime(2024, 1, 1, tzinfo=timezone.utc)),
            (1, "JOIN", datetime(2024, 9, 1, tzinfo=timezone.utc)),
        ]
        lifespans = metrics.build_lifespans(events, [make_server(guild_id=1)])
        self.assertEqual([metrics.GuildLifespan(1, datetime(2024, 1, 1, tzinfo=timezone.utc), None)], lifespans)

    def test_a_guild_back_after_its_last_leave_without_a_join_uses_its_config(self):
        events = [
            (1, "JOIN", datetime(2024, 1, 1, tzinfo=timezone.utc)),
            (1, "LEAVE", datetime(2024, 6, 1, tzinfo=timezone.utc)),
        ]
        server = make_server(guild_id=1, joined_at=datetime(2025, 1, 1, tzinfo=timezone.utc))
        lifespans = metrics.build_lifespans(events, [server])
        self.assertEqual(2, len(lifespans))
        self.assertEqual(metrics.GuildLifespan(1, datetime(2025, 1, 1, tzinfo=timezone.utc), None), lifespans[-1])


class UnknownJoinDateTests(unittest.TestCase):
    """Stays that began before the lifecycle log, whose join date was lost with their config row."""

    def setUp(self):
        self.now = datetime(2025, 4, 15, tzinfo=timezone.utc)
        self.lifespans = [
            metrics.GuildLifespan(1, None, datetime(2025, 2, 10, tzinfo=timezone.utc)),
            metrics.GuildLifespan(2, datetime(2025, 1, 5, tzinfo=timezone.utc)),
        ]

    def test_count_as_installed_and_as_churn_but_never_as_a_join(self):
        rows = metrics.lifecycle_by_month(self.lifespans, self.now)
        self.assertEqual(1, sum(row["joined"] for row in rows))
        self.assertEqual(1, sum(row["left"] for row in rows))
        february = next(row for row in rows if row["month"] == date(2025, 2, 1))
        self.assertEqual(50.0, february["churn_rate"])
        self.assertEqual(1, rows[-1]["installed"])

    def test_belong_to_no_cohort(self):
        retention = metrics.cohort_retention(self.lifespans, self.now)
        self.assertEqual([date(2025, 1, 1)], retention["cohorts"])

    def test_have_no_age_on_the_survival_curve(self):
        points = metrics.survival_curve(self.lifespans, self.now, max_months=0)
        self.assertEqual(1, points[0]["eligible"])


class LifecycleByMonthTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2025, 4, 15, tzinfo=timezone.utc)
        self.lifespans = [
            metrics.GuildLifespan(1, datetime(2025, 1, 10, tzinfo=timezone.utc)),
            metrics.GuildLifespan(2, datetime(2025, 1, 20, tzinfo=timezone.utc),
                                  datetime(2025, 3, 5, tzinfo=timezone.utc)),
            metrics.GuildLifespan(3, datetime(2025, 2, 2, tzinfo=timezone.utc)),
        ]

    def test_installed_base_is_the_running_net(self):
        rows = metrics.lifecycle_by_month(self.lifespans, self.now)
        self.assertEqual([row["installed"] for row in rows], [2, 3, 2, 2])

    def test_joins_and_leaves_land_in_the_right_months(self):
        rows = {row["month"]: row for row in metrics.lifecycle_by_month(self.lifespans, self.now)}
        self.assertEqual(rows[date(2025, 1, 1)]["joined"], 2)
        self.assertEqual(rows[date(2025, 3, 1)]["left"], 1)
        self.assertEqual(rows[date(2025, 3, 1)]["net"], -1)

    def test_churn_is_measured_against_the_opening_installed_base(self):
        rows = {row["month"]: row for row in metrics.lifecycle_by_month(self.lifespans, self.now)}
        # Three servers were installed entering March and one of them left.
        self.assertAlmostEqual(rows[date(2025, 3, 1)]["churn_rate"], 100 / 3)

    def test_the_first_month_cannot_churn(self):
        rows = metrics.lifecycle_by_month(self.lifespans, self.now)
        self.assertEqual(rows[0]["churn_rate"], 0.0)


NOW_FOR_TRACKING = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


class DeparturesTrackedFromTests(unittest.TestCase):
    """Departures are only known from the first LEAVE in the log, since leaving deletes the config row."""

    def test_tracking_starts_at_the_first_leave(self):
        events = [
            (1, "JOIN", datetime(2025, 6, 1, tzinfo=timezone.utc)),
            (2, "LEAVE", datetime(2026, 4, 26, 13, tzinfo=timezone.utc)),
            (3, "LEAVE", datetime(2026, 5, 2, tzinfo=timezone.utc)),
        ]
        self.assertEqual(datetime(2026, 4, 26, 13, tzinfo=timezone.utc),
                         metrics.departures_tracked_from(events, NOW_FOR_TRACKING))

    def test_no_leave_means_tracking_starts_now(self):
        """Joins without a single leave say nothing about who left, so departures are unknown, not none."""
        events = [(1, "JOIN", datetime(2025, 6, 1, tzinfo=timezone.utc))]
        self.assertEqual(NOW_FOR_TRACKING, metrics.departures_tracked_from(events, NOW_FOR_TRACKING))

    def test_no_log_at_all_means_tracking_starts_now(self):
        """The lifecycle table is optional, and a missing one loads as no events."""
        self.assertEqual(NOW_FOR_TRACKING, metrics.departures_tracked_from([], NOW_FOR_TRACKING))

    def test_a_placeholder_timestamp_is_not_the_start(self):
        events = [
            (1, "LEAVE", datetime(1970, 1, 1, tzinfo=timezone.utc)),
            (2, "LEAVE", datetime(2026, 5, 2, tzinfo=timezone.utc)),
        ]
        self.assertEqual(datetime(2026, 5, 2, tzinfo=timezone.utc),
                         metrics.departures_tracked_from(events, NOW_FOR_TRACKING))

    def test_a_log_starting_mid_month_completes_the_month_after(self):
        self.assertEqual(date(2026, 5, 1),
                         metrics.first_complete_month(datetime(2026, 4, 26, tzinfo=timezone.utc)))

    def test_a_log_starting_on_the_first_completes_that_month(self):
        self.assertEqual(date(2026, 5, 1),
                         metrics.first_complete_month(datetime(2026, 5, 1, tzinfo=timezone.utc)))

    def test_a_complete_history_has_no_first_month(self):
        self.assertIsNone(metrics.first_complete_month(None))
        self.assertIsNone(metrics.StatsDataset(generated_at=datetime(2026, 5, 1, tzinfo=timezone.utc))
                          .first_tracked_month)


class UntrackedDeparturesTests(unittest.TestCase):
    """Figures that count departures leave out what happened before departures were recorded."""

    def setUp(self):
        self.now = datetime(2025, 6, 15, tzinfo=timezone.utc)
        self.first_tracked = date(2025, 3, 1)
        self.lifespans = [
            # A survivor from before tracking: its departed neighbours are missing from the data
            metrics.GuildLifespan(1, datetime(2025, 1, 10, tzinfo=timezone.utc)),
            # A departure dated before tracking began, as the fallback for a JOIN with no config
            metrics.GuildLifespan(2, datetime(2025, 1, 20, tzinfo=timezone.utc),
                                  datetime(2025, 1, 20, tzinfo=timezone.utc)),
            metrics.GuildLifespan(3, datetime(2025, 3, 5, tzinfo=timezone.utc)),
            metrics.GuildLifespan(4, datetime(2025, 3, 9, tzinfo=timezone.utc),
                                  datetime(2025, 3, 20, tzinfo=timezone.utc)),
        ]

    def test_months_before_tracking_have_no_departures_or_churn(self):
        rows = {row["month"]: row for row in
                metrics.lifecycle_by_month(self.lifespans, self.now, self.first_tracked)}
        january = rows[date(2025, 1, 1)]
        self.assertIsNone(january["left"])
        self.assertIsNone(january["net"])
        self.assertIsNone(january["churn_rate"])
        self.assertEqual(2, january["joined"])
        self.assertEqual(1, rows[date(2025, 3, 1)]["left"])

    def test_the_installed_base_still_runs_through_untracked_months(self):
        rows = metrics.lifecycle_by_month(self.lifespans, self.now, self.first_tracked)
        self.assertEqual([1, 1, 2, 2, 2, 2], [row["installed"] for row in rows])

    def test_recent_churn_skips_untracked_months(self):
        rows = metrics.lifecycle_by_month(self.lifespans, self.now, self.first_tracked)
        # March: 1 of 1 opening server left; April to June: none of 2
        self.assertEqual((100 / 4, 4), metrics.recent_churn(rows))

    def test_recent_churn_says_how_many_months_it_covers(self):
        rows = [{"churn_rate": rate} for rate in (None, None, 10.0, 20.0)]
        self.assertEqual((15.0, 2), metrics.recent_churn(rows))
        self.assertEqual("2 month average", metrics.churn_average_label(2))

    def test_churn_with_no_recorded_month_is_unknown_not_zero(self):
        rows = [{"churn_rate": None}, {"churn_rate": None}]
        self.assertEqual((None, 0), metrics.recent_churn(rows))
        self.assertEqual("no month with recorded uninstalls yet", metrics.churn_average_label(0))

    def test_cohorts_before_tracking_are_left_out(self):
        result = metrics.cohort_retention(self.lifespans, self.now, max_months=2,
                                          first_tracked_month=self.first_tracked)
        self.assertEqual([date(2025, 3, 1)], result["cohorts"])
        self.assertEqual([50.0, 50.0, 50.0], result["matrix"][0])

    def test_survival_counts_only_installs_from_tracking_on(self):
        points = metrics.survival_curve(self.lifespans, self.now, max_months=1,
                                        first_tracked_month=self.first_tracked)
        self.assertEqual(2, points[0]["eligible"])
        self.assertEqual(50.0, points[1]["survival"])

    def test_without_a_start_every_month_and_cohort_counts(self):
        rows = metrics.lifecycle_by_month(self.lifespans, self.now)
        self.assertEqual(1, rows[0]["left"])
        self.assertEqual(2, len(metrics.cohort_retention(self.lifespans, self.now)["cohorts"]))


class ActivationFunnelTests(unittest.TestCase):
    def setUp(self):
        self.servers = [
            # Posting now, but has never reached ten posts.
            make_server(guild_id=1, total_posts=3, posts_last_30d=3),
            # Plenty of posts, but dormant.
            make_server(guild_id=2, total_posts=40, posts_last_30d=0),
            # The full funnel.
            make_server(guild_id=3, total_posts=40, posts_last_30d=6),
            # Installed and never configured.
            make_server(guild_id=4, hof_channel_configured=False),
        ]

    def test_stages_never_grow(self):
        counts = [row["servers"] for row in metrics.activation_funnel(self.servers)]
        self.assertEqual(counts, sorted(counts, reverse=True))

    def test_no_stage_converts_above_100_percent(self):
        # Counting stages independently used to report a live server that never
        # reached ten posts as a gain over the stage above it.
        for row in metrics.activation_funnel(self.servers):
            self.assertLessEqual(row["step_conversion"], 100.0)

    def test_the_final_stage_requires_every_earlier_condition(self):
        rows = metrics.activation_funnel(self.servers)
        self.assertEqual(rows[0]["servers"], 4)
        self.assertEqual(rows[-1]["servers"], 1)

    def test_an_empty_fleet_does_not_divide_by_zero(self):
        rows = metrics.activation_funnel([])
        self.assertEqual([row["servers"] for row in rows], [0, 0, 0, 0, 0])
        self.assertEqual(rows[0]["share_of_installs"], 0.0)


class CohortRetentionTests(unittest.TestCase):
    def test_months_that_have_not_happened_are_left_blank(self):
        lifespans = [metrics.GuildLifespan(1, datetime(2025, 1, 10, tzinfo=timezone.utc))]
        result = metrics.cohort_retention(lifespans, datetime(2025, 3, 15, tzinfo=timezone.utc),
                                          max_months=6)
        row = result["matrix"][0]
        # January and February have ended; March is still running.
        self.assertEqual(row[:2], [100.0, 100.0])
        self.assertTrue(all(value is None for value in row[2:]))

    def test_an_uninstall_in_the_install_month_shows_in_m0(self):
        lifespans = [
            metrics.GuildLifespan(1, datetime(2025, 1, 10, tzinfo=timezone.utc)),
            metrics.GuildLifespan(2, datetime(2025, 1, 12, tzinfo=timezone.utc),
                                  datetime(2025, 1, 14, tzinfo=timezone.utc)),
        ]
        result = metrics.cohort_retention(lifespans, datetime(2025, 3, 15, tzinfo=timezone.utc),
                                          max_months=2)
        self.assertEqual(result["matrix"][0][0], 50.0)

    def test_a_departure_shows_up_from_the_month_it_happened(self):
        lifespans = [
            metrics.GuildLifespan(1, datetime(2025, 1, 10, tzinfo=timezone.utc)),
            metrics.GuildLifespan(2, datetime(2025, 1, 12, tzinfo=timezone.utc),
                                  datetime(2025, 2, 20, tzinfo=timezone.utc)),
        ]
        result = metrics.cohort_retention(lifespans, datetime(2025, 4, 15, tzinfo=timezone.utc),
                                          max_months=3)
        self.assertEqual(result["sizes"], [2])
        # Both alive at the end of M0; the second is gone by the end of M1.
        self.assertEqual(result["matrix"][0], [100.0, 50.0, 50.0, None])

    def test_no_lifespans_gives_an_empty_grid(self):
        result = metrics.cohort_retention([], datetime(2025, 4, 15, tzinfo=timezone.utc))
        self.assertEqual(result["cohorts"], [])


class SurvivalTests(unittest.TestCase):
    def test_only_servers_old_enough_are_counted(self):
        lifespans = [
            metrics.GuildLifespan(1, datetime(2024, 1, 10, tzinfo=timezone.utc)),
            metrics.GuildLifespan(2, datetime(2025, 3, 10, tzinfo=timezone.utc)),
        ]
        points = metrics.survival_curve(lifespans, datetime(2025, 4, 15, tzinfo=timezone.utc),
                                        max_months=12)
        self.assertEqual(points[0]["eligible"], 2)
        # Only the 2024 install is old enough to have reached month 12.
        self.assertEqual(points[12]["eligible"], 1)

    def test_survival_is_none_when_nothing_is_eligible(self):
        lifespans = [metrics.GuildLifespan(1, datetime(2025, 4, 1, tzinfo=timezone.utc))]
        points = metrics.survival_curve(lifespans, datetime(2025, 4, 15, tzinfo=timezone.utc),
                                        max_months=3)
        self.assertIsNone(points[2]["survival"])

    def test_half_life_is_the_first_age_below_fifty_percent(self):
        points = [
            {"month": 0, "survival": 100.0},
            {"month": 1, "survival": 70.0},
            {"month": 2, "survival": 40.0},
            {"month": 3, "survival": 45.0},
        ]
        self.assertEqual(metrics.survival_half_life(points), 2)

    def test_half_life_is_none_when_survival_stays_high(self):
        points = [{"month": 0, "survival": 100.0}, {"month": 1, "survival": 80.0}]
        self.assertIsNone(metrics.survival_half_life(points))


class MonthlyPostSummaryTests(unittest.TestCase):
    def test_months_with_no_posts_are_still_reported(self):
        entries = [
            metrics.MonthlyGuildPosts(date(2025, 1, 1), 1, 4),
            metrics.MonthlyGuildPosts(date(2025, 3, 1), 1, 6),
        ]
        rows = metrics.monthly_post_summary(entries)
        self.assertEqual([row["month"] for row in rows],
                         [date(2025, 1, 1), date(2025, 2, 1), date(2025, 3, 1)])
        self.assertEqual(rows[1]["posts"], 0)
        self.assertEqual(rows[1]["active_servers"], 0)

    def test_the_median_ignores_servers_that_did_not_post(self):
        entries = [
            metrics.MonthlyGuildPosts(date(2025, 1, 1), 1, 2),
            metrics.MonthlyGuildPosts(date(2025, 1, 1), 2, 4),
            metrics.MonthlyGuildPosts(date(2025, 1, 1), 3, 300),
        ]
        row = metrics.monthly_post_summary(entries)[0]
        self.assertEqual(row["active_servers"], 3)
        self.assertAlmostEqual(row["median_per_server"], 4.0)


class SegmentationTests(unittest.TestCase):
    def test_servers_land_in_the_expected_size_band(self):
        self.assertEqual(make_server(member_count=50).size_bucket, "< 100")
        self.assertEqual(make_server(member_count=100).size_bucket, "100 - 499")
        self.assertEqual(make_server(member_count=25_000).size_bucket, "10k+")

    def test_size_segments_shares_add_up(self):
        servers = [
            make_server(guild_id=1, member_count=50, total_posts=1),
            make_server(guild_id=2, member_count=800, total_posts=9),
            make_server(guild_id=3, member_count=20_000, total_posts=90),
        ]
        rows = metrics.size_segments(servers)
        self.assertAlmostEqual(sum(row["share_of_servers"] for row in rows), 100.0)
        self.assertAlmostEqual(sum(row["share_of_posts"] for row in rows), 100.0)
        self.assertAlmostEqual(sum(row["share_of_members"] for row in rows), 100.0)

    def test_empty_size_bands_do_not_divide_by_zero(self):
        rows = metrics.size_segments([make_server(member_count=50)])
        empty = [row for row in rows if row["segment"] == "10k+"][0]
        self.assertEqual(empty["servers"], 0)
        self.assertEqual(empty["activation_rate"], 0.0)

    def test_threshold_bands_split_on_the_documented_edges(self):
        self.assertEqual(make_server(reaction_threshold=3).threshold_band, "1 - 3")
        self.assertEqual(make_server(reaction_threshold=5).threshold_band, "4 - 5")
        self.assertEqual(make_server(reaction_threshold=25).threshold_band, "20+")

    def test_config_adoption_compares_activation_on_and_off(self):
        servers = [
            make_server(guild_id=1, total_posts=5, leaderboard_setup=True),
            make_server(guild_id=2, total_posts=0, leaderboard_setup=False),
        ]
        row = [r for r in metrics.config_adoption(servers) if r["setting"] == "Leaderboard set up"][0]
        self.assertEqual(row["servers_on"], 1)
        self.assertAlmostEqual(row["activation_on"], 100.0)
        self.assertAlmostEqual(row["activation_off"], 0.0)


class ServerRowDerivationTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2025, 4, 1, tzinfo=timezone.utc)

    def test_posts_per_day_uses_days_installed(self):
        server = make_server(joined_at=datetime(2025, 3, 2, tzinfo=timezone.utc), total_posts=30)
        self.assertAlmostEqual(server.posts_per_day(self.now), 1.0, places=2)

    def test_posts_per_day_is_none_without_a_usable_join_date(self):
        server = make_server(joined_at=datetime(1970, 1, 1, tzinfo=timezone.utc), total_posts=30)
        self.assertIsNone(server.posts_per_day(self.now))

    def test_posts_per_1k_members_is_none_for_an_unknown_member_count(self):
        self.assertIsNone(make_server(member_count=0, total_posts=5).posts_per_1k_members)
        self.assertAlmostEqual(make_server(member_count=500, total_posts=5).posts_per_1k_members, 10.0)

    def test_days_to_first_post_needs_both_timestamps(self):
        server = make_server(
            joined_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
            first_post_at=datetime(2025, 1, 11, tzinfo=timezone.utc),
            total_posts=1,
        )
        self.assertAlmostEqual(server.days_to_first_post, 10.0)
        self.assertIsNone(make_server(total_posts=1).days_to_first_post)


class ReactionHeadroomTests(unittest.TestCase):
    def test_posts_are_bucketed_by_multiple_of_the_threshold(self):
        buckets = [
            metrics.ReactionBucket(reaction_count=5, reaction_threshold=5, posts=10),   # 1.0x
            metrics.ReactionBucket(reaction_count=10, reaction_threshold=5, posts=4),   # 2.0x
            metrics.ReactionBucket(reaction_count=30, reaction_threshold=5, posts=1),   # 6.0x
        ]
        labels, counts = metrics.reaction_headroom_histogram(buckets)
        self.assertEqual(counts[labels.index("1 - 1.25x")], 10)
        self.assertEqual(counts[labels.index("2 - 3x")], 4)
        self.assertEqual(counts[-1], 1)

    def test_posts_below_the_current_threshold_are_counted_rather_than_dropped(self):
        """A server that raised its threshold later has older posts that no longer clear it."""
        buckets = [
            metrics.ReactionBucket(reaction_count=3, reaction_threshold=5, posts=7),    # 0.6x
            metrics.ReactionBucket(reaction_count=5, reaction_threshold=5, posts=2),    # 1.0x
        ]
        labels, counts = metrics.reaction_headroom_histogram(buckets)
        self.assertEqual("below 1x", labels[0])
        self.assertEqual(7, counts[0])
        self.assertEqual(9, sum(counts))

    def test_a_zero_threshold_is_skipped_rather_than_crashing(self):
        buckets = [metrics.ReactionBucket(reaction_count=5, reaction_threshold=0, posts=3)]
        _labels, counts = metrics.reaction_headroom_histogram(buckets)
        self.assertEqual(sum(counts), 0)

    def test_median_multiple_is_weighted_by_post_count(self):
        buckets = [
            metrics.ReactionBucket(reaction_count=5, reaction_threshold=5, posts=99),
            metrics.ReactionBucket(reaction_count=50, reaction_threshold=5, posts=1),
        ]
        self.assertAlmostEqual(metrics.median_reaction_multiple(buckets), 1.0)

    def test_median_multiple_of_an_even_number_of_posts_is_between_the_middle_two(self):
        buckets = [
            metrics.ReactionBucket(reaction_count=5, reaction_threshold=5, posts=1),    # 1x
            metrics.ReactionBucket(reaction_count=15, reaction_threshold=5, posts=1),   # 3x
        ]
        self.assertAlmostEqual(metrics.median_reaction_multiple(buckets), 2.0)

    def test_median_multiple_of_an_odd_number_of_posts_is_the_middle_one(self):
        buckets = [
            metrics.ReactionBucket(reaction_count=5, reaction_threshold=5, posts=1),    # 1x
            metrics.ReactionBucket(reaction_count=10, reaction_threshold=5, posts=1),   # 2x
            metrics.ReactionBucket(reaction_count=40, reaction_threshold=5, posts=1),   # 8x
        ]
        self.assertAlmostEqual(metrics.median_reaction_multiple(buckets), 2.0)

    def test_median_multiple_of_nothing_is_zero(self):
        self.assertEqual(metrics.median_reaction_multiple([]), 0.0)


class HeadlineKpiTests(unittest.TestCase):
    def churn_kpi(self, tracked_from):
        now = datetime(2025, 4, 15, tzinfo=timezone.utc)
        dataset = metrics.StatsDataset(
            generated_at=now,
            servers=[make_server(guild_id=1, total_posts=5, posts_last_30d=2)],
            lifespans=[metrics.GuildLifespan(1, datetime(2025, 1, 10, tzinfo=timezone.utc))],
            departures_tracked_from=tracked_from,
        )
        return next(kpi for kpi in metrics.headline_kpis(dataset) if kpi["label"] == "Monthly churn")

    def test_churn_with_no_recorded_uninstall_is_unknown(self):
        kpi = self.churn_kpi(datetime(2025, 4, 15, tzinfo=timezone.utc))
        self.assertIsNone(kpi["value"])
        self.assertEqual("no month with recorded uninstalls yet, uninstalls last month not recorded", kpi["note"])

    def test_churn_is_labelled_by_the_months_it_covers(self):
        kpi = self.churn_kpi(datetime(2025, 3, 1, tzinfo=timezone.utc))
        self.assertEqual(0.0, kpi["value"])
        self.assertEqual("2 month average, 0 left last month", kpi["note"])


    def test_an_empty_fleet_reports_nothing_rather_than_crashing(self):
        dataset = metrics.StatsDataset(generated_at=datetime(2025, 4, 1, tzinfo=timezone.utc))
        self.assertEqual(metrics.headline_kpis(dataset), [])

    def test_every_kpi_has_a_label_value_and_note(self):
        dataset = metrics.StatsDataset(
            generated_at=datetime(2025, 4, 1, tzinfo=timezone.utc),
            servers=[make_server(guild_id=1, total_posts=5, posts_last_30d=2)],
            lifespans=[metrics.GuildLifespan(1, datetime(2025, 1, 1, tzinfo=timezone.utc))],
            monthly_guild_posts=[metrics.MonthlyGuildPosts(date(2025, 3, 1), 1, 5)],
        )
        kpis = metrics.headline_kpis(dataset)
        self.assertTrue(kpis)
        for kpi in kpis:
            self.assertIn(kpi["format"], {"int", "pct", "float"})
            self.assertTrue(kpi["label"])
            self.assertTrue(kpi["note"])


if __name__ == "__main__":
    unittest.main()
