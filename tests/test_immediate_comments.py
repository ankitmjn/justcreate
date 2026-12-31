"""Exercise the live delivery path down to the HTTP boundary, without network calls."""
import time
from unittest.mock import Mock, patch

import pytest

from conftest import ingest
from replylane.meta import MetaClient
from test_meta import response
from test_public_replies import enable, task
from test_follow import event


def delivery(app, follow=True):
    enable(app, follow=follow)
    meta, engine = app.extensions['meta'], app.extensions['engine']
    for name in ('comment', 'send', 'send_message', 'reply_to_comment'):
        setattr(meta, name, getattr(MetaClient, name).__get__(meta))
    engine.store.set_setting('last_meta_request_at', time.time())
    return meta, engine, ingest(app)['id']


@pytest.mark.parametrize('follow', [True, False])
def test_live_comment_has_no_pacing_sleep_and_public_waits_for_confirmation(live, follow):
    meta, engine, eid = delivery(live, follow)
    order = []
    def provider(method, url, **kwargs):
        order.append((method, url.rsplit('/', 1)[1]))
        if method == 'GET':
            assert kwargs['params'] == {'fields': 'timestamp'}
            return response({'timestamp': time.time()})
        if url.endswith('/messages'):
            assert kwargs['json']['recipient'] == {'comment_id': 'comment-1'}
            assert task(live, eid)['status'] == 'waiting'
            return response({'message_id': 'confirmed-dm'})
        assert event(live, eid)['message_id'] == 'confirmed-dm'
        return response({'id': 'confirmed-public'})
    meta.http.request = Mock(side_effect=provider)
    with patch('replylane.meta.time.sleep') as sleep:
        assert engine.process_one()
        assert engine.process_public_reply()
        sleep.assert_not_called()
    assert order == [('GET', 'comment-1'), ('POST', 'messages'), ('POST', 'replies')]
    assert task(live, eid)['reply_id'] == 'confirmed-public'
    assert not engine.process_public_reply()
    assert engine.store.one("SELECT COUNT(*) AS n FROM attempts")['n'] == 2
    assert engine.store.one("SELECT COUNT(*) AS n FROM meta_requests WHERE endpoint='comment lookup'")['n'] == 1


@pytest.mark.parametrize('result,expected', [
    (response({}), 'unknown'),
    (response({'error': {'code': 100}}, 400), 'failed'),
    (response({'error': {'code': 613}}, 429), 'retry'),
])
def test_no_public_write_without_confirmed_opening(live, result, expected):
    meta, engine, eid = delivery(live)
    meta.http.request = Mock(side_effect=[response({'timestamp': time.time()}), result])
    assert engine.process_one()
    assert event(live, eid)['status'] == expected
    assert not engine.process_public_reply()
    assert task(live, eid)['attempts'] == 0
    assert meta.http.request.call_count == 2


@pytest.mark.parametrize('step', ['lookup', 'dm'])
def test_exhausted_app_quota_stops_dm_but_allows_confirmed_public_reply(live, step):
    meta, engine, eid = delivery(live)
    high = {'X-App-Usage': '{"call_count":100}'}
    meta.http.request = Mock(side_effect=[
        response({'timestamp': time.time()}, headers=high if step == 'lookup' else {}),
        response({'message_id': 'confirmed'}, headers=high), response({'id': 'public'})])
    assert engine.process_one()
    assert engine.cooling_down()
    assert engine.process_public_reply() is (step == 'dm')
    assert task(live, eid)['attempts'] == (0 if step == 'lookup' else 1)
    assert meta.http.request.call_count == (1 if step == 'lookup' else 3)


def test_reconciled_comments_still_have_request_spacing(live):
    meta, engine, eid = delivery(live)
    engine.store.execute("UPDATE events SET source='reconciliation' WHERE id=?", (eid,))
    meta.http.request = Mock(side_effect=[response({'timestamp': time.time()}),
                                          response({'message_id': 'confirmed'}), response({'id': 'public'})])
    with patch('replylane.meta.time.sleep') as sleep:
        assert engine.process_one()
        assert engine.process_public_reply()
        assert sleep.call_count == 3
    assert task(live, eid)['status'] == 'accepted'
