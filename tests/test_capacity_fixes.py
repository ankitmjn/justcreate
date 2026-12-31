import json
import hashlib
import hmac
import threading
import time
from dataclasses import replace
from unittest.mock import Mock

import pytest

from replylane.ai_jobs import AIJobs
from replylane.config import Settings
from replylane.invoices import InvoiceError
from replylane import rate_limits
from replylane.store import Store
from replylane.web import create_app
from test_reel_scripts import prepare, versions, url, review_brief, save_script, approve
from test_reel_continuous import script
from test_beta import beta, join, connect, Browser
from test_brands import incoming


def test_quota_reads_do_not_open_peer_databases_and_commits_are_immediate(tmp_path, monkeypatch):
    registry = rate_limits.AppQuotaRegistry()
    stores = [Store(tmp_path/str(i)/'live.sqlite3') for i in range(20)]
    for store in stores:
        registry.register(store, Settings(meta_app_id='shared'))
    for store in stores:
        assert rate_limits.active(store) is None
    deadline = time.time()+600
    stores[0].set_setting('meta_quota_pauses', {'app':{'until':deadline}})
    assert rate_limits.active(stores[-1])['until'] == deadline
    for store in stores:
        monkeypatch.setattr(store, 'connect', Mock(side_effect=AssertionError('Unexpected quota database scan')))
    for _ in range(100):
        assert rate_limits.active(stores[-1])['until'] == deadline


def test_quota_rollback_and_rehydration_preserve_group_boundaries(tmp_path):
    a,b,c = [Store(tmp_path/str(i)/'live.sqlite3') for i in range(3)]
    registry = rate_limits.AppQuotaRegistry()
    for store, app_id in ((a,'one'),(b,'one'),(c,'other')):
        registry.register(store, Settings(meta_app_id=app_id))
    deadline = time.time()+600
    with pytest.raises(RuntimeError):
        with a.connect() as db:
            db.execute('INSERT INTO settings VALUES (?,?)',('meta_quota_pauses',json.dumps({'app':{'until':deadline}})))
            raise RuntimeError()
    assert rate_limits.active(b) is None
    with a.connect() as db:
        db.execute('INSERT INTO settings VALUES (?,?)',('meta_quota_pauses',json.dumps({'app':{'until':deadline}})))
    assert rate_limits.active(b)['until']==deadline
    assert rate_limits.active(c) is None
    fresh = rate_limits.AppQuotaRegistry()
    for store in (a,b):
        fresh.register(Store(store.path),Settings(meta_app_id='one'))
    last=list(fresh.members.values())[-1][0]
    assert rate_limits.active(last)['until']==deadline
    a.execute("DELETE FROM settings WHERE key='meta_quota_pauses'")
    assert rate_limits.active(b) is None


@pytest.fixture
def queued(tmp_path):
    jobs=AIJobs(workers=2,pending=2)
    app=create_app(Settings(data_dir=tmp_path,secret='test-secret-that-is-long-enough',base_url='http://localhost'),
                   start_worker=False,ai_jobs=jobs)
    client=app.test_client()
    client.environ_base['HTTP_X_CSRF_TOKEN']=client.get('/api/session').json['csrf']
    yield app,client,jobs
    jobs.stop()


def poll(client, did, ident, timeout=3):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        r=client.get(url(did,'/jobs/'+ident))
        if r.status_code!=200 or r.json['status'] in ('done','failed'):return r
        time.sleep(.01)
    raise AssertionError('AI job did not complete')


def test_async_draft_keeps_health_available_and_requires_review(queued):
    app,client,jobs=queued
    did=prepare(app,client)
    started,release=threading.Event(),threading.Event()
    def draft(_):
        started.set()
        assert release.wait(3)
        return dict(provider='openai',script=script())
    app.extensions['reel_scripts'].assistant_factory=lambda:Mock(continuous_script=draft)
    body={**versions(client,did),'mode':'ai','format':'continuous'}
    try:
        r=client.post(url(did,'/generate'),json=body,headers={'Idempotency-Key':'a'*32})
        assert r.status_code==202 and started.wait(1)
        assert client.get('/healthz').status_code==200
        repeated=client.post(url(did,'/generate'),json=body,headers={'Idempotency-Key':'a'*32})
        assert repeated.json['job_id']==r.json['job_id']
        assert client.get(url(did,'/jobs/'+r.json['job_id'])).json['status']=='running'
    finally:release.set()
    result=poll(client,did,r.json['job_id']).json['result']
    assert result['requires_review'] and not result['saved'] and result['source']=='openai'
    save_script(client,did,result['script'])
    assert client.post(url(did,'/export'),json=versions(client,did)).status_code==409
    approve(client,did)
    assert client.post(url(did,'/export'),json=versions(client,did)).json['shared'] is False
    stored=app.extensions['brands'].store.one('SELECT payload,result FROM reel_ai_jobs')
    assert b'Check care instructions' not in stored['result']
    assert not app.extensions['brands'].store.all('SELECT * FROM outbox')


