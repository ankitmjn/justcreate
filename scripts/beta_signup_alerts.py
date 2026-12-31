"""Read completed JustCreate registrations and track each alert channel separately."""
import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import unicodedata
from zoneinfo import ZoneInfo


PILOT = Path(__file__).resolve().parents[1] / 'data' / 'live-pilot'
CHANNELS = ('codex', 'email')
LOCAL_TIME = ZoneInfo('America/New_York')


def clean(value):
    # Keep user input on a single line, without hidden direction controls.
    return ' '.join(''.join(c for c in value if unicodedata.category(c) != 'Cf').split())


def completed(pilot):
    path = pilot / 'workspace' / 'beta' / 'accounts.sqlite3'
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT u.id, u.name, u.email, u.created_at, d.instagram
            FROM users u LEFT JOIN signup_details d ON d.user_id = u.id
            WHERE EXISTS (
                SELECT 1 FROM audit a WHERE a.subject = u.id
                AND a.action IN ('shared_signup', 'joined')
            )
            ORDER BY u.created_at, u.id
        """).fetchall()
    result = {}
    for row in rows:
        key = 'JC' + hashlib.sha256(row['id'].encode()).hexdigest()[:16]
        result[key] = {
            'event': key,
            'name': clean(row['name']),
            'registered': datetime.fromtimestamp(row['created_at'], LOCAL_TIME).strftime('%b %d, %Y %I:%M %p %Z'),
            'instagram': '@' + clean(row['instagram']) if row['instagram'] else None,
        }
        if not row['instagram']:
            result[key]['contact_for_handle'] = clean(row['email'])
    return result


def check(pilot, channel=None, event=None, *, only=None):
    if only is not None and only not in CHANNELS:
        raise ValueError('Unknown alert channel.')
    signups = completed(pilot)
    if channel is not None and (channel not in CHANNELS or event not in signups):
        raise ValueError('Unknown alert channel or registration.')
    directory = pilot / 'signup-alerts'
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / 'receipts.sqlite3'
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        path.chmod(0o600)
        db.execute("""CREATE TABLE IF NOT EXISTS receipts (
            event TEXT NOT NULL, channel TEXT NOT NULL, recorded_at REAL NOT NULL,
            PRIMARY KEY (event, channel))""")
        if channel is not None:
            db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?,?)', (event, channel, time.time()))
            return {'recorded': channel, 'event': event}
        receipts = set(db.execute('SELECT event, channel FROM receipts'))
    result = []
    for key, item in signups.items():
        pending = [c for c in CHANNELS if (only is None or c == only) and (key, c) not in receipts]
        if pending:
            result.append(dict(item, pending=pending))
    return result


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    pending = commands.add_parser('pending')
    pending.add_argument('channel', nargs='?', choices=CHANNELS)
    sent = commands.add_parser('sent')
    sent.add_argument('channel', choices=CHANNELS)
    sent.add_argument('event')
    args = parser.parse_args()
    response = check(PILOT, only=args.channel) if args.action == 'pending' else check(PILOT, args.channel, args.event)
    print(json.dumps(response, ensure_ascii=False))
