import hashlib
import hmac
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

import pytest
from werkzeug.test import Client
from werkzeug.wrappers import Response

from replylane.beta import COOKIE, create_beta_app
from replylane.beta_accounts import Accounts, digest
from replylane.config import Settings
from replylane.meta import MetaClient, MetaError
from test_invoices import create, draft_data, profile_data, signature
from test_media_kit import sample_kit
from test_brands import incoming

PASSWORD = 'a private creator test password'


class Browser(Client):
    def __init__(self, app):
        super().__init__(app, Response)
        self.csrf = ''

    def open(self, *args, **kwargs):
        kwargs.setdefault('base_url', 'https://localhost')
        kwargs.setdefault('headers', {}).setdefault('X-CSRF-Token', self.csrf)
        return super().open(*args, **kwargs)

    def form_session(self):
        self.csrf = self.get('/api/beta/session').json['csrf']

    def workspace_session(self):
        self.csrf = self.get('/api/session').json['csrf']


class BetaMeta(MetaClient):
    def __init__(self, config):
        super().__init__(config)
        self.account_id = 'ig-' + getattr(config, 'workspace_id', 'owner')
        self.subscriptions = []

    def exchange_code(self, code):
        return {'access_token': 'test-token', 'expires_in': 3600}

    def discover_account(self, token):
        return {'id': self.account_id, 'username': 'test-creator'}

    def subscribe(self, account_id, token):
        self.subscriptions.append(account_id)

    def media(self, account_id, token, *, required_ids=()):
        return []

    def health(self, account_id, token):
        return ['comments', 'messages', 'messaging_postbacks']

    def follow_app_ready(self):
        return True


@pytest.fixture
def beta(tmp_path):
    config = Settings(mode='live', data_dir=tmp_path, secret='test-root-secret-with-at-least-32-characters',
                      admin_password='test-owner-password', base_url='https://localhost',
                      meta_app_id='123', meta_app_secret='meta-test-secret', meta_config_id='456', meta_verify_token='verify-test')
    app = create_beta_app(config, start_worker=False, meta_factory=BetaMeta)
    yield app
    app.stop()


def join(beta, email='alice@example.com', name='Alice'):
    token = beta.accounts.invite(email, name)
    client = Browser(beta)
    client.form_session()
    response = client.post('/api/beta/accept', json=dict(token=token, email=email, name=name, password=PASSWORD, agreement=True))
    assert response.status_code == 200, response.json
    client.workspace_session()
    user = next(user for user in beta.accounts.users() if user['email'] == email)
    return client, user, beta.apps[user['id']]


def operator(beta):
    client = Browser(beta)
    client.workspace_session()
    assert client.post('/api/login', json={'password':beta.config.admin_password}).status_code == 200
    client.workspace_session()
    return client


def test_push_devices_follow_explicit_workspace_opt_in(beta):
    from test_push import subscription, accepted
    from unittest.mock import patch
    alice, _, app_a = join(beta)
    bob, _, app_b = join(beta, 'bob@example.com', 'Bob')
    sub = subscription()
    body = dict(action='subscribe', subscription=sub, brand_enquiries=True, payment_reminders=True)
    assert alice.post('/api/push/device', json=body).json['enabled']
    a, b = app_a.extensions['push'], app_b.extensions['push']
    assert a.hub is b.hub
    assert a.hub.public_key == b.hub.public_key
    assert len(a.hub.devices(a.owner)) == 1
    # The same physical browser switching accounts revokes the old account,
    # but does not opt the new one in until the creator asks for notifications.
    assert not bob.post('/api/push/device', json={**body, 'action': 'inspect'}).json['enabled']
    assert not a.hub.devices(a.owner)
    assert not b.hub.devices(b.owner)
    assert bob.post('/api/push/device', json=body).json['enabled']
    app_a.extensions['brands'].store.ingest('instagram', 'alice', 'thread', 'brand', 'Brand', '',
            'message', 'Can we collaborate on a paid campaign?', time.time())
    with patch('replylane.push.webpush', return_value=accepted()) as send:
        a.scan()
        send.assert_not_called()
    assert bob.post('/api/logout', json={}).status_code == 200
    assert not b.hub.devices(b.owner)


