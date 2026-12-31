import base64
import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from email import message_from_bytes
from urllib.parse import parse_qs, urlparse

import pytest

from replylane.brands import BrandError
from replylane.brand_email import EmailError, body_text, SCOPES
from replylane.local_ai import LocalAIDeferred
from replylane.meta import MetaError


def incoming(app, text='Hello! We are Aster Studio. Can we collaborate on a paid campaign?', mid='dm1', stamp=None):
    account = app.extensions['store'].one('SELECT id FROM account WHERE singleton=1')['id']
    item = {'sender': {'id': 'brand-person', 'username': 'asterstudio'}, 'recipient': {'id': account},
            'message': {'mid': mid, 'text': text}, 'timestamp': (stamp or time.time()) * 1000}
    return {'object': 'instagram', 'entry': [{'id': account, 'messaging': [item]}]}


def ingest(app):
    service = app.extensions['brands']
    service.receive(incoming(app))
    return service, service.store.one('SELECT * FROM deals'), service.store.one('SELECT * FROM messages')


def draft(service, deal, message, text='Thanks for reaching out. Could you share the campaign brief?'):
    now = time.time()
    service.store.execute('INSERT INTO drafts(id,deal_id,message_id,body,source,created_at,updated_at) VALUES (?,?,?,?,?,?,?)',
                          ('draft1', deal['id'], message['id'], text, 'manual', now, now))
    return service.preview('draft1', 1)['review_token']


def live_client(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['authenticated'] = True
        sess['csrf'] = 'csrf'
    client.environ_base['HTTP_X_CSRF_TOKEN'] = 'csrf'
    return client


def test_ingest_is_separate_and_idempotent(live):
    s, d, m = ingest(live)
    s.receive(incoming(live))
    assert len(s.store.all('SELECT * FROM messages')) == 1
    assert not live.extensions['store'].all('SELECT * FROM events')
    assert d['channel'] == 'instagram'
    assert m['analysis_status'] == 'pending'


@pytest.mark.parametrize('alter', ['echo','self','postback','quick','wrong_account','wrong_recipient','future','bad_stamp','deleted'])
def test_non_enquiry_webhooks_ignored(live, alter):
    p = incoming(live)
    item = p['entry'][0]['messaging'][0]
    if alter == 'echo': item['message']['is_echo'] = True
    if alter == 'self': item['sender']['id'] = item['recipient']['id']
    if alter == 'postback': item['postback'] = {'payload':'replylane:follow:test'}
    if alter == 'quick': item['message']['quick_reply'] = {'payload':'replylane:follow:test'}
    if alter == 'wrong_account': p['entry'][0]['id'] = 'wrong'
    if alter == 'wrong_recipient': item['recipient']['id'] = 'wrong'
    if alter == 'future': item['timestamp'] = (time.time()+600)*1000
    if alter == 'bad_stamp': item['timestamp'] = float('nan')
    if alter == 'deleted': item['message']['is_deleted'] = True
    live.extensions['brands'].receive(p)
    assert not live.extensions['brands'].store.all('SELECT * FROM messages')


@pytest.mark.parametrize('text',['LINK','Links please!','Send me the details',"I’m following ✅"])
def test_standard_flow_keywords_do_not_become_brand_jobs(live,text):
    # LINKS please can be ordinary text and is filtered by the classifier; plain automation labels are excluded immediately.
    s=live.extensions['brands'];s.receive(incoming(live,text))
    if text != 'Links please!': assert not s.store.all('SELECT * FROM messages')


def test_webhook_signature_required_and_capture(live):
    client=live_client(live);p=incoming(live);raw=json.dumps(p).encode()
    assert client.post('/webhooks/instagram',data=raw,content_type='application/json').status_code==403
    signature='sha256='+hmac.new(live.extensions['settings'].meta_app_secret.encode(),raw,hashlib.sha256).hexdigest()
    assert client.post('/webhooks/instagram',data=raw,content_type='application/json',headers={'X-Hub-Signature-256':signature}).status_code==200
    assert live.extensions['brands'].store.one('SELECT COUNT(*) AS n FROM messages')['n']==1


def test_qwen_only_drafts_and_preserves_edits(live):
    s,d,m=ingest(live)
    class AI:
        def analyze(self,*args,**kwargs):
            return {'is_campaign_request':True,'brand':'Aster Studio','deliverables':'one Reel','draft_reply':'Could you share the brief?','requires_review':True}
    s.assistant_factory=AI
    assert s.analyze_one()
    assert s.store.one('SELECT * FROM drafts')['body']=='Could you share the brief?'
    assert not s.store.all('SELECT * FROM outbox')
    assert s.store.one('SELECT * FROM deals')['stage']=='new'
    s.store.execute("UPDATE drafts SET body='My edited response',version=2")
    s.store.execute("UPDATE messages SET analysis_status='pending'")
    s.analyze_one()
    assert s.store.one('SELECT * FROM drafts')['body']=='My edited response'


def test_resource_deferral_keeps_enquiry(live):
    s,d,m=ingest(live)
    class AI:
        def analyze(self,*args,**kwargs): raise LocalAIDeferred('low_disk','Local drafting is waiting for more disk space.')
    s.assistant_factory=AI;s.analyze_one()
    assert s.store.one('SELECT * FROM messages')['analysis_status']=='deferred'
    assert not s.store.all('SELECT * FROM drafts')
    assert not s.store.all('SELECT * FROM outbox')


def test_preview_never_sends(live):
    s,d,m=ingest(live);draft(s,d,m)
    assert not s.store.all('SELECT * FROM outbox')
    assert not live.extensions['meta'].sends


def test_double_click_only_sends_once(live):
    s,d,m=ingest(live);token=draft(s,d,m);calls=[]
    def send(*args): calls.append(args);return 'accepted-mid'
    s.meta.send_message=send
    with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(s.send,[token,token]))
    assert results[0]['id']==results[1]['id']
    assert len(calls)==1
    assert results[0]['status']=='accepted'
    assert s.automation.one('SELECT COUNT(*) AS n FROM attempts')['n']==1


