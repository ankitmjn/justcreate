"""Invitation and session registry. Creator content lives outside this database."""
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

CAPACITY = 20
AGREEMENT_VERSION = '2026-12-05'
SESSION_SECONDS = 8 * 3600


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def email_address(value):
    if not isinstance(value, str) or len(value) > 254:
        raise ValueError('Enter a valid email address.')
    value = value.strip().lower()
    if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value):
        raise ValueError('Enter a valid email address.')
    return value


def password_hash(password):
    if not isinstance(password, str) or not 14 <= len(password) <= 256:
        raise ValueError('Choose a password with 14 to 256 characters.')
    # PBKDF2 is available on both supported Python runtimes, including Python 3.9.
    return generate_password_hash(password, method='pbkdf2:sha256:1000000')


def instagram_handle(value):
    handle = value.strip() if isinstance(value, str) else ''
    if handle.startswith('@'):
        handle = handle[1:]
    if (not re.fullmatch(r'[a-zA-Z0-9_.]{1,30}', handle)
            or handle.startswith('.') or handle.endswith('.') or '..' in handle):
        raise ValueError('Enter your Instagram username, for example @yourname.')
    return handle.lower()


def reserved_places(db, now):
    return db.execute('''SELECT (SELECT count(*) FROM users) + (SELECT count(*) FROM invitations
        WHERE user_id IS NULL AND used_at IS NULL AND revoked_at IS NULL AND expires_at>?)''', (now,)).fetchone()[0]


def create_creator(db, email, name, hashed, agreement, now):
    if agreement is not True:
        raise ValueError('Confirm that you agree to participate in the private beta as a tester.')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError('Enter your name, up to 80 characters.')
    user_id = secrets.token_hex(16)
    db.execute('INSERT INTO users VALUES (?,?,?,?,1,?,?,?)',
               (user_id, email, name.strip(), hashed, now, AGREEMENT_VERSION, now))
    return user_id