def test_pwa_files_are_public_and_notification_destination_survives_login(beta):
    browser = Browser(beta)
    browser.set_cookie(COOKIE, 'signed-out')
    for path in ('/sw.js', '/manifest.webmanifest', '/static/offline.html'):
        assert browser.get(path).status_code == 200
    response = browser.get('/?push_workspace=creator123&push_deal=deal123')
    assert response.status_code == 302
    assert response.location == '/beta?push_workspace=creator123&push_deal=deal123'


def test_owner_document_allows_workspace_thumbnails_without_relaxing_beta_portal(beta):
    client = operator(beta)
    owner = client.get('/owner')
    home = client.get('/')
    assert owner.status_code == home.status_code == 200
    assert owner.headers['Content-Security-Policy'] == home.headers['Content-Security-Policy']
    assert "img-src 'self' https: data: blob:" in owner.headers['Content-Security-Policy']
    assert "script-src 'self';" in owner.headers['Content-Security-Policy']
    assert "img-src 'self' data:;" in client.get('/beta').headers['Content-Security-Policy']


def test_creator_records_and_keys_are_private(beta):
    alice, a, app_a = join(beta)
    bob, b, app_b = join(beta, 'bob@example.com', 'Bob')
    assert alice.get('/api/session').json['workspace']['email'] == 'alice@example.com'
    assert bob.get('/api/session').json['workspace']['email'] == 'bob@example.com'
    assert app_a.extensions['settings'].data_dir != app_b.extensions['settings'].data_dir != beta.config.data_dir
    encrypted = app_a.extensions['meta'].encrypt('private-token')
    with pytest.raises(MetaError):
        app_b.extensions['meta'].decrypt(encrypted)
    assert alice.put('/api/media-kit', json=sample_kit()).status_code == 200
    assert bob.get('/api/media-kit').json['kit']['name'] == ''

    assert alice.put('/api/invoices/profile', json=profile_data()).status_code == 200
    assert alice.post('/api/invoices/profile/signature', data={'version':'1', 'signature':(io.BytesIO(signature()), 'signature.png')}).status_code == 200
    assert bob.get('/api/invoices/profile/signature').status_code == 404
    row = create(alice)
    for suffix in ('', '/pdf', '/signature', '/revisions/1/pdf'):
        assert bob.get('/api/invoices/' + row['id'] + suffix).status_code == 404
    assert bob.get('/api/invoices').json['invoices'] == []
    assert bob.put('/api/invoices/' + row['id'], json={'version':1,'data':draft_data()}).status_code == 404
    deal = alice.post('/api/brands/manual', json={'body':'Private Alice campaign', 'name':'Private Client'}).json['id']
    assert bob.get('/api/brands/' + deal).status_code == 404
    assert bob.post('/api/brands/' + deal + '/dismiss', json={}).status_code == 404
    assert 'Private Alice' not in bob.get('/api/brands').text
    assert 'Private Alice' not in operator(beta).get('/api/brands').text
    # Supplying another workspace in a query, header or JSON never changes identity.
    response = bob.get('/api/media-kit?workspace_id=' + a['id'], headers={'X-Workspace-ID':a['id']})
    assert response.json['kit']['name'] == ''
    assert b['id'] != a['id']


def test_reel_briefs_versions_and_approvals_stay_inside_creator_workspace(beta):
    from test_reel_scripts import prepare, save_script, approve, url, versions
    alice, _, app_a = join(beta)
    bob, _, app_b = join(beta, 'reels-bob@example.com', 'Bob')
    did = prepare(app_a, alice)
    save_script(alice, did)
    approved = approve(alice, did)
    assert bob.get(url(did)).status_code == 404
    assert bob.get(url(did, '/versions/1')).status_code == 404
    assert bob.post(url(did, '/export'), json=versions(alice, did)).status_code == 404
    other = prepare(app_b, bob)
    save_script(bob, other)
    assert bob.post(url(other, '/approve'), json=dict(approved=True, review_token=approved['review_token'])).status_code == 409
    assert bob.post(url(other, '/export'), json=versions(bob, other)).status_code == 409


