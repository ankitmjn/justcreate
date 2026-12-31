import threading
import time
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane.meta import MetaClient, MetaError
from test_follow import gated, tap, event
from test_follow_recovery import conversation
from test_meta import response


@pytest.mark.parametrize('action', ['comment', 'tap'])
def test_live_work_finishes_while_inbox_http_still_blocked(live, action):
    engine, meta = live.extensions['engine'], live.extensions['meta']
    eid = gated(live)
    started, release = threading.Event(), threading.Event()
    def blocked(*args, **kwargs):
        started.set()
        assert release.wait(8)
        return response({'data': []})
    meta.inbox_http.request = Mock(side_effect=blocked)
    meta.http.request = Mock(return_value=response({'timestamp': time.time(), 'is_user_follow_business': True}))
    meta.comment = MetaClient.comment.__get__(meta)
    meta.follows = MetaClient.follows.__get__(meta)
    engine.next_follow_scan = 0
    try:
        engine.service_follow_actions()
        assert started.wait(2)
        original = engine.scan_thread
        engine.follow_lookup.set()
        engine.service_follow_actions()
        assert engine.scan_thread is original
        assert engine.follow_lookup.is_set()
        assert engine.store.get_setting('last_meta_request_at') is None
        assert engine.store.get_setting('last_inbox_request_at')
        if action == 'comment':
            eid = ingest(live, sender='person-2', comment_id='new-comment')['id']
            assert engine.process_one()
            assert event(live, eid)['status'] == 'waiting'
        else:
            assert tap(live, eid)
            engine.service_follow_actions()
            assert event(live, eid)['status'] == 'accepted'
        assert original.is_alive()
        meta.http.request.assert_called_once()
        meta.inbox_http.request.assert_called_once()
        assert meta.send_message.call_count == 2
    finally:
        release.set()
        engine.scan_thread.join(timeout=2)
    assert not engine.scan_thread.is_alive()
    assert not engine.store.get_setting('follow_recovery_warning')


def test_recovery_only_enqueues_and_wakes_foreground(live):
    engine, meta, eid = conversation(live)
    engine.next_follow_scan = 0
    engine.wake.clear()
    engine.service_follow_actions()
    engine.scan_thread.join(timeout=2)
    assert engine.wake.is_set() and engine.follow_pending.is_set()
    assert event(live, eid)['status'] == 'waiting'
    meta.follows.assert_not_called()
    assert meta.send_message.call_count == 1
    meta.follows.return_value = True
    engine.service_follow_actions()
    assert event(live, eid)['status'] == 'accepted'
    assert meta.send_message.call_count == 2


def test_cancel_during_thread_read_does_not_enqueue(live):
    engine, meta, eid = conversation(live)
    def cancel(*args):
        engine.stopped.set()
        return meta.thread_messages.return_value
    meta.thread_messages.side_effect = cancel
    engine.next_follow_scan = 0
    engine.service_follow_actions()
    engine.scan_thread.join(timeout=2)
    assert not engine.store.one('SELECT * FROM follow_interactions')
    assert not engine.follow_pending.is_set()


def test_inbox_cooldown_applies_to_sends(live):
    meta = live.extensions['meta']
    meta.inbox_http.request = Mock(return_value=response({'error': {'code': 613}}, 429))
    meta.http.request = Mock()
    with pytest.raises(MetaError) as err:
        meta.recent_threads('account','token')
    assert err.value.rate_limited
    with pytest.raises(MetaError) as err:
        meta.request('POST','account/messages','token',sending=True)
    assert err.value.rate_limited
    meta.http.request.assert_not_called()


def test_comment_during_reconciliation_processed_between_pages(live):
    engine = live.extensions['engine']
    ids = []
    def page(media_id, token, after):
        if not after:
            ids.append(ingest(live)['id'])
            return {'paging': {'next': 'next', 'cursors': {'after': 'next'}}}
        assert event(live, ids[0])['status'] == 'accepted'
        return {}
    engine.meta.comments = page
    engine.reconcile()
    assert len(engine.meta.sends) == 1
