"""Authenticated consent, isolated provider reads and private style traits."""
import base64
from datetime import datetime, timezone
import json
import time
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock

import pytest

from replylane.brand_email import GmailInbox
from replylane.direct_replies import gmail_pairs
from replylane.meta import MetaError
from replylane.reply_voice import MAX_EXAMPLES
from test_beta import beta, join
from test_brands import live_client
from test_media_kit import saved
from test_reply_voice import voice, enquiry, suggestion, save, add_example

REQUEST = 'Can you share your commercials for one Instagram Reel?'
REPLY = "hey, thanks for reaching out! i'm happy to discuss ₹57,997 with Oriole.\ncan you share the details? cheers!"
EMAIL = 'creator@example.com'
RECIPIENT = 'agency@example.com'


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def dm(mid, who, text, sent):
    return {'id': mid, 'from': {'id': who}, 'message': text, 'created_time': stamp(sent)}


def mail(mid, who, sent, body, headers=None, labels=None, mime='text/plain'):
    fields = {'From': who, 'To': RECIPIENT, 'Message-ID': '<' + mid + '@example.com>', **(headers or {})}
    return {'id': mid, 'threadId': 'email-thread', 'internalDate': str(int(sent * 1000)),
            'labelIds': labels or [], 'payload': {'mimeType': mime,
            'headers': [{'name': k, 'value': v} for k, v in fields.items()],
            'body': {'data': base64.urlsafe_b64encode(body.encode()).decode()}}}


def emails(now):
    return {'id': 'email-thread', 'messages': [
        mail('in', RECIPIENT, now - 120, REQUEST, {'To':EMAIL}, ['INBOX']),
        mail('out', EMAIL, now - 60, REPLY + '\nOn Sun, Agency wrote:\n> Old quoted text',
             {'In-Reply-To':'<in@example.com>'}, ['SENT'])]}


def setup(app, client, channel='instagram'):
    service = app.extensions['brands']
    if channel == 'email':
        service.store.put('gmail_email', EMAIL)
        service.store.put('gmail_tokens', 'test-token')
        service.email.access_token = Mock(return_value='token')
        account, thread, person = EMAIL, 'email-thread', RECIPIENT
    else:
        account, thread, person = 'live-account', 'contact', 'contact'
    saved(client)
    now = time.time()
    deal, _ = service.store.ingest(channel, account, thread, person, 'Agency', 'Partnership',
                                   'in', REQUEST, now - 120, {'message_id': '<in@example.com>'})
    service.store.execute("UPDATE messages SET analysis_status='ready',analysis=? WHERE deal_id=?",
                          (json.dumps({'is_campaign_request': True}), deal))
    service.store.execute("UPDATE deals SET stage='new' WHERE id=?", (deal,))
    service.meta._inbox_get = Mock(side_effect=lambda path, token, params:
        {'data': [{'id': 'ig-thread', 'participants': {'data': [{'id':person}, {'id':account}]}}]}
        if path.endswith('/conversations') else {'messages': {'data': [
            dm('out', account, REPLY, now - 60), dm('in', person, REQUEST, now - 120)]}})
    return service, service.reply_voice.direct, deal


def consent(client, channel='instagram', enabled=True, **changes):
    v = voice(client, channel)
    data = dict(channel=channel, key=v['direct']['key'], enabled=enabled, version=v['version'], confirmed=enabled)
    return client.post('/api/reply-voice/direct', json={**data, **changes})


def poll_again(direct, channel='instagram'):
    direct.store.execute('UPDATE reply_direct_settings SET next_check=0')
    direct.poll(channel)


def test_no_provider_reads_without_explicit_consent(live):
    client = live_client(live)
    service, direct, _ = setup(live, client)
    direct.poll('instagram')
    assert consent(client, confirmed=False).status_code == 409
    assert consent(client, key='different-account').status_code == 409
    assert consent(client, version=0).status_code == 409
    assert consent(client, enabled=False).status_code == 200
    direct.poll('instagram')
    direct.schedule()
    assert not direct.running()
    service.meta._inbox_get.assert_not_called()
    assert not voice(client)['direct']['offered']
    assert live.test_client().post('/api/reply-voice/direct', json={}).status_code == 401