@pytest.mark.parametrize('change',['draft','incoming','deal'])
def test_preview_invalidated_by_new_information(live,change):
    s,d,m=ingest(live);token=draft(s,d,m)
    if change=='draft': s.store.execute("UPDATE drafts SET body='Changed',version=2")
    if change=='incoming': s.receive(incoming(live,mid='dm2',stamp=time.time()+.1))
    if change=='deal': s.store.execute('UPDATE deals SET version=version+1')
    with pytest.raises(BrandError): s.send(token)
    assert not s.store.all('SELECT * FROM outbox')


def test_invalid_preview_and_no_confirmation_rejected(live):
    client=live_client(live)
    assert client.post('/api/brands/send',json={'review_token':'fake'}).status_code==400
    assert client.post('/api/brands/send',json={'review_token':'fake','confirmed':True}).status_code==409


@pytest.mark.parametrize('block',['window','cooldown','expired','different_account','quota'])
def test_send_rechecks_limits_at_action_time(live,block):
    s,d,m=ingest(live);token=draft(s,d,m)
    if block=='window':s.store.execute('UPDATE deals SET last_inbound=?',(time.time()-86401,))
    if block=='cooldown':s.automation.set_setting('meta_cooldown',{'until':time.time()+600})
    if block=='expired':s.automation.execute('UPDATE account SET expires_at=?',(time.time()-1,))
    if block=='different_account':s.automation.execute("UPDATE account SET id='different'")
    if block=='quota':s.config.hourly_limit=1;s.automation.execute('INSERT INTO attempts(event_id,account_id,attempted_at) VALUES (?,?,?)',('used',d['account'],time.time()))
    with pytest.raises(BrandError):s.send(token)
    assert not s.store.all('SELECT * FROM outbox')