def test_async_result_rejects_newer_brief_and_other_deal(queued):
    app,client,jobs=queued
    did=prepare(app,client);other=prepare(app,client)
    app.extensions['reel_scripts'].assistant_factory=lambda:Mock(continuous_script=Mock(return_value=dict(provider='claude',script=script())))
    r=client.post(url(did,'/generate'),json={**versions(client,did),'mode':'ai','format':'continuous'})
    assert poll(client,did,r.json['job_id']).status_code==200
    assert client.get(url(other,'/jobs/'+r.json['job_id'])).status_code==404
    review_brief(client,did,objective='A newer objective.')
    assert client.get(url(did,'/jobs/'+r.json['job_id'])).status_code==409
    assert not app.extensions['brands'].store.all('SELECT * FROM reel_script_versions')


@pytest.mark.parametrize('status',['queued','running'])
def test_restart_fails_pending_ai_without_generating_or_approving(queued,status):
    app,client,jobs=queued
    did=prepare(app,client)
    jobs.start=lambda:None
    body={**versions(client,did),'mode':'ai','format':'continuous'}
    r=client.post(url(did,'/generate'),json=body)
    app.extensions['brands'].store.execute('UPDATE reel_ai_jobs SET status=?',(status,))
    jobs.stop()
    restarted=AIJobs(workers=1,pending=1)
    restarted.register(app.extensions['reel_scripts'])
    row=app.extensions['brands'].store.one('SELECT * FROM reel_ai_jobs')
    assert row['status']=='failed' and 'restart' in row['error']
    assert poll(client,did,r.json['job_id']).status_code==503
    assert not app.extensions['brands'].store.all('SELECT * FROM reel_script_versions')
    restarted.stop()


def test_queue_limits_and_reused_request_identifier(queued):
    app,client,jobs=queued
    jobs.start=lambda:None
    dids=[prepare(app,client) for _ in range(3)]
    for did in dids[:2]:
        assert client.post(url(did,'/generate'),json={**versions(client,did),'mode':'ai','format':'continuous'}).status_code==202
    assert client.post(url(dids[2],'/generate'),json={**versions(client,dids[2]),'mode':'ai','format':'continuous'}).status_code==503
    assert client.post(url(dids[0],'/generate'),json={**versions(client,dids[0]),'mode':'ai','format':'continuous'}).status_code==409


def test_webhook_routes_without_reading_other_workspace_databases(beta, monkeypatch):
    alice,_,a=join(beta)
    bob,_,b=join(beta,'bob@example.com','Bob')
    connect(alice,a);connect(bob,b)
    raw=json.dumps(incoming(a,text='A private campaign',mid='direct-route')).encode()
    signature='sha256='+hmac.new(beta.config.meta_app_secret.encode(),raw,hashlib.sha256).hexdigest()
    with monkeypatch.context() as patch:
        for app in (b,beta.owner):
            patch.setattr(app.extensions['store'],'connect',Mock(side_effect=AssertionError('Unrelated workspace queried')))
        r=Browser(beta).post('/webhooks/instagram',data=raw,content_type='application/json',headers={'X-Hub-Signature-256':signature})
        assert r.status_code==200
    account=b.extensions['store'].one('SELECT id FROM account')['id']
    assert account in beta.routes
    b.extensions['store'].execute('DELETE FROM account')
    assert account not in beta.routes


def test_global_ai_admission_is_bounded_and_failures_preserve_approved_work(tmp_path):
    jobs=AIJobs(workers=1,pending=1)
    jobs.start=lambda:None
    apps=[]
    for i in range(3):
        app=create_app(Settings(data_dir=tmp_path/str(i),secret='test-secret-long-enough-for-job-data',base_url='http://localhost'),start_worker=False,ai_jobs=jobs)
        client=app.test_client();client.environ_base['HTTP_X_CSRF_TOKEN']=client.get('/api/session').json['csrf']
        did=prepare(app,client);apps.append((app,client,did))
        r=client.post(url(did,'/generate'),json={**versions(client,did),'mode':'ai','format':'continuous'})
        assert r.status_code==(202 if i<2 else 503)
    assert len(jobs.active)==2
    jobs.stop()


def test_provider_failure_in_ai_job_does_not_replace_approved_version(queued):
    from replylane.script_ai import ScriptGenerationError
    app,client,jobs=queued
    did=prepare(app,client)
    save_script(client,did,script());approve(client,did)
    app.extensions['reel_scripts'].assistant_factory=lambda:Mock(continuous_script=Mock(side_effect=ScriptGenerationError()))
    r=client.post(url(did,'/generate'),json={**versions(client,did),'mode':'ai','format':'continuous'})
    failed=poll(client,did,r.json['job_id'])
    assert failed.status_code==503
    current=client.get(url(did)).json
    assert current['version']==1 and current['script']['approved_at']
    assert len(app.extensions['brands'].store.all('SELECT * FROM reel_script_versions'))==1
