import asyncio
import unittest

import concurrency


class KeyedLocksTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.locks = concurrency.KeyedLocks()

    async def test_work_on_the_same_key_does_not_overlap(self):
        events = []

        async def work(name):
            async with self.locks.acquire("message"):
                events.append(f"{name} start")
                await asyncio.sleep(0)
                events.append(f"{name} end")

        await asyncio.gather(work("first"), work("second"))

        self.assertEqual(["first start", "first end", "second start", "second end"], events)

    async def test_work_on_different_keys_overlaps(self):
        started = asyncio.Event()
        released = asyncio.Event()

        async def holder():
            async with self.locks.acquire("one"):
                started.set()
                await released.wait()

        async def other():
            await started.wait()
            async with self.locks.acquire("two"):
                released.set()

        await asyncio.wait_for(asyncio.gather(holder(), other()), timeout=1)

        self.assertTrue(released.is_set())

    async def test_a_failure_releases_the_lock(self):
        with self.assertRaises(ValueError):
            async with self.locks.acquire("message"):
                raise ValueError("boom")

        async with self.locks.acquire("message"):
            pass

        self.assertEqual(0, self.locks.active_keys())

    async def test_locks_are_discarded_once_nobody_waits(self):
        async def work():
            async with self.locks.acquire("message"):
                await asyncio.sleep(0)

        await asyncio.gather(work(), work(), work())

        self.assertEqual(0, self.locks.active_keys())

    async def test_a_lock_is_kept_while_another_caller_waits(self):
        inside = asyncio.Event()
        release = asyncio.Event()

        async def holder():
            async with self.locks.acquire("message"):
                inside.set()
                await release.wait()

        async def waiter():
            await inside.wait()
            async with self.locks.acquire("message"):
                pass

        holder_task = asyncio.create_task(holder())
        waiter_task = asyncio.create_task(waiter())
        await inside.wait()
        await asyncio.sleep(0)

        self.assertEqual(1, self.locks.active_keys())

        release.set()
        await asyncio.wait_for(asyncio.gather(holder_task, waiter_task), timeout=1)
        self.assertEqual(0, self.locks.active_keys())


class KeyedSlotsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.slots = concurrency.KeyedSlots(2)

    async def hold(self, key, release, in_flight, peak):
        async with self.slots.acquire(key):
            in_flight[key] = in_flight.get(key, 0) + 1
            peak[key] = max(peak.get(key, 0), in_flight[key])
            await release.wait()
            in_flight[key] -= 1

    async def test_a_key_never_holds_more_than_its_share(self):
        release = asyncio.Event()
        in_flight, peak = {}, {}
        tasks = [asyncio.create_task(self.hold("server", release, in_flight, peak)) for _ in range(5)]
        await asyncio.sleep(0.01)

        self.assertEqual(2, in_flight["server"])
        release.set()
        await asyncio.gather(*tasks)
        self.assertEqual(2, peak["server"])

    async def test_a_full_key_does_not_hold_up_another(self):
        """The point of the share: one server's backlog stays its own."""
        release = asyncio.Event()
        in_flight, peak = {}, {}
        busy = [asyncio.create_task(self.hold("busy", release, in_flight, peak)) for _ in range(4)]
        await asyncio.sleep(0.01)

        async with self.slots.acquire("quiet", timeout=0.1):
            pass

        release.set()
        await asyncio.gather(*busy)

    async def test_waiting_too_long_raises_its_own_error(self):
        """Not an asyncio.TimeoutError, so it is not mistaken for the database pool running out."""
        release = asyncio.Event()
        in_flight, peak = {}, {}
        busy = [asyncio.create_task(self.hold("server", release, in_flight, peak)) for _ in range(2)]
        await asyncio.sleep(0.01)

        with self.assertRaises(concurrency.SlotWaitTimeout) as raised:
            async with self.slots.acquire("server", timeout=0.02):
                pass
        self.assertNotIsInstance(raised.exception, asyncio.TimeoutError)

        release.set()
        await asyncio.gather(*busy)
        self.assertEqual(0, self.slots.active_keys())

    async def test_a_failure_gives_the_slot_back(self):
        slots = concurrency.KeyedSlots(1)
        with self.assertRaises(ValueError):
            async with slots.acquire("server"):
                raise ValueError("boom")

        async with slots.acquire("server", timeout=0.1):
            pass
        self.assertEqual(0, slots.active_keys())

    async def test_keys_are_discarded_once_nobody_holds_or_waits(self):
        release = asyncio.Event()
        release.set()
        in_flight, peak = {}, {}
        await asyncio.gather(*(self.hold(key, release, in_flight, peak) for key in ("one", "two", "one")))

        self.assertEqual(0, self.slots.active_keys())

    def test_a_share_is_at_least_one(self):
        self.assertEqual(1, concurrency.KeyedSlots(0).limit)


