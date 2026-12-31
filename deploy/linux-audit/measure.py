"""Measure isolated Docker containers using counters, not resource limit estimates."""
import argparse
import concurrent.futures
import http.client
import json
import socket
import subprocess
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'data/linux-validation-20261231'
COMPOSE = ['docker', 'compose', '-f', 'deploy/linux-audit/compose.yaml']


class DockerHTTP(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost', timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def main():
    global OUT, COMPOSE
    parser = argparse.ArgumentParser()
    parser.add_argument('--railway', action='store_true')
    parser.add_argument('--output', default='data/linux-validation-20261231')
    parser.add_argument('--soak-seconds', type=int, default=0)
    args = parser.parse_args()
    OUT = ROOT / args.output
    if args.railway:
        COMPOSE = ['docker', 'compose', '-f', 'deploy/linux-audit/compose.railway.yaml']
    OUT.mkdir(parents=True, exist_ok=True)
    context = json.loads(subprocess.check_output(['docker', 'context', 'inspect'], text=True))[0]
    sock = context['Endpoints']['docker']['Host'].removeprefix('unix://')

    def api(path):
        conn = DockerHTTP(sock)
        try:
            conn.request('GET', path)
            response = conn.getresponse()
            assert response.status == 200, response.status
            return json.loads(response.read())
        finally:
            conn.close()

    info = api('/info')
    # Test images inherit Compose image labels, so labels alone can accidentally
    # select the separate regression runner. Resolve actual service IDs instead.
    containers = {name: subprocess.check_output(COMPOSE + ['ps', '-q', name], cwd=ROOT, text=True).strip()
                  for name in (('app', 'ocr') if args.railway else ('app', 'ai', 'ocr'))}
    assert all(containers.values()), containers
    result = {'environment': {k: info.get(k) for k in ('Architecture', 'NCPU', 'MemTotal', 'ServerVersion')},
              'profile': 'hosted_haiku' if args.railway else 'legacy_local_qwen',
              'hosted_api_responses_simulated': args.railway, 'workspaces': 5, 'containers': containers, 'phases': [], 'started_at': time.time(),
              'limitations': ['Local ARM Linux VM, not a Railway billing measurement.',
                              'No live Meta, Gmail or hosted script API requests; no production data.',
                              'Provider adapters and approval paths covered separately by offline regression tests.']}
    stop = threading.Event()
    phase = {'name': 'startup'}
    samples = []
    health = []

    def sample_service(service, ident):
        s = api(f'/containers/{ident}/stats?stream=false&one-shot=true')
        memory = s['memory_stats']
        stats = memory.get('stats', {})
        raw = memory.get('usage', 0)
        inactive = stats.get('inactive_file', stats.get('total_inactive_file', 0))
        return {'service': service, 'cpu_ns': s['cpu_stats']['cpu_usage']['total_usage'],
                'raw_bytes': raw, 'working_bytes': max(0, raw - inactive),
                'inactive_file_bytes': inactive,
                'network_tx_bytes': sum(n.get('tx_bytes', 0) for n in s.get('networks', {}).values())}

    def monitor():
        with (OUT / 'samples.jsonl').open('w') as f, concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            while not stop.is_set():
                started = time.monotonic()
                try:
                    services = list(pool.map(lambda pair: sample_service(*pair), containers.items()))
                    row = {'time': time.time(), 'phase': phase['name'], 'services': services}
                    samples.append(row)
                    f.write(json.dumps(row) + '\n')
                    f.flush()
                except Exception as exc:
                    f.write(json.dumps({'time': time.time(), 'error': type(exc).__name__}) + '\n')
                    f.flush()
                stop.wait(max(0.1, 2 - (time.monotonic() - started)))

    def monitor_health():
        while not stop.is_set():
            start = time.monotonic()
            conn = http.client.HTTPConnection('127.0.0.1', 18040, timeout=5)
            try:
                conn.request('GET', '/healthz', headers={'Host': 'benchmark.local'})
                response = conn.getresponse()
                body = json.loads(response.read())
                health.append({'time': time.time(), 'phase': phase['name'], 'status': response.status,
                               'elapsed_ms': round((time.monotonic() - start) * 1000, 2), 'body': body})
            except Exception as exc:
                health.append({'time': time.time(), 'phase': phase['name'], 'error': type(exc).__name__})
            finally:
                conn.close()
            stop.wait(1)

    def run(name, action=None, duration=0):
        phase['name'] = name
        before = {name: sample_service(name, ident) for name, ident in containers.items()}
        began = time.time()
        print(json.dumps({'phase': name, 'state': 'started'}), flush=True)
        row = {'name': name, 'started_at': began}
        if action:
            try:
                completed = subprocess.run(COMPOSE + ['exec', '-T', '--user', '10001:10001', 'app', 'python', '/app/audit_workload.py', action],
                                           cwd=ROOT, capture_output=True, text=True, timeout=660)
                row.update(returncode=completed.returncode, output=completed.stdout, errors=completed.stderr)
            except subprocess.TimeoutExpired:
                row.update(returncode=-1, errors='Workload exceeded 660 seconds. Container child may still be active.')
        if duration:
            time.sleep(duration)
        after = {name: sample_service(name, ident) for name, ident in containers.items()}
        row['cpu_counters'] = {name: {'start_ns': before[name]['cpu_ns'], 'end_ns': after[name]['cpu_ns']} for name in containers}
        row['ended_at'] = time.time()
        row['duration_seconds'] = row['ended_at'] - began
        result['phases'].append(row)
        (OUT / 'measurements.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps({'phase': name, 'state': 'finished', 'seconds': round(row['duration_seconds'], 2),
                          'returncode': row.get('returncode'), 'output': row.get('output')}), flush=True)

    threads = [threading.Thread(target=monitor), threading.Thread(target=monitor_health)]
    for t in threads: t.start()
    try:
        run('idle_before', duration=60)
        run('web_burst', action='web')
        run('ocr', action='ocr')
        run('ai', action='hosted' if args.railway else 'ai')
        run('idle_after_ai', duration=60)
        run('concurrent_ai_ocr', action='hosted_concurrent' if args.railway else 'concurrent')
        run('idle_after_all', duration=60)
        run('backup', action='backup')
        if args.soak_seconds:
            run('soak', duration=args.soak_seconds)
    finally:
        stop.set()
        for t in threads: t.join(timeout=15)
        result['finished_at'] = time.time()
        result['final_container_states'] = {name: api(f'/containers/{ident}/json')['State'] for name, ident in containers.items()}
        result['health_samples'] = health
        for p in result['phases']:
            selected = [s for s in samples if s['phase'] == p['name']]
            if not selected: continue
            p['services'] = {}
            for name in containers:
                entries = [next(x for x in s['services'] if x['service'] == name) for s in selected]
                p['services'][name] = {
                    'mean_working_mib': sum(e['working_bytes'] for e in entries) / len(entries) / 2**20,
                    'peak_working_mib': max(e['working_bytes'] for e in entries) / 2**20,
                    'mean_raw_mib': sum(e['raw_bytes'] for e in entries) / len(entries) / 2**20,
                    'peak_raw_mib': max(e['raw_bytes'] for e in entries) / 2**20,
                    'cpu_seconds': (p['cpu_counters'][name]['end_ns'] - p['cpu_counters'][name]['start_ns']) / 1e9,
                    'sample_span_seconds': p['duration_seconds']}
        (OUT / 'measurements.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps({'measurement_finished': True, 'workload_exits_ok': all(p.get('returncode', 0) == 0 for p in result['phases']), 'result_file': str(OUT / 'measurements.json')}), flush=True)


if __name__ == '__main__': main()
