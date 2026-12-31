"""Exercise production HTTP limits, not only Flask's in process test client."""
import threading

import requests
from waitress import create_server
from waitress import wasyncore

from replylane import __main__ as entrypoint
from replylane.invoice_extract import MAX_UPLOAD


def test_real_http_accepts_six_mb_invoice_but_keeps_other_requests_small(sandbox, monkeypatch):
    monkeypatch.setattr(entrypoint, 'serve', create_server)
    server = entrypoint.serve_app(sandbox, '127.0.0.1', 0)
    stopped = threading.Event()
    def run():
        while not stopped.is_set():
            wasyncore.loop(timeout=0.1, count=1, map=server._map)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    session = requests.Session()
    session.trust_env = False
    session.headers['Host'] = 'localhost'
    base = 'http://127.0.0.1:' + str(server.effective_port)
    try:
        token = session.get(base + '/api/session', timeout=5).json()['csrf']
        session.headers['X-CSRF-Token'] = token
        monkeypatch.setattr('replylane.invoice_extract.read_pdf', lambda raw: ('Bill to: Test Agency\nAmount: INR 5000', False))
        raw = b'%PDF-1.7\n' + b' ' * (MAX_UPLOAD - 9)
        response = session.post(base + '/api/invoices/extract',
            files={'attachment': ('billing.pdf', raw, 'application/pdf')},
            data={'message': 'Description: One Reel'}, timeout=15)
        assert response.status_code == 200
        assert response.json()['requires_review'] is True
        assert response.json()['fields']['client_name'] == 'Test Agency'
        assert session.get(base + '/api/invoices', timeout=5).json()['invoices'] == []
        response = session.post(base + '/api/invoices/calculate', json={'source': 'x' * (2 * 1024 * 1024)}, timeout=10)
        assert response.status_code == 413
    finally:
        session.close()
        stopped.set()
        server.pull_trigger()
        thread.join(timeout=5)
        server.task_dispatcher.shutdown()
        server.close()
