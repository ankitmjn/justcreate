import time
from datetime import datetime, timezone

import pytest

from replylane.config import Settings
from replylane.meta import MetaClient
from replylane.web import create_app


class FakeMeta(MetaClient):
    def __init__(self, config):
        super().__init__(config)
        self.sends = []
        self.send_error = None
        self.comment_time = time.time()
        self.comment_pages = []
        self.health_error = None

    def comment(self, comment_id, token, *, immediate=False):
        return {'id': comment_id, 'timestamp': datetime.fromtimestamp(self.comment_time, timezone.utc).isoformat()}

    def send(self, account_id, comment_id, message, token, *, immediate=False):
        self.sends.append((account_id, comment_id, message))
        if self.send_error:
            raise self.send_error
        return 'confirmed-' + comment_id

    def health(self, account_id, token):
        if self.health_error:
            raise self.health_error
        return ['comments', 'messages', 'messaging_postbacks']

    def follow_app_ready(self):
        return True

    def comments(self, media_id, token, after=None):
        return self.comment_pages.pop(0) if self.comment_pages else {'data': []}

    def comment_details(self, comment_id, token):
        return {}


@pytest.fixture
def sandbox(tmp_path):
    config = Settings(data_dir=tmp_path, secret='test-secret-value-that-is-long-enough', base_url='http://localhost')
    app = create_app(config, start_worker=False)
    app.testing = True
    return app


@pytest.fixture
def client(sandbox):
    client = sandbox.test_client()
    token = client.get('/api/session').json['csrf']
    client.environ_base['HTTP_X_CSRF_TOKEN'] = token
    return client


def add_rule(app, match_mode='keywords', keywords=None):
    store = app.extensions['store']
    now = time.time() - 10
    store.execute('INSERT INTO rules(id,media_id,keywords,match_mode,message,link,active,activated_at,updated_at) VALUES (?,?,?,?,?,?,1,?,?)',
                  ('rule-1','sample-edit','["link"]' if keywords is None else keywords,match_mode,'Here is the link','https://example.com',now,now))
    return now


@pytest.fixture
def live(tmp_path):
    config = Settings(mode='live', data_dir=tmp_path, secret='test-secret-value-that-is-long-enough',
                      admin_password='only-for-this-test', base_url='https://localhost',
                      meta_app_id='123', meta_app_secret='test-meta-secret', meta_config_id='456',
                      meta_verify_token='test-verify-value')
    meta = FakeMeta(config)
    app = create_app(config, start_worker=False, meta_client=meta)
    app.testing = True
    store = app.extensions['store']
    store.execute("INSERT INTO account(singleton,id,username,token,status,connected_at,subscribed) VALUES (1,'live-account','creator',?,'connected',?,1)", (meta.encrypt('test-access-token'), time.time()))
    store.execute("INSERT INTO media VALUES ('sample-edit','A post','IMAGE','','',?)", (time.time(),))
    add_rule(app)
    return app


def ingest(app, comment='LINK please', comment_id='comment-1', sender='person-1', created=None):
    account = app.extensions['store'].one('SELECT id FROM account WHERE singleton=1')['id']
    return app.extensions['engine'].ingest(account, comment_id, 'sample-edit', sender, 'sample_follower',
                                           comment, time.time() if created is None else created)