@pytest.mark.parametrize('path', ['/api/setup','/api/login','/api/beta-admin','/api/beta-admin/invites','/beta/admin'])
def test_creators_cannot_reach_operator_controls(beta, path):
    client, _, _ = join(beta)
    assert client.get(path).status_code == 403
    assert client.post(path, json={}).status_code == 403


def test_missing_or_tampered_auth_is_never_owner_auth(beta):
    owner = operator(beta)
    owner.set_cookie(COOKIE, 'forged-token')
    assert owner.get('/api/state').status_code == 401
    assert owner.get('/').location == '/beta'
    anonymous = Browser(beta)
    assert anonymous.get('/api/state', headers={'X-Workspace-ID':'owner', 'Replylane-Workspace-Id':'owner'}).status_code == 401
    assert anonymous.get('/').location == '/beta'
    assert anonymous.get('/owner').status_code == 200


def test_logout_revokes_replayed_session(beta):
    client, _, _ = join(beta)
    token = client.get_cookie(COOKIE).value
    assert client.post('/api/logout', json={}).status_code == 200
    assert client.get('/api/state').status_code == 401
    client.set_cookie(COOKIE, token)
    assert client.get('/api/state').status_code == 401


def test_expired_session_and_suspension_revoke_access(beta):
    client, user, _ = join(beta)
    with beta.accounts.connect() as db:
        db.execute('UPDATE sessions SET expires_at=0')
    assert client.get('/api/state').status_code == 401
    client.form_session()
    assert client.post('/api/beta/login', json={'email':user['email'], 'password':PASSWORD}).status_code == 200
    owner = operator(beta)
    assert owner.post('/api/beta-admin/users/' + user['id'] + '/suspend', json={}).status_code == 200
    assert client.get('/api/state').status_code == 401
    client.form_session()
    assert client.post('/api/beta/login', json={'email':user['email'], 'password':PASSWORD}).status_code == 401


def test_csrf_and_origin_required_for_signup_login_and_creator_writes(beta):
    client = Browser(beta)
    assert client.post('/api/beta/login', json={}).status_code == 403
    client.form_session()
    assert client.post('/api/beta/login', json={}, headers={'Origin':'https://attacker.example'}).status_code == 403
    alice, _, _ = join(beta)
    bob, _, _ = join(beta, 'bob@example.com', 'Bob')
    assert bob.post('/api/brands/manual', json={'body':'hello'}, headers={'X-CSRF-Token':alice.csrf}).status_code == 403
    assert bob.post('/api/brands/manual', json={'body':'hello'}, headers={'Origin':'https://attacker.example'}).status_code == 403


def test_invitation_is_single_use_email_bound_and_agreement_required(beta):
    token = beta.accounts.invite('Alice@Example.com', 'Alice')
    client = Browser(beta)
    client.form_session()
    data = dict(token=token, email='bob@example.com', name='Alice', password=PASSWORD, agreement=True)
    assert client.post('/api/beta/accept', json=data).status_code == 400
    data.update(email='alice@example.com', agreement=False)
    assert client.post('/api/beta/accept', json=data).status_code == 400
    data['agreement'] = True
    assert client.post('/api/beta/accept', json=data).status_code == 200
    client.form_session()
    assert client.post('/api/beta/accept', json=data).status_code == 400
    user = beta.accounts.users()[0]
    assert user['agreement_version'] and user['agreement_at']
    with beta.accounts.connect() as db:
        row = dict(db.execute('SELECT * FROM users').fetchone())
        invitation = dict(db.execute('SELECT * FROM invitations').fetchone())
    assert row['password_hash'] != PASSWORD and PASSWORD not in str(row)
    assert token not in str(invitation)


@pytest.mark.parametrize('reason', ['expired','revoked','weak_password','no_invitation'])
def test_invalid_invitations_never_create_accounts(beta, reason):
    token = beta.accounts.invite('alice@example.com', 'Alice')
    if reason == 'expired':
        with beta.accounts.connect() as db:
            db.execute('UPDATE invitations SET expires_at=0')
    if reason == 'revoked':
        beta.accounts.revoke_invite(beta.accounts.invitations()[0]['id'])
    client = Browser(beta)
    client.form_session()
    response = client.post('/api/beta/accept', json=dict(token='' if reason == 'no_invitation' else token, email='alice@example.com', name='Alice', password='short' if reason == 'weak_password' else PASSWORD, agreement=True))
    assert response.status_code == 400
    assert beta.accounts.users() == []


