import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

from replylane.engine import Engine, matches, validate_rule
from replylane.meta import MetaError
from replylane.store import Store
from conftest import add_rule, ingest


@pytest.mark.parametrize('text,words,expected', [
    ('LINK please!', ['link'], True), ('A link?', ['LINK'], True),
    ('Blink twice', ['link'], False), ('links', ['link'], False),
    ('SEND GUIDE please', ['send guide'], True), ('लिंक भेजो', ['लिंक'], True),
    ('ＬＩＮＫ', ['link'], True), ('Nothing here', ['link'], False),
])
def test_keyword_boundaries(text, words, expected):
    assert matches(text, words) == expected


def test_composed_message_uses_utf8_limit():
    with pytest.raises(ValueError, match='UTF-8'):
        validate_rule({'keywords':['link'], 'message':'🙂' * 251})
    assert validate_rule({'keywords':['LINK','link'], 'message':'Hi', 'link':'https://example.com'})[-1] == 'Hi\n\nhttps://example.com'


@pytest.mark.parametrize('link', ['javascript:alert(1)', 'https://user:pass@example.com', 'not a link'])
def test_rejects_unsafe_links(link):
    with pytest.raises(ValueError):
        validate_rule({'keywords':['link'], 'message':'Hi', 'link':link})


def test_durable_queue_survives_restart(sandbox):
    add_rule(sandbox)
    result = ingest(sandbox)
    restarted = Engine(Store(sandbox.extensions['store'].path), sandbox.extensions['settings'], sandbox.extensions['meta'])
    assert restarted.process_one()
    saved = restarted.store.one('SELECT * FROM events WHERE id=?', (result['id'],))
    assert saved['status'] == 'accepted'
    assert saved['message_id'].startswith('sandbox-')


def test_event_replays_and_repeat_comments_never_duplicate(sandbox):
    add_rule(sandbox)
    first = ingest(sandbox)
    same = ingest(sandbox)
    second_comment = ingest(sandbox, comment_id='comment-2')
    assert first['id'] == same['id']
    assert second_comment['status'] == 'skipped'
    engine = sandbox.extensions['engine']
    engine.process_one()
    assert not engine.process_one()
    assert len(engine.store.all("SELECT * FROM events WHERE status='accepted'")) == 1


def test_concurrent_duplicate_receipt_is_atomic(sandbox):
    add_rule(sandbox)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: ingest(sandbox), range(20)))
    assert len({result['id'] for result in results}) == 1
    assert len(sandbox.extensions['store'].all('SELECT * FROM events')) == 1


def test_concurrent_workers_claim_only_once(live):
    ingest(live)
    engine = live.extensions['engine']
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: engine.process_one(), range(4)))
    assert len(live.extensions['meta'].sends) == 1


def test_nonmatching_old_and_self_comments_are_skipped(sandbox):
    add_rule(sandbox)
    assert ingest(sandbox, 'Lovely', comment_id='a')['status'] == 'skipped'
    assert ingest(sandbox, comment_id='b', created=time.time() - 30)['status'] == 'skipped'
    assert ingest(sandbox, comment_id='c', sender='sandbox-account')['status'] == 'skipped'
    assert not sandbox.extensions['engine'].process_one()


def test_any_comment_mode_still_prevents_repeat_sends(sandbox):
    add_rule(sandbox, 'any')
    assert ingest(sandbox, 'Lovely!')['status'] == 'queued'
    assert ingest(sandbox, 'Again', comment_id='another')['status'] == 'skipped'


def test_pause_cancels_queued_message(sandbox, client):
    add_rule(sandbox)
    ingest(sandbox)
    assert client.patch('/api/rules/rule-1',json={'active':False}).status_code == 200
    assert not sandbox.extensions['engine'].process_one()
    assert sandbox.extensions['store'].one('SELECT status FROM events')['status'] == 'skipped'


def test_rule_edits_keep_message_snapshot_for_existing_queue(sandbox):
    add_rule(sandbox)
    ingest(sandbox)
    sandbox.extensions['store'].execute("UPDATE rules SET message='A different message'")
    sandbox.extensions['engine'].process_one()
    assert sandbox.extensions['store'].one('SELECT message FROM events')['message'] == 'Here is the link\n\nhttps://example.com'


