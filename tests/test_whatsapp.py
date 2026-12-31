import hashlib
import hmac
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
import requests

from replylane.brands import BrandError
from replylane.local_ai import validate_request
from replylane.media_kit import blank_kit
from replylane.whatsapp import WhatsAppError, parse_message


SECRET = '0123456789abcdef0123456789abcdef'
TOKEN = 'only-test-whatsapp-access-token'


def client_for(app):
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(authenticated=True, csrf='csrf')
    client.environ_base['HTTP_X_CSRF_TOKEN'] = 'csrf'
    return client


def prepared(app):
    inbox = app.extensions['brands'].whatsapp
    inbox.save(dict(version=1, app_id='123', waba_id='456', phone_id='789',
        app_secret=SECRET, access_token=TOKEN, verify_token='test-verify-token',
        display_phone='+1 555 010 0200', name='Demo Creator', subscribed=False))
    return inbox


def payload(body='Please share your rates for one Instagram Reel.', mid='wamid.1', stamp=None):
    return {'object':'whatsapp_business_account','entry':[{'id':'456','changes':[{'field':'messages','value':{
        'messaging_product':'whatsapp','metadata':{'phone_number_id':'789'},
        'contacts':[{'wa_id':'15550100201','user_id':'US.123456789','profile':{'name':'Demo Brand'}}],
        'messages':[{'id':mid,'from':'15550100201','from_user_id':'US.123456789','timestamp':str(int(stamp or time.time())),
                     'type':'text','text':{'body':body}}]}}]}]}


def message(p):
    return p['entry'][0]['changes'][0]['value']['messages'][0]


def deliver(app, p):
    raw = json.dumps(p).encode()
    return app.test_client().post('/webhooks/whatsapp', data=raw, content_type='application/json',
        headers={'X-Hub-Signature-256':'sha256='+hmac.new(SECRET.encode(),raw,hashlib.sha256).hexdigest()})


def setup_data(**overrides):
    return dict(dict(version=0,app_id='123',waba_id='456',phone_id='789',app_secret=SECRET,access_token=TOKEN), **overrides)


def mock_graph(monkeypatch, inbox, **overrides):
    calls=[]
    def graph(method,path,token,params=None):
        calls.append((method,path))
        responses={
            'debug_token':{'data':{'is_valid':True,'app_id':'123','scopes':['whatsapp_business_messaging','whatsapp_business_management']}},
            '456/phone_numbers':{'data':[{'id':'789','display_phone_number':'+1 555 010 0200','verified_name':'Demo Creator'}]},
            '789':{'id':'789','status':'CONNECTED'}, '456/subscribed_apps':{'success':True}}
        responses.update(overrides)
        return deepcopy(responses[path])
    monkeypatch.setattr(inbox,'graph',graph)
    return calls


def test_authenticated_setup_stores_encrypted_secrets_and_checks_version(live,monkeypatch):
    inbox=live.extensions['brands'].whatsapp;client=client_for(live)
    calls=mock_graph(monkeypatch,inbox)
    assert live.test_client().get('/api/brands/whatsapp').status_code==401
    r=client.post('/api/brands/whatsapp/configure',json=setup_data())
    assert r.status_code==200 and r.json['state']=='needs_webhook'
    assert r.json['app_id']=='123' and r.json['version']==1
    assert not any(secret in r.get_data(as_text=True) for secret in (SECRET,TOKEN))
    assert not any(secret in inbox.store.get('whatsapp_connection') for secret in (SECRET,TOKEN))
    assert calls==[('GET','debug_token'),('GET','456/phone_numbers'),('GET','789')]
    assert client.post('/api/brands/whatsapp/configure',json=setup_data()).status_code==409
    assert client.post('/api/brands/whatsapp/configure',json=setup_data(version=True)).status_code==409
    assert 'no-store' in r.headers['Cache-Control']
    assert inbox.read()['access_token']==TOKEN
    with client.session_transaction() as session: session['csrf']='different'
    assert client.post('/api/brands/whatsapp/disconnect',json={'version':1}).status_code==403


@pytest.mark.parametrize('change',[
    {'debug_token':{'data':{'is_valid':False}}},
    {'debug_token':{'data':{'is_valid':True,'app_id':'different'}}},
    {'debug_token':{'data':{'is_valid':True,'app_id':'123','scopes':['whatsapp_business_management']}}},
    {'456/phone_numbers':{'data':[{'id':'999'}]}},
    {'789':{'status':'PENDING'}}])
