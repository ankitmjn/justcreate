import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from werkzeug.test import Client
from werkzeug.wrappers import Response

from replylane import enquiry_ai, private_service
from replylane.beta import create_beta_app
from replylane.config import Settings
from replylane.local_ai import LocalAIError, LocalAIDeferred
from replylane.web import create_app
from scripts import pilot_maintenance as maintenance


@pytest.mark.parametrize('gateway', [True, False])
def test_railway_health_host_cannot_access_other_routes(tmp_path, gateway):
    config = Settings(data_dir=tmp_path, secret='test-key-value-with-enough-length',
                      base_url='https://justcreate.example', admin_password='test-password-long',
                      healthcheck_host='healthcheck.railway.app')
    app = create_beta_app(config, start_worker=False) if gateway else create_app(config, start_worker=False)
    client = Client(app, Response)
    for method in ('GET', 'HEAD'):
        assert client.open('/healthz', method=method, base_url='http://healthcheck.railway.app').status_code == 200
    for path in ('/api/session', '/api/login', '/owner', '/privacy', '/api/beta/session'):
        assert client.get(path, base_url='http://healthcheck.railway.app').status_code == 400
    assert client.get('/healthz', base_url='http://evil.example').status_code == 400
    assert client.get('/healthz', base_url='http://healthcheck.railway.app.evil.example').status_code == 400
    assert not config.allows_host('healthcheck.railway.app', '/healthz', 'POST')
    if gateway: app.stop()


def test_health_host_is_disabled_by_default():
    assert not Settings().allows_host('healthcheck.railway.app', '/healthz', 'GET')


@pytest.mark.parametrize('host', ['*.railway.internal', 'example.com', 'ocr.railway.internal.evil.test', 'user@ocr.railway.internal'])
def test_private_host_configuration_rejects_public_or_wildcard_hosts(monkeypatch, host):
    monkeypatch.setenv('PRIVATE_SERVICE_HOSTS', host)
    with patch.object(private_service.http.client, 'HTTPConnection') as connect:
        with pytest.raises(ValueError): private_service.request_service('http://'+host, '/pdf')
        connect.assert_not_called()


def test_private_host_allowlist_is_exact(monkeypatch):
    monkeypatch.setenv('PRIVATE_SERVICE_HOSTS', 'ocr.railway.internal')
    with patch.object(private_service.http.client, 'HTTPConnection') as connect:
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"status":"ok"}'
        assert private_service.request_service('http://ocr.railway.internal:8050', '/healthz')['status'] == 'ok'
        connect.assert_called_once_with('ocr.railway.internal', 8050, timeout=5)
        with pytest.raises(ValueError): private_service.request_service('http://other.railway.internal:8050', '/healthz')


@pytest.fixture
def haiku(monkeypatch):
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'SYNTHETIC_TEST_KEY')
    monkeypatch.setenv('ENQUIRY_AI_PROVIDER', 'haiku')
    monkeypatch.setattr(enquiry_ai, '_cooldown', 0)
    from replylane.brands import configured_assistant
    return configured_assistant()


def test_haiku_introduction_has_no_local_model_dependency(haiku, monkeypatch):
    request = Mock(return_value=(json.dumps({'headline':'a fashion creator sharing everyday inspiration'}),
                                {'input_tokens':100, 'output_tokens':20}))
    monkeypatch.setattr(enquiry_ai, 'request', request)
    with patch('replylane.local_ai.LocalBrandAssistant', side_effect=AssertionError('No local model')):
        result = haiku.introduce('fashion')
    assert result['provider'] == 'claude_haiku'
    assert result['requires_review'] and not result['can_auto_send']
    assert request.call_count == 1 and request.call_args.args[4] == 100


