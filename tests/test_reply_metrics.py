from unittest.mock import Mock

import pytest

from conftest import add_rule, ingest
from test_follow import gated, tap


def live_state(app):
    client = app.test_client()
    with client.session_transaction() as session:
        session['authenticated'] = True
    return client.get('/api/state', base_url='https://localhost').json


def assert_metrics(state, opening, awaiting, final):
    expected = {'opening_accepted': opening, 'awaiting_follow_or_tap': awaiting, 'final_accepted': final}
    assert state['reply_counts'] == expected
    assert state['rules'][0]['reply_counts'] == expected
    assert state['rules'][0]['accepted'] == final
    assert state['counts'].get('accepted', 0) == final


def test_metrics_follow_conversation_progress_without_counting_reminders_twice(live):
    engine = live.extensions['engine']
    assert_metrics(live_state(live), 0, 0, 0)
    # A direct reply completes without an opening or follow stage.
    ingest(live, comment_id='direct', sender='direct-person')
    engine.process_one()
    assert_metrics(live_state(live), 0, 0, 1)

    eid = gated(live)
    assert_metrics(live_state(live), 1, 1, 1)
    for mid in ('first-tap', 'second-tap'):
        assert tap(live, eid, mid) == 1
        engine.process_one()
        assert_metrics(live_state(live), 1, 1, 1)

    live.extensions['meta'].follows = Mock(return_value=True)
    assert tap(live, eid, 'following-tap') == 1
    engine.process_one()
    assert_metrics(live_state(live), 1, 0, 2)
    assert tap(live, eid, 'duplicate-tap') == 0
    assert_metrics(live_state(live), 1, 0, 2)


@pytest.mark.parametrize('status', ['queued', 'retry', 'sending', 'failed', 'blocked', 'unknown', 'skipped', 'resolved'])
def test_completed_opening_remains_counted_when_later_step_is_not_waiting(live, status):
    eid = gated(live)
    live.extensions['store'].execute('UPDATE events SET status=? WHERE id=?', (status, eid))
    assert_metrics(live_state(live), 1, 0, 0)


def test_metrics_include_older_history_and_separate_rules(client, sandbox):
    add_rule(sandbox)
    store = sandbox.extensions['store']
    store.execute('UPDATE rules SET require_follow=1')
    engine = sandbox.extensions['engine']
    # More conversations than the 100 items shown in Activity, all simulated.
    for i in range(105):
        ingest(sandbox, comment_id=f'comment-{i}', sender=f'person-{i}')
        engine.process_one()
    pending = ingest(sandbox, comment_id='not-sent', sender='not-sent')
    failed = ingest(sandbox, comment_id='failed-opening', sender='failed-opening')
    store.execute("UPDATE events SET status='failed' WHERE id=?", (failed['id'],))
    result = client.post('/api/rules', json={'media_id': 'sample-morning', 'keywords': ['LINK'], 'message': 'Details'})
    assert result.status_code == 200
    state = client.get('/api/state').json
    assert len(state['events']) == 100
    assert state['reply_counts'] == {'opening_accepted': 105, 'awaiting_follow_or_tap': 105, 'final_accepted': 0}
    rules = {rule['media_id']: rule for rule in state['rules']}
    assert rules['sample-edit']['reply_counts'] == state['reply_counts']
    assert rules['sample-morning']['reply_counts'] == {'opening_accepted': 0, 'awaiting_follow_or_tap': 0, 'final_accepted': 0}
    assert store.one('SELECT status FROM events WHERE id=?', (pending['id'],))['status'] == 'queued'