def test_unknown_send_blocks_even_an_edited_draft(live):
    s,d,m=ingest(live);token=draft(s,d,m);calls=[]
    def fail(*args):calls.append(1);raise MetaError('Unconfirmed','unknown')
    s.meta.send_message=fail
    assert s.send(token)['status']=='unknown'
    assert s.send(token)['status']=='unknown'
    assert len(calls)==1
    s.store.execute("UPDATE drafts SET body='Another reply',version=2")
    with pytest.raises(BrandError):s.preview('draft1',2)


def test_manual_notes_can_never_send(client,sandbox):
    response=client.post('/api/brands/manual',json={'body':'Hello. Brand campaign collaboration?','name':'Example','subject':'Sample'})
    assert response.status_code==201
    d=client.get('/api/brands/'+response.json['id']).json
    r=client.post('/api/brands/'+d['deal']['id']+'/draft',json={'message_id':d['messages'][0]['id'],'body':'Thanks!','version':0})
    assert r.status_code==200
    assert client.post('/api/brands/drafts/'+r.json['id']+'/preview',json={'version':1}).status_code==409


def test_brand_auth_csrf(live):
    c=live.test_client()
    assert c.get('/api/brands').status_code==401
    c=live_client(live)
    assert c.post('/api/brands/manual',json={'body':'Hello'},headers={'X-CSRF-Token':''}).status_code==403
    assert c.post('/api/brands/manual',json={'body':'Hello'},headers={'Origin':'https://evil.test'}).status_code==403


def test_settings_encrypted_and_never_returned(live):
    c=live_client(live);s=live.extensions['brands'];secret='GOCSPX-example-secret-value'
    assert c.post('/api/brands/gmail/configure',json={'client_id':'123456789-example.apps.googleusercontent.com','client_secret':secret}).status_code==200
    assert secret not in s.store.get('gmail_client')
    assert secret not in c.get('/api/brands').get_data(as_text=True)
    auth=c.post('/api/brands/gmail/connect').json['url'];q=parse_qs(urlparse(auth).query)
    assert q['code_challenge_method']==['S256']
    assert q['redirect_uri'][0].endswith('/auth/brands/gmail/callback')
    assert set(q['scope'][0].split())==set(SCOPES)
    assert c.get('/auth/brands/gmail/callback?state=wrong&code=bad').status_code==400


def test_gmail_wrong_mailbox_not_connected(live):
    s=live.extensions['brands'];s.store.put('gmail_expected_account','wife@example.com')
    s.email.token_request=lambda extra:dict(access_token='access',refresh_token='refresh',scope=' '.join(SCOPES))
    s.email.call=lambda *args,**kw:{'emailAddress':'wrong@example.com'}
    with pytest.raises(EmailError):s.email.exchange('code','verifier')
    assert not s.store.get('gmail_tokens')


def test_mime_html_safe_and_plain_preferred():
    encode=lambda s:base64.urlsafe_b64encode(s.encode()).decode()
    payload={'mimeType':'multipart/alternative','parts':[{'mimeType':'text/plain','body':{'data':encode('Real enquiry')}},{'mimeType':'text/html','body':{'data':encode('<script>danger</script><p>HTML enquiry</p>')}}]}
    assert body_text(payload)=='Real enquiry'
    assert body_text(payload['parts'][1])=='HTML enquiry'


def test_gmail_threaded_reply_uses_original_sender(live):
    s=live.extensions['brands'];account='wife@example.com';s.store.put('gmail_email',account)
    deal={'account':account,'contact':'brand@example.com','subject':'A campaign','thread':'thread-one'}
    original={'metadata':json.dumps({'message_id':'<original@example.com>','references':'<previous@example.com>'})}
    calls=[]
    def call(*args,**kw):calls.append(kw['json']);return {'id':'accepted'}
    s.email.call=call
    assert s.email.send(deal,original,'Please share the campaign brief.')=='accepted'
    mail=message_from_bytes(base64.urlsafe_b64decode(calls[0]['raw']))
    assert mail['To']=='brand@example.com'
    assert mail['In-Reply-To']=='<original@example.com>'
    assert calls[0]['threadId']=='thread-one'
    assert mail['Subject']=='Re: A campaign'