def test_invalid_provider_identity_does_not_save(live,monkeypatch,change):
    inbox=live.extensions['brands'].whatsapp
    mock_graph(monkeypatch,inbox,**change)
    with pytest.raises(WhatsAppError): inbox.configure(setup_data())
    assert inbox.read()=={'version':0}


@pytest.mark.parametrize('key,value',[('app_id','123/../me'),('phone_id',789),('waba_id','x'),('access_token','bad\ntoken'),('app_secret','bad')])
def test_invalid_setup_never_calls_provider(live,monkeypatch,key,value):
    inbox=live.extensions['brands'].whatsapp
    calls=mock_graph(monkeypatch,inbox)
    with pytest.raises(WhatsAppError): inbox.configure(setup_data(**{key:value}))
    assert calls==[]


def test_verification_subscription_and_disconnect(live,monkeypatch):
    inbox=prepared(live);client=client_for(live);calls=mock_graph(monkeypatch,inbox)
    assert client.post('/api/brands/whatsapp/subscribe',json={'version':1}).status_code==409
    path='/webhooks/whatsapp?hub.mode=subscribe&hub.challenge=12345&hub.verify_token='
    assert live.test_client().get(path+'wrong').status_code==403
    r=live.test_client().get(path+'test-verify-token')
    assert r.status_code==200 and r.data==b'12345'
    assert inbox.status()['state']=='needs_subscription'
    r=client.post('/api/brands/whatsapp/subscribe',json={'version':1})
    assert r.status_code==200 and r.json['state']=='waiting_for_message'
    assert calls==[('POST','456/subscribed_apps')]
    assert deliver(live,payload()).status_code==200
    assert inbox.status()['state']=='receiving'
    assert client.post('/api/brands/whatsapp/disconnect',json={'version':1}).status_code==409
    assert client.post('/api/brands/whatsapp/disconnect',json={'version':2}).status_code==200
    assert inbox.read()=={'version':3,'disconnected':True}
    assert deliver(live,payload(mid='wamid.2')).status_code==200
    assert len(inbox.store.all('SELECT * FROM messages'))==1
    assert not any(method=='DELETE' for method,path in calls)


def test_changed_public_url_requires_callback_verification_again(live):
    inbox=prepared(live);c=inbox.read();c.update(verified_url=inbox.callback,subscribed=True,last_received=time.time());inbox.save(c)
    assert inbox.status()['connected']
    inbox.config.base_url='https://changed.example'
    assert not inbox.status()['connected'] and inbox.status()['state']=='needs_webhook'


def test_signature_exact_body_and_json_validation(live):
    prepared(live);client=live.test_client()
    assert client.post('/webhooks/whatsapp',json=payload()).status_code==403
    raw=json.dumps(payload()).encode();signature='sha256='+hmac.new(SECRET.encode(),raw,hashlib.sha256).hexdigest()
    assert client.post('/webhooks/whatsapp',data=raw+b' ',headers={'X-Hub-Signature-256':signature}).status_code==403
    assert deliver(live,[]).status_code==400
    raw=b'not json';signature='sha256='+hmac.new(SECRET.encode(),raw,hashlib.sha256).hexdigest()
    assert client.post('/webhooks/whatsapp',data=raw,headers={'X-Hub-Signature-256':signature}).status_code==400
    assert not live.extensions['brands'].store.all('SELECT * FROM deals')


def test_batch_deduplication_threading_and_out_of_order(live):
    inbox=prepared(live);p=payload();older=message(payload(mid='wamid.older',stamp=time.time()-86400))
    p['entry'][0]['changes'][0]['value']['messages'].append(older)
    assert deliver(live,p).status_code==200
    assert deliver(live,p).status_code==200
    deals=inbox.store.all('SELECT * FROM deals');messages=inbox.store.all('SELECT * FROM messages')
    assert len(deals)==1 and len(messages)==2
    assert deals[0]['channel']=='whatsapp' and deals[0]['thread']=='US.123456789'
    assert deals[0]['stage']=='new' and deals[0]['last_inbound']>time.time()-5
    assert not live.extensions['store'].all('SELECT * FROM events')
    assert not inbox.store.all('SELECT * FROM outbox')


def test_username_without_phone_is_captured(live):
    inbox=prepared(live);p=payload();message(p).pop('from')
    contact=p['entry'][0]['changes'][0]['value']['contacts'][0];contact.pop('wa_id')
    assert deliver(live,p).status_code==200
    assert inbox.store.one('SELECT * FROM deals')['contact']=='US.123456789'
    assert deliver(live,payload(mid='wamid.2')).status_code==200
    assert len(inbox.store.all('SELECT * FROM deals'))==1


