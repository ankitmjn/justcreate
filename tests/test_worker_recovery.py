import sqlite3
import time
from unittest.mock import Mock

from conftest import add_rule, ingest
from replylane.meta import MetaError
from replylane.local_ai import LocalAIConfig, LocalBrandAssistant
from replylane.web import create_app
from test_local_ai import mock_memory


def health_assistant(store, monkeypatch):
    mock_memory(monkeypatch)
    return LocalBrandAssistant(LocalAIConfig(store.path, store.path.parent, store.path.parent, store.path))


def test_paginated_reconciliation_keeps_ai_health_current(live, monkeypatch):
    engine, store = live.extensions['engine'], live.extensions['store']
    assistant = health_assistant(store, monkeypatch)
    clock = [time.time()]
    monkeypatch.setattr('replylane.engine.time.time', lambda: clock[0])
    store.set_setting('worker_heartbeat', clock[0])
    pages = []

    def comments(media_id, token, after=None):
        assistant._guard()
        clock[0] += 12
        pages.append(after)
        return {'data': [], 'paging': {'next': 'next', 'cursors': {'after': str(len(pages))}}} if len(pages) < 4 else {'data': []}

    monkeypatch.setattr(engine.meta, 'comments', comments)
    engine.reconcile()
    assert pages == [None, '1', '2', '3']
    assistant._guard()
    assert store.get_setting('last_reconcile_at') == clock[0]


def test_worker_reports_progress_between_operations(sandbox, monkeypatch):
    engine, store = sandbox.extensions['engine'], sandbox.extensions['store']
    assistant = health_assistant(store, monkeypatch)
    clock = [time.time()]
    monkeypatch.setattr('replylane.engine.time.time', lambda: clock[0])
    engine.last_reconcile = clock[0]

    def operation():
        assistant._guard()
        clock[0] += 12
        return False

    def last_operation():
        operation()
        engine.stopped.set()
        return False

    monkeypatch.setattr(engine, 'process_incoming_dm', operation)
    monkeypatch.setattr(engine, 'process_one', operation)
    monkeypatch.setattr(engine, 'process_public_reply', last_operation)
    engine.wake = Mock()
    engine.wake.wait.side_effect = lambda seconds: engine.stopped.set()
    engine.run()
    assert engine.stopped.is_set()
    assert engine.loop_error is None
    assistant._guard()


def test_worker_recovers_when_storage_and_error_recording_both_fail(sandbox, monkeypatch):
    engine, store = sandbox.extensions['engine'], sandbox.extensions['store']
    add_rule(sandbox)
    event = ingest(sandbox)
    engine.last_reconcile = time.time()
    real_write, real_process = store.set_setting, engine.process_one
    writes = 0

    def temporarily_unavailable(key, value):
        nonlocal writes
        writes += 1
        if writes <= 2:
            raise sqlite3.OperationalError('disk I/O error')
        return real_write(key, value)

    def process_and_stop():
        result = real_process()
        engine.stopped.set()
        return result

    monkeypatch.setattr(store, 'set_setting', temporarily_unavailable)
    monkeypatch.setattr(engine, 'process_one', process_and_stop)
    engine.wake = Mock()
    engine.run()
    assert engine.wake.wait.call_args_list[0].args == (5,)
    assert engine.loop_error is None
    assert store.one('SELECT status FROM events WHERE id=?', (event['id'],))['status'] == 'accepted'
    assert time.time() - store.get_setting('worker_heartbeat') < 5


def test_provider_error_during_storage_failure_does_not_escape(sandbox, monkeypatch):
    engine, store = sandbox.extensions['engine'], sandbox.extensions['store']
    real_write = store.set_setting

    def failed_warning_write(key, value):
        if key == 'reconcile_warning':
            raise sqlite3.OperationalError('disk is full')
        return real_write(key, value)

    def provider_failure():
        engine.stopped.set()
        raise MetaError('Instagram is temporarily unavailable.', 'retry')

    monkeypatch.setattr(store, 'set_setting', failed_warning_write)
    monkeypatch.setattr(engine, 'process_one', provider_failure)
    engine.wake = Mock()
    engine.run()
    assert engine.loop_error == 'Instagram is temporarily unavailable.'
    engine.wake.wait.assert_called_once_with(5)


def test_health_reports_database_failure(sandbox, client, monkeypatch):
    store = sandbox.extensions['store']
    monkeypatch.setattr(store, 'one', Mock(side_effect=sqlite3.OperationalError('disk I/O error')))
    response = client.get('/healthz')
    assert response.status_code == 503
    assert response.json['database'] == 'unavailable'


def test_health_checks_worker_liveness_progress_and_recovery(sandbox, monkeypatch):
    monkeypatch.setattr('replylane.engine.Engine.start', lambda self: None)
    app = create_app(sandbox.extensions['settings'], start_worker=True)
    engine, store = app.extensions['engine'], app.extensions['store']
    client = app.test_client()
    store.set_setting('worker_heartbeat', time.time())
    assert client.get('/healthz').status_code == 503
    engine.thread = Mock()
    engine.thread.is_alive.return_value = True
    assert client.get('/healthz').status_code == 200
    store.set_setting('worker_heartbeat', time.time() - 600)
    assert client.get('/healthz').status_code == 503
    store.set_setting('worker_heartbeat', time.time())
    engine.loop_error = 'Storage unavailable'
    assert client.get('/healthz').status_code == 503
    engine.loop_error = None
    assert client.get('/healthz').status_code == 200
    engine.thread.is_alive.return_value = False
    assert client.get('/healthz').status_code == 503