def test_capacity_cannot_be_exceeded_by_concurrent_invitations(beta):
    def invite(i):
        try:
            beta.accounts.invite('person%s@example.com' % i, 'Creator')
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(invite, range(25)))
    assert sum(results) == 20
    beta.accounts.revoke_invite(beta.accounts.invitations()[0]['id'])
    assert invite(30)


def test_concurrent_claim_creates_only_one_workspace(beta):
    token = beta.accounts.invite('alice@example.com', 'Alice')
    def accept(_):
        try:
            return beta.accounts.accept(token, 'alice@example.com', 'Alice', PASSWORD, True)
        except ValueError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(accept, range(2)))
    assert sum(bool(item) for item in result) == 1
    assert len(beta.accounts.users()) == 1


def test_password_reset_preserves_workspace_and_revokes_old_sessions(beta):
    client, user, app = join(beta)
    owner = operator(beta)
    response = owner.post('/api/beta-admin/users/' + user['id'] + '/reset', json={})
    token = urlparse(response.json['url']).fragment
    reset = Browser(beta); reset.form_session()
    assert reset.post('/api/beta/accept', json=dict(token=token, email=user['email'], password=PASSWORD+' new')).status_code == 200
    assert client.get('/api/state').status_code == 401
    assert reset.get('/api/state').status_code == 200
    assert beta.apps[user['id']] is app
    assert beta.accounts.authenticate(user['email'], PASSWORD) is None


def test_login_throttle_and_cookie_security(beta):
    client, _, _ = join(beta)
    client.form_session()
    for _ in range(9):
        assert client.post('/api/beta/login', json={'email':'alice@example.com','password':'wrong'}).status_code == 401
    assert client.post('/api/beta/login', json={'email':'alice@example.com','password':'wrong'}).status_code == 429
    other = Browser(beta); other.form_session()
    response = other.post('/api/beta/login', json={'email':'unknown@example.com','password':'wrong'})
    assert response.status_code == 401 and 'did not match' in response.json['error']
    cookie = client.get_cookie(COOKIE)
    assert cookie.http_only and cookie.secure and cookie.same_site == 'Lax'


def connect(client, app):
    result = client.post('/api/connection/start', json={})
    assert result.status_code == 200
    state = parse_qs(urlparse(result.json['url']).query)['state'][0]
    return client.get('/auth/meta/callback?code=test-code&state=' + state)


def test_oauth_connections_and_shared_webhooks_route_to_account_owner(beta):
    alice, a, app_a = join(beta)
    bob, b, app_b = join(beta, 'bob@example.com', 'Bob')
    assert 'success' in connect(alice, app_a).location
    assert 'success' in connect(bob, app_b).location
    payload = incoming(app_a, text='Alice private campaign', mid='a')
    payload['entry'].extend(incoming(app_b, text='Bob private campaign', mid='b')['entry'])
    raw = json.dumps(payload).encode()
    signature = 'sha256=' + hmac.new(beta.config.meta_app_secret.encode(), raw, hashlib.sha256).hexdigest()
    webhook = Browser(beta)
    assert webhook.post('/webhooks/instagram', data=raw, content_type='application/json').status_code == 403
    assert webhook.post('/webhooks/instagram', data=raw, content_type='application/json', headers={'X-Hub-Signature-256':signature}).status_code == 200
    messages_a = app_a.extensions['brands'].store.all('SELECT body FROM messages')
    messages_b = app_b.extensions['brands'].store.all('SELECT body FROM messages')
    assert len(messages_a) == len(messages_b) == 1
    assert 'Alice' in messages_a[0]['body'] and 'Bob' in messages_b[0]['body']
    assert not beta.owner.extensions['brands'].store.all('SELECT * FROM messages')
    app_b.extensions['meta'].account_id = app_a.extensions['meta'].account_id
    assert 'failed' in connect(bob, app_b).location
    assert len(app_b.extensions['meta'].subscriptions) == 1


