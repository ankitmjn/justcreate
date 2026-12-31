"""Several Gmail accounts in one workspace, with all Google responses simulated."""
import base64
import json
import time
import uuid
from email import message_from_bytes
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest

from replylane.brand_email import GmailInbox, SCOPES
from replylane.reply_voice import ReplyVoice
from test_brands import live_client
from test_business import date
from test_direct_replies import REQUEST, emails, EMAIL, RECIPIENT
from test_media_kit import saved
from test_reply_voice import save, suggestion

SECOND = 'partnerships@example.com'


@pytest.fixture
def mail(live):
    service = live.extensions['brands']
    client = live_client(live)
    service.email.configure('123456789-example.apps.googleusercontent.com', 'mock-secret-123')
    service.store.put('gmail_expected_account', EMAIL)
    service.email.token_request = Mock(side_effect=lambda data: dict(
        access_token='token:' + data.get('code', 'renewed'), scope=' '.join(SCOPES),
        refresh_token='refresh:' + data.get('code', 'renewed')))
    def google(method, url, headers, **kwargs):
        assert method == 'GET' and url.endswith('/profile')
        return Mock(ok=True, json=lambda: {'emailAddress': headers['Authorization'].split(':')[-1]})
    service.email.http.request = Mock(side_effect=google)
    return service, client


def connect(client, address, reconnect=None):
    resp = client.post('/api/brands/gmail/connect', json={'account': reconnect} if reconnect else {})
    assert resp.status_code == 200
    state = parse_qs(urlparse(resp.json['url']).query)['state'][0]
    result = client.get('/auth/brands/gmail/callback', query_string={'state':state, 'code':address})
    assert result.status_code == 302 and result.location.endswith('#brands-connections')


def both(mail):
    service, client = mail
    connect(client, EMAIL)
    connect(client, SECOND)
    assert service.email.accounts() == [EMAIL, SECOND]
    return service, client


def disconnect(client, address):
    return client.post('/api/brands/gmail/disconnect', json={'account':address})


def test_existing_mailbox_add_reconnect_and_cancel(mail):
    s, c = mail
    # Keep the existing pilot's initial account restriction and original settings.
    connect(c, SECOND)
    assert not s.email.accounts() and s.email.status()['error']
    connect(c, EMAIL)
    original = s.store.get('gmail_tokens')
    s.store.put('gmail_page', 'page-one')
    s.store.put('gmail_last_sync', 1234)
    connect(c, SECOND)
    assert s.store.get('gmail_tokens') == original
    assert s.store.get('gmail_page') == 'page-one'
    assert s.email.access_token(EMAIL) == 'token:' + EMAIL
    assert s.email.access_token(SECOND) == 'token:' + SECOND
    res = c.get('/api/brands').json['connections']['gmail']
    assert res['mailboxes'] == [dict(account=EMAIL,last_sync=1234,error=''),
                                dict(account=SECOND,last_sync=None,error='')]
    assert all(value not in json.dumps(res) for value in ['token:', 'refresh:', 'mock-secret', original])
    connect(c, SECOND.upper())
    assert s.email.accounts() == [EMAIL, SECOND]
    connect(c, EMAIL, reconnect=SECOND)
    assert s.email.status()['error'] and s.store.get('gmail_tokens') == original
    assert s.email.access_token(SECOND) == 'token:' + SECOND.upper()
    resp = c.post('/api/brands/gmail/connect').json
    state = parse_qs(urlparse(resp['url']).query)['state'][0]
    c.get('/auth/brands/gmail/callback', query_string={'state':state,'error':'access_denied'})
    assert s.email.accounts() == [EMAIL, SECOND]
    assert c.post('/api/brands/gmail/disconnect').status_code == 409
    assert disconnect(c, 'unknown').status_code == 409
    assert c.post('/api/brands/gmail/connect',json={'account':'unknown'}).status_code == 409
    assert disconnect(c, EMAIL).status_code == 200
    assert s.email.accounts() == [SECOND]
    assert s.email.access_token(SECOND) == 'token:' + SECOND.upper()
    assert c.post('/api/brands/gmail/disconnect').status_code == 409
    with pytest.raises(ValueError):
        s.email.configure('123456789-third.apps.googleusercontent.com', 'other-secret')
    connect(c, EMAIL)
    assert set(s.email.accounts()) == {EMAIL, SECOND}
    assert disconnect(c, SECOND).status_code == 200
    assert s.email.accounts() == [EMAIL]
    assert s.email.access_token(EMAIL) == 'token:' + EMAIL


