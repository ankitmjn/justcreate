"""Synthetic Linux validation. Never mount the live workspace or provider keys."""
import concurrent.futures
import io
import http.client
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from reportlab.lib.pdfencrypt import StandardEncryption


def seed():
    from replylane.beta import create_beta_app
    from replylane.config import Settings
    app = create_beta_app(Settings.from_env(), start_worker=False)
    try:
        for i in range(4):
            email = f'linux-benchmark-{i}@example.com'
            if any(u['email'] == email for u in app.accounts.users()):
                continue
            token = app.accounts.invite(email, f'Synthetic Creator {i}')
            uid = app.accounts.accept(token, email, f'Synthetic Creator {i}',
                                      'Synthetic-only-password-123', True)
            app.workspace_app(app.accounts.user(uid))
        print(json.dumps({'seeded_workspaces': 1 + len(app.accounts.users())}), flush=True)
    finally:
        app.stop()


def fixtures():
    image = Image.new('RGB', (1400, 1800), 'white')
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=42)
    lines = ['INVOICE', 'Bill to: Aster Agency', 'Brand: Example Brand',
             'Description: One Instagram Reel', 'Amount: INR 12000',
             'Invoice date: 31 December 2026', 'Payment terms: 30 days']
    for i, line in enumerate(lines):
        draw.text((80, 100 + 110 * i), line, font=font, fill='black')
    png = io.BytesIO()
    image.save(png, 'PNG')

    def pdf(scanned=False, pages=1, encrypted=False):
        output = io.BytesIO()
        c = canvas.Canvas(output, encrypt=StandardEncryption('synthetic-password') if encrypted else None)
        for _ in range(pages):
            if scanned:
                c.drawImage(ImageReader(image), 20, 40, width=550, height=710)
            else:
                for i, line in enumerate(lines):
                    c.drawString(40, 780 - 25 * i, line)
            c.showPage()
        c.save()
        return output.getvalue()

    return {'text_pdf': ('pdf', pdf()), 'image': ('image', png.getvalue()),
            'scanned_pdf': ('pdf', pdf(True, 2)), 'ten_page_scan': ('pdf', pdf(True, 10)),
            'encrypted_pdf': ('pdf', pdf(encrypted=True)), 'eleven_pages': ('pdf', pdf(pages=11)),
            'oversized': ('image', b'x' * (6 * 1024**2 + 1))}


def ocr():
    from replylane.invoice_extract import read_pdf, read_screenshot
    from replylane.invoices import InvoiceError
    results = []
    for name, (kind, raw) in fixtures().items():
        start = time.monotonic()
        expected_rejection = name in {'encrypted_pdf', 'eleven_pages', 'oversized'}
        try:
            text, uncertain = (read_pdf if kind == 'pdf' else read_screenshot)(raw)
            passed = not expected_rejection and '12000' in text and 'Aster' in text
            row = {'case': name, 'ok': passed, 'characters': len(text), 'uncertain': uncertain}
        except InvoiceError as exc:
            row = {'case': name, 'ok': expected_rejection, 'error': str(exc)}
        row['elapsed_seconds'] = round(time.monotonic() - start, 3)
        results.append(row)
        print(json.dumps(row), flush=True)
    return results


def ai():
    from replylane.local_ai import LocalBrandAssistant, LocalAIError
    cases = [
        'Hello from Glow Studio. A paid campaign: 1 Reel. Budget INR 25,000. Due 15 December.',
        'Hi creator, Aster Agency wants to book you for a paid collaboration for Example Bottle: 1 Instagram Reel and 2 Stories. Budget INR 12000. Can you share your rates?',
        'Your order has shipped. Use SAVE20 for 20 percent off your next purchase. Shop now.'
    ]
    results = []
    for i, source in enumerate(cases):
        start = time.monotonic()
        try:
            result = LocalBrandAssistant().analyze(source, creator_name='Synthetic Creator')
            passed = result['requires_review'] and not result['can_auto_send']
            passed = passed and result['is_campaign_request'] is (i < 2)
            row = {'case': i, 'ok': passed, 'campaign': result['is_campaign_request'],
                   'review_required': result['requires_review'], 'can_auto_send': result['can_auto_send'],
                   'metrics': result.get('metrics')}
        except LocalAIError as exc:
            row = {'case': i, 'ok': False, 'code': exc.code, 'error': str(exc)}
        row['elapsed_seconds'] = round(time.monotonic() - start, 3)
        results.append(row)
        print(json.dumps(row), flush=True)
    return results


