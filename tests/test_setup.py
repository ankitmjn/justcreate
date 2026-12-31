import hashlib
import hmac
import json
import stat

import pytest

from replylane.config import Settings
from replylane.web import create_app


@pytest.fixture
def owner(tmp_path):
    config = Settings(mode='live', data_dir=tmp_path, secret='a-stable-encryption-secret-for-tests',
                      admin_password='a-long-workspace-password', base_url='https://localhost')
    app = create_app(config, start_worker=False)
    app.testing = True
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(authenticated=True, csrf='owner-csrf')
    return app, client


def details(**updates):
    body = dict(app_id='123456789', config_id='987654321', app_secret='a' * 32,
                workspace_password='a-long-workspace-password')
    body.update(updates)
    return body


def submit(client, body=None, headers=None):
    return client.post('/api/setup', json=details() if body is None else body,
                       base_url='https://localhost', headers=headers or {'X-CSRF-Token':'owner-csrf'})


def test_setup_requires_session_csrf_origin_and_password(owner):
    app, client = owner
    assert app.test_client().get('/api/setup', base_url='https://localhost').status_code == 401
    assert submit(app.test_client()).status_code == 401
    assert submit(client, headers={'X-CSRF-Token':'wrong'}).status_code == 403
    assert submit(client, headers={'X-CSRF-Token':'owner-csrf','Origin':'https://elsewhere.example'}).status_code == 403
    assert submit(client, details(workspace_password='wrong')).status_code == 401
    assert not (app.extensions['settings'].data_dir / 'meta-setup.enc').exists()


def test_saved_setup_is_encrypted_survives_restart_and_enables_verified_webhooks(owner):
    app, client = owner
    assert submit(client).status_code == 200
    config = app.extensions['settings']
    encrypted = (config.data_dir / 'meta-setup.enc').read_bytes()
    assert b'a' * 32 not in encrypted
    assert b'123456789' not in encrypted
    assert stat.S_IMODE((config.data_dir / 'meta-setup.enc').stat().st_mode) == 0o600
    status = client.get('/api/setup', base_url='https://localhost').json
    assert status['app_secret_saved'] and len(status['verify_token']) >= 32
    assert 'app_secret' not in status
    assert 'a' * 32 not in json.dumps(status)
    assert config.oauth_ready
    restored = Settings(mode='live', data_dir=config.data_dir, secret=config.secret,
                        admin_password=config.admin_password, base_url=config.base_url)
    restarted = create_app(restored, start_worker=False)
    assert restored.meta_app_secret == 'a' * 32
    assert restored.meta_verify_token == status['verify_token']
    callback = restarted.test_client()
    assert callback.get('/webhooks/instagram', base_url='https://localhost', query_string={
        'hub.mode':'subscribe','hub.verify_token':status['verify_token'],'hub.challenge':'verified'
    }).text == 'verified'
    payload = b'{"object":"instagram","entry":[]}'
    signature = 'sha256=' + hmac.new(('a' * 32).encode(), payload, hashlib.sha256).hexdigest()
    assert callback.post('/webhooks/instagram', data=payload, content_type='application/json',
                         headers={'X-Hub-Signature-256':signature}, base_url='https://localhost').status_code == 200
    assert callback.post('/webhooks/instagram', json={}, base_url='https://localhost').status_code == 403


def test_new_app_requires_new_secret_and_validation_does_not_replace_saved_setup(owner):
    app, client = owner
    assert submit(client).status_code == 200
    path = app.extensions['settings'].data_dir / 'meta-setup.enc'
    before = path.read_bytes()
    assert submit(client, details(app_id='5555555', app_secret='')).status_code == 400
    assert submit(client, details(app_id='not-an-id')).status_code == 400
    assert path.read_bytes() == before
    assert submit(client, details(app_secret='', config_id='5555555')).status_code == 200
    assert app.extensions['settings'].meta_app_secret == 'a' * 32


def test_cannot_reconfigure_connected_account(owner):
    app, client = owner
    app.extensions['store'].execute("INSERT INTO account(singleton,id,username,token,status,connected_at,subscribed) VALUES(1,'account','creator','encrypted','connected',0,1)")
    assert submit(client).status_code == 409
    assert client.get('/api/setup', base_url='https://localhost').json['locked']


def test_sandbox_cannot_store_meta_configuration(client):
    assert client.get('/api/setup').status_code == 403
    assert client.post('/api/setup', json=details()).status_code == 403


def test_wrong_encryption_key_fails_closed(owner):
    app, client = owner
    assert submit(client).status_code == 200
    wrong = Settings(mode='live', data_dir=app.extensions['settings'].data_dir,
                     secret='a-different-encryption-secret')
    with pytest.raises(ValueError, match='original APP_SECRET'):
        create_app(wrong, start_worker=False)


def test_setup_password_attempts_are_limited(owner):
    app, client = owner
    for _ in range(5):
        assert submit(client, details(workspace_password='wrong')).status_code == 401
    assert submit(client).status_code == 429


def test_setup_invalidates_pending_login(owner):
    app, client = owner
    with client.session_transaction() as session:
        session.update(oauth_state='pending-state', oauth_started_at=100)
    assert submit(client).status_code == 200
    with client.session_transaction() as session:
        assert 'oauth_state' not in session