@pytest.mark.parametrize('case',['wrong_object','wrong_account','wrong_number','echo_field','status','reaction','system','echo','future','ancient','bad_time','bad_sender','bad_type','malformed_entry','malformed_changes','malformed_messages','empty_text'])
def test_unrelated_or_malformed_events_ignored(live,case):
    inbox=prepared(live);p=payload();v=p['entry'][0]['changes'][0]['value'];m=message(p)
    if case=='wrong_object':p['object']='instagram'
    if case=='wrong_account':p['entry'][0]['id']='999'
    if case=='wrong_number':v['metadata']['phone_number_id']='999'
    if case=='echo_field':p['entry'][0]['changes'][0]['field']='smb_message_echoes'
    if case=='status':v.pop('messages');v['statuses']=[{'id':'sent','status':'delivered'}]
    if case in ('reaction','system'):m['type']=case
    if case=='echo':m['is_echo']=True
    if case=='future':m['timestamp']=str(time.time()+600)
    if case=='ancient':m['timestamp']=str(int(time.time()-31*86400))
    if case=='bad_time':m['timestamp']={}
    if case=='bad_sender':m['from_user_id']=[];m['from']=[]
    if case=='bad_type':m['type']=['text']
    if case=='malformed_entry':p['entry']=[None,0,'bad']
    if case=='malformed_changes':p['entry'][0]['changes']=[None,0,[]]
    if case=='malformed_messages':v['messages']=[None,0,[]]
    if case=='empty_text':m['text']['body']=' '
    assert deliver(live,p).status_code==200
    assert not inbox.store.all('SELECT * FROM messages')


@pytest.mark.parametrize('kind',['image','audio','video','document','sticker','location','contacts','order','unknown'])
def test_attachments_recorded_for_manual_review_without_fetch(live,kind):
    inbox=prepared(live);p=payload();m=message(p);m['type']=kind;m[kind]={'id':'media-id','caption':'Please share your rates for one Reel.','filename':'brief.pdf','url':'https://never-fetch.example'}
    assert deliver(live,p).status_code==200
    incoming=inbox.store.one('SELECT * FROM messages')
    assert incoming['analysis_status']=='manual'
    assert 'cannot read' in incoming['analysis_error']
    assert 'never-fetch' not in incoming['metadata']
    # Clear text in the caption is enough for detection, never for bypassing review.
    assert inbox.store.one('SELECT * FROM deals')['stage']=='new'
    assert not inbox.store.all('SELECT * FROM drafts')
    assert not inbox.service.analyze_one()


def test_commit_failure_is_retried_without_duplicate(live,monkeypatch):
    inbox=prepared(live);original=inbox.store.ingest
    def fail(*args,**kwargs):raise sqlite3.OperationalError('test unavailable')
    monkeypatch.setattr(inbox.store,'ingest',fail)
    with pytest.raises(sqlite3.OperationalError):deliver(live,payload())
    monkeypatch.setattr(inbox.store,'ingest',original)
    assert deliver(live,payload()).status_code==200
    assert deliver(live,payload()).status_code==200
    assert len(inbox.store.all('SELECT * FROM messages'))==1


def test_concurrent_redelivery_is_idempotent(live):
    inbox=prepared(live)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(r.status_code==200 for r in pool.map(lambda _:deliver(live,payload()),range(4)))
    assert len(inbox.store.all('SELECT * FROM messages'))==1


def test_redelivery_recovers_receipt_status_after_post_commit_failure(live,monkeypatch):
    inbox=prepared(live);save=inbox.save
    def fail(*args):raise sqlite3.OperationalError('test status write failure')
    monkeypatch.setattr(inbox,'save',fail)
    with pytest.raises(sqlite3.OperationalError):deliver(live,payload())
    monkeypatch.setattr(inbox,'save',save)
    assert deliver(live,payload()).status_code==200
    assert inbox.status()['last_received']
    assert len(inbox.store.all('SELECT * FROM messages'))==1


def test_legacy_phone_sender_and_own_number_echo(live):
    inbox=prepared(live);p=payload();message(p).pop('from_user_id')
    assert deliver(live,p).status_code==200
    assert inbox.store.one('SELECT * FROM deals')['contact']=='15550100201'
    p=payload(mid='self');message(p)['from']='15550100200'
    assert deliver(live,p).status_code==200
    assert len(inbox.store.all('SELECT * FROM messages'))==1


