"""Run the existing private pilot under launchd without changing its data or keys."""
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / 'data/live-pilot'
STATUS = RUNTIME / 'status.json'
TUNNEL_LOG = RUNTIME / 'tunnel-recovery.log'


def alive(pid, expected):
    if not isinstance(pid, int) or pid <= 1:
        return False
    result = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'stat=,command='],
                            capture_output=True, text=True, timeout=5)
    return result.returncode == 0 and not result.stdout.strip().startswith('Z') and expected in result.stdout


def save(status):
    status.pop('password', None)
    temporary = STATUS.with_suffix('.next.json')
    temporary.write_text(json.dumps(status, indent=2))
    temporary.replace(STATUS)


def start_app(url):
    credentials = json.loads((RUNTIME / 'credentials.json').read_text())
    env = {key: os.environ[key] for key in ('PATH', 'HOME', 'TMPDIR', 'LANG') if key in os.environ}
    env.update(APP_MODE='live', APP_BASE_URL=url, ADMIN_PASSWORD=credentials['password'],
               APP_SECRET=credentials['secret'], HOST='127.0.0.1', PORT='8042',
               DATA_DIR=str(RUNTIME / 'workspace'), META_APP_ID='', META_APP_SECRET='',
               META_CONFIG_ID='', META_VERIFY_TOKEN=credentials['verify_token'], PYTHONUNBUFFERED='1')
    with (RUNTIME / 'app.log').open('a') as log:
        return subprocess.Popen([str(ROOT / '.venv-live/bin/python'), '-m', 'replylane'],
                                cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)


def stop_process(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main():
    os.umask(0o077)
    lock = (RUNTIME / 'service.lock').open('a')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    status = json.loads(STATUS.read_text())
    previous_url = status.get('url')
    app = tunnel = awake = None
    tunnel_pid = None
    url = None
    recovery = RUNTIME / 'recovery-tunnel.json'
    if recovery.exists():
        saved = json.loads(recovery.read_text())
        if alive(saved.get('pid'), str(ROOT / 'data/preview-tools/cloudflared')):
            matches = re.findall(r'https://[a-z0-9-]+\.trycloudflare\.com', TUNNEL_LOG.read_text())
            if matches:
                tunnel_pid, url = saved['pid'], matches[-1]
    if alive(status.get('app_pid'), '-m replylane'):
        raise RuntimeError('An existing application is already running; refusing a duplicate.')

    def shutdown(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        awake = subprocess.Popen(['/usr/bin/caffeinate', '-i', '-w', str(os.getpid())],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        while True:
            if not alive(tunnel_pid, str(ROOT / 'data/preview-tools/cloudflared')):
                stop_process(app)
                app = None
                if tunnel:
                    tunnel.poll()
                if TUNNEL_LOG.exists():
                    TUNNEL_LOG.replace(TUNNEL_LOG.with_suffix('.previous.log'))
                with TUNNEL_LOG.open('w') as log:
                    tunnel = subprocess.Popen([str(ROOT / 'data/preview-tools/cloudflared'), 'tunnel',
                        '--config', str(RUNTIME / 'tunnel.yml'), '--no-autoupdate',
                        '--url', 'http://127.0.0.1:8042', '--metrics', '127.0.0.1:0'],
                        cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
                tunnel_pid = tunnel.pid
                deadline = time.monotonic() + 90
                url = None
                while time.monotonic() < deadline and tunnel.poll() is None:
                    matches = re.findall(r'https://[a-z0-9-]+\.trycloudflare\.com', TUNNEL_LOG.read_text())
                    if matches:
                        url = matches[-1]
                        break
                    time.sleep(1)
                if not url:
                    stop_process(tunnel)
                    status.update(running=False, tunnel_error='Tunnel connection unavailable; retrying.')
                    save(status)
                    time.sleep(20)
                    continue
                recovery.write_text(json.dumps({'pid': tunnel_pid, 'log': str(TUNNEL_LOG)}))
            if app is None or app.poll() is not None:
                app = start_app(url)
                status.update(running=True, url=url, app_pid=app.pid, tunnel_pid=tunnel_pid,
                              controller_pid=os.getpid(), expires_at=None,
                              hosting='mac-mini-launchd', last_app_restart_at=time.time())
                status.pop('tunnel_error', None)
                if previous_url != url:
                    status.update(callback_update_required=True, previous_url=previous_url)
                save(status)
                print('JustCreate started at ' + url, flush=True)
                time.sleep(10)
            time.sleep(5)
    finally:
        stop_process(app)
        stop_process(tunnel)
        if tunnel is None and alive(tunnel_pid, str(ROOT / 'data/preview-tools/cloudflared')):
            os.kill(tunnel_pid, signal.SIGTERM)
        stop_process(awake)
        status.update(running=False)
        save(status)
        lock.close()


if __name__ == '__main__':
    main()
