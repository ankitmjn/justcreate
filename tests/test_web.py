import hashlib
import hmac
import json
import time
from unittest.mock import Mock

from conftest import add_rule, ingest


def payload():
    return {'object':'instagram','entry':[{'id':'live-account','time':int(time.time()),'changes':[{
        'field':'comments','value':{'id':'comment-1','from':{'id':'person-1','username':'follower'},
        'media':{'id':'sample-edit'},'text':'LINK please'},
    }]}]}


def test_rule_and_simulation_flow(client, sandbox):
    response = client.post('/api/rules',json={'media_id':'sample-edit','keywords':['LINK'],'message':'Here you go','link':'https://example.com'})
    assert response.status_code == 200
    result = client.post('/api/simulate',json={'media_id':'sample-edit','comment':'link!','username':'reader'})
    assert result.status_code == 200 and result.json['status'] == 'queued'
    sandbox.extensions['engine'].process_one()
    state = client.get('/api/state').json
    assert state['counts']['accepted'] == 1
    assert state['events'][0]['message'] == 'Here you go\n\nhttps://example.com'


def test_state_does_not_expose_credentials(live):
    client = live.test_client()
    with client.session_transaction() as session:
        session['authenticated'] = True
    response = client.get('/api/state', base_url='https://localhost')
    assert response.status_code == 200
    for secret in ('test-access-token','test-meta-secret','test-secret-value-that-is-long-enough','test-verify-value'):
        assert secret not in response.text
    assert 'token' not in response.json['account']


def test_live_api_requires_authentication(live):
    client = live.test_client()
    assert client.get('/api/state',base_url='https://localhost').status_code == 401


def test_csrf_and_origin_protection(client, sandbox):
    data = {'media_id':'sample-edit','keywords':['link'],'message':'Hi'}
    assert sandbox.test_client().post('/api/rules',json=data).status_code == 403
    assert client.post('/api/rules',json=data,headers={'Origin':'https://other.example'}).status_code == 403
    assert client.get('/api/state',headers={'Host':'attacker.example'}).status_code == 400


def test_remote_sandbox_is_not_implicitly_authenticated(sandbox):
    client = sandbox.test_client()
    assert client.get('/api/state', environ_overrides={'REMOTE_ADDR':'192.0.2.1'}).status_code == 401


def test_signed_webhook_is_committed_and_idempotent(live):
    client = live.test_client()
    data = json.dumps(payload()).encode()
    signature = 'sha256=' + hmac.new(live.extensions['settings'].meta_app_secret.encode(),data,hashlib.sha256).hexdigest()
    for _ in range(2):
        response = client.post('/webhooks/instagram',data=data,content_type='application/json',headers={'X-Hub-Signature-256':signature},base_url='https://localhost')
        assert response.status_code == 200
    assert len(live.extensions['store'].all('SELECT * FROM events')) == 1


def test_forged_webhook_is_rejected(live):
    client = live.test_client()
    response = client.post('/webhooks/instagram',json=payload(),headers={'X-Hub-Signature-256':'sha256=forged'},base_url='https://localhost')
    assert response.status_code == 403
    assert not live.extensions['store'].all('SELECT * FROM events')


def test_webhook_verification(live):
    client = live.test_client()
    assert client.get('/webhooks/instagram?hub.mode=subscribe&hub.verify_token=test-verify-value&hub.challenge=12345',base_url='https://localhost').text == '12345'
    assert client.get('/webhooks/instagram?hub.mode=subscribe&hub.verify_token=wrong',base_url='https://localhost').status_code == 403


def test_sandbox_cannot_receive_live_webhooks(client):
    assert client.post('/webhooks/instagram',json=payload()).status_code == 503


def test_live_cannot_simulate_messages(live):
    client = live.test_client()
    with client.session_transaction() as session:
        session.update(authenticated=True,csrf='test-csrf')
    response = client.post('/api/simulate',json={},headers={'X-CSRF-Token':'test-csrf'},base_url='https://localhost')
    assert response.status_code == 403


def test_invalid_oauth_state_does_not_exchange_code(live):
    client = live.test_client()
    response = client.get('/auth/meta/callback?code=something&state=wrong',base_url='https://localhost')
    assert response.status_code == 302
    assert response.location == '/?connection=invalid'