class Accounts:
    def __init__(self, directory, signup_key):
        self.signup_key = signup_key
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        self.path = self.directory / 'accounts.sqlite3'
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                    password_hash TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL, agreement_version TEXT NOT NULL,
                    agreement_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS invitations (
                    id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
                    email TEXT NOT NULL, name TEXT NOT NULL, user_id TEXT,
                    created_at REAL NOT NULL, expires_at REAL NOT NULL, used_at REAL, revoked_at REAL);
                CREATE TABLE IF NOT EXISTS signup_link (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    nonce TEXT NOT NULL, enabled INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS public_signup (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), nonce TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS signup_details (
                    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    instagram TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                    created_at REAL NOT NULL, expires_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts (key TEXT NOT NULL, at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS recent_attempts ON attempts(key,at);
                CREATE TABLE IF NOT EXISTS audit (
                    id INTEGER PRIMARY KEY, action TEXT NOT NULL, subject TEXT NOT NULL, at REAL NOT NULL);
            ''')
        self.path.chmod(0o600)
        self.dummy_hash = generate_password_hash(secrets.token_urlsafe(32), method='pbkdf2:sha256:1000000')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(str(self.path), timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def users(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute('''SELECT id,email,name,enabled,created_at,
                agreement_version,agreement_at,instagram FROM users
                LEFT JOIN signup_details ON signup_details.user_id=users.id ORDER BY created_at''')]

    def user(self, user_id):
        return next((row for row in self.users() if row['id'] == user_id), None)

    def invitations(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute('SELECT id,email,name,user_id,created_at,expires_at,used_at,revoked_at FROM invitations ORDER BY created_at DESC')]

    def _link_token(self, row):
        # The registry stores a nonce. Only the operator can retrieve the signed link.
        return hmac.new(self.signup_key, row['nonce'].encode(), hashlib.sha256).hexdigest()[:32]

    @staticmethod
    def _signup_status(db):
        # A public opt in applies only to the current generation of the link.
        return db.execute('''SELECT s.nonce, s.enabled, p.nonce IS NOT NULL AS public
            FROM signup_link s LEFT JOIN public_signup p ON p.nonce=s.nonce
            WHERE s.singleton=1''').fetchone()

    def signup_link(self, action=None):
        with self.connect() as db:
            if action is not None:
                if action not in ('open', 'public', 'pause', 'replace'):
                    raise ValueError('Choose a signup link action.')
                db.execute('BEGIN IMMEDIATE')
                if action == 'replace':
                    db.execute('DELETE FROM public_signup')
                    db.execute('INSERT OR REPLACE INTO signup_link VALUES (1,?,1)', (secrets.token_hex(16),))
                elif action in ('open', 'public'):
                    db.execute('INSERT OR IGNORE INTO signup_link VALUES (1,?,1)', (secrets.token_hex(16),))
                    db.execute('UPDATE signup_link SET enabled=1')
                    if action == 'public':
                        db.execute('INSERT OR REPLACE INTO public_signup SELECT singleton,nonce FROM signup_link')
                else:
                    db.execute('UPDATE signup_link SET enabled=0')
                db.execute('INSERT INTO audit(action,subject,at) VALUES (?,?,?)',
                           ('signup_' + action, 'shared_link', time.time()))
            row = self._signup_status(db)
            return (self._link_token(row) if row and row['enabled'] else None,
                    bool(row and row['public']))

    def check_signup(self, db, token):
        row = self._signup_status(db)
        if (not row or not row['enabled'] or not isinstance(token, str) or not token.isascii()
                or not ((row['public'] and token == '') or hmac.compare_digest(self._link_token(row), token))):
            raise ValueError('This signup link is inactive. Ask the person who invited you for the current link.')
        if reserved_places(db, time.time()) >= CAPACITY:
            raise ValueError('All 20 beta places are taken. Check back with the person who invited you.')

    def signup(self, token, email, name, instagram, password, agreement):
        email = email_address(email)
        handle = instagram_handle(instagram)
        with self.connect() as db:
            self.check_signup(db, token)
        hashed = password_hash(password)
        # Recheck both the link and capacity under the same lock as personal invites.
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check_signup(db, token)
            now = time.time()
            if (db.execute('SELECT 1 FROM users WHERE email=?', (email,)).fetchone()
                    or db.execute('''SELECT 1 FROM invitations WHERE email=? AND user_id IS NULL
                        AND used_at IS NULL AND revoked_at IS NULL AND expires_at>?''', (email, now)).fetchone()):
                raise ValueError('This email is already registered or reserved. Sign in or use your personal invitation.')
            uid = create_creator(db, email, name, hashed, agreement, now)
            db.execute('INSERT INTO signup_details(user_id,instagram) VALUES (?,?)', (uid, handle))
            db.execute('INSERT INTO audit(action,subject,at) VALUES (?,?,?)', ('shared_signup', uid, now))
            return uid

    def invite(self, email, name, user_id=None):
        email = email_address(email)
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise ValueError('Enter the creator’s name, up to 80 characters.')
        now, token, invite_id = time.time(), secrets.token_urlsafe(32), secrets.token_hex(16)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            user = db.execute('SELECT * FROM users WHERE email=?', (email,)).fetchone()
            if user_id:
                if not user or user['id'] != user_id or not user['enabled']:
                    raise ValueError('Choose an active creator account.')
                db.execute('UPDATE invitations SET revoked_at=? WHERE user_id=? AND used_at IS NULL', (now, user_id))
            else:
                if user:
                    raise ValueError('This email already has a creator account.')
                if db.execute('SELECT 1 FROM invitations WHERE email=? AND used_at IS NULL AND revoked_at IS NULL AND expires_at>?', (email, now)).fetchone():
                    raise ValueError('This creator already has a pending invitation. Revoke it before creating another.')
                if reserved_places(db, now) >= CAPACITY:
                    raise ValueError('All 20 beta places are reserved. Revoke an unused invitation to free a place.')
            db.execute('INSERT INTO invitations VALUES (?,?,?,?,?,?,?,NULL,NULL)',
                       (invite_id, digest(token), email, name.strip(), user_id, now, now + (3600 if user_id else 7 * 86400)))
            db.execute('INSERT INTO audit(action,subject,at) VALUES (?,?,?)', ('reset_created' if user_id else 'invite_created', invite_id, now))
        return token

    def accept(self, token, email, name, password, agreement):
        email = email_address(email)
        if not isinstance(token, str) or not 20 <= len(token) <= 200:
            raise ValueError('This invitation is invalid or has expired.')
        hashed = password_hash(password)
        now = time.time()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            invite = db.execute('SELECT * FROM invitations WHERE token_hash=? AND used_at IS NULL AND revoked_at IS NULL AND expires_at>?', (digest(token), now)).fetchone()
            if not invite or invite['email'] != email:
                raise ValueError('This invitation is invalid or has expired.')
            user_id = invite['user_id']
            if user_id:
                if not db.execute('SELECT 1 FROM users WHERE id=? AND enabled=1', (user_id,)).fetchone():
                    raise ValueError('This invitation is invalid or has expired.')
                db.execute('UPDATE users SET password_hash=? WHERE id=?', (hashed, user_id))
                db.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
            else:
                user_id = create_creator(db, email, name, hashed, agreement, now)
            db.execute('UPDATE invitations SET used_at=? WHERE id=?', (now, invite['id']))
            db.execute('INSERT INTO audit(action,subject,at) VALUES (?,?,?)', ('password_reset' if invite['user_id'] else 'joined', user_id, now))
        return user_id

    def authenticate(self, email, password):
        try:
            email = email_address(email)
        except ValueError:
            email = ''
        with self.connect() as db:
            user = db.execute('SELECT * FROM users WHERE email=?', (email,)).fetchone()
        password = password if isinstance(password, str) and len(password) <= 256 else ''
        valid = check_password_hash(user['password_hash'] if user else self.dummy_hash, password)
        return user['id'] if valid and user and user['enabled'] else None

    def start_session(self, user_id):
        token, now = secrets.token_urlsafe(32), time.time()
        with self.connect() as db:
            db.execute('DELETE FROM sessions WHERE expires_at<?', (now,))
            db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (digest(token), user_id, now, now + SESSION_SECONDS))
        return token

    def session_user(self, token):
        if not isinstance(token, str) or not 20 <= len(token) <= 200:
            return None
        with self.connect() as db:
            row = db.execute('''SELECT u.id,u.email,u.name,u.enabled FROM sessions s JOIN users u ON u.id=s.user_id
                                WHERE s.token_hash=? AND s.expires_at>? AND u.enabled=1''', (digest(token), time.time())).fetchone()
        return dict(row) if row else None

    def logout(self, token):
        with self.connect() as db:
            db.execute('DELETE FROM sessions WHERE token_hash=?', (digest(token or ''),))

    def revoke_invite(self, invite_id):
        with self.connect() as db:
            db.execute('UPDATE invitations SET revoked_at=? WHERE id=? AND used_at IS NULL', (time.time(), invite_id))

    def suspend(self, user_id):
        with self.connect() as db:
            if not db.execute('UPDATE users SET enabled=0 WHERE id=?', (user_id,)).rowcount:
                raise ValueError('Creator account not found.')
            db.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
            db.execute('UPDATE invitations SET revoked_at=? WHERE user_id=?', (time.time(), user_id))
            db.execute('INSERT INTO audit(action,subject,at) VALUES (?,?,?)', ('suspended', user_id, time.time()))

    def throttle(self, key, limit=10):
        now = time.time()
        # Hash identifiers so failed attempts do not accumulate raw email addresses or IPs.
        key = digest(key)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM attempts WHERE at<?', (now - 600,))
            count = db.execute('SELECT COUNT(*) FROM attempts WHERE key=?', (key,)).fetchone()[0]
            if count >= limit:
                return False
            db.execute('INSERT INTO attempts VALUES (?,?)', (key, now))
        return True

    def resume(self, user_id):
        with self.connect() as db:
            if not db.execute('UPDATE users SET enabled=1 WHERE id=?', (user_id,)).rowcount:
                raise ValueError('Creator account not found.')
            db.execute('INSERT INTO audit(action,subject,at) VALUES (?,?,?)', ('resumed', user_id, time.time()))
