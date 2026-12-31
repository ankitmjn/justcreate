import time
from types import SimpleNamespace

import pytest

from replylane.local_ai import LocalAIError, LocalAIDeferred


@pytest.fixture
def probe(monkeypatch):
    state = SimpleNamespace(error=None, checks=0)

    class Readiness:
        def check_ready(self):
            state.checks += 1
            if state.error:
                raise state.error

        def analyze(self, *args, **kwargs):
            pytest.fail('Reading health must never run inference')

    monkeypatch.setattr('replylane.brands.LocalBrandAssistant', Readiness)
    return state


@pytest.mark.parametrize('past_error', [
    'AI is paused because the automation heartbeat is not healthy.',
    'AI is paused to preserve disk space for automations.',
])
@pytest.mark.parametrize('endpoint', ['/api/brands', '/api/brands/status'])
def test_recovered_health_does_not_reuse_old_message_error(sandbox, client, probe, past_error, endpoint):
    store = sandbox.extensions['brands'].store
    store.ingest('email', 'creator@example.com', 'thread', 'brand@example.com',
                 'Brand', 'Campaign', 'message', 'Could we collaborate?', time.time())
    store.execute("UPDATE messages SET analysis_status='deferred',analysis_error=?,next_attempt=?",
                  (past_error, time.time() + 300))
    before = store.all('SELECT * FROM messages')
    result = client.get(endpoint).json
    assert result['classification_notice'] == ''
    assert result['connections']['qwen']['ready'] is True
    assert result['connections']['qwen']['state'] == 'ready'
    assert time.time() - result['connections']['qwen']['checked_at'] < 2
    assert store.all('SELECT * FROM messages') == before
    assert probe.checks == 1


@pytest.mark.parametrize('code', ['low_disk', 'automation_health', 'memory_pressure'])
@pytest.mark.parametrize('endpoint', ['/api/brands', '/api/brands/status'])
def test_current_blocker_is_shown_without_a_failed_message(client, probe, code, endpoint):
    probe.error = LocalAIDeferred(code, 'Current resource check is paused.')
    paused = client.get(endpoint).json
    assert paused['classification_notice'] == str(probe.error)
    assert paused['connections']['qwen']['state'] == 'paused'
    assert paused['connections']['qwen']['code'] == code
    assert paused['connections']['qwen']['ready'] is False
    probe.error = None
    recovered = client.get(endpoint).json
    assert recovered['classification_notice'] == ''
    assert recovered['connections']['qwen']['ready'] is True


def test_missing_setup_is_distinguished_from_pause(client, probe):
    probe.error = LocalAIError('model_missing', 'The local Qwen model is incomplete.')
    result = client.get('/api/brands').json
    assert result['connections']['qwen']['state'] == 'unavailable'
    assert not result['connections']['qwen']['ready']
    assert result['classification_notice'] == str(probe.error)


def test_stopped_campaign_worker_is_not_reported_ready(sandbox, client, probe):
    sandbox.extensions['brands'].thread = SimpleNamespace(is_alive=lambda: False)
    result = client.get('/api/brands').json
    assert result['connections']['qwen']['state'] == 'paused'
    assert result['connections']['qwen']['code'] == 'worker_stopped'
    assert probe.checks == 0


def test_health_probe_io_failure_does_not_hide_inbox(client, probe):
    probe.error = OSError('private filesystem detail')
    response = client.get('/api/brands')
    assert response.status_code == 200
    assert response.json['connections']['qwen']['code'] == 'health_unknown'
    assert 'private filesystem detail' not in response.get_data(as_text=True)