def test_oauth_state_from_another_creator_is_rejected(beta):
    alice, _, app_a = join(beta)
    bob, _, app_b = join(beta, 'bob@example.com', 'Bob')
    state_a = parse_qs(urlparse(alice.post('/api/connection/start', json={}).json['url']).query)['state'][0]
    assert 'invalid' in bob.get('/auth/meta/callback?code=test&state=' + state_a).location
    assert app_b.extensions['meta'].subscriptions == []


def test_workspaces_and_session_survive_server_restart(beta):
    client, user, _ = join(beta)
    client.put('/api/media-kit', json=sample_kit())
    token = client.get_cookie(COOKIE).value
    beta.stop()
    restarted = create_beta_app(beta.config, start_worker=False, meta_factory=BetaMeta)
    try:
        browser = Browser(restarted); browser.set_cookie(COOKIE, token)
        assert browser.get('/api/media-kit').json['kit']['name'] == 'Asha Demo'
        assert list(restarted.apps) == [user['id']]
    finally:
        restarted.stop()


def test_whatsapp_callback_is_private_and_signed(beta):
    client, user, app = join(beta)
    inbox = app.extensions['brands'].whatsapp
    assert inbox.callback.endswith('/webhooks/beta/' + user['id'] + '/whatsapp')
    webhook = Browser(beta)
    assert webhook.post('/webhooks/beta/unknown/whatsapp', json={}).status_code == 404
    assert webhook.post('/webhooks/beta/' + user['id'] + '/whatsapp', json={}).status_code == 503


def test_saved_reply_styles_and_preview_tokens_do_not_cross_workspaces(beta):
    from test_reply_voice import add_example, enquiry, voice
    alice, _, app_a = join(beta)
    bob, _, app_b = join(beta, 'bob@example.com', 'Bob')
    deal, message = enquiry(app_a)
    draft = add_example(alice, deal, message)
    assert voice(alice)['count'] == 1
    assert voice(bob)['count'] == 0
    assert bob.post('/api/brands/drafts/' + draft['id'] + '/learn-tone', json={'version':draft['version']}).status_code == 404
    token = app_a.extensions['brands'].signer.dumps({'draft_id':draft['id']})
    assert bob.post('/api/brands/send', json={'review_token':token, 'confirm':True}).status_code in (400, 409)


def test_restoring_access_requires_a_fresh_login(beta):
    client, user, _ = join(beta)
    owner = operator(beta)
    assert owner.post('/api/beta-admin/users/' + user['id'] + '/suspend', json={}).status_code == 200
    assert owner.post('/api/beta-admin/users/' + user['id'] + '/resume', json={}).status_code == 200
    assert client.get('/api/state').status_code == 401
    client.form_session()
    assert client.post('/api/beta/login', json={'email':user['email'], 'password':PASSWORD}).status_code == 200
    assert client.get('/api/state').status_code == 200


def test_health_reports_every_active_workspace(beta):
    join(beta)
    browser = Browser(beta)
    assert browser.get('/healthz').json == {'status':'ok', 'database':'ok', 'worker':'ok', 'workspaces':2}


def test_suspended_workspaces_do_not_receive_webhooks(beta):
    alice, user, app = join(beta)
    assert 'success' in connect(alice, app).location
    beta.accounts.suspend(user['id'])
    raw = json.dumps(incoming(app)).encode()
    signature = 'sha256=' + hmac.new(beta.config.meta_app_secret.encode(), raw, hashlib.sha256).hexdigest()
    browser = Browser(beta)
    assert browser.post('/webhooks/instagram', data=raw, content_type='application/json', headers={'X-Hub-Signature-256':signature}).status_code == 200
    assert not app.extensions['brands'].store.all('SELECT * FROM messages')


def test_switching_accounts_clears_other_role_session_in_shared_browser(beta):
    browser = operator(beta)
    assert browser.get_cookie('session') is not None
    token = beta.accounts.invite('alice@example.com', 'Alice')
    browser.form_session()
    assert browser.post('/api/beta/accept', json=dict(token=token, email='alice@example.com', name='Alice', password=PASSWORD, agreement=True)).status_code == 200
    assert browser.get_cookie('session') is None
    creator_token = browser.get_cookie(COOKIE).value
    assert browser.get('/api/state').status_code == 200
    assert browser.get('/owner').status_code == 200
    assert browser.get('/api/state').status_code == 401
    assert beta.accounts.session_user(creator_token) is None


