"""Fixed worker pools for serial, wakeable workspace tasks.

Only scheduling is in memory. Work claims, sending leases and approvals remain
in each workspace database. One turn per job prevents a busy creator monopolizing
an entire pool, and wake notifications coalesce while that turn is running.
"""
import heapq
import itertools
import threading
import time


class WakeEvent(threading.Event):
    def __init__(self, notify):
        super().__init__()
        self.notify = notify

    def set(self):
        super().set()
        self.notify()


class Job:
    def __init__(self, pool, callback):
        self.pool, self.callback = pool, callback
        self.cancelled = self.running = self.pending = False
        self.due = float('inf')
        self.generation = 0
        self.finished = threading.Event()
        self.error = False

    def wake(self):
        with self.pool.condition:
            if self.cancelled or self.pool.stopped:
                return
            if self.running:
                self.pending = True
            elif self.due > time.monotonic():
                self.pool.schedule(self, 0)

    def cancel(self):
        with self.pool.condition:
            self.cancelled = True
            if not self.running:
                self.finished.set()
                self.pool.jobs.discard(self)
            self.pool.condition.notify_all()

    def is_alive(self):
        with self.pool.condition:
            return self.running or (not self.cancelled and not self.pool.stopped and self in self.pool.jobs)

    def join(self, timeout=None):
        self.finished.wait(timeout)


class Pool:
    def __init__(self, name, workers):
        self.name, self.workers = name, workers
        self.condition = threading.Condition()
        self.heap, self.threads, self.jobs = [], [], set()
        self.sequence = itertools.count()
        self.stopped = False

    def schedule(self, job, delay):
        job.generation += 1
        job.due = time.monotonic() + max(0, delay)
        heapq.heappush(self.heap, (job.due, next(self.sequence), job.generation, job))
        self.condition.notify_all()

    def add(self, callback, delay=0):
        with self.condition:
            if self.stopped:
                raise RuntimeError('The worker pool has stopped.')
            job = Job(self, callback)
            self.jobs.add(job)
            self.schedule(job, delay)
            return job

    def start(self):
        with self.condition:
            if self.threads or self.stopped:
                return
            for i in range(self.workers):
                thread = threading.Thread(target=self.run, name=f'justcreate-{self.name}-{i}', daemon=True)
                self.threads.append(thread)
                thread.start()

    def run(self):
        while True:
            with self.condition:
                while True:
                    if self.stopped:
                        return
                    if not self.heap:
                        self.condition.wait()
                        continue
                    due, _, generation, job = self.heap[0]
                    if job.cancelled or generation != job.generation:
                        heapq.heappop(self.heap)
                        continue
                    delay = due - time.monotonic()
                    if delay > 0:
                        self.condition.wait(delay)
                        continue
                    heapq.heappop(self.heap)
                    job.running, job.pending, job.due = True, False, float('inf')
                    break
            delay = 5
            try:
                delay = job.callback()
                job.error = False
            except Exception:
                # No provider response, customer content or credential is logged.
                job.error, delay = True, 5
            finally:
                with self.condition:
                    job.running = False
                    if delay is None or job.cancelled or self.stopped:
                        job.cancelled = True
                        job.finished.set()
                        self.jobs.discard(job)
                    else:
                        self.schedule(job, 0 if job.pending else delay)

    def stop(self):
        with self.condition:
            self.stopped = True
            for job in list(self.jobs):
                job.cancel()
            self.condition.notify_all()

    def healthy(self):
        return not self.stopped and len(self.threads) == self.workers and all(t.is_alive() for t in self.threads)


class Scheduler:
    def __init__(self, sizes=None):
        self.pools = {name: Pool(name, count) for name, count in
                      (sizes or dict(replies=8, campaigns=4, maintenance=2, scans=4, health=2)).items()}

    def add(self, pool, callback, delay=0):
        return self.pools[pool].add(callback, delay)

    def start(self):
        for pool in self.pools.values():
            pool.start()

    def stop(self):
        for pool in self.pools.values():
            pool.stop()

    def healthy(self):
        return all(pool.healthy() for pool in self.pools.values())


class HealthWatch:
    """Fresh database probes plus live worker progress, without request fanout."""
    def __init__(self, app, scheduler):
        self.app, self.scheduler = app, scheduler
        self.result = (0, False)
        self.job = scheduler.add('health', self.probe)

    def probe(self):
        ok = False
        try:
            self.app.extensions['store'].one('SELECT COUNT(*) FROM settings')
            self.app.extensions['brands'].store.one('SELECT COUNT(*) FROM settings')
            ok = True
        finally:
            self.result = (time.monotonic(), ok)
        return 30

    def snapshot(self, pools_healthy=None):
        stamp, ok = self.result
        database = ok and 0 <= time.monotonic()-stamp < 60 and self.job.is_alive() and not self.job.error
        engine = self.app.extensions['engine']
        pools_healthy = self.scheduler.healthy() if pools_healthy is None else pools_healthy
        worker = (pools_healthy and engine.thread and engine.thread.is_alive()
                  and not engine.thread.error and not engine.loop_error
                  and 0 <= time.time()-engine.last_heartbeat_written < 300)
        return bool(database), bool(worker)

    def stop(self):
        self.job.cancel()
