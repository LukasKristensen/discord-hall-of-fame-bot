import asyncio
import time
from contextlib import asynccontextmanager


class KeyedLocks:
    """
    Hands out one lock per key so that work on the same key runs one at a time.

    Reaction events arrive in bursts for the same message, and handling them concurrently makes the
    bot post duplicates or write stale reaction counts. Dropping the extra events loses the newest
    count instead, so they are queued behind the message they belong to. Locks are discarded once
    nobody is waiting for them, which keeps the bot from growing a lock per message it has ever seen.
    """

    def __init__(self):
        self._locks = {}
        self._waiters = {}

    def active_keys(self) -> int:
        """
        :return: The number of keys currently holding a lock, used to assert nothing leaks
        """
        return len(self._locks)

    @asynccontextmanager
    async def acquire(self, key):
        """
        Acquire the lock belonging to a key for the duration of the block
        :param key: The key to serialize on, for example a message id
        """
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        self._waiters[key] = self._waiters.get(key, 0) + 1

        try:
            async with lock:
                yield
        finally:
            self._waiters[key] -= 1
            if self._waiters[key] == 0:
                del self._waiters[key]
                del self._locks[key]


class ConnectionWaitTimeout(asyncio.TimeoutError):
    """
    Raised when a caller waited too long for a database connection. Its own type, so a handler can
    tell it apart from a timeout inside its own work, and skip logging what the wait has already
    reported. It is also an asyncio.TimeoutError, so a caller that catches one catches this too
    """


class DropReport:
    """
    Counts events dropped for one reason and reports how many at most once per window.

    The log collapses repeats of the same line, so a line carrying a count would be logged on every
    drop, and a line without one says nothing about how many there are. This sends the first drop
    at once, then holds later ones until the window has passed and sends them as a single count.
    A drop held back is still sent when its window ends, so the last drops of a burst are reported
    without waiting for another drop.
    """

    def __init__(self, window_seconds: float, report, clock=time.monotonic):
        """
        :param window_seconds: The least time between two reports
        :param report: Awaited with the number dropped since the last report
        :param clock: Where the time comes from, replaced in tests
        """
        self.window_seconds = window_seconds
        self._report = report
        self._clock = clock
        self._pending = 0
        self._last_reported = None
        self._flush_task = None

    @property
    def pending(self) -> int:
        """
        :return: The drops counted but not reported yet
        """
        return self._pending

    async def drop(self):
        """
        Count one dropped event, and report it now if the last report is a window ago
        """
        self._pending += 1
        now = self._clock()
        if self._last_reported is None or now - self._last_reported >= self.window_seconds:
            # A report still waiting from the last window is covered by this one. Left running, it would
            # wake and send whatever dropped next, less than a window after this
            if self._flush_task is not None and not self._flush_task.done():
                self._flush_task.cancel()
            self._flush_task = None
            await self._send()
        elif self._flush_task is None or self._flush_task.done():
            # A task that is done without having run to the end belongs to an event loop that has stopped
            delay = self._last_reported + self.window_seconds - now
            self._flush_task = asyncio.create_task(self._flush_later(delay))

    async def _send(self):
        count, self._pending = self._pending, 0
        self._last_reported = self._clock()
        try:
            await self._report(count)
        except asyncio.CancelledError:
            # Cancelled mid-report, by the loop shutting down or the caller's own task, so the count is
            # kept for the next report. drop() never cancels a report already sending: _flush_later
            # lets go of _flush_task before it sends
            self._pending += count
            raise
        except Exception:
            # The count rides along with the next report rather than being lost. Nor is it raised: the
            # caller is already failing for the drop itself, and that is the error it should see
            self._pending += count

    async def _flush_later(self, delay: float):
        await asyncio.sleep(delay)
        # A report sent while this slept moves the deadline on, so the window is checked again
        remaining = self._last_reported + self.window_seconds - self._clock()
        while remaining > 0:
            await asyncio.sleep(remaining)
            remaining = self._last_reported + self.window_seconds - self._clock()
        self._flush_task = None
        if self._pending:
            await self._send()


class SlotWaitTimeout(Exception):
    """
    Raised when a caller waited too long for one of its key's slots. Not an asyncio.TimeoutError, so a
    handler can tell its own key's backlog apart from the database pool running out
    """


