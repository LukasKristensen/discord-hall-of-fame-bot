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


if __name__ == "__main__":
    unittest.main()
