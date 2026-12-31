"""Isolated HTTP providers with a durable, deliberately non deduplicating ledger."""
import json
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from pathlib import Path
from replylane.reel_content import continuous, starter
from common import ORIGIN

DB = '/persist/provider.sqlite3'
Path('/persist').mkdir(exist_ok=True)
with sqlite3.connect(DB) as db:
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY, kind TEXT, account TEXT, item TEXT, at REAL, outcome TEXT)')

def record(kind, account, item, outcome='accepted'):
    with sqlite3.connect(DB, timeout=30) as db:
        db.execute('INSERT INTO calls(kind,account,item,at,outcome) VALUES (?,?,?,?,?)',
                   (kind, account, item, time.time(), outcome))

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def reply(self, data, code=200):
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        try: self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError): pass

    def do_GET(self):
        path = urlparse(self.path).path.strip('/')
        if path == 'ledger':
            with sqlite3.connect(DB, timeout=30) as db:
                db.row_factory = sqlite3.Row
                return self.reply([dict(r) for r in db.execute('SELECT * FROM calls')])
        time.sleep(.05)
        if path.endswith('/subscriptions'):
            return self.reply({'data': [dict(object='instagram', active=True,
                callback_url=ORIGIN + '/webhooks/instagram',
                fields=[{'name': x} for x in ('comments','messages','messaging_postbacks')])]})
        if path.endswith('/subscribed_apps'):
            return self.reply({'data': [dict(app_id='capacity-app',
                subscribed_fields=['comments','messages','messaging_postbacks'])]})
        if '/' in path:
            return self.reply({'data': []})
        return self.reply(dict(id=path, username='synthetic_creator', timestamp=time.time()))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))))
        path = urlparse(self.path).path.strip('/')
        if path == 'ai':
            provider = body['provider']
            supplied = json.loads(body['prompt'])
            b = supplied['brief']
            fail = provider == 'claude' and b.get('creator_notes') == 'force fallback'
            time.sleep(5)
            record('ai', provider, b['language'], '503' if fail else 'valid')
            if fail:
                return self.reply({'error': 'synthetic upstream overload'}, 503)
            value = continuous(starter(b), keep_shots=False)
            raw = json.dumps({k: value[k] for k in ('text','caption','disclosure')})
            if provider == 'claude':
                return self.reply({'stop_reason':'end_turn', 'content':[{'type':'text','text':raw}]})
            return self.reply({'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':raw}]}]})
        if path.endswith('/messages'):
            account, item = path.split('/')[0], body['recipient']['comment_id']
            time.sleep(.1)
            record('send', account, item)
            # Acceptance is durable before confirmation, modelling an uncertain
            # external result if the application is killed during this delay.
            if item.startswith('crash-'):
                time.sleep(12)
            return self.reply({'message_id': 'synthetic-' + item})
        self.reply({'error':'unexpected synthetic endpoint'}, 400)

ThreadingHTTPServer(('0.0.0.0', 18051), Handler).serve_forever()