def test_connection_revocation_blocks_sending_and_requires_reconnect(live):
    ingest(live)
    live.extensions['meta'].send_error = MetaError('Reconnect Instagram.', 'blocked')
    engine = live.extensions['engine']
    engine.process_one()
    assert engine.store.one('SELECT status FROM events')['status'] == 'blocked'
    assert engine.store.one('SELECT status FROM account')['status'] == 'needs_attention'
    ingest(live, comment_id='b', sender='b')
    assert not engine.process_one()


def test_expired_token_never_sends(live):
    ingest(live)
    live.extensions['store'].execute('UPDATE account SET expires_at=?', (time.time() - 10,))
    live.extensions['engine'].process_one()
    assert not live.extensions['meta'].sends
    assert live.extensions['store'].one('SELECT status FROM events')['status'] == 'blocked'


def test_throttled_send_waits_then_recovers(live):
    ingest(live)
    meta, engine = live.extensions['meta'], live.extensions['engine']
    meta.send_error = MetaError('Rate limited.', 'retry', 180)
    engine.process_one()
    event = engine.store.one('SELECT * FROM events')
    assert event['status'] == 'retry' and event['next_attempt_at'] > time.time() + 170
    assert not engine.process_one()
    engine.store.execute('UPDATE events SET next_attempt_at=0')
    meta.send_error = None
    engine.process_one()
    assert engine.store.one('SELECT status FROM events')['status'] == 'accepted'


def test_uncertain_delivery_is_never_automatically_retried(live):
    ingest(live)
    meta, engine = live.extensions['meta'], live.extensions['engine']
    meta.send_error = MetaError('Unknown result.', 'unknown')
    engine.process_one()
    assert engine.store.one('SELECT status FROM events')['status'] == 'unknown'
    assert not engine.process_one()
    assert len(meta.sends) == 1


def test_crash_after_send_claim_requires_manual_review(live):
    ingest(live)
    store = live.extensions['store']
    store.execute("UPDATE events SET status='sending',started_at=?", (time.time() - 200,))
    live.extensions['engine'].process_one()
    assert store.one('SELECT status FROM events')['status'] == 'unknown'
    assert not live.extensions['meta'].sends


def test_stale_webhook_timestamp_does_not_bypass_real_comment_age(live):
    ingest(live)
    live.extensions['meta'].comment_time = time.time() - 8 * 86400
    live.extensions['engine'].process_one()
    assert live.extensions['store'].one('SELECT status FROM events')['status'] == 'skipped'
    assert not live.extensions['meta'].sends


def test_hourly_rate_budget_survives_process_restart(live):
    ingest(live)
    config = live.extensions['settings']
    config.hourly_limit = 1
    engine = live.extensions['engine']
    engine.process_one()
    ingest(live, comment_id='second', sender='second')
    restarted = Engine(Store(engine.store.path), config, live.extensions['meta'])
    assert not restarted.process_one()
    assert restarted.store.one("SELECT status FROM events WHERE comment_id='second'")['status'] == 'retry'
    assert len(live.extensions['meta'].sends) == 1


def test_reconciliation_recovers_missing_webhook(live):
    meta, engine = live.extensions['meta'], live.extensions['engine']
    meta.comment_pages = [{'data':[{'id':'missed', 'text':'LINK', 'timestamp':datetime.now(timezone.utc).isoformat(), 'from':{'id':'person','username':'someone'}}]}]
    engine.reconcile()
    event = engine.store.one('SELECT * FROM events')
    assert event['source'] == 'reconciliation' and event['status'] == 'queued'
    assert engine.store.get_setting('recovered_comments') == 1
    engine.process_one()
    assert len(meta.sends) == 1


def test_reconciliation_reports_incomplete_scan(live):
    live.extensions['meta'].comment_pages = [{'data':[], 'paging':{'next':'unused-url','cursors':{'after':'cursor'}}} for _ in range(10)]
    live.extensions['engine'].reconcile()
    assert 'incomplete' in live.extensions['store'].get_setting('reconcile_warning')
