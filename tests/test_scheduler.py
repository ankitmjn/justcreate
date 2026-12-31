import sqlite3
import threading
import time
from unittest.mock import Mock

import pytest

from replylane.scheduler import Scheduler, HealthWatch, WakeEvent
from replylane.beta import create_beta_app
from replylane import rate_limits
from test_beta import beta, join, BetaMeta


def until(predicate, seconds=3):
    end = time.monotonic()+seconds
    while time.monotonic()<end:
        if predicate():
            return
        time.sleep(.005)
    assert predicate()


def test_pool_bounds_execution_and_serializes_repeated_wakes():
    scheduler=Scheduler({'replies':2})
    release=threading.Event()
    lock=threading.Lock()
    active=peak=0
    counts={}
    def callback(key):
        def tick():
            nonlocal active,peak
            with lock:
                counts[key]=counts.get(key,0)+1
                active+=1;peak=max(peak,active)
            release.wait(3)
            with lock:active-=1
            return 60
        return tick
    jobs=[scheduler.add('replies',callback(i)) for i in range(10)]
    try:
        scheduler.start()
        until(lambda:active==2)
        for _ in range(1000):jobs[0].wake()
        assert counts[0]==1 and len(scheduler.pools['replies'].jobs)==10
        release.set()
        until(lambda:len(counts)==10 and counts[0]==2)
        assert peak==2
    finally:
        release.set();scheduler.stop()


def test_busy_job_yields_to_other_due_creators_and_cancellation_is_final():
    scheduler=Scheduler({'replies':1})
    order=[]
    busy=scheduler.add('replies',lambda:order.append('busy') or .001)
    quiet=scheduler.add('replies',lambda:order.append('quiet'))
    try:
        scheduler.start()
        until(lambda:'quiet' in order)
        assert order.index('quiet')<=1
        busy.cancel();busy.join(1)
        count=len(order)
        busy.wake();time.sleep(.03)
        assert len(order)==count and not busy.is_alive() and not quiet.is_alive()
    finally:scheduler.stop()


def test_wake_during_turn_is_not_lost_and_failure_does_not_kill_pool():
    scheduler=Scheduler({'replies':1})
    started=threading.Event();release=threading.Event();calls=[]
    def tick():
        calls.append(1)
        if len(calls)==1:
            started.set();release.wait(2)
            raise RuntimeError('synthetic failure')
        return 60
    job=scheduler.add('replies',tick)
    wake=WakeEvent(job.wake)
    try:
        scheduler.start();assert started.wait(1)
        wake.set();release.set()
        until(lambda:len(calls)==2 and not job.error)
        assert scheduler.healthy()
    finally:release.set();scheduler.stop()


def test_cancel_running_task_blocks_restart_until_it_finishes():
    scheduler=Scheduler({'replies':1})
    started=threading.Event();release=threading.Event()
    def tick():started.set();release.wait(2);return 0
    job=scheduler.add('replies',tick)
    try:
        scheduler.start();assert started.wait(1)
        job.cancel()
        assert job.is_alive()
        release.set();job.join(1)
        assert not job.is_alive()
    finally:release.set();scheduler.stop()


def test_health_is_fresh_fail_closed_and_does_not_query_databases_per_request(sandbox,monkeypatch):
    scheduler=Scheduler({'health':1})
    engine=sandbox.extensions['engine']
    engine.thread=Mock(is_alive=Mock(return_value=True),error=False)
    engine.last_heartbeat_written=time.time()
    watch=HealthWatch(sandbox,scheduler)
    sandbox.extensions['health_watch']=watch
    client=sandbox.test_client()
    assert client.get('/healthz').status_code==503
    try:
        scheduler.start();until(lambda:watch.snapshot()==(True,True))
        with monkeypatch.context() as patch:
            patch.setattr(sandbox.extensions['store'],'one',Mock(side_effect=AssertionError('Request fanout')))
            for _ in range(100):assert client.get('/healthz').status_code==200
        stamp=watch.result[0]
        watch.result=(stamp-61,True)
        assert client.get('/healthz').status_code==503
        watch.result=(stamp,True)
        engine.loop_error='Storage unavailable'
        assert client.get('/healthz').json['worker']=='unavailable'
        engine.loop_error=None
        with monkeypatch.context() as patch:
            patch.setattr(sandbox.extensions['store'],'one',Mock(side_effect=sqlite3.OperationalError('unavailable')))
            with pytest.raises(sqlite3.OperationalError):watch.probe()
            assert client.get('/healthz').json['database']=='unavailable'
        watch.probe();assert client.get('/healthz').status_code==200
        scheduler.stop();assert client.get('/healthz').status_code==503
    finally:scheduler.stop()


def test_gateway_loads_all_quota_pauses_before_scheduled_workers(beta,monkeypatch):
    _,_,a=join(beta)
    _,_,b=join(beta,'bob@example.com','Bob')
    b.extensions['store'].set_setting('meta_quota_pauses',{'app':{'until':time.time()+600}})
    observations=[]
    def iteration(engine):
        observations.append((len(engine.store.app_quota_registry.members),bool(rate_limits.active(engine.store))))
        engine.heartbeat()
        return False
    monkeypatch.setattr('replylane.engine.Engine.iteration',iteration)
    running=create_beta_app(beta.config,start_worker=True,meta_factory=BetaMeta)
    try:
        until(lambda:len(observations)>=3)
        assert all(size==3 and paused for size,paused in observations)
        assert sum(len(p.threads) for p in running.scheduler.pools.values())==20
        assert all(app.extensions['engine'].thread.pool is running.scheduler.pools['replies'] for app in [running.owner,*running.apps.values()])
    finally:running.stop()


def test_scheduled_engine_keeps_heartbeat_compatible_and_wakes_for_new_work(sandbox,monkeypatch):
    scheduler=Scheduler({'replies':1})
    engine=sandbox.extensions['engine']
    calls=[]
    monkeypatch.setattr(engine,'iteration',lambda:calls.append(time.monotonic()) or False)
    try:
        engine.start(scheduler)
        for _ in range(8):assert engine.scheduled_tick()<=15
        calls.clear();scheduler.start()
        until(lambda:len(calls)==1)
        engine.wake.set();until(lambda:len(calls)==2)
    finally:engine.stop();scheduler.stop()
