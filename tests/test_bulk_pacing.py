import time
from dataclasses import replace
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane import rate_limits
from replylane.engine import Engine
from replylane.store import Store
from test_earlier_comments import comment, service
from test_older_invites import queue


def healthy_usage(store, now, peak=20):
    store.set_setting('meta_usage', {
        scope: {'call_count': 1, 'total_cputime': 0, 'total_time': peak, 'observed_at': now}
        for scope in ('app', 'business')})
    store.set_setting('meta_quota_routes', {
        'messages': ['app'], 'comment lookup': ['business'], 'public replies': ['business']})


@pytest.mark.parametrize('usage, seconds', [
    ({}, 300),
    ({'app': {'call_count': 49, 'total_time': 10}}, 300),
    ({'app': {'call_count': 12, 'total_time': 50}}, 600),
    ({'app': {'call_count': 12, 'total_time': 69}}, 600),
    ({'app': {'total_time': 70}, 'business': {'call_count': 1}}, 900),
    ({'page': {'total_cputime': 75}}, 900),
    ({'business': {'call_count': 80}}, 900),
])
def test_bulk_interval_reserves_capacity_using_highest_reported_usage(live, usage, seconds):
    store = live.extensions['store']
    now = time.time()
    store.set_setting('meta_usage', {key: dict(value, observed_at=now) for key, value in usage.items()})
    assert rate_limits.bulk_interval(store, now) == seconds


def test_stale_or_invalid_metrics_do_not_clear_an_existing_pause(live):
    store = live.extensions['store']
    now = time.time()
    store.set_setting('meta_usage', {
        'app': {'total_time': 99, 'observed_at': now-3600},
        'business': {'call_count': '99', 'observed_at': now},
        'page': {'call_count': 99, 'observed_at': now+60},
    })
    store.set_setting('meta_cooldown', {'until': now+600})
    assert rate_limits.bulk_interval(store, now) == 300
    assert rate_limits.active(store)['until'] == now+600
    assert not live.extensions['engine'].process_one()


@pytest.mark.parametrize('first', ['private', 'public'])
@pytest.mark.parametrize('fast', [False, True])
def test_bulk_types_share_budget_across_restart_without_consuming_retries(live, monkeypatch, first, fast):
    store, engine, meta = (live.extensions[k] for k in ('store', 'engine', 'meta'))
    now = time.time()
    monkeypatch.setattr('replylane.rate_limits.time.time', lambda: now)
    if fast:
        healthy_usage(store, now)
    api = service(live, [comment('private', 'person-private')])
    preview = api.start('rule-1')
    api.confirm(preview['id'], 'send')
    queue(live, [comment('public', 'person-public', age=14*86400)])
    meta.comment_time = now-86400
    meta.reply_to_comment = Mock(return_value='confirmed-public')
    run = {'private': engine.process_one, 'public': engine.process_public_reply}
    assert run[first]()
    restarted = Engine(Store(store.path), live.extensions['settings'], meta)
    second = restarted.process_public_reply if first == 'private' else restarted.process_one
    assert not second()
    if first == 'private':
        assert store.one('SELECT status,attempts FROM public_replies') == {'status': 'queued', 'attempts': 0}
    else:
        assert store.one("SELECT status,attempts FROM events WHERE comment_id='private'") == {'status': 'queued', 'attempts': 0}
    now += 59 if fast else 299
    assert not second()
    now += 1
    assert second()
    assert len(meta.sends) == meta.reply_to_comment.call_count == 1


def test_usage_increase_extends_wait_without_blocking_new_live_comment(live, monkeypatch):
    store, engine, meta = (live.extensions[k] for k in ('store', 'engine', 'meta'))
    now = time.time()
    monkeypatch.setattr('replylane.rate_limits.time.time', lambda: now)
    api = service(live, [comment('bulk', 'bulk-person')])
    preview = api.start('rule-1')
    api.confirm(preview['id'], 'send')
    store.set_setting('last_bulk_send_at', now-301)
    store.set_setting('meta_usage', {'app': {'total_time': 75, 'observed_at': now}})
    assert not engine.process_one()
    new = ingest(live, comment_id='live', sender='new-person')
    assert engine.process_one()
    assert store.one('SELECT status FROM events WHERE id=?', (new['id'],))['status'] == 'accepted'
    assert store.one("SELECT attempts FROM events WHERE comment_id='bulk'")['attempts'] == 0
    assert len(meta.sends) == 1