@pytest.mark.parametrize('channel', ['instagram', 'email'])
def test_consent_learns_style_without_storing_reply_or_changing_deals(live, monkeypatch, channel):
    client = live_client(live)
    service, direct, deal = setup(live, client, channel)
    msg = service.store.one('SELECT * FROM messages WHERE deal_id=?', (deal,))
    save(client, deal, msg, 'I have not finished writing this different draft yet.')
    def ledger():
        return [service.store.all('SELECT * FROM ' + t) for t in ('deals','messages','drafts','outbox')]
    before = ledger()
    read = Mock(return_value=emails(time.time()))
    monkeypatch.setattr(GmailInbox, 'call', read)
    assert consent(client, channel).status_code == 200
    direct.schedule()
    direct.thread.join(3)
    assert not direct.running()
    state = voice(client, channel)
    assert state['direct']['enabled'] and state['count'] == state['total'] == 1, state
    assert state['examples'][0]['direct'] and 'body' not in state['examples'][0]
    assert 'Oriole' not in json.dumps(state)
    if channel == 'instagram':
        assert service.meta._inbox_get.call_args_list[0].args[2]['user_id'] == 'contact'
        assert service.meta._inbox_get.call_args_list[1].args[0] == 'ig-thread'
        read.assert_not_called()
    else:
        read.assert_called_once_with('GET', 'threads/email-thread', token='token', params={'format':'full'})
        service.meta._inbox_get.assert_not_called()
    blob = service.store.one('SELECT payload FROM reply_direct_examples')['payload']
    decoded = json.loads(service.meta.decrypt(blob))
    assert 'body' not in decoded and 'Oriole' not in str(decoded) and '57,997' not in str(decoded)
    assert 'cheers!' in str(decoded['features']) and 'cheers!' not in blob
    assert ledger() == before and not service.meta.sends
    poll_again(direct, channel)
    assert state == voice(client, channel)
    # A second enquiry sent to this same connected account can use its direct examples.
    next_deal, _ = service.store.ingest(channel, msg['account'], 'next', 'agency', 'Agency', 'Campaign',
                                        'second', REQUEST, time.time())
    result = suggestion(client, next_deal, service.store.one('SELECT * FROM messages WHERE deal_id=?', (next_deal,)))
    assert result['reply_voice']['method'] == 'style'
    assert result['draft_reply'].startswith('hey, thanks for reaching out!')
    assert '₹25,000' in result['draft_reply'] and 'Oriole' not in result['draft_reply']
    assert result['requires_review'] and not result['can_auto_send']
    assert voice(client, 'email' if channel=='instagram' else 'instagram')['count'] == 0
    assert consent(client, channel, enabled=False).json['total'] == 0
    assert not service.store.all('SELECT * FROM reply_direct_examples')
    assert consent(client, channel).status_code == 200
    poll_again(direct, channel)
    assert voice(client, channel)['count'] == 0


@pytest.mark.parametrize('case', ['wrong_origin','wrong_person','unrelated','generated','old','short',
                                  'automation','from_app','app_copy','auto_reply','self','unsupported',
                                  'group','mismatched_participants','unknown_send','foreign_account',
                                  'not_campaign','removed','unclassified','no_evidence','disconnected'])
