"""Bounded local health recovery and daily SQLite snapshots for the Mac pilot."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import time
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'data/live-pilot'


def read_json(path):
    try:
        value = path.read_text()
        data = json.loads(value)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(path, data):
    temporary = path.with_suffix('.next.json')
    temporary.write_text(json.dumps(data, indent=2))
    temporary.chmod(0o600)
    temporary.replace(path)


def check_health(url):
    parsed = urlparse(url or '')
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        return {'healthy': False, 'reason': 'configuration', 'http': None}
    request = Request('http://127.0.0.1:8042/healthz', headers={'Host': parsed.netloc})
    try:
        # Local checks must not depend on internet access or an ambient proxy.
        with build_opener(ProxyHandler({})).open(request, timeout=8) as response:
            payload = json.loads(response.read(16384))
            ok = isinstance(payload, dict) and all(payload.get(k) == 'ok' for k in ('status', 'database', 'worker'))
            return {'healthy': ok, 'reason': 'ok' if ok else 'degraded', 'http': response.status}
    except HTTPError as error:
        return {'healthy': False, 'reason': 'degraded' if error.code >= 500 else 'configuration', 'http': error.code}
    except (OSError, ValueError):
        return {'healthy': False, 'reason': 'unreachable', 'http': None}


def process_matches(pid, expected, parent=None):
    if type(pid) is not int or pid <= 1:
        return False
    result = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'ppid=,stat=,command='],
                            capture_output=True, text=True, timeout=5)
    fields = result.stdout.strip().split(None, 2)
    return (result.returncode == 0 and len(fields) == 3 and not fields[1].startswith('Z')
            and fields[2] == expected and (parent is None or fields[0] == str(parent)))


def recovery_action(status, health, state, now):
    """Require repeated local failures; never restart for an external API quota."""
    pid = status.get('app_pid')
    if state.get('app_pid') != pid:
        state.update(app_pid=pid, consecutive_failures=0)
        state.pop('termination_requested_at', None)
    state.update(checked_at=now, health=health)
    if health['healthy'] or health['reason'] == 'configuration':
        state['consecutive_failures'] = 0
        state.pop('termination_requested_at', None)
        return None
    if not status.get('running') or now - status.get('last_app_restart_at', now) < 180:
        state['consecutive_failures'] = 0
        return None
    state['consecutive_failures'] = state.get('consecutive_failures', 0) + 1
    requested = state.get('termination_requested_at')
    if requested and now - requested >= 60:
        return signal.SIGKILL
    if (not requested and state['consecutive_failures'] >= 3
            and now - state.get('last_recovery_at', 0) >= 900):
        return signal.SIGTERM
    return None


def recover(status, health, state, now):
    action = recovery_action(status, health, state, now)
    if action is None:
        return
    python = str(ROOT / '.venv-live/bin/python')
    supervisor = status.get('controller_pid')
    if not process_matches(supervisor, python + ' ' + str(ROOT / 'scripts/run_pilot.py')):
        state['recovery_error'] = 'supervisor_not_running'
        return
    if not process_matches(status.get('app_pid'), python + ' -m replylane', supervisor):
        state['recovery_error'] = 'application_identity_changed'
        return
    os.kill(status['app_pid'], action)
    state.update(last_recovery_at=now, last_recovery_signal=int(action), consecutive_failures=0)
    state.pop('recovery_error', None)
    if action == signal.SIGTERM:
        state['termination_requested_at'] = now
    else:
        state.pop('termination_requested_at', None)


def snapshot(workspace, destination, now):
    """Each SQLite copy is consistent, including committed WAL transactions."""
    workspace, destination = workspace.resolve(), destination.resolve()
    if destination.is_relative_to(workspace) or workspace.is_relative_to(destination):
        raise ValueError('Workspace and backup directories must be separate siblings')
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.chmod(0o700)
    with (destination.parent / ('.' + destination.name + '.snapshot.lock')).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _snapshot(workspace, destination, now)


def _snapshot(workspace, destination, now):
    name = datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%d')
    final = destination / name
    if (final / 'manifest.json').is_file():
        return final
    sources = sorted(workspace.rglob('*'))
    if any(source.is_symlink() for source in sources):
        raise OSError('Workspace backup does not follow symlinks')
    # Include WAL in the estimate, reserve space for ongoing app writes and allow
    # growth while copying. Never delete the last good backup to make room.
    reserve = 256 * 1024 ** 2
    estimate = sum(source.stat().st_size for source in sources if source.is_file()) * 2
    if shutil.disk_usage(destination).free < reserve + estimate:
        raise OSError('Not enough free space for a pilot backup')
    temporary = destination / ('.pending-' + name)
    if temporary.exists():
        shutil.rmtree(temporary)
    temporary.mkdir(mode=0o700)
    files = []
    deadline = time.monotonic() + 90
    def progress(status, remaining, total):
        if time.monotonic() > deadline:
            raise TimeoutError('Backup exceeded its time budget')
        if shutil.disk_usage(destination).free < reserve:
            raise OSError('Backup stopped to preserve space for the app')
    try:
        for source in sources:
            progress(None, None, None)
            if source.is_symlink():
                raise OSError('Workspace backup does not follow symlinks')
            if not source.is_file() or source.name.endswith(('-wal', '-shm', '-journal')):
                continue
            relative = source.relative_to(workspace)
            target = temporary / relative
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if source.suffix == '.sqlite3':
                with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as src:
                    with closing(sqlite3.connect(target)) as dst:
                        src.backup(dst, pages=256, progress=progress, sleep=0.05)
                        if dst.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                            raise ValueError('Backup database integrity check failed')
                        dst.execute('PRAGMA journal_mode=DELETE')
            else:
                shutil.copyfile(source, target)
            target.chmod(0o600)
            files.append(str(relative))
        if not files:
            raise ValueError('No workspace files to back up')
        save(temporary / 'manifest.json', {'created_at': now, 'files': files,
             'keys_included': False, 'consistency': 'per_database_online_snapshot'})
        temporary.replace(final)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    completed = sorted(p for p in destination.iterdir()
                       if p.is_dir() and (p / 'manifest.json').is_file()
                       and len(p.name) == 10 and p.name[4] == '-' and p.name[7] == '-')
    for old in completed[:-7]:
        shutil.rmtree(old)
    return final


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backup-only', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    with (RUNTIME / 'maintenance.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        status = read_json(RUNTIME / 'status.json')
        state = read_json(RUNTIME / 'maintenance-status.json')
        now = time.time()
        if not args.backup_only:
            health = check_health(status.get('url'))
            try:
                recover(status, health, state, now)
            except (OSError, subprocess.SubprocessError):
                state['recovery_error'] = 'process_recovery_failed'
            save(RUNTIME / 'maintenance-status.json', state)
        if now - state.get('last_backup_at', 0) >= 86400 or args.backup_only:
            try:
                backup = snapshot(RUNTIME / 'workspace', RUNTIME / 'backups', now)
                state.update(last_backup_at=now, backup_directory=str(backup), backup_error=None)
            except (OSError, ValueError, sqlite3.Error) as error:
                state['backup_error'] = type(error).__name__
        save(RUNTIME / 'maintenance-status.json', state)
        print(json.dumps({key: state.get(key) for key in ('checked_at', 'health', 'last_recovery_at',
              'recovery_error', 'last_backup_at', 'backup_error')}), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
