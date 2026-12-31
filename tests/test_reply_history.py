"""History import uses the existing workspace's confirmed outbox, without any sends."""
import json
import time
import uuid

import pytest

from replylane.reply_voice import HISTORY_KEY, MAX_EXAMPLES, ReplyVoice, features
from replylane.beta import create_beta_app
from replylane.web import create_app
from test_beta import BetaMeta, beta, join
from test_brands import live_client
from test_media_kit import saved
from test_reply_voice import CUSTOM, INCOMING, add_example, enquiry, save, suggestion, voice


def old_send(app, client, text=CUSTOM, channel='instagram', status='accepted',
             source='edited', incoming=INCOMING, learned=0, at=None):
    deal, msg = enquiry(app, channel, incoming)
    draft = save(client, deal, msg, text)
    now = time.time() - 100 if at is None else at
    with app.extensions['brands'].store.connect() as db:
        db.execute('UPDATE drafts SET source=? WHERE id=?', (source, draft['id']))
        db.execute('''INSERT INTO outbox(id,deal_id,draft_id,draft_version,body,recipient,subject,
                      channel,status,created_at,updated_at,learn_style) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                   (uuid.uuid4().hex, deal, draft['id'], draft['version'], text, 'recipient', '',
                    channel, status, now, now, learned))
    return draft


def restart(app):
    return create_app(app.extensions['settings'], start_worker=False, meta_client=app.extensions['meta'])


def upgrade(app):
    # Simulate a workspace that predates the manual history option.
    app.extensions['brands'].store.execute('DELETE FROM settings WHERE key=?', (HISTORY_KEY,))
    return restart(app)


def test_import_preserves_outbox_and_drafts_and_groups_by_channel(live):
    client = live_client(live)
    saved(client)
    old_send(live, client, source='manual')
    old_send(live, client, status='reviewed_sent', channel='email')
    latest = old_send(live, client)
    service = live.extensions['brands']

    def ledger():
        return [service.store.all('SELECT * FROM ' + t + ' ORDER BY id')
                for t in ('outbox', 'messages', 'deals', 'drafts')]
    before = ledger()
    assert voice(client)['total'] == 0
    upgraded = upgrade(live)
    # No browser or API request is required to fill the workspace.
    assert service.store.one('SELECT count(*) AS n FROM reply_voice_examples')['n'] == 2
    result = voice(client)
    assert 'history_available' not in result
    assert result['count'] == 1 and result['examples'][0]['draft_id'] == latest['id']
    assert voice(client, 'email')['examples'][0]['body'] == CUSTOM
    assert service.store.get(HISTORY_KEY) == 0
    restart(upgraded)
    assert voice(client) == result
    assert client.post('/api/reply-voice/history', json={'confirmed': True}).status_code == 404
    assert ledger() == before and not service.meta.sends
    assert all(CUSTOM not in r['payload'] for r in service.store.all('SELECT * FROM reply_voice_examples'))
    reply = suggestion(client, *enquiry(live))
    assert reply['draft_reply'] == CUSTOM and reply['requires_review'] and not reply['can_auto_send']


def test_only_confirmed_creator_authored_text_is_added(live):
    client = live_client(live)
    service = live.extensions['brands']
    for status in ('unknown', 'failed', 'sending', 'reviewed_not_sent', 'simulated'):
        old_send(live, client, text=CUSTOM + status, status=status)
    for channel in ('manual', 'whatsapp'):
        old_send(live, client, text=CUSTOM + channel, channel=channel)
    for source in ('local_qwen', 'suggested'):
        old_send(live, client, text=CUSTOM + source, source=source)
    old_send(live, client, text=INCOMING)
    old_send(live, client, text='Ok!')
    old_send(live, client, text=CUSTOM + ' refreshed')
    with service.store.connect() as db:
        service.reply_voice.generated(db, CUSTOM + ' refreshed')
    original = old_send(live, client, text=CUSTOM + ' original')
    service.store.execute('UPDATE messages SET analysis=? WHERE id=?',
                          (json.dumps({'draft_reply': original['body']}), original['message_id']))
    save(client, *enquiry(live), CUSTOM + ' unsent')
    for eligible in (0, 1):
        draft = old_send(live, client, text=CUSTOM + str(eligible), learned=eligible)
        service.store.execute('UPDATE drafts SET version=version+1,body=? WHERE id=?',
                              ('This text was added after the send.', draft['id']))
    upgrade(live)
    assert [e['body'] for e in voice(client)['examples']] == [CUSTOM + '1']


def test_legacy_examples_gain_context_only_for_the_identical_sent_reply(live):
    client = live_client(live)
    saved(client)
    service = live.extensions['brands']
    original = old_send(live, client)
    different = old_send(live, client, text=CUSTOM + ' A different sent version.')
    for draft, text in ((original, CUSTOM), (different, 'This saved version was never sent to anyone.')):
        payload = service.meta.cipher.encrypt(json.dumps({'body': text, 'features': features(text)}).encode()).decode()
        with service.store.connect() as db:
            service.reply_voice.generated(db, text)
            db.execute('INSERT INTO reply_voice_examples VALUES (?,?,?,?)', (draft['id'], 'instagram', payload, 45))
            db.execute('UPDATE reply_voice_state SET version=version+1')
    before = voice(client)
    upgrade(live)
    assert voice(client)['version'] == before['version'] + 1
    assert voice(client)['examples'] == before['examples']
    with service.store.connect() as db:
        examples = {r['draft_id']: r for r in service.reply_voice.examples(db, 'instagram')}
    assert examples[original['id']]['context']['intent'] == 'gifted_to_paid'
    assert examples[original['id']]['body'] == CUSTOM and examples[original['id']]['updated_at'] == 45
    assert 'context' not in examples[different['id']]


@pytest.mark.parametrize('action', ['pause', 'forget'])
@pytest.mark.parametrize('pending', [True, False])
def test_past_privacy_choices_prevent_relearning(live, action, pending):
    client = live_client(live)
    old_send(live, client)
    add_example(client, *enquiry(live), text=CUSTOM + ' I saved this independently.')
    store = live.extensions['brands'].store
    if pending:
        store.put(HISTORY_KEY, time.time())
    if action == 'pause':
        for enabled in (False, True):
            assert client.post('/api/reply-voice/settings', json={
                'version':voice(client)['version'], 'enabled':enabled, 'channel':'instagram'}).status_code == 200
    else:
        assert client.post('/api/reply-voice/forget', json={
            'version':voice(client)['version'], 'draft_id':'all', 'channel':'instagram'}).status_code == 200
    if pending:
        restart(live)
    else:
        upgrade(live)
    assert store.get(HISTORY_KEY) == 0
    assert voice(client)['total'] == (1 if action == 'pause' else 0)


def test_keep_existing_examples_and_only_fill_remaining_slots_newest_first(live):
    client = live_client(live)
    existing = add_example(client, *enquiry(live))
    for i in range(MAX_EXAMPLES + 2):
        old_send(live, client, text=CUSTOM + str(i), at=i+1)
    live.extensions['brands'].store.put(HISTORY_KEY, MAX_EXAMPLES + 2)
    old_send(live, client, text=CUSTOM + ' After cutoff.', at=time.time())
    restart(live)
    result = voice(client)
    assert result['total'] == MAX_EXAMPLES
    assert result['examples'][0]['draft_id'] == existing['id']
    assert [e['body'] for e in result['examples'][1:]] == [
        CUSTOM + str(i) for i in range(MAX_EXAMPLES + 1, 2, -1)]


def test_all_creator_workspaces_learn_privately_at_startup_without_logging_in(beta):
    alice, _, app = join(beta)
    bob, _, other = join(beta, 'other@example.com', 'Other')
    old_send(app, alice)
    app.extensions['brands'].store.put(HISTORY_KEY, time.time())
    old_send(other, bob, text=CUSTOM + ' Written by Bob.', channel='email')
    other.extensions['brands'].store.execute('DELETE FROM settings WHERE key=?', (HISTORY_KEY,))
    gateway = create_beta_app(beta.config, start_worker=False, meta_factory=BetaMeta)
    try:
        assert voice(alice)['total'] == 1 and voice(alice)['examples'][0]['body'] == CUSTOM
        assert voice(bob)['total'] == 1 and voice(bob)['count'] == 0
        assert voice(bob, 'email')['examples'][0]['body'] == CUSTOM + ' Written by Bob.'
        assert gateway.owner.extensions['brands'].reply_voice.summary('instagram')['total'] == 0
    finally:
        gateway.stop()


def test_paused_workspace_stays_paused_and_resume_does_not_replay_history(live):
    client = live_client(live)
    old_send(live, client)
    store = live.extensions['brands'].store
    store.put(HISTORY_KEY, time.time())
    store.execute('UPDATE reply_voice_state SET enabled=0')
    restart(live)
    state = voice(client)
    assert not state['enabled'] and not state['total'] and store.get(HISTORY_KEY) == 0
    assert client.post('/api/reply-voice/settings', json={
        'version': state['version'], 'enabled': True, 'channel': 'instagram'}).status_code == 200
    restart(live)
    assert voice(client)['total'] == 0


def test_forgotten_example_never_reappears_on_restart(live):
    client = live_client(live)
    draft = old_send(live, client)
    upgrade(live)
    state = voice(client)
    assert state['count'] == 1
    assert client.post('/api/reply-voice/forget', json={
        'version': state['version'], 'channel': 'instagram', 'draft_id': draft['id']}).status_code == 200
    restart(live)
    assert voice(client)['total'] == 0


def test_closed_history_does_not_reopen_even_if_an_unlearned_send_exists(live):
    client = live_client(live)
    old_send(live, client)
    assert live.extensions['brands'].store.get(HISTORY_KEY) == 0
    restart(live)
    assert voice(client)['total'] == 0


def test_failed_import_rolls_back_and_retries_only_original_history(live, monkeypatch):
    client = live_client(live)
    old_send(live, client)
    old_send(live, client, text=CUSTOM + ' Another.')
    service = live.extensions['brands']
    original = ReplyVoice.learn

    def fail_after_write(self, db, *args, **kwargs):
        original(self, db, *args, **kwargs)
        raise RuntimeError('Failed to store an example')

    with monkeypatch.context() as patch:
        patch.setattr(ReplyVoice, 'learn', fail_after_write)
        app = upgrade(live)
    assert voice(live_client(app))['total'] == 0 and service.store.get(HISTORY_KEY) > 0
    old_send(live, client, text=CUSTOM + ' Later.', at=time.time())
    restart(app)
    assert {e['body'] for e in voice(client)['examples']} == {CUSTOM, CUSTOM + ' Another.'}
    assert service.store.get(HISTORY_KEY) == 0 and not service.meta.sends


def test_sandbox_never_imports_even_with_a_pending_cutoff(sandbox, client):
    old_send(sandbox, client)
    sandbox.extensions['brands'].store.put(HISTORY_KEY, time.time())
    restart(sandbox)
    assert voice(client)['total'] == 0