def test_dms_skip_unverified_or_ineligible_messages(live, case):
    client = live_client(live)
    service, direct, deal = setup(live, client)
    assert consent(client).status_code == 200
    now = time.time()
    messages = [dm('out','live-account',REPLY,now-60), dm('in','contact',REQUEST,now-120)]
    participants = [{'id':'live-account'}, {'id':'contact'}]
    if case == 'wrong_origin': messages[0]['from']['id'] = 'someone'
    if case == 'wrong_person': messages[1]['from']['id'] = 'someone'
    if case == 'unrelated': messages[1]['id'] = 'not-the-enquiry'
    if case == 'old': messages[0]['created_time'] = stamp(now-31*86400)
    if case == 'short': messages[0]['message'] = 'Ok'
    if case == 'auto_reply': messages[0]['message'] = 'Thank you for writing. I am out of office today.'
    if case == 'self': messages[0]['is_self'] = True
    if case == 'unsupported': messages[0]['is_unsupported'] = True
    if case == 'group': participants.append({'id':'another'})
    if case == 'mismatched_participants': participants[1]['id'] = 'someone'
    if case == 'foreign_account': service.automation.execute("UPDATE account SET id='other'")
    if case == 'not_campaign': service.store.execute("UPDATE deals SET stage='not_campaign'")
    if case == 'removed': service.store.execute("UPDATE deals SET dismissed_at=1")
    if case == 'unclassified': service.store.execute("UPDATE messages SET analysis_status='pending'")
    if case == 'no_evidence': service.store.execute("UPDATE messages SET body='Dinner tomorrow?'")
    if case == 'disconnected': service.automation.execute("DELETE FROM account")
    if case == 'automation':
        service.automation.execute("""INSERT INTO dm_requests(id,account_id,sender_id,happened_at,text,message_id,next_attempt_at)
            VALUES ('request','live-account','contact',?,'link','out',0)""", (now-90,))
    if case in ('from_app','app_copy','unknown_send'):
        service.store.execute("""INSERT INTO outbox(id,deal_id,draft_id,draft_version,body,recipient,subject,
            channel,status,provider_id,created_at,updated_at) VALUES('a',?,'draft',1,?,'contact','','instagram',?,?,?,?)""",
            (deal, REPLY if case=='app_copy' else 'other', 'unknown' if case=='unknown_send' else 'accepted',
             'out' if case=='from_app' else 'other',now,now))
    if case == 'generated':
        with service.store.connect() as db: service.reply_voice.generated(db, REPLY)
    service.meta._inbox_get.side_effect = [{'data':[{'id':'thread','participants':{'data':participants}}]},
                                           {'messages':{'data':messages}}]
    direct.poll('instagram')
    assert not voice(client)['total']
    if case in ('foreign_account','not_campaign','removed','unclassified','disconnected','no_evidence'):
        service.meta._inbox_get.assert_not_called()
    if case in ('group','mismatched_participants'):
        assert service.meta._inbox_get.call_count == 1


@pytest.mark.parametrize('change', ['pause','forget','forget_all','account','disconnect','stop','removed'])
def test_revocation_and_late_network_results(live, change):
    client = live_client(live)
    service, direct, _ = setup(live, client)
    assert consent(client).status_code == 200
    if change in ('forget','forget_all'):
        direct.poll('instagram')
        v = voice(client)
        assert v['count'] == 1
        assert client.post('/api/reply-voice/forget', json={'channel':'instagram','version':v['version'],
            'draft_id':'all' if change == 'forget_all' else v['examples'][0]['draft_id']}).json['total'] == 0
        poll_again(direct)
    else:
        read = service.meta.thread_messages
        def change_during_read(*args):
            if change == 'account': service.automation.execute("UPDATE account SET id='other'")
            if change == 'disconnect': direct.disconnect('instagram')
            if change == 'stop': service.stop()
            if change == 'removed': service.store.execute('UPDATE deals SET dismissed_at=1')
            if change == 'pause':
                for enabled in (False, True):
                    assert client.post('/api/reply-voice/settings', json={'channel':'instagram',
                        'version':voice(client)['version'],'enabled':enabled}).status_code == 200
            return read(*args)
        service.meta.thread_messages = change_during_read
        direct.poll('instagram')
        if change == 'pause':
            service.meta.thread_messages = read
            poll_again(direct)
    assert not service.store.all('SELECT * FROM reply_direct_examples')


@pytest.mark.parametrize('case', ['inbound','draft','scheduled','other_from','other_to','group','auto',
                                  'no_parent','different_thread','quoted','signature','forwarded'])