def test_existing_timestamps_protect_first_send_after_upgrade(live):
    store = live.extensions['store']
    now = time.time()
    store.set_setting('last_earlier_send_at', now-200)
    store.set_setting('last_older_invitation_at', now-60)
    restarted = Store(store.path)
    assert rate_limits.bulk_ready_at(restarted, now) == now+240


@pytest.mark.parametrize('peak,seconds', [(0,60),(49,60),(50,600),(70,900)])
def test_faster_bulk_pacing_requires_low_usage_in_all_resources(live, peak, seconds):
    store = live.extensions['store']; now = time.time()
    healthy_usage(store, now, peak)
    assert rate_limits.bulk_interval(store, now) == seconds


@pytest.mark.parametrize('change', ['old','future','missing_scope','partial','invalid','negative','unknown_route'])
def test_missing_or_unreliable_headroom_keeps_conservative_pacing(live, change):
    store = live.extensions['store']; now = time.time()
    healthy_usage(store, now)
    usage = store.get_setting('meta_usage')
    if change == 'old': usage['app']['observed_at'] = now-120
    if change == 'future': usage['app']['observed_at'] = now+1
    if change == 'missing_scope': del usage['app']
    if change == 'partial': del usage['app']['total_time']
    if change == 'invalid': usage['app']['total_time'] = '20'
    if change == 'negative': usage['app']['total_time'] = -1
    if change == 'unknown_route': store.set_setting('meta_quota_routes', {})
    store.set_setting('meta_usage', usage)
    assert rate_limits.bulk_interval(store, now) == 300


def test_faster_pacing_does_not_shorten_provider_pause_or_speed_up_recovery(live, monkeypatch):
    store, engine = live.extensions['store'], live.extensions['engine']
    now = time.time()
    monkeypatch.setattr('replylane.rate_limits.time.time', lambda: now)
    healthy_usage(store, now)
    deadline = now+600
    store.set_setting('meta_quota_pauses', {'app': {'scope':'app','until':deadline,'code':4}})
    store.set_setting('last_meta_limit', {'scope':'app','recorded_at':now,'until':deadline,'code':4})
    pending = ingest(live)
    assert rate_limits.bulk_interval(store, now) == 300
    assert rate_limits.active(store)['until'] == deadline
    assert not engine.process_one()
    assert store.one('SELECT status,attempts FROM events WHERE id=?', (pending['id'],)) == {'status':'queued','attempts':0}
    now = deadline+1
    healthy_usage(store, now)
    assert rate_limits.bulk_interval(store, now) == 300
    now = deadline+901
    healthy_usage(store, now)
    assert rate_limits.bulk_interval(store, now) == 60


def test_newest_shared_app_usage_controls_speed_but_peer_business_usage_is_isolated(live, tmp_path):
    store = live.extensions['store']; config = live.extensions['settings']; now = time.time()
    peer = Store(tmp_path/'peer.sqlite3')
    other = Store(tmp_path/'other.sqlite3')
    registry = rate_limits.AppQuotaRegistry()
    registry.register(store, config)
    registry.register(peer, replace(config, data_dir=tmp_path/'peer'))
    registry.register(other, replace(config, meta_app_id='unrelated'))
    healthy_usage(store, now-10)
    healthy_usage(peer, now-1, peak=80)
    healthy_usage(other, now, peak=100)
    assert rate_limits.bulk_interval(store, now) == 900
    usage = peer.get_setting('meta_usage')
    usage['app']['total_time'] = 20
    peer.set_setting('meta_usage', usage)
    assert rate_limits.bulk_interval(store, now) == 60
    peer.set_setting('last_meta_limit', {'scope':'business','until':now+600})
    assert rate_limits.bulk_interval(store, now) == 60
    peer.set_setting('last_meta_limit', {'scope':'app','until':now+600})
    assert rate_limits.bulk_interval(store, now) == 300