def test_identical_ids_separate_sync_and_original_sender_at_send(mail):
    s, c = both(mail)
    submissions = []
    def google(method, url, headers, **kw):
        account = headers['Authorization'].split(':')[-1]
        if method == 'POST':
            submissions.append((account, kw['json']['threadId'],
                                message_from_bytes(base64.urlsafe_b64decode(kw['json']['raw']))))
            result = {'id':'sent'}
        elif url.endswith('/messages'):
            result = {'messages':[{'id':'shared'}], 'nextPageToken':'next:' + account}
        else:
            assert url.endswith('/messages/shared')
            result = {'threadId':'same', 'internalDate':int(time.time()*1000), 'payload':{
                'mimeType':'text/plain', 'headers':[{'name':'From','value':RECIPIENT}],
                'body':{'data':base64.urlsafe_b64encode(REQUEST.encode()).decode()}}}
        return Mock(ok=True, json=lambda:result)
    s.email.http.request.side_effect = google
    s.email.poll()
    s.email.poll()
    rows = s.store.all('SELECT * FROM messages')
    assert len(rows) == 2 and {m['account'] for m in rows} == {EMAIL, SECOND}
    assert all(box['last_sync'] for box in s.email.mailboxes())
    assert s.store.get('gmail_page') == 'next:' + EMAIL
    assert s.store.get('gmail_page:' + SECOND) == 'next:' + SECOND
    previews = {}
    for msg in rows:
        draft = save(c, msg['deal_id'], msg)
        preview = s.preview(draft['id'], draft['version'])
        assert preview['account'] == msg['account']
        previews[msg['account']] = preview['review_token']
    assert not submissions
    assert disconnect(c, EMAIL).status_code == 200
    assert c.post('/api/brands/send', json={'confirmed':True,'review_token':previews[EMAIL]}).status_code == 409
    assert not submissions
    assert c.post('/api/brands/send', json={'confirmed':True,'review_token':previews[SECOND],
                                            'account':EMAIL}).json['status'] == 'accepted'
    assert len(submissions) == 1
    used, thread, message = submissions[0]
    assert used == message['From'] == SECOND and thread == 'same' and message['To'] == RECIPIENT
    assert len(s.store.all('SELECT * FROM drafts')) == 2


def test_one_mailbox_backoff_and_refresh_do_not_change_other_accounts(mail):
    s, _ = both(mail)
    def google(method, url, headers, **kw):
        failed = headers['Authorization'].endswith(EMAIL)
        return Mock(ok=not failed, status_code=429 if failed else 200, json=lambda:{})
    s.email.http.request.side_effect = google
    s.email.poll()
    s.email.poll()
    first, second = s.email.mailboxes()
    assert first['error'] and not second['error'] and second['last_sync']
    assert first['next_sync'] > second['next_sync'] + 600
    token = s.email.private('gmail_tokens:' + SECOND)
    s.email.save_private('gmail_tokens:' + SECOND, {**token, 'expires_at':0})
    assert s.email.access_token(SECOND) == 'token:renewed'
    assert s.email.token_request.call_args.args[0]['refresh_token'] == 'refresh:' + SECOND
    assert s.email.access_token(EMAIL) == 'token:' + EMAIL