def backup():
    sys.path.insert(0, '/app/scripts')
    from pilot_maintenance import snapshot
    root = snapshot(Path(os.getenv('DATA_DIR', '/app/data')), Path(os.getenv('APP_BACKUP_DIR', '/app/backups')), time.time())
    checks = []
    for p in root.rglob('*.sqlite3'):
        with sqlite3.connect(str(p)) as db:
            checks.append(db.execute('PRAGMA quick_check').fetchone()[0] == 'ok')
    print(json.dumps({'backup_database_count': len(checks), 'all_integrity_checks_passed': all(checks)}))


def web():
    def request(i):
        conn = http.client.HTTPConnection('127.0.0.1', 8040, timeout=10)
        start = time.monotonic()
        try:
            conn.request('GET', ['/healthz', '/api/session', '/owner'][i % 3], headers={'Host': 'benchmark.local'})
            response = conn.getresponse()
            response.read()
            return response.status, time.monotonic() - start
        finally:
            conn.close()
    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(request, range(600)))
    latencies = sorted(row[1] for row in rows)
    print(json.dumps({'requests': len(rows), 'successes': sum(r[0] == 200 for r in rows),
                      'elapsed_seconds': time.monotonic() - start, 'p95_ms': latencies[int(.95 * len(rows))] * 1000}))



def hosted():
    # Transport only is simulated. Production selection, request validation,
    # parsing and review flags run unchanged. Never load real credentials here.
    from unittest.mock import patch
    from replylane import enquiry_ai
    from replylane.brands import configured_assistant
    calls = []
    def transport(key, system, message, examples, limit, deadline):
        time.sleep(.25)
        calls.append(limit)
        if system == enquiry_ai.INTRO_SYSTEM:
            raw = json.dumps({'headline':'a fashion creator sharing everyday inspiration'})
        elif system == enquiry_ai.DRAFT_SYSTEM:
            raw = 'Could you share the campaign brief?'
        else:
            raw = json.dumps(dict(is_campaign_request=True, reason_quote='paid campaign',
                                 brand='Glow Studio', budget='INR 25,000', deliverables='1 Reel', deadline='15 December'))
        return raw, {'input_tokens':500, 'output_tokens':80}
    start = time.monotonic()
    with patch.dict(os.environ, {'ANTHROPIC_API_KEY':'synthetic-benchmark-only', 'ENQUIRY_AI_PROVIDER':'haiku'}), patch.object(enquiry_ai, 'request', transport):
        assistant = configured_assistant()
        for _ in range(30):
            result = assistant.analyze('Hello from Glow Studio. A paid campaign: 1 Reel. Budget INR 25,000. Due 15 December.')
            assert result['provider'] == 'claude_haiku' and result['requires_review'] and not result['can_auto_send']
        for _ in range(3):
            result = assistant.introduce('fashion')
            assert result['requires_review'] and not result['can_auto_send']
    print(json.dumps({'case':'hosted_haiku', 'analyses':30, 'introductions':3, 'simulated_api_requests':len(calls),
                      'live_provider_calls':0, 'ok':True, 'elapsed_seconds':time.monotonic()-start}), flush=True)

if __name__ == '__main__':
    action = sys.argv[1]
    if action == 'seed': seed()
    elif action == 'ocr': ocr()
    elif action == 'ai': ai()
    elif action == 'hosted': hosted()
    elif action == 'backup': backup()
    elif action == 'web': web()
    elif action in ('concurrent', 'hosted_concurrent'):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(hosted if action == 'hosted_concurrent' else ai), pool.submit(ocr)]
            for future in futures: future.result()
    else: raise SystemExit('Unknown synthetic workload')