def open_shared_link(beta):
    owner = operator(beta)
    result = owner.post('/api/beta-admin/signup-link', json={'action': 'open'})
    assert result.status_code == 200
    url = urlparse(result.json['signup_url'])
    assert url.path == '/beta/signup' and url.fragment
    return owner, url.fragment


def signup_data(token, email='alice@example.com', instagram='@Alice.Studio'):
    return dict(token=token, name='Alice', email=email, instagram=instagram, password=PASSWORD, agreement=True)


def test_shared_link_creates_two_independent_creators_and_preserves_invites(beta):
    invite = beta.accounts.invite('reserved@example.com', 'Reserved')
    owner, token = open_shared_link(beta)
    alice, bob, invited = Browser(beta), Browser(beta), Browser(beta)
    for client in (alice, bob, invited):
        client.form_session()
        assert client.post('/api/beta/signup/check', json={'token': token}).status_code == 200
    data = signup_data(token, '  ALICE@example.com ')
    assert alice.post('/api/beta/signup', json=data).status_code == 200
    alice.workspace_session()
    assert alice.put('/api/media-kit', json=sample_kit()).status_code == 200
    assert bob.post('/api/beta/signup', json=signup_data(token, 'bob@example.com', 'bob_photo')).status_code == 200
    assert bob.get('/api/media-kit').json['kit']['name'] == ''
    assert bob.get('/api/session').json['workspace']['email'] == 'bob@example.com'
    assert alice.get('/api/session').json['workspace']['email'] == 'alice@example.com'
    for client in (alice, bob):
        assert client.get('/api/beta-admin').status_code == 403
        assert client.post('/api/beta-admin/signup-link', json={'action':'pause'}).status_code == 403
    assert invited.post('/api/beta/signup', json=data).status_code == 400
    assert invited.post('/api/beta/signup', json=signup_data(token, 'RESERVED@example.com')).status_code == 400
    assert invited.post('/api/beta/accept', json=signup_data(invite, 'reserved@example.com')).status_code == 200
    registry = owner.get('/api/beta-admin').json
    assert registry['reserved'] == len(registry['users']) == 3
    assert [u['instagram'] for u in registry['users']] == ['alice.studio', 'bob_photo', None]
    assert all(u['agreement_at'] and u['agreement_version'] for u in registry['users'])
    assert token not in alice.get('/api/beta/session').text
    assert token not in alice.get('/beta/signup').text
    assert beta.accounts.authenticate('Alice@example.com', PASSWORD) == registry['users'][0]['id']


def test_shared_link_closed_by_default_and_operator_can_pause_resume_replace(beta):
    guest = Browser(beta)
    guest.form_session()
    assert guest.get('/beta/signup').status_code == 200
    assert guest.post('/api/beta-admin/signup-link', json={'action':'open'}).status_code == 401
    assert guest.post('/api/beta/signup', json=signup_data('a'*32)).status_code == 400
    owner, token = open_shared_link(beta)
    path = '/api/beta-admin/signup-link'
    assert owner.post(path, json={'action':'pause'}, headers={'X-CSRF-Token':'wrong'}).status_code == 403
    assert owner.post(path, json={'action':'pause'}).json['signup_url'] is None
    assert guest.post('/api/beta/signup/check', json={'token':token}).status_code == 400
    assert guest.post('/api/beta/signup', json=signup_data(token)).status_code == 400
    assert urlparse(owner.post(path, json={'action':'open'}).json['signup_url']).fragment == token
    replacement = urlparse(owner.post(path, json={'action':'replace'}).json['signup_url']).fragment
    assert replacement != token
    assert guest.post('/api/beta/signup', json=signup_data(token)).status_code == 400
    restarted = create_beta_app(beta.config, start_worker=False, meta_factory=BetaMeta)
    try:
        guest = Browser(restarted)
        guest.form_session()
        assert guest.post('/api/beta/signup', json=signup_data(replacement)).status_code == 200
        assert owner.post(path, json={'action':'pause'}).status_code == 200
        assert guest.get('/api/state').status_code == 200
    finally:
        restarted.stop()