def test_digest_never_switches_or_broadcasts(mail, live):
    s, c = both(mail)
    business = live.extensions['business']
    business.save_task(str(uuid.uuid4()), dict(version=0, title='Test', kind='gst_payment', due=date(-1)))
    assert c.get('/api/business/reminders').json['gmail_accounts'] == [EMAIL, SECOND]
    body = dict(version=0,enabled=True,hour=0,lead_days=5,account=SECOND)
    assert c.put('/api/business/preferences',json={**body,'account':'unknown'}).status_code == 409
    assert c.put('/api/business/preferences',json=body).status_code == 200
    assert c.get('/api/business/digest-preview').json['recipient'] == SECOND
    s.email.call = Mock(return_value={'id':'digest'})
    business.send_due_digest()
    args = s.email.call.call_args.kwargs
    assert args['token'] == 'token:' + SECOND
    assert message_from_bytes(base64.urlsafe_b64decode(args['json']['raw']))['To'] == SECOND
    assert disconnect(c, SECOND).status_code == 200
    assert business.reminder_state()['account_changed']
    business.send_due_digest()
    assert s.email.call.call_count == 1


def test_direct_consent_read_examples_and_disconnect_are_per_address(mail, monkeypatch, live):
    s, c = both(mail)
    saved(c)
    direct = s.reply_voice.direct
    def voice(address):
        return c.get('/api/reply-voice',query_string={'channel':'email','account':address}).json
    def allow(address):
        state = voice(address)
        return c.post('/api/reply-voice/direct',json=dict(channel='email',account=address,
            key=state['direct']['key'],version=state['version'],enabled=True,confirmed=True))
    def read(self, method, path, token, **kwargs):
        address = token.split(':')[-1]
        return json.loads(json.dumps(emails(time.time())).replace(EMAIL, address))
    monkeypatch.setattr(GmailInbox,'call',read)
    ids = {}
    for account in (EMAIL, SECOND):
        deal, _ = s.store.ingest('email',account,'email-thread',RECIPIENT,'Brand','Campaign',
                                 'in',REQUEST,time.time()-120)
        s.store.execute("UPDATE messages SET analysis_status='ready',analysis=? WHERE deal_id=?",
                        (json.dumps({'is_campaign_request':True}),deal))
        s.store.execute("UPDATE deals SET stage='new' WHERE id=?", (deal,))
        ids[account] = deal
    first_state = voice(EMAIL)
    assert c.post('/api/reply-voice/direct',json=dict(channel='email',account=SECOND,
        key=first_state['direct']['key'],version=first_state['version'],enabled=True,confirmed=True)).status_code == 409
    assert allow(SECOND).json['direct']['account'] == SECOND
    displayed = c.get('/api/reply-voice',query_string={'channel':'email','deal':ids[SECOND]}).json
    assert displayed['direct']['account'] == SECOND and displayed['direct']['enabled']
    direct.poll('email')
    assert voice(SECOND)['count'] == 1
    assert voice(EMAIL)['count'] == 0 and voice(EMAIL)['direct']['offered']
    first = s.store.one('SELECT * FROM messages WHERE account=?', (EMAIL,))
    assert suggestion(c,ids[EMAIL],first)['reply_voice']['method'] == 'none'
    assert s.detail(ids[SECOND])['reply_voice']['direct']['enabled']
    assert allow(EMAIL).status_code == 200
    direct.poll('email')
    assert voice(EMAIL)['count'] == voice(SECOND)['count'] == 1
    assert disconnect(c, SECOND).status_code == 200
    assert voice(SECOND)['direct'] is None and voice(SECOND)['count'] == 0
    assert voice(EMAIL)['count'] == 1 and voice(EMAIL)['direct']['enabled']
    assert s.store.one('SELECT count(*) AS n FROM reply_direct_examples')['n'] == 1


def test_legacy_learning_preferences_are_migrated_once(mail):
    s, _ = mail
    with s.store.connect() as db:
        db.execute('DROP TABLE reply_direct_settings')
        db.execute("""CREATE TABLE reply_direct_settings(
            channel TEXT PRIMARY KEY,account_key TEXT NOT NULL,enabled INTEGER NOT NULL,since REAL NOT NULL,
            next_check REAL NOT NULL DEFAULT 0,cursor TEXT NOT NULL DEFAULT '',failed INTEGER NOT NULL DEFAULT 0)""")
        db.execute("INSERT INTO reply_direct_settings VALUES('email','abc',1,7,11,'next',0)")
    for _ in range(2):
        ReplyVoice(s.store,s.meta.cipher)
        assert tuple(s.store.one('SELECT * FROM reply_direct_settings').values()) == ('email','abc',1,7,11,'next',0)
