"""Give live interactions prompt service without abandoning queued catchup work."""
import json
import math


POLICY_KEY = 'send_queue_policy_v1'
RECENT_AT_UPGRADE = 15 * 60
LIVE_BURST = 3


def _save(db, value):
    db.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
               (POLICY_KEY, json.dumps(value)))


def policy(db, now):
    row = db.execute('SELECT value FROM settings WHERE key=?', (POLICY_KEY,)).fetchone()
    try:
        value = json.loads(row['value']) if row else None
    except (ValueError, TypeError):
        value = None
    if (not isinstance(value, dict) or type(value.get('live_since')) not in (int, float)
            or not math.isfinite(value['live_since']) or not 0 <= value['live_since'] <= now):
        value = {'live_since': max(0, now - RECENT_AT_UPGRADE), 'live_claims': 0}
        _save(db, value)
    elif type(value.get('live_claims')) is not int or not 0 <= value['live_claims'] <= LIVE_BURST:
        value['live_claims'] = 0
        _save(db, value)
    return value


def next_event(db, now, earlier_ready):
    saved = policy(db, now)
    # The cutoff persists across restarts. A new live comment keeps its lane
    # while waiting through a provider pause; it never ages behind the old queue.
    live = """(flow_step='check' OR source='demo_webhook' OR
        (source IN ('webhook','dm_share') AND earlier_preview_id IS NULL
         AND received_at>=? AND created_at>=?))"""
    # After three live claims, one ready older job gets the next slot. When
    # either lane is empty, the other uses every available slot without waiting.
    ranks = (0, 1, 2, 3) if saved['live_claims'] >= LIVE_BURST else (3, 0, 1, 2)
    row = db.execute(f'''SELECT *,{live} AS _queue_live FROM events
        WHERE status IN ('queued','retry') AND source!='older_invite' AND next_attempt_at<=?
          AND (source!='earlier_comments' OR flow_step='check' OR ?<=?)
        ORDER BY CASE WHEN NOT _queue_live THEN ? WHEN flow_step='check' THEN ?
                      WHEN source='demo_webhook' THEN ? ELSE ? END,received_at,id LIMIT 1''',
                     (saved['live_since'], saved['live_since'], now, earlier_ready, now, *ranks)).fetchone()
    return row, saved


def record_claim(db, event, saved):
    # Called in the existing atomic claim transaction, after quota and rule
    # checks. Retries keep their deadline; disabled or uncertain jobs never enter.
    saved = dict(saved)
    saved['live_claims'] = min(LIVE_BURST, saved['live_claims'] + 1) if event['_queue_live'] else 0
    _save(db, saved)
