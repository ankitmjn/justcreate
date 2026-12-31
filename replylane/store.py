import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .comment_delivery import repair_legacy_failures, sync_public_replies
from .rate_limits import migrate_quota_settings


SCHEMA = '''
CREATE TABLE IF NOT EXISTS account (
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  id TEXT NOT NULL, username TEXT NOT NULL, business_id TEXT,
  token TEXT, expires_at REAL, status TEXT NOT NULL DEFAULT 'connected',
  detail TEXT NOT NULL DEFAULT '', connected_at REAL NOT NULL,
  checked_at REAL, subscribed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS media (
  id TEXT PRIMARY KEY, caption TEXT NOT NULL, kind TEXT NOT NULL,
  image_url TEXT, permalink TEXT, published_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
  id TEXT PRIMARY KEY, media_id TEXT NOT NULL UNIQUE REFERENCES media(id),
  keywords TEXT NOT NULL, match_mode TEXT NOT NULL, message TEXT NOT NULL,
  link TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
  activated_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY, account_id TEXT NOT NULL, comment_id TEXT NOT NULL,
  media_id TEXT NOT NULL, sender_id TEXT NOT NULL, username TEXT NOT NULL,
  comment TEXT NOT NULL, created_at REAL NOT NULL, received_at REAL NOT NULL,
  rule_id TEXT, rule_activated_at REAL, message TEXT,
  status TEXT NOT NULL, detail TEXT NOT NULL, source TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL NOT NULL,
  started_at REAL, accepted_at REAL, message_id TEXT,
  UNIQUE(account_id, comment_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_reply_per_person_post
ON events(account_id, media_id, sender_id)
WHERE status IN ('queued','retry','sending','blocked','unknown','accepted','resolved');
CREATE INDEX IF NOT EXISTS event_queue ON events(status,next_attempt_at);
CREATE TABLE IF NOT EXISTS attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL,
  account_id TEXT NOT NULL, attempted_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS rate_window ON attempts(account_id,attempted_at);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
'''


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(SCHEMA)
            # Additive migration preserves connected accounts and existing automations.
            for table, columns in {
                'rules': {'require_follow': 'INTEGER NOT NULL DEFAULT 0',
                          'demo_rule': 'INTEGER NOT NULL DEFAULT 0',
                          'dm_share_enabled': 'INTEGER NOT NULL DEFAULT 0',
                          'dm_share_enabled_at': 'REAL',
                          'public_reply_enabled': 'INTEGER NOT NULL DEFAULT 0',
                          'public_reply_options': "TEXT NOT NULL DEFAULT '[]'",
                          'follow_copy': "TEXT NOT NULL DEFAULT '{}'"},
                'events': {'require_follow': 'INTEGER NOT NULL DEFAULT 0',
                           'demo_revision': "TEXT NOT NULL DEFAULT ''",
                           'earlier_preview_id': 'TEXT',
                           'follow_copy': "TEXT NOT NULL DEFAULT '{}'",
                           'flow_step': "TEXT NOT NULL DEFAULT 'reply'",
                           'last_interaction_at': 'REAL', 'follow_verified_at': 'REAL',
                           'follow_response': "TEXT NOT NULL DEFAULT '{}'",
                           'follow_prompt_sent_at': 'REAL',
                           'follow_check_count': 'INTEGER NOT NULL DEFAULT 0'},
            }.items():
                existing = {row['name'] for row in db.execute('PRAGMA table_info(' + table + ')')}
                for name, definition in columns.items():
                    if name not in existing:
                        db.execute('ALTER TABLE ' + table + ' ADD COLUMN ' + name + ' ' + definition)
            db.execute('''CREATE TABLE IF NOT EXISTS follow_interactions (
                id TEXT PRIMARY KEY, event_id TEXT NOT NULL, happened_at REAL NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0)''')
            db.execute('CREATE INDEX IF NOT EXISTS pending_interactions ON follow_interactions(consumed,event_id)')
            # Retire the reminder limit without replaying scheduled checks or messages.
            # Keep the additive v12 columns for compatibility with existing databases.
            db.execute("""UPDATE events SET status='waiting',detail=?,attempts=0,
                next_attempt_at=0,follow_response='{}'
                WHERE require_follow=1 AND flow_step='check' AND (
                    (status='retry' AND detail=?) OR
                    (status='failed' AND detail IN (?,?)))""", (
                'Not following yet. Follow reminder and buttons sent. Details are withheld.',
                'Instagram has not confirmed the follow yet. Rechecking shortly without sending another reminder.',
                'Instagram still could not confirm this follow after three checks. No more reminders were sent. Review the conversation in Instagram.',
                'Follow verification needs review. Repeat reminder protection is enabled. Check this conversation in Instagram.'))
            db.execute('DROP INDEX IF EXISTS one_reply_per_person_post')
            db.execute('''CREATE UNIQUE INDEX one_reply_per_person_post ON events(account_id,media_id,sender_id)
                WHERE status IN ('queued','retry','sending','blocked','unknown','accepted','resolved','waiting')
                OR (require_follow=1 AND flow_step!='opening')''')
            db.execute('''CREATE TABLE IF NOT EXISTS public_replies (
                event_id TEXT PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
                text TEXT NOT NULL,status TEXT NOT NULL,detail TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,next_attempt_at REAL NOT NULL,
                started_at REAL,accepted_at REAL,reply_id TEXT)''')
            db.execute('CREATE INDEX IF NOT EXISTS public_reply_queue ON public_replies(status,next_attempt_at)')
            db.execute('''CREATE TABLE IF NOT EXISTS earlier_previews (
                id TEXT PRIMARY KEY, account_id TEXT NOT NULL, rule_id TEXT NOT NULL,
                media_id TEXT NOT NULL, rule_version TEXT NOT NULL,
                created_at REAL NOT NULL, expires_at REAL NOT NULL,
                comments TEXT NOT NULL DEFAULT '[]', cursor TEXT,
                pages INTEGER NOT NULL DEFAULT 0, complete INTEGER NOT NULL DEFAULT 0,
                limited INTEGER NOT NULL DEFAULT 0, confirmed_at REAL, result TEXT)''')
            preview_columns = {row['name'] for row in db.execute('PRAGMA table_info(earlier_previews)')}
            for name, definition in {'filter_keywords': 'TEXT', 'filter_revision': "TEXT NOT NULL DEFAULT ''",
                                     'action': "TEXT NOT NULL DEFAULT 'private_reply'", 'invite_text': "TEXT NOT NULL DEFAULT ''"}.items():
                if name not in preview_columns:
                    db.execute('ALTER TABLE earlier_previews ADD COLUMN ' + name + ' ' + definition)
            db.execute('''CREATE TABLE IF NOT EXISTS dm_requests (
                id TEXT PRIMARY KEY, account_id TEXT NOT NULL, sender_id TEXT NOT NULL,
                happened_at REAL NOT NULL, text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
                event_id TEXT, response TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at REAL NOT NULL, started_at REAL, message_id TEXT, detail TEXT NOT NULL DEFAULT '')''')
            db.execute('CREATE INDEX IF NOT EXISTS dm_request_queue ON dm_requests(status,next_attempt_at)')
            # Retain legacy picker records for activity history and deletion cascades.
            # No new sessions or pages are created by the application.
            db.execute('''CREATE TABLE IF NOT EXISTS dm_picker_sessions (
                id TEXT PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
                account_id TEXT NOT NULL, sender_id TEXT NOT NULL,
                happened_at REAL NOT NULL, options TEXT NOT NULL, selected_event_id TEXT)''')
            db.execute('CREATE INDEX IF NOT EXISTS dm_picker_person ON dm_picker_sessions(account_id,sender_id,happened_at)')
            db.execute('''CREATE TABLE IF NOT EXISTS dm_picker_pages (
                event_id TEXT PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
                session_id TEXT NOT NULL REFERENCES dm_picker_sessions(id) ON DELETE CASCADE,
                offset INTEGER NOT NULL, shown TEXT NOT NULL DEFAULT '[]', next_offset INTEGER,
                UNIQUE(session_id,offset))''')
            db.execute("""UPDATE events SET status='skipped',
                detail='The Reel picker was removed. This pending menu was cancelled.',next_attempt_at=0
                WHERE source='dm_picker' AND status IN ('queued','retry','blocked','failed','waiting')""")
            # Interrupted sends retain their uncertainty and are never replayed.
            db.execute("""UPDATE events SET status='unknown',
                detail='The Reel picker was removed during an unconfirmed send. Check the conversation. It will not be resent.'
                WHERE source='dm_picker' AND status='sending'""")
            db.execute('''CREATE TABLE IF NOT EXISTS meta_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,started_at REAL NOT NULL,completed_at REAL NOT NULL,
                endpoint TEXT NOT NULL,method TEXT NOT NULL,sending INTEGER NOT NULL,
                duration_ms INTEGER NOT NULL,status_code INTEGER,usage TEXT NOT NULL DEFAULT '{}')''')
            db.execute('CREATE INDEX IF NOT EXISTS meta_request_time ON meta_requests(completed_at)')
            repair_legacy_failures(db)
            sync_public_replies(db)
            migrate_quota_settings(db)
            db.execute('''CREATE TABLE IF NOT EXISTS demo_config (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision TEXT NOT NULL,
                account_id TEXT NOT NULL, media_id TEXT NOT NULL, rule_id TEXT NOT NULL,
                app_id TEXT NOT NULL,
                username TEXT NOT NULL, sender_id TEXT NOT NULL DEFAULT '',
                verified_at REAL, verify_after REAL NOT NULL, enabled INTEGER NOT NULL DEFAULT 0,
                activated_at REAL, status TEXT NOT NULL DEFAULT 'awaiting_identity')''')
            db.execute('''CREATE TABLE IF NOT EXISTS demo_receipts (
                account_id TEXT NOT NULL, comment_id TEXT NOT NULL, media_id TEXT NOT NULL,
                sender_id TEXT NOT NULL, username TEXT NOT NULL, revision TEXT NOT NULL,
                received_at REAL NOT NULL, purpose TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                actual_time REAL, comment TEXT, event_id TEXT,
                PRIMARY KEY(account_id,comment_id))''')
            db.execute('PRAGMA user_version=16')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(str(self.path), timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
            db.commit()
            if db.total_changes:
                registry = getattr(self, 'app_quota_registry', None)
                if registry:
                    registry.refresh(self, db)
                observer = getattr(self, 'commit_observer', None)
                if observer:
                    observer(db)
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def one(self, sql, args=()):
        with self.connect() as db:
            row = db.execute(sql, args).fetchone()
            return dict(row) if row else None

    def all(self, sql, args=()):
        with self.connect() as db:
            return [dict(row) for row in db.execute(sql, args).fetchall()]

    def execute(self, sql, args=()):
        with self.connect() as db:
            return db.execute(sql, args).rowcount

    def get_setting(self, key, default=None):
        registry = getattr(self, 'app_quota_registry', None)
        from .rate_limits import SHARED_KEYS
        if registry and key in SHARED_KEYS:
            return registry.setting(self, key, default)
        row = self.one('SELECT value FROM settings WHERE key=?', (key,))
        return json.loads(row['value']) if row else default

    def set_setting(self, key, value):
        self.execute('INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     (key, json.dumps(value)))

    def seed_sandbox(self):
        now = time.time()
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO account (singleton,id,username,status,connected_at,checked_at,subscribed) VALUES (1,'sandbox-account','yourstudio','connected',?,?,1)", (now, now))
            for identifier, caption, kind, image, age in [
                ('sample-edit', 'The everyday edit. A few favourites worth sharing. Comment LINK for the details.', 'VIDEO', '/static/post-edit.svg', 1),
                ('sample-morning', 'A slower kind of morning. Comment ROUTINE for my little ritual.', 'IMAGE', '/static/post-morning.svg', 3),
                ('sample-guide', 'Your next creative chapter. Comment GUIDE for the free workbook.', 'CAROUSEL_ALBUM', '/static/post-guide.svg', 5),
            ]:
                db.execute('INSERT OR IGNORE INTO media VALUES (?,?,?,?,?,?)',
                           (identifier, caption, kind, image, '', now - age * 86400))
