import json
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane.follow_copy import defaults
from test_follow import tap


CUSTOM = {
    'opening_text': 'Loved that look?\nTap for the outfit details 💚',
    'opening_button': 'Get the outfit',
    'follow_text': 'Follow my page, then tap Check my follow. धन्यवाद 💚',
    'profile_button': 'My Instagram',
    'check_button': 'Check my follow',
}
RULE = {'media_id': 'sample-edit', 'keywords': ['link'], 'message': 'Your outfit links', 'require_follow': True}


def test_copy_saved_per_post_and_preserved_when_omitted(client):
    assert client.post('/api/rules', json={**RULE, 'follow_copy': CUSTOM}).status_code == 200
    assert client.post('/api/rules', json={**RULE, 'media_id': 'sample-morning'}).status_code == 200
    state = client.get('/api/state').json
    rules = {rule['media_id']: rule for rule in state['rules']}
    assert rules['sample-edit']['follow_copy'] == CUSTOM
    assert rules['sample-morning']['follow_copy'] == defaults('yourstudio')
    assert state['follow_editor']['defaults'] == defaults('yourstudio')
    # Older clients and a disabled follow toggle must not erase custom wording.
    assert client.post('/api/rules', json={**RULE, 'require_follow': False}).status_code == 200
    assert next(r for r in client.get('/api/state').json['rules'] if r['media_id'] == 'sample-edit')['follow_copy'] == CUSTOM


@pytest.mark.parametrize('value', [None, [], 'hello', {'unexpected': 'value'},
    {'opening_text': ''}, {'opening_text': ' '}, {'follow_text': 123}, {'profile_button': None},
    {'opening_text': 'x' * 641}, {'follow_text': 'x' * 641}, {'opening_button': 'x' * 21},
    {'check_button': '💚' * 11}, {'profile_button': 'x' * 21}, {'opening_text': '\ud800'},
    {'check_button': 'Tap\nHere'}, {'follow_text': 'Hello\x00there'}])
def test_invalid_copy_rejected_without_saving(client, value):
    response = client.post('/api/rules', json={**RULE, 'follow_copy': value})
    assert response.status_code == 400
    assert client.get('/api/state').json['rules'] == []


def test_copy_limits_and_unicode(client):
    copy = {**CUSTOM, 'opening_text': 'न' * 640, 'opening_button': '💚' * 10,
            'profile_button': 'x' * 20, 'follow_text': 'x' * 640}
    assert client.post('/api/rules', json={**RULE, 'follow_copy': copy}).status_code == 200
    assert client.get('/api/state').json['rules'][0]['follow_copy'] == copy


def test_outgoing_copy_is_frozen_at_comment_and_follow_still_required(live):
    store, meta, engine = (live.extensions[k] for k in ('store', 'meta', 'engine'))
    store.execute('UPDATE rules SET require_follow=1,follow_copy=?', (json.dumps(CUSTOM),))
    meta.send_message = Mock(return_value='sent')
    meta.follows = Mock(return_value=False)
    eid = ingest(live)['id']
    # An edit before sending must not mix versions within an existing conversation.
    store.execute('UPDATE rules SET follow_copy=?', (json.dumps(defaults('creator')),))
    engine.process_one()
    opening = meta.send_message.call_args.args[2]['attachment']['payload']
    assert opening['text'] == CUSTOM['opening_text']
    assert opening['buttons'] == [{'type': 'postback', 'title': CUSTOM['opening_button'], 'payload': 'replylane:follow:' + eid}]
    tap(live, eid)
    engine.process_one()
    reminder = meta.send_message.call_args.args[2]['attachment']['payload']
    assert reminder['text'] == CUSTOM['follow_text']
    assert reminder['buttons'] == [
        {'type': 'web_url', 'title': CUSTOM['profile_button'], 'url': 'https://www.instagram.com/creator/'},
        {'type': 'postback', 'title': CUSTOM['check_button'], 'payload': 'replylane:follow:' + eid},
    ]
    assert store.one('SELECT status FROM events WHERE id=?', (eid,))['status'] == 'waiting'
    meta.follows.return_value = True
    tap(live, eid, 'tap-2')
    engine.process_one()
    assert meta.send_message.call_args.args[2] == {'text': 'Here is the link\n\nhttps://example.com'}
    # Future commenters receive the newer wording.
    ingest(live, comment_id='new-comment', sender='another-person')
    engine.process_one()
    assert meta.send_message.call_args.args[2]['attachment']['payload']['text'] == defaults('creator')['opening_text']


def test_waiting_flow_from_previous_version_keeps_default_wording(live):
    store, meta, engine = (live.extensions[k] for k in ('store', 'meta', 'engine'))
    store.execute('UPDATE rules SET require_follow=1')
    meta.send_message = Mock(return_value='sent')
    meta.follows = Mock(return_value=False)
    eid = ingest(live)['id']
    engine.process_one()
    store.execute("UPDATE events SET follow_copy='{}' WHERE id=?", (eid,))
    store.execute('UPDATE rules SET follow_copy=?', (json.dumps(CUSTOM),))
    tap(live, eid)
    engine.process_one()
    assert meta.send_message.call_args.args[2]['attachment']['payload']['text'] == defaults('creator')['follow_text']