def test_gmail_poll_is_deduplicated(live):
    s=live.extensions['brands'];s.store.put('gmail_tokens','saved');s.store.put('gmail_email','wife@example.com')
    payload={'mimeType':'text/plain','headers':[{'name':'From','value':'Aster <brand@example.com>'},{'name':'Subject','value':'Campaign'}],'body':{'data':base64.urlsafe_b64encode(b'Can we collaborate on a campaign?').decode()}}
    def call(method,path,**kw):return {'messages':[{'id':'abcdef'}]} if path=='messages' else {'threadId':'thread-one','internalDate':str(int(time.time()*1000)),'payload':payload}
    s.email.call=call;s.email.poll();s.store.put('gmail_next_sync',0);s.email.poll()
    assert s.store.one('SELECT COUNT(*) AS n FROM messages')['n']==1
    assert s.store.one('SELECT * FROM deals')['contact']=='brand@example.com'


def test_late_webhook_cannot_extend_reply_window(live):
    s,d,m=ingest(live);original=d['last_inbound']
    s.receive(incoming(live,mid='old',stamp=time.time()-86400))
    assert s.store.one('SELECT * FROM deals')['last_inbound']==original


def test_versioned_deal_update(client,sandbox):
    r=client.post('/api/brands/manual',json={'body':'Campaign invitation'})
    d=client.get('/api/brands/'+r.json['id']).json['deal']
    d.update(stage='negotiating',payment='not_agreed',currency='INR',value='25000',deadline='2026-12-10')
    assert client.patch('/api/brands/'+d['id'],json=d).status_code==200
    assert client.patch('/api/brands/'+d['id'],json=d).status_code==409


def test_confirmed_not_sent_requires_another_preview(live):
    s,d,m=ingest(live);token=draft(s,d,m)
    def fail(*args):raise MetaError('Unconfirmed','unknown')
    s.meta.send_message=fail
    result=s.send(token);c=live_client(live)
    assert c.post('/api/brands/outbox/'+result['id']+'/resolve',json={'outcome':'not_sent'}).status_code==400
    assert c.post('/api/brands/outbox/'+result['id']+'/resolve',json={'confirmed':True,'outcome':'not_sent'}).status_code==200
    assert s.store.one('SELECT * FROM drafts')['version']==2
    assert s.send(token)['status']=='reviewed_not_sent'
    assert s.preview('draft1',2)['review_token'] != token


def test_human_deal_edits_survive_later_qwen_analysis(live):
    s,d,m=ingest(live)
    s.store.execute("UPDATE deals SET user_edited=1,brand='Chosen brand',stage='declined'")
    class AI:
        def analyze(self,*args,**kwargs):return {'is_campaign_request':True,'brand':'Model brand','draft_reply':'Could you share the brief?'}
    s.assistant_factory=AI;s.analyze_one()
    row=s.store.one('SELECT * FROM deals')
    assert row['brand']=='Chosen brand' and row['stage']=='declined'


def test_reply_recipient_tracks_latest_email_sender(live):
    s=live.extensions['brands'];now=time.time()
    args=('email','wife@example.com','thread1')
    s.store.ingest(*args,'first@example.com','First','Campaign','one','First message',now)
    s.store.ingest(*args,'second@example.com','Second','Campaign','two','Latest message',now+1)
    s.store.ingest(*args,'older@example.com','Older','Campaign','old','Old message',now-10)
    assert s.store.one('SELECT * FROM deals')['contact']=='second@example.com'