class DropReportTests(unittest.IsolatedAsyncioTestCase):
    """
    The log collapses repeats, so the page about dropped events went out twice in 17 minutes on
    8 December 2026 and never said how many. This counts every drop and pages once per window.
    """

    def setUp(self):
        self.now = 1000.0
        self.reports = []

        async def report(count):
            self.reports.append(count)

        self.drops = concurrency.DropReport(600, report, clock=lambda: self.now)

    async def test_the_first_drop_is_reported_at_once(self):
        await self.drops.drop()

        self.assertEqual([1], self.reports)
        self.assertEqual(0, self.drops.pending)

    async def test_later_drops_in_the_window_are_held_and_counted(self):
        for _ in range(5):
            await self.drops.drop()

        self.assertEqual([1], self.reports)
        self.assertEqual(4, self.drops.pending)

    async def test_the_next_report_carries_everything_held(self):
        for _ in range(5):
            await self.drops.drop()
        self.now += 600
        await self.drops.drop()

        self.assertEqual([1, 5], self.reports)

    async def test_once_per_window_however_many_drop(self):
        for _ in range(3):
            for _ in range(10):
                await self.drops.drop()
                self.now += 30
        # Ten drops 30 seconds apart span 300 seconds, so three rounds need two windows past the first
        self.assertEqual(30, sum(self.reports) + self.drops.pending)
        self.assertEqual(2, len(self.reports))

    async def test_held_drops_are_reported_when_the_window_ends(self):
        reports = []

        async def report(count):
            reports.append(count)

        drops = concurrency.DropReport(0.05, report)
        for _ in range(4):
            await drops.drop()
        self.assertEqual([1], reports)

        await asyncio.sleep(0.1)

        self.assertEqual([1, 3], reports)
        self.assertEqual(0, drops.pending)

    async def test_a_failed_report_at_the_window_end_keeps_the_count_for_the_next(self):
        calls = []

        async def report(count):
            calls.append(count)
            if len(calls) == 2:
                raise RuntimeError("the log channel is gone")

        drops = concurrency.DropReport(0.05, report)
        await drops.drop()
        await drops.drop()
        await asyncio.sleep(0.1)

        self.assertEqual([1, 1], calls)
        self.assertEqual(1, drops.pending)

    async def test_a_failed_report_does_not_raise_from_the_drop(self):
        """The caller is failing for the drop itself, and that is the error it should see."""
        async def report(_count):
            raise RuntimeError("the log channel is gone")

        drops = concurrency.DropReport(600, report)
        await drops.drop()

        self.assertEqual(1, drops.pending)

    async def test_a_report_cancelled_with_its_loop_does_not_stop_the_next(self):
        """The crash-restart loop starts a new event loop, and the old one's pending task never runs."""
        reports = []

        async def report(count):
            reports.append(count)

        drops = concurrency.DropReport(0.05, report)
        await drops.drop()
        await drops.drop()
        drops._flush_task.cancel()
        await asyncio.sleep(0)
        await drops.drop()
        await asyncio.sleep(0.1)

        self.assertEqual([1, 2], reports)

    async def test_a_report_sent_after_the_window_replaces_the_one_waiting_for_it(self):
        """
        Drop, the window passes, drop, drop: the second report goes out at once, and the one held from
        the first window must not wake and send the third drop less than a window later
        """
        now = [0.0]
        reports = []

        async def report(count):
            reports.append(count)

        drops = concurrency.DropReport(0.05, report, clock=lambda: now[0])
        await drops.drop()
        now[0] = 0.01
        await drops.drop()
        now[0] = 0.06
        await drops.drop()
        now[0] = 0.07
        await drops.drop()
        self.assertEqual([1, 2], reports)

        await asyncio.sleep(0.1)
        self.assertEqual([1, 2], reports)
        self.assertEqual(1, drops.pending)

        now[0] = 0.11
        await asyncio.sleep(0.1)
        self.assertEqual([1, 2, 1], reports)

    async def test_a_held_report_waits_out_a_window_moved_on_while_it_slept(self):
        """However the held report and a later one interleave, two never go out within one window."""
        now = [0.0]
        reports = []

        async def report(count):
            reports.append(count)

        drops = concurrency.DropReport(0.05, report, clock=lambda: now[0])
        await drops.drop()
        await drops.drop()
        # A report sent behind the held one's back, as a drop arriving as it wakes would
        now[0] = 0.04
        await drops._send()
        now[0] = 0.05
        await drops.drop()
        await asyncio.sleep(0.1)

        self.assertEqual([1, 1], reports)
        now[0] = 0.09
        await asyncio.sleep(0.1)
        self.assertEqual([1, 1, 1], reports)


    async def test_a_report_cancelled_while_sending_keeps_its_count(self):
        """The loop shutting down, or the caller's task being cancelled, must not lose the held drops."""
        now = [0.0]
        started = asyncio.Event()
        reports = []
        sending = []

        async def report(count):
            reports.append(count)
            if len(reports) == 2:
                sending.append(asyncio.current_task())
                started.set()
                await asyncio.sleep(10)

        drops = concurrency.DropReport(0.05, report, clock=lambda: now[0])
        await drops.drop()
        await drops.drop()
        await drops.drop()
        now[0] = 0.05
        await asyncio.wait_for(started.wait(), 1)
        sending[0].cancel()
        await asyncio.gather(sending[0], return_exceptions=True)

        self.assertEqual([1, 2], reports)
        self.assertEqual(2, drops.pending)

    async def test_a_drop_after_the_window_never_cancels_a_report_already_sending(self):
        now = [0.0]
        started = asyncio.Event()
        finish = asyncio.Event()
        reports = []
        sending = []

        async def report(count):
            reports.append(count)
            if len(reports) == 2:
                sending.append(asyncio.current_task())
                started.set()
                await finish.wait()

        drops = concurrency.DropReport(0.05, report, clock=lambda: now[0])
        await drops.drop()
        await drops.drop()
        now[0] = 0.05
        await asyncio.wait_for(started.wait(), 1)
        # The held report is sending, and its window has passed by the time the next drop arrives
        now[0] = 0.2
        await drops.drop()
        finish.set()
        await asyncio.sleep(0.01)

        self.assertFalse(sending[0].cancelled())
        self.assertEqual([1, 1, 1], reports)
        self.assertEqual(0, drops.pending)


if __name__ == "__main__":
    unittest.main()