class KeyedSlots:
    """
    Hands out up to a fixed number of slots per key, so work on one key can never take every slot of
    something shared.

    Each reaction holds a database connection while it waits on Discord, rate limits included. A
    server that Discord is rate-limiting could hold every connection in the pool that way, and every
    other server's reactions were dropped waiting for one. Capping each server's share keeps a slow
    server's backlog to itself. Like KeyedLocks, a key's semaphore is discarded once nobody holds or
    waits for one of its slots.
    """

    def __init__(self, limit: int):
        self.limit = max(1, limit)
        self._semaphores = {}
        self._waiters = {}

    def active_keys(self) -> int:
        """
        :return: The number of keys with a slot held or waited for, used to assert nothing leaks
        """
        return len(self._semaphores)

    @asynccontextmanager
    async def acquire(self, key, timeout: float = None):
        """
        Hold one of the key's slots for the duration of the block
        :param key: The key whose slots are shared, for example a server id
        :param timeout: How many seconds to wait for a slot before raising SlotWaitTimeout, or None to wait
        """
        semaphore = self._semaphores.get(key)
        if semaphore is None:
            semaphore = asyncio.Semaphore(self.limit)
            self._semaphores[key] = semaphore
        self._waiters[key] = self._waiters.get(key, 0) + 1

        try:
            try:
                if timeout is None:
                    await semaphore.acquire()
                else:
                    await asyncio.wait_for(semaphore.acquire(), timeout)
            except asyncio.TimeoutError:
                raise SlotWaitTimeout(f"waited {timeout} seconds for a slot") from None
            try:
                yield
            finally:
                semaphore.release()
        finally:
            self._waiters[key] -= 1
            if self._waiters[key] == 0:
                del self._waiters[key]
                del self._semaphores[key]


class BatchOutcome:
    """
    What a batched run managed to do, so the caller can report it without counting for itself.
    """

    def __init__(self):
        self.completed = []
        self.failed = []

    @property
    def timed_out(self) -> list:
        """
        :return: The items that were abandoned for taking too long
        """
        return [item for item, error in self.failed if isinstance(error, asyncio.TimeoutError)]

    def __len__(self) -> int:
        return len(self.completed) + len(self.failed)


async def run_in_batches(items, worker, limit: int, timeout: float = None, on_error=None) -> BatchOutcome:
    """
    Run the worker over every item, with at most a fixed number of them in flight at once.

    The daily maintenance work runs across every server the bot is in, so it needs three
    guarantees that a plain loop does not give. Nothing may be dropped or done twice, since a
    skipped server means a stale leaderboard for a day. One server may not stall the rest, so each
    item is given its own timeout and abandoned when it passes. And the number of requests in
    flight stays bounded, because the point of doing this concurrently is to stop waiting on one
    server at a time, not to open a request per server at once.

    The timeout is measured from when an item starts rather than from when the batch does, so an
    item waiting for a free slot is not charged for the wait.
    :param items: The items to process, each passed to the worker on its own
    :param worker: An async callable taking one item
    :param limit: How many items may be in flight at once
    :param timeout: How many seconds one item may take, or None to let it run
    :param on_error: An async callable taking the item and the exception it raised
    :return: A BatchOutcome naming what finished and what did not
    """
    items = list(items)
    outcome = BatchOutcome()
    if not items:
        return outcome

    semaphore = asyncio.Semaphore(max(1, limit))

    async def run_one(item):
        failure = None
        async with semaphore:
            try:
                if timeout is None:
                    await worker(item)
                else:
                    await asyncio.wait_for(worker(item), timeout)
            except Exception as error:
                outcome.failed.append((item, error))
                failure = error
            else:
                outcome.completed.append(item)

        # Reported after the slot is given back, so a report that stalls cannot keep the next item
        # from starting, and under the same timeout as the work, so it cannot hold up the batch either
        if failure is None or on_error is None:
            return
        try:
            if timeout is None:
                await on_error(item, failure)
            else:
                await asyncio.wait_for(on_error(item, failure), timeout)
        except Exception:
            # Reporting a failure must not become a second failure that stops the batch, as the
            # reporting itself goes over the same connection that just broke
            pass

    await asyncio.gather(*(run_one(item) for item in items))
    return outcome