def test_public_address_requires_operator_opt_in_and_respects_pause_and_rotation(beta):
    owner, private_token = open_shared_link(beta)
    path = '/api/beta-admin/signup-link'
    guest = Browser(beta)
    guest.form_session()
    def check(token=''):
        return guest.post('/api/beta/signup/check', json={'token':token}).status_code
    assert check() == 400
    assert guest.post(path, json={'action':'public'}).status_code == 401
    assert owner.post(path, json={'action':'public'}, headers={'X-CSRF-Token':'bad'}).status_code == 403
    assert check() == 400
    opened = owner.post(path, json={'action':'public'}).json
    assert opened == {'signup_url':'https://localhost/beta/signup', 'public_signup':True}
    assert check() == check(private_token) == 200
    assert check(None) == check('invalid') == 400
    assert guest.post('/api/beta/signup', json=signup_data('')).status_code == 200
    assert guest.get('/api/session').json['workspace']['email'] == 'alice@example.com'
    assert guest.post(path, json={'action':'public'}).status_code == 403
    guest.form_session()
    assert owner.post(path, json={'action':'pause'}).json == {'signup_url':None,'public_signup':True}
    assert check() == check(private_token) == 400
    assert guest.post('/api/beta/signup', json=signup_data('', 'other@example.com')).status_code == 400
    assert owner.post(path, json={'action':'open'}).json == opened
    assert check() == 200
    result = owner.post(path, json={'action':'replace'}).json
    assert not result['public_signup'] and check() == check(private_token) == 400
    assert check(urlparse(result['signup_url']).fragment) == 200
    assert guest.get('/api/session').json['workspace']['email'] == 'alice@example.com'


def test_public_address_preserves_personal_invitations_and_enforces_capacity(beta):
    owner = operator(beta)
    personal = beta.accounts.invite('reserved@example.com', 'Reserved')
    owner.post('/api/beta-admin/signup-link', json={'action':'public'})
    guest = Browser(beta)
    guest.form_session()
    assert guest.post('/api/beta/signup', json=signup_data('', 'reserved@example.com')).status_code == 400
    for index in range(18):
        beta.accounts.invite('other%s@example.com' % index, 'Reserved')
    assert guest.post('/api/beta/signup', json=signup_data('')).status_code == 200
    next_guest = Browser(beta)
    next_guest.form_session()
    assert next_guest.post('/api/beta/signup/check', json={'token':''}).status_code == 400
    assert next_guest.post('/api/beta/signup', json=signup_data('', 'extra@example.com')).status_code == 400
    assert next_guest.post('/api/beta/accept', json=signup_data(personal,'reserved@example.com')).status_code == 200
    assert owner.get('/api/beta-admin').json['reserved'] == 20


def test_shared_link_requires_consent_and_validates_before_registration(beta):
    _, token = open_shared_link(beta)
    client = Browser(beta)
    data = signup_data(token)
    assert client.post('/api/beta/signup', json=data).status_code == 403
    client.form_session()
    assert client.post('/api/beta/signup', json=data, headers={'Origin':'https://other.example'}).status_code == 403
    for invalid in (dict(agreement=False),dict(name=' '),dict(email='bad'),dict(instagram='@a..b'),
                    dict(instagram='https://instagram.com/a'),dict(instagram=''),dict(password='short'),
                    dict(token=''),dict(token='☃'*32)):
        assert client.post('/api/beta/signup', json={**data, **invalid}).status_code == 400
    assert not beta.accounts.users()
    assert client.get('/api/state').status_code == 401


def test_shared_link_and_pending_invites_share_last_place(beta):
    owner, token = open_shared_link(beta)
    for index in range(19):
        beta.accounts.invite('reserved%s@example.com' % index, 'Reserved')
    def signup(index):
        client = Browser(beta)
        client.form_session()
        return client.post('/api/beta/signup', json=signup_data(token, 'person%s@example.com' % index, 'person%s' % index)).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(signup, range(2))) == [200, 400]
    assert owner.get('/api/beta-admin').json['reserved'] == 20
    with pytest.raises(ValueError, match='20 beta places'):
        beta.accounts.invite('extra@example.com', 'Extra')
    client = Browser(beta)
    client.form_session()
    assert '20 beta places' in client.post('/api/beta/signup/check', json={'token':token}).json['error']
    assert len(beta.accounts.users()) == 1