@pytest.mark.parametrize('raw', ['{"headline":"an award winning creator"}', '{}', 'not json'])
def test_invalid_haiku_introduction_stays_unsaved(haiku, monkeypatch, raw):
    monkeypatch.setattr(enquiry_ai, 'request', lambda *args: (raw, {}))
    with pytest.raises(LocalAIError): haiku.introduce('fashion')
    assert enquiry_ai._gate.acquire(blocking=False)
    enquiry_ai._gate.release()


def test_haiku_outage_does_not_fall_back_to_qwen(haiku, monkeypatch):
    monkeypatch.setattr(enquiry_ai, 'request', Mock(side_effect=enquiry_ai.RequestFailure('http_429', 300)))
    with patch('replylane.local_ai.LocalBrandAssistant', side_effect=AssertionError('No local model')):
        with pytest.raises(LocalAIDeferred): haiku.introduce('fashion')
        with pytest.raises(LocalAIDeferred): haiku.check_ready()
    assert enquiry_ai._gate.acquire(blocking=False)
    enquiry_ai._gate.release()


def test_backups_fit_default_volume_without_removing_reserve(tmp_path, monkeypatch):
    workspace, backups = tmp_path/'workspace', tmp_path/'backups'
    workspace.mkdir(); (workspace/'sample.enc').write_bytes(b'synthetic')
    monkeypatch.setattr(maintenance.shutil, 'disk_usage', lambda p: SimpleNamespace(free=4_800_000_000))
    result = maintenance.snapshot(workspace, backups, 1700000000)
    assert (result/'sample.enc').read_bytes() == b'synthetic'
    monkeypatch.setattr(maintenance.shutil, 'disk_usage', lambda p: SimpleNamespace(free=128*1024**2))
    with pytest.raises(OSError): maintenance.snapshot(workspace, backups, 1700086400)
    assert (result/'manifest.json').is_file()
    assert not (backups/'.pending-2023-11-15').exists()


def test_nested_backup_cannot_recursively_copy_itself(tmp_path):
    with pytest.raises(ValueError): maintenance.snapshot(tmp_path, tmp_path/'backups', 1700000000)


def test_volume_initialization_rejects_links_before_chown(tmp_path):
    path = Path(__file__).resolve().parents[1]/'deploy/railway/entrypoint.py'
    spec = importlib.util.spec_from_file_location('railway_entry',path)
    entry = importlib.util.module_from_spec(spec); spec.loader.exec_module(entry)
    root = tmp_path/'persist'; root.mkdir()
    (root/'workspace').symlink_to(tmp_path, target_is_directory=True)
    with patch.object(entry.os,'chown') as chown:
        with pytest.raises(RuntimeError): entry.prepare(root)
        chown.assert_not_called()


def test_worker_throttles_heartbeat_without_hiding_failed_writes(sandbox, monkeypatch):
    engine = sandbox.extensions['engine']
    clock = [1000.0]
    monkeypatch.setattr('replylane.engine.time.time', lambda: clock[0])
    write = Mock(); monkeypatch.setattr(engine.store, 'set_setting', write)
    for _ in range(20): engine.heartbeat()
    assert write.call_count == 1
    clock[0] += 5
    write.side_effect = OSError('disk unavailable')
    with pytest.raises(OSError): engine.heartbeat()
    write.side_effect = None
    engine.heartbeat()
    assert write.call_count == 3 and engine.last_heartbeat_written == 1005


def test_worker_idle_backoff_and_immediate_wake(sandbox, monkeypatch):
    engine = sandbox.extensions['engine']
    engine.last_reconcile = 10**12
    for name in ('process_incoming_dm','process_one','process_public_reply'):
        monkeypatch.setattr(engine, name, lambda: False)
    monkeypatch.setattr('replylane.engine.demo_mode.process_receipt', lambda e: False)
    waits=[]
    def wait(seconds):
        waits.append(seconds)
        if len(waits)==4: return True
        if len(waits)==5: engine.stopped.set()
        return False
    engine.wake=Mock();engine.wake.wait.side_effect=wait
    engine.run()
    assert waits == [1,2,4,5,1]
