import time

from test_follow import gated, tap, event


def test_tap_during_cooldown_updates_activity_without_meta_calls(live):
    eid = gated(live)
    engine, store, meta = (live.extensions[k] for k in ('engine', 'store', 'meta'))
    happened = time.time()
    deadline = time.time()+900
    store.set_setting('meta_cooldown', {'until': deadline})
    assert tap(live, eid, stamp=happened)
    assert not engine.process_one()
    saved = event(live, eid)
    assert saved['status'] == 'queued'
    assert saved['detail'].startswith('Button tap received.')
    assert abs(saved['last_interaction_at']-happened) < 0.002
    assert saved['next_attempt_at'] == deadline
    assert saved['attempts'] == 0
    assert store.one('SELECT consumed FROM follow_interactions')['consumed'] == 1
    meta.follows.assert_not_called()
    assert meta.send_message.call_count == 1
    assert not engine.process_one()
    assert store.get_setting('meta_cooldown')['until'] == deadline


def test_cooldown_extension_does_not_lose_tap_or_reopen_response_window(live, monkeypatch):
    eid = gated(live)
    engine, store, meta = (live.extensions[k] for k in ('engine', 'store', 'meta'))
    now = time.time()
    monkeypatch.setattr('replylane.engine.time.time', lambda: now)
    store.set_setting('meta_cooldown', {'until': now+900})
    assert tap(live, eid)
    engine.process_one()
    interaction = event(live, eid)['last_interaction_at']
    store.set_setting('meta_cooldown', {'until': now+1800})
    now += 901
    assert not engine.process_one()
    assert event(live, eid)['last_interaction_at'] == interaction
    meta.follows.assert_not_called()
    now += 900
    assert engine.process_one()
    assert 'Follow reminder and buttons sent' in event(live, eid)['detail']
    assert event(live, eid)['last_interaction_at'] == interaction
    assert meta.follows.call_count == 1
    assert meta.send_message.call_count == 2
    assert not engine.process_one()


def test_extended_cooldown_never_sends_after_response_window_expires(live, monkeypatch):
    eid = gated(live)
    engine, store, meta = (live.extensions[k] for k in ('engine', 'store', 'meta'))
    now = time.time()
    monkeypatch.setattr('replylane.engine.time.time', lambda: now)
    store.set_setting('meta_cooldown', {'until': now+90000})
    assert tap(live, eid)
    assert not engine.process_one()
    now += 90001
    assert engine.process_one()
    assert '24 hour response window closed' in event(live, eid)['detail']
    meta.follows.assert_not_called()
    assert meta.send_message.call_count == 1
