import json
import time

import pytest

from replylane.meta import MetaError
from replylane.store import Store
from test_follow import gated, tap, event


WAITING_DETAIL = 'Not following yet. Follow reminder and buttons sent. Details are withheld.'
SILENT_RETRY = 'Instagram has not confirmed the follow yet. Rechecking shortly without sending another reminder.'
AUTOMATIC_FAILURE = 'Instagram still could not confirm this follow after three checks. No more reminders were sent. Review the conversation in Instagram.'
MANUAL_FAILURE = 'Follow verification needs review. Repeat reminder protection is enabled. Check this conversation in Instagram.'


def test_nonfollowers_remain_waiting_and_receive_reminder_only_on_fresh_tap(live):
    eid = gated(live)
    engine, meta = live.extensions['engine'], live.extensions['meta']
    for index in range(6):
        assert tap(live, eid, 'distinct-confirmation-' + str(index))
        assert engine.process_one()
        assert event(live, eid)['status'] == 'waiting'
        assert event(live, eid)['detail'] == WAITING_DETAIL
        assert meta.send_message.call_count == index + 2
        assert meta.follows.call_count == index + 1
        assert 'https://example.com' not in json.dumps(meta.send_message.call_args.args[2])
        assert not engine.process_one()
    assert not tap(live, eid, 'distinct-confirmation-5')
    assert not engine.process_one()
    assert meta.send_message.call_count == 7


def test_retired_reminder_limit_does_not_block_confirmation(live):
    eid = gated(live)
    live.extensions['store'].execute('UPDATE events SET follow_prompt_sent_at=?,follow_check_count=3 WHERE id=?', (time.time(), eid))
    tap(live, eid)
    live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'waiting'
    assert live.extensions['meta'].send_message.call_count == 2


@pytest.mark.parametrize('status,detail', [('retry', SILENT_RETRY), ('failed', AUTOMATIC_FAILURE), ('failed', MANUAL_FAILURE)])
def test_upgrade_retires_silent_checks_without_replaying_messages(live, status, detail):
    eid = gated(live)
    store = live.extensions['store']
    store.execute('UPDATE events SET status=?,detail=?,next_attempt_at=0,follow_prompt_sent_at=?,follow_check_count=3 WHERE id=?', (status, detail, time.time(), eid))
    upgraded = Store(store.path)
    assert upgraded.one('PRAGMA user_version')['user_version'] == 16
    assert event(live, eid)['status'] == 'waiting'
    assert event(live, eid)['detail'] == WAITING_DETAIL
    assert not live.extensions['engine'].process_one()
    assert live.extensions['meta'].send_message.call_count == 1
    live.extensions['meta'].follows.return_value = True
    tap(live, eid, 'fresh-after-rollback')
    live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'accepted'
    assert live.extensions['meta'].send_message.call_count == 2


@pytest.mark.parametrize('status,detail', [('unknown', AUTOMATIC_FAILURE), ('accepted', MANUAL_FAILURE), ('failed', 'Invalid follow status response.'), ('retry', 'Instagram temporarily unavailable.')])
def test_upgrade_preserves_unrelated_states(live, status, detail):
    eid = gated(live)
    store = live.extensions['store']
    store.execute('UPDATE events SET status=?,detail=? WHERE id=?', (status, detail, eid))
    Store(store.path)
    row = event(live, eid)
    assert (row['status'], row['detail']) == (status, detail)


def test_stale_negative_decision_is_rechecked_before_reminder(live):
    eid = gated(live)
    meta, store = live.extensions['meta'], live.extensions['store']
    meta.send_message.side_effect = MetaError('Rejected before acceptance', 'retry')
    tap(live, eid)
    live.extensions['engine'].process_one()
    pending = json.loads(event(live, eid)['follow_response'])
    pending['checked_at'] -= 61
    store.execute('UPDATE events SET follow_response=?,next_attempt_at=0 WHERE id=?', (json.dumps(pending), eid))
    meta.follows.return_value = True
    meta.send_message.side_effect = None
    live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'accepted'
    assert meta.follows.call_count == 2
    assert 'text' in meta.send_message.call_args.args[2]


def test_unconfirmed_reminder_send_is_not_replayed(live):
    eid = gated(live)
    meta = live.extensions['meta']
    meta.send_message.side_effect = MetaError('Send result unknown', 'unknown')
    tap(live, eid)
    live.extensions['engine'].process_one()
    assert event(live, eid)['status'] == 'unknown'
    assert not tap(live, eid, 'another-tap')
    assert not live.extensions['engine'].process_one()
    assert meta.send_message.call_count == 2
