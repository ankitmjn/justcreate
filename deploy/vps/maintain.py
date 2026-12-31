"""Host timer: bounded app recovery and daily online backups. Never logs secrets."""
import json
import os
from pathlib import Path
import subprocess
import time

STATE = Path('/var/lib/justcreate/maintenance.json')
COMPOSE = ['docker', 'compose', '--env-file', '/etc/justcreate/domain.env',
           '-f', '/opt/justcreate/deploy/vps/compose.yaml']


def should_restart(state, health, now):
    state['unhealthy_checks'] = state.get('unhealthy_checks', 0) + 1 if health == 'unhealthy' else 0
    return (state['unhealthy_checks'] >= 3
            and now - state.get('last_restart', 0) >= 900)


def run(command, timeout=15):
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=timeout).stdout.strip()


def main():
    os.umask(0o077)
    try:
        state = json.loads(STATE.read_text())
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    now = time.time()
    try:
        container = run(COMPOSE + ['ps', '-q', 'app'])
        if not container or '\n' in container:
            raise ValueError('Expected one app container')
        info = json.loads(run(['docker', 'inspect', '--format', '{{json .State}}', container]))
        health = info.get('Health', {}).get('Status', 'unknown')
        state['health'] = health
        if should_restart(state, health, now):
            run(COMPOSE + ['restart', 'app'], timeout=45)
            state.update(last_restart=now, unhealthy_checks=0)
        if health == 'healthy' and now - state.get('last_backup', 0) >= 86400:
            run(COMPOSE + ['exec', '-T', 'app', 'python', '/app/scripts/vps_backup.py'], timeout=110)
            state['last_backup'] = now
        state.pop('error', None)
    except Exception as error:
        state['error'] = type(error).__name__
    state['checked_at'] = now
    temporary = STATE.with_suffix('.next')
    temporary.write_text(json.dumps(state))
    temporary.replace(STATE)
    print(json.dumps(state))


if __name__ == '__main__':
    main()
