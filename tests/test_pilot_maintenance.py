import json
from contextlib import closing
import signal
import sqlite3
from unittest.mock import Mock

import pytest

from scripts import pilot_maintenance as maintenance


def running():
    return {'running': True, 'app_pid': 42, 'controller_pid': 41, 'last_app_restart_at': 1000}


def bad_health():
    return {'healthy': False, 'reason': 'unreachable', 'http': None}


def test_recovery_requires_three_failures_and_cools_down():
    state = {}
    assert maintenance.recovery_action(running(), bad_health(), state, 2000) is None
    assert maintenance.recovery_action(running(), bad_health(), state, 2060) is None
    assert maintenance.recovery_action(running(), bad_health(), state, 2120) == signal.SIGTERM
    state.update(last_recovery_at=2120, consecutive_failures=0)
    for now in [2180, 2240, 2300]:
        assert maintenance.recovery_action(running(), bad_health(), state, now) is None


def test_startup_configuration_and_healthy_app_do_not_restart():
    for health, now in [(bad_health(), 1100),
                        ({'healthy': False, 'reason': 'configuration'}, 2000),
                        ({'healthy': True, 'reason': 'ok'}, 2000)]:
        state = {'app_pid': 42, 'consecutive_failures': 10}
        assert maintenance.recovery_action(running(), health, state, now) is None
        assert state['consecutive_failures'] == 0


def test_new_process_resets_old_failures_and_termination():
    state = {'app_pid': 40, 'consecutive_failures': 10, 'termination_requested_at': 1900}
    assert maintenance.recovery_action(running(), bad_health(), state, 2000) is None
    assert state['consecutive_failures'] == 1
    assert 'termination_requested_at' not in state


def test_process_identity_checked_before_termination(monkeypatch):
    kill = Mock()
    monkeypatch.setattr(maintenance.os, 'kill', kill)
    monkeypatch.setattr(maintenance, 'process_matches', lambda *args: False)
    state = {'app_pid': 42, 'consecutive_failures': 2}
    maintenance.recover(running(), bad_health(), state, 2000)
    kill.assert_not_called()
    assert state['recovery_error'] == 'supervisor_not_running'


def test_graceful_recovery_escalates_only_same_stuck_process(monkeypatch):
    kill = Mock()
    monkeypatch.setattr(maintenance.os, 'kill', kill)
    monkeypatch.setattr(maintenance, 'process_matches', lambda *args: True)
    state = {'app_pid': 42, 'consecutive_failures': 2}
    maintenance.recover(running(), bad_health(), state, 2000)
    kill.assert_called_once_with(42, signal.SIGTERM)
    maintenance.recover(running(), bad_health(), state, 2030)
    assert kill.call_count == 1
    maintenance.recover(running(), bad_health(), state, 2060)
    assert kill.call_args.args == (42, signal.SIGKILL)


def test_health_uses_local_origin_and_configured_host(monkeypatch):
    response = Mock()
    response.status = 200
    response.read.return_value = b'{"status":"ok","database":"ok","worker":"ok"}'
    opened = Mock()
    opened.__enter__ = Mock(return_value=response)
    opened.__exit__ = Mock(return_value=False)
    opener = Mock()
    opener.open.return_value = opened
    monkeypatch.setattr(maintenance, 'build_opener', lambda *args: opener)
    assert maintenance.check_health('https://example.com')['healthy']
    request = opener.open.call_args.args[0]
    assert request.full_url == 'http://127.0.0.1:8042/healthz'
    assert request.headers['Host'] == 'example.com'
    assert maintenance.check_health('')['reason'] == 'configuration'


def test_online_backup_includes_wal_and_restores_independently(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'meta-setup.enc').write_bytes(b'encrypted setup')
    (tmp_path / 'credentials.json').write_text('private key stays separate')
    with closing(sqlite3.connect(workspace / 'live.sqlite3')) as live:
        live.execute('PRAGMA journal_mode=WAL')
        live.execute('CREATE TABLE sample(value TEXT)')
        live.execute("INSERT INTO sample VALUES ('committed record')")
        live.commit()
        copy = maintenance.snapshot(workspace, tmp_path / 'backups', 1700000000)
        with closing(sqlite3.connect(copy / 'live.sqlite3')) as restored:
            assert restored.execute('SELECT value FROM sample').fetchone()[0] == 'committed record'
            assert restored.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert not (copy / 'credentials.json').exists()
    assert not (copy / 'live.sqlite3-wal').exists()
    assert (copy / 'live.sqlite3').stat().st_mode & 0o777 == 0o600
    assert copy.stat().st_mode & 0o777 == 0o700
    assert json.loads((copy / 'manifest.json').read_text())['keys_included'] is False


def test_backup_reuses_same_day_and_keeps_seven_completed_snapshots(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'meta-setup.enc').write_bytes(b'encrypted')
    destination = tmp_path / 'backups'
    first = maintenance.snapshot(workspace, destination, 1700000000)
    assert maintenance.snapshot(workspace, destination, 1700000010) == first
    for day in range(1, 9):
        maintenance.snapshot(workspace, destination, 1700000000 + day * 86400)
    assert len(list(destination.iterdir())) == 7
    assert not first.exists()


def test_failed_snapshot_preserves_previous_completed_copy(tmp_path):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'meta-setup.enc').write_bytes(b'encrypted')
    destination = tmp_path / 'backups'
    first = maintenance.snapshot(workspace, destination, 1700000000)
    (workspace / 'broken.sqlite3').write_bytes(b'not a database')
    with pytest.raises(sqlite3.Error):
        maintenance.snapshot(workspace, destination, 1700086400)
    assert list(destination.iterdir()) == [first]
