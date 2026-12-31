import json
import sqlite3
import time
from unittest.mock import patch

import pytest

from conftest import ingest
from test_follow import gated, tap, event


def test_database_error_after_follow_lookup_recovers_without_repeating_opening(live):
    eid = gated(live)
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    tap(live, eid)
    original = store.one
    def unavailable(sql, args=()):
        if sql.startswith('SELECT active,activated_at,dm_share_enabled,dm_share_enabled_at FROM rules'):
            raise sqlite3.OperationalError('disk I/O error private-source-marker')
        return original(sql, args)
    with patch.object(store, 'one', side_effect=unavailable):
        assert engine.process_one()
    row = event(live, eid)
    assert row['status'] == 'retry'
    assert row['next_attempt_at'] > time.time() + 50
    assert meta.send_message.call_count == 1
    diagnostic = store.get_setting('last_send_internal_error')
    assert diagnostic['phase'] == 'before_send'
    assert diagnostic['error_type'] == 'OperationalError'
    assert 'private-source-marker' not in json.dumps(diagnostic)
    assert 'private-source-marker' not in row['detail']
    assert not engine.process_one()
    store.execute('UPDATE events SET next_attempt_at=0 WHERE id=?', (eid,))
    assert engine.process_one()
    assert event(live, eid)['status'] == 'waiting'
    assert meta.send_message.call_count == 2
    assert meta.send_message.call_args.args[1] == {'id': 'person-1'}
    assert len(meta.send_message.call_args.args[2]['attachment']['payload']['buttons']) == 2


def test_unexpected_error_during_send_remains_unknown_and_never_replayed(live):
    eid = gated(live)
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    tap(live, eid)
    meta.send_message.side_effect = RuntimeError('private-provider-details')
    engine.process_one()
    assert event(live, eid)['status'] == 'unknown'
    assert tap(live, eid, 'new-tap') == 0
    assert not engine.process_one()
    assert meta.send_message.call_count == 2
    assert store.get_setting('last_send_internal_error')['phase'] == 'send_or_confirmation'


def test_preflight_internal_retries_are_bounded(live):
    eid = gated(live)
    tap(live, eid)
    engine, meta, store = (live.extensions[k] for k in ('engine', 'meta', 'store'))
    meta.follows.side_effect = sqlite3.OperationalError('temporarily unavailable')
    for attempt in range(6):
        store.execute('UPDATE events SET next_attempt_at=0 WHERE id=?', (eid,))
        assert engine.process_one()
    assert event(live, eid)['status'] == 'failed'
    assert meta.send_message.call_count == 1


def test_plain_reply_send_failure_is_still_unknown(live):
    ingest(live)
    meta, engine = live.extensions['meta'], live.extensions['engine']
    meta.send_error = RuntimeError('unexpected failure after dispatch')
    engine.process_one()
    assert engine.store.one('SELECT status FROM events')['status'] == 'unknown'
    assert not engine.process_one()
    assert len(meta.sends) == 1
