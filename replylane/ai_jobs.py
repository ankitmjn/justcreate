"""Bounded, workspace scoped AI suggestions. Jobs never save or approve scripts."""
import hashlib
import json
import queue
import re
import threading
import time
import uuid

from .invoices import InvoiceError

SCHEMA = '''CREATE TABLE IF NOT EXISTS reel_ai_jobs (
 id TEXT PRIMARY KEY, deal_id TEXT NOT NULL REFERENCES deals(id) ON DELETE CASCADE, request_key TEXT NOT NULL,
 fingerprint TEXT NOT NULL, action TEXT NOT NULL, payload BLOB NOT NULL,
 result BLOB, status TEXT NOT NULL, error TEXT, error_status INTEGER,
 created_at REAL NOT NULL, updated_at REAL NOT NULL,
 UNIQUE(deal_id,request_key));'''


class AIJobs:
    def __init__(self, workers=16, pending=64):
        self.lock = threading.RLock()
        self.queue = queue.Queue(maxsize=workers+pending)
        self.limit = workers+pending
        self.active = {}
        self.threads = []
        self.worker_count = workers
        self.stopped = threading.Event()

    def register(self, service):
        with service.store.connect() as db:
            db.executescript(SCHEMA)
            # An interrupted request may already have spent provider tokens.
            # Keep its failure visible; only an explicit new request retries it.
            db.execute("UPDATE reel_ai_jobs SET status='failed',error=?,error_status=503,updated_at=? WHERE status IN ('queued','running')",
                       ('Drafting was interrupted by a restart. Your saved work is unchanged. Try again.', time.time()))

    def start(self):
        if not self.threads:
            for i in range(self.worker_count):
                thread = threading.Thread(target=self.run, name='justcreate-ai-'+str(i), daemon=True)
                self.threads.append(thread)
                thread.start()

    def submit(self, service, deal_id, action, body, request_key=None):
        service.validate_ai(deal_id, action, body)
        raw = json.dumps(body, sort_keys=True)
        if len(raw.encode()) > 65536:
            raise InvoiceError('This AI request is too large.', 413)
        request_key = request_key or uuid.uuid4().hex
        if not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', request_key):
            raise InvoiceError('Use a valid request identifier.')
        fingerprint = hashlib.sha256((action+raw).encode()).hexdigest()
        owner = str(service.store.path)
        key = (owner, deal_id)
        with self.lock:
            if self.stopped.is_set():
                raise InvoiceError('Drafting is stopping. Your saved work is unchanged. Try again shortly.', 503)
            with service.store.connect() as db:
                old = db.execute('SELECT * FROM reel_ai_jobs WHERE deal_id=? AND request_key=?', (deal_id, request_key)).fetchone()
                if old:
                    if old['fingerprint'] != fingerprint:
                        raise InvoiceError('This request identifier was already used for different details.', 409)
                    return dict(job_id=old['id'], status=old['status'], requires_review=True, saved=False)
                if key in self.active:
                    raise InvoiceError('An AI suggestion for this deal is already in progress.', 409)
                if len(self.active) >= self.limit or sum(k[0] == owner for k in self.active) >= 2:
                    raise InvoiceError('Drafting is busy. Your saved work is unchanged. Try again shortly.', 503)
                now = time.time()
                db.execute("DELETE FROM reel_ai_jobs WHERE status IN ('done','failed') AND (updated_at<? OR id IN (SELECT id FROM reel_ai_jobs WHERE status IN ('done','failed') ORDER BY updated_at DESC LIMIT -1 OFFSET 19))", (now-900,))
                ident = uuid.uuid4().hex
                db.execute('INSERT INTO reel_ai_jobs VALUES (?,?,?,?,?,?,NULL,\'queued\',NULL,NULL,?,?)',
                           (ident, deal_id, request_key, fingerprint, action, service.invoices.pack(body), now, now))
            self.active[key] = ident
            self.queue.put_nowait((service, deal_id, ident, action, body, now))
            self.start()
        return dict(job_id=ident, status='queued', requires_review=True, saved=False)

    def read(self, service, deal_id, ident):
        row = service.store.one('SELECT * FROM reel_ai_jobs WHERE id=? AND deal_id=?', (ident, deal_id))
        if not row or time.time()-row['updated_at'] > 900:
            raise InvoiceError('This suggestion is no longer available. Your saved versions are unchanged.', 404)
        service.validate_ai(deal_id, row['action'], service.invoices.unpack(row['payload']))
        if row['status'] == 'failed':
            raise InvoiceError(row['error'], row['error_status'])
        if row['status'] == 'done':
            return dict(status='done', result=service.invoices.unpack(row['result']), requires_review=True, saved=False)
        if time.time()-row['created_at'] > 210:
            raise InvoiceError('Drafting did not finish in time. Your saved work is unchanged. Try again.', 503)
        return dict(job_id=ident, status=row['status'], requires_review=True, saved=False)

    def run(self):
        while not self.stopped.is_set():
            try:
                item = self.queue.get(timeout=.5)
            except queue.Empty:
                continue
            service, deal_id, ident, action, body, created = item
            try:
                if self.stopped.is_set() or time.time()-created > 120:
                    raise InvoiceError('Drafting could not start in time. Your saved work is unchanged. Try again.', 503)
                service.store.execute("UPDATE reel_ai_jobs SET status='running',updated_at=? WHERE id=?", (time.time(), ident))
                service.validate_ai(deal_id, action, body)
                result = service.generate(deal_id, body) if action == 'generate' else service.suggest(deal_id, body, action)
                service.validate_ai(deal_id, action, body)
                service.store.execute("UPDATE reel_ai_jobs SET status='done',result=?,updated_at=? WHERE id=?",
                                      (service.invoices.pack(result), time.time(), ident))
            except Exception as exc:
                error = str(exc) if isinstance(exc, InvoiceError) else 'AI drafting could not finish. Your saved work is unchanged. Try again.'
                status = exc.status if isinstance(exc, InvoiceError) else 503
                try:
                    service.store.execute("UPDATE reel_ai_jobs SET status='failed',error=?,error_status=?,updated_at=? WHERE id=?",
                                          (error, status, time.time(), ident))
                except Exception:
                    # Persisted running state is repaired on process restart.
                    pass
            finally:
                with self.lock:
                    self.active.pop((str(service.store.path), deal_id), None)
                self.queue.task_done()

    def stop(self):
        self.stopped.set()