def test_gmail_skips_nonreplies_and_removes_quotes(case):
    thread = emails(time.time())
    out = thread['messages'][1]
    fields = out['payload']['headers']
    if case == 'inbound': out['labelIds'] = ['INBOX']
    if case in ('draft','scheduled'): out['labelIds'].append(case.upper())
    if case == 'other_from': fields[0]['value'] = 'other@example.com'
    if case == 'other_to': fields[1]['value'] = 'other@example.com'
    if case == 'group': fields.append({'name':'Cc','value':'other@example.com'})
    if case == 'auto': fields.append({'name':'Auto-Submitted','value':'auto-replied'})
    if case == 'no_parent': fields[-1]['value'] = 'nope'
    if case == 'different_thread': out['threadId'] = 'other'
    if case == 'forwarded': fields.append({'name':'Subject','value':'Fwd: Personal'})
    if case in ('quoted','signature'):
        html = '<p>' + REPLY + '</p>' + ('<blockquote>secret quoted text</blockquote>' if case=='quoted'
                                                else '<div class="gmail_signature">secret signature</div>')
        out['payload'].update(mimeType='text/html', body={'data':base64.urlsafe_b64encode(html.encode()).decode()})
    results = list(gmail_pairs(thread, {'thread':'email-thread','account':EMAIL,'contact':RECIPIENT}))
    if case in ('quoted','signature'): assert results[0][-1] == REPLY
    else: assert not results


def test_backoff_does_not_disrupt_inbox_and_recovery_is_idempotent(live):
    client = live_client(live)
    service, direct, _ = setup(live, client)
    assert consent(client).status_code == 200
    original = service.meta._inbox_get.side_effect
    service.meta._inbox_get.side_effect = MetaError('Provider unavailable')
    direct.poll('instagram')
    direct.poll('instagram')
    assert service.meta._inbox_get.call_count == 1 and voice(client)['direct']['failed']
    assert not service.store.get('worker_error')
    service.meta._inbox_get.side_effect = original
    poll_again(direct)
    assert not voice(client)['direct']['failed'] and voice(client)['count'] == 1


def test_shared_example_limit_and_channel_specific_shutdown(live):
    client = live_client(live)
    service, direct, _ = setup(live, client)
    assert consent(client).status_code == 200
    direct.poll('instagram')
    for i in range(MAX_EXAMPLES):
        add_example(client, *enquiry(live), text='Hello, thank you for your campaign invitation number ' + str(i))
    assert voice(client)['total'] == MAX_EXAMPLES
    assert not service.store.all('SELECT * FROM reply_direct_examples')
    poll_again(direct)
    assert voice(client)['total'] == MAX_EXAMPLES
    assert not service.store.all('SELECT * FROM reply_direct_examples')


def test_creator_gmail_callback_and_learning_are_workspace_scoped(beta):
    client, user, app = join(beta)
    other, _, _ = join(beta, 'another@example.com', 'Bob')
    service = app.extensions['brands']
    service.email.authorize_url = lambda state, verifier: 'https://example.com?state=' + state
    service.email.exchange = Mock()
    state = parse_qs(urlparse(client.post('/api/brands/gmail/connect').json['url']).query)['state'][0]
    assert other.get('/auth/brands/gmail/callback?state=' + state + '&code=wrong').status_code == 400
    assert client.get('/auth/brands/gmail/callback?state=' + state + '&code=right').status_code == 302
    service.email.exchange.assert_called_once()
    service, direct, _ = setup(app, client, channel='email')
    assert consent(client, 'email').status_code == 200
    assert not voice(other, 'email')['direct']
    assert client.post('/api/brands/gmail/disconnect').status_code == 200
    assert not voice(client, 'email')['direct']
    assert not service.store.all('SELECT * FROM reply_direct_settings')


def test_sandbox_never_uses_real_inboxes(sandbox, client):
    assert voice(client)['direct'] is None
    assert client.post('/api/reply-voice/direct', json={'enabled':True}).status_code == 400