def test_campaign_gate_and_media_kit_work_for_whatsapp(live):
    inbox=prepared(live);client=client_for(live);s=inbox.service
    kit=blank_kit();kit.update(version=0,name='Demo Creator',rates=[{'format':'instagram_reel','quantity':1,'amount':'25000','notes':''}])
    assert client.put('/api/media-kit',json=kit).status_code==200
    class AI:
        def analyze(self,message,**kwargs):
            assert kwargs['channel']=='whatsapp'
            return {'is_campaign_request':True,'draft_reply':'Unreliable model pricing','requires_review':True}
    s.assistant_factory=AI
    deliver(live,payload());assert s.analyze_one()
    assert s.store.one('SELECT * FROM deals')['stage']=='new'
    draft=s.store.one('SELECT * FROM drafts')
    assert '25,000' in draft['body'] and draft['media_kit_version']==1
    deliver(live,payload('Cyber Monday! Everything 40% off.',mid='spam'))
    assert s.analyze_one()
    m=s.store.one("SELECT * FROM messages WHERE external_id='spam'")
    assert m['analysis_status']=='manual'
    assert len(s.store.all('SELECT * FROM drafts'))==1
    assert validate_request('An enquiry','Creator','whatsapp')['channel']=='whatsapp'


def test_incoming_only_cannot_send_through_gmail_or_instagram(live,monkeypatch):
    inbox=prepared(live);s=inbox.service;deliver(live,payload())
    d=s.store.one('SELECT * FROM deals');m=s.store.one('SELECT * FROM messages');now=time.time()
    s.store.execute('INSERT INTO drafts(id,deal_id,message_id,body,source,created_at,updated_at) VALUES (?,?,?,?,?,?,?)',('draft',d['id'],m['id'],'A draft','manual',now,now))
    def never(*args,**kwargs):pytest.fail('WhatsApp must never use another channel to send')
    monkeypatch.setattr(s.email,'send',never);monkeypatch.setattr(s.meta,'send_message',never)
    with pytest.raises(BrandError,match='WhatsApp captures incoming'):s.preview('draft',1)
    token=s.signer.dumps(s.snapshot(s.store.one('SELECT * FROM drafts'),d,m))
    with pytest.raises(BrandError,match='WhatsApp captures incoming'):s.send(token)
    assert not s.store.all('SELECT * FROM outbox')


def test_removed_whatsapp_conversation_stays_removed(live):
    inbox=prepared(live);client=client_for(live);deliver(live,payload())
    d=inbox.store.one('SELECT * FROM deals')
    assert client.post('/api/brands/'+d['id']+'/dismiss',json={'version':d['version']}).status_code==200
    deliver(live,payload(mid='new-message'))
    assert inbox.store.one('SELECT * FROM deals')['dismissed_at']
    assert not inbox.service.analyze_one()
    assert client.get('/api/brands').json['deals']==[]
    assert len(client.get('/api/brands?view=removed').json['deals'])==1


def test_provider_errors_redacted_and_redirects_disabled(live,monkeypatch):
    inbox=prepared(live);calls=[]
    class Response:
        status_code=400
        def json(self):return {'error':{'code':100,'message':TOKEN+SECRET}}
    def request(*args,**kwargs):calls.append(kwargs);return Response()
    monkeypatch.setattr(inbox.http,'request',request)
    with pytest.raises(WhatsAppError) as exc:inbox.graph('GET','789',TOKEN)
    assert TOKEN not in str(exc.value) and SECRET not in str(exc.value)
    assert calls[0]['allow_redirects'] is False
    assert calls[0]['headers']['Authorization']=='Bearer '+TOKEN
    def timeout(*args,**kwargs):raise requests.Timeout(TOKEN)
    monkeypatch.setattr(inbox.http,'request',timeout)
    with pytest.raises(WhatsAppError) as exc:inbox.graph('GET','789',TOKEN)
    assert TOKEN not in str(exc.value)


def test_sandbox_cannot_contact_meta(sandbox,client,monkeypatch):
    inbox=sandbox.extensions['brands'].whatsapp
    calls=mock_graph(monkeypatch,inbox)
    assert client.post('/api/brands/whatsapp/configure',json=setup_data()).status_code==409
    assert client.post('/api/brands/whatsapp/subscribe',json={'version':0}).status_code==409
    assert calls==[]
