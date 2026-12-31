"""Bounded, resumable comment recovery. Live webhook work has priority."""
import time
from collections import deque

from . import rate_limits
from .meta import MetaError


def reconcile(engine):
    from .engine import timestamp
    store = engine.store
    if engine.cooling_down('comments') or not engine.config.live:
        return
    account = store.one("SELECT * FROM account WHERE singleton=1 AND status='connected'")
    if not account:
        return
    rules = store.all('SELECT * FROM rules WHERE active=1 AND demo_rule=0 ORDER BY id')
    state = store.get_setting('comment_scan_progress', {})
    if state.get('account') != account['id']:
        state = {'account': account['id']}
    previous = state.get('rules', {})
    progress = {rule['id']: previous.get(rule['id'], {}) for rule in rules}
    for rule in rules:
        if progress[rule['id']].get('generation') != rule['activated_at']:
            progress[rule['id']] = {'generation': rule['activated_at'], 'page': 0, 'after': None}
    state['rules'] = progress
    ids = [rule['id'] for rule in rules]
    if state.get('last_rule') in ids:
        start = ids.index(state['last_rule']) + 1
        rules = rules[start:] + rules[:start]
    pending = deque(rules)
    token = engine.meta.decrypt(account['token'])
    pages = 0
    while pending and pages < rate_limits.reconciliation_pages(store):
        engine.service_follow_actions()
        if engine.cooling_down('comments') or engine.stopped.is_set():
            break
        # A notification can arrive while a page is in flight. Drain live work
        # before spending the rest of this scan's budget.
        def live_work():
            return store.one("""SELECT 1 FROM events WHERE source IN ('webhook','dm_share')
                AND status IN ('queued','retry') AND next_attempt_at<=? LIMIT 1""", (time.time(),))
        if live_work() and not engine.cooling_down('messages'):
            engine.process_one()
            engine.process_public_reply()
            engine.heartbeat()
            if ((live_work() and not engine.cooling_down('messages'))
                    or engine.cooling_down('comments') or engine.stopped.is_set()):
                break
        rule = pending.popleft()
        current = store.one('SELECT active,activated_at FROM rules WHERE id=?', (rule['id'],))
        if not current or not current['active'] or current['activated_at'] != rule['activated_at']:
            continue
        checkpoint = progress[rule['id']]
        try:
            result = engine.meta.comments(rule['media_id'], token, checkpoint.get('after'))
        except MetaError as exc:
            # An expired cursor must not pin this post to an invalid page forever.
            if checkpoint.get('after') and exc.provider_code == 100 and not exc.rate_limited:
                checkpoint.update(after=None, page=0)
                store.set_setting('comment_scan_progress', state)
            raise
        recovered = 0
        for comment in result.get('data', []):
            sender = comment.get('from') or {}
            created = timestamp(comment.get('timestamp'), 0)
            if created < max(rule['activated_at'], time.time() - 7 * 86400):
                continue
            exists = store.one('SELECT id FROM events WHERE account_id=? AND comment_id=?',
                               (account['id'], str(comment.get('id', ''))))
            if not exists:
                record = engine.ingest(account['id'], str(comment.get('id', '')), rule['media_id'],
                    str(sender.get('id', '')), sender.get('username', 'Instagram user'),
                    comment.get('text', ''), created, source='reconciliation')
                recovered += int(record is not None)
        paging = result.get('paging', {})
        after = paging.get('cursors', {}).get('after')
        page = checkpoint['page'] + 1
        more = bool(paging.get('next'))
        incomplete = more and (not after or after == checkpoint.get('after') or page >= 10)
        checkpoint.update(after=after if more and not incomplete else None,
                          page=page if more and not incomplete else 0, incomplete=incomplete)
        if more and not incomplete:
            pending.append(rule)
        state['last_rule'] = rule['id']
        store.set_setting('comment_scan_progress', state)
        store.set_setting('recovered_comments', store.get_setting('recovered_comments', 0) + recovered)
        store.set_setting('last_reconcile_at', time.time())
        engine.heartbeat()
        pages += 1
    store.set_setting('reconcile_warning',
        'Some posts exceeded the scan limit or could not be paginated. Coverage is incomplete; review those posts manually.'
        if any(value.get('incomplete') for value in progress.values()) else None)