def test_unknown_result_cannot_be_manually_retried(sandbox, client):
    add_rule(sandbox)
    event = ingest(sandbox)
    sandbox.extensions['store'].execute("UPDATE events SET status='unknown'")
    assert client.post('/api/events/' + event['id'] + '/retry',json={}).status_code == 400
    assert client.post('/api/events/' + event['id'] + '/resolve',json={}).status_code == 200
    assert ingest(sandbox,comment_id='new-comment')['status'] == 'skipped'


def test_retry_limit_and_failed_retry(sandbox, client):
    add_rule(sandbox)
    event = ingest(sandbox)
    sandbox.extensions['store'].execute("UPDATE events SET status='failed'")
    assert client.post('/api/events/' + event['id'] + '/retry',json={}).status_code == 200
    sandbox.extensions['engine'].process_one()
    assert sandbox.extensions['store'].one('SELECT status FROM events')['status'] == 'accepted'


def test_rule_requires_a_post_owned_by_connected_account(client):
    assert client.post('/api/rules',json={'media_id':'not-my-post','keywords':['link'],'message':'Hi'}).status_code == 400


def test_login_throttling(live):
    client = live.test_client()
    csrf = client.get('/api/session',base_url='https://localhost').json['csrf']
    for _ in range(5):
        assert client.post('/api/login',json={'password':'wrong'},headers={'X-CSRF-Token':csrf},base_url='https://localhost').status_code == 401
    assert client.post('/api/login',json={'password':'wrong'},headers={'X-CSRF-Token':csrf},base_url='https://localhost').status_code == 429


def test_api_security_headers(client):
    response = client.get('/api/state')
    assert response.headers['Cache-Control'] == 'no-store'
    assert response.headers['X-Frame-Options'] == 'DENY'
    assert "script-src 'self'" in response.headers['Content-Security-Policy']


def test_oauth_round_trip_persists_encrypted_connection(live):
    client = live.test_client()
    with client.session_transaction() as session:
        session.update(authenticated=True,csrf='test-csrf')
    begin = client.post('/api/connection/start',json={},headers={'X-CSRF-Token':'test-csrf'},base_url='https://localhost')
    assert begin.status_code == 200 and begin.json['url'].startswith('https://www.facebook.com/dialog/oauth?')
    with client.session_transaction() as session:
        state = session['oauth_state']
    meta = live.extensions['meta']
    meta.exchange_code = Mock(return_value={'access_token':'brand-new-token','expires_in':3600})
    meta.discover_account = Mock(return_value={'id':'live-account','username':'creator','business_id':'business'})
    meta.subscribe = Mock()
    meta.media = Mock(return_value=[])
    result = client.get('/auth/meta/callback?code=one-time-code&state=' + state,base_url='https://localhost')
    assert result.location == '/?connection=success'
    row = live.extensions['store'].one('SELECT * FROM account')
    assert row['token'] != 'brand-new-token'
    assert meta.decrypt(row['token']) == 'brand-new-token'
    assert row['expires_at'] > time.time() + 3500
    meta.subscribe.assert_called_once_with('live-account','brand-new-token')
    repeated = client.get('/auth/meta/callback?code=one-time-code&state=' + state,base_url='https://localhost')
    assert repeated.location == '/?connection=invalid'
    assert meta.exchange_code.call_count == 1


def test_disconnect_deletes_private_data(live):
    ingest(live)
    client = live.test_client()
    with client.session_transaction() as session:
        session.update(authenticated=True,csrf='test-csrf')
    live.extensions['meta'].unsubscribe = Mock()
    response = client.post('/api/connection/disconnect',json={'confirm':'disconnect'},headers={'X-CSRF-Token':'test-csrf'},base_url='https://localhost')
    assert response.status_code == 200
    for table in ('account','rules','events','media','attempts'):
        assert not live.extensions['store'].all('SELECT * FROM ' + table)


def test_information_pages_are_available_without_login(live):
    client = live.test_client()
    assert client.get('/privacy',base_url='https://localhost').status_code == 200
    assert client.get('/data-deletion',base_url='https://localhost').status_code == 200
