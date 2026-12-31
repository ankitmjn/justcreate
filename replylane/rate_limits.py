"""Persist provider cooldowns and scoped quota pauses without private request data."""
import math
import time
from email.utils import parsedate_to_datetime
import json
import threading
import copy
from contextlib import nullcontext

DEFAULT_WAIT = 1800
SHARED_KEYS = ('meta_cooldown', 'meta_quota_pauses', 'last_meta_limit', 'meta_usage', 'meta_quota_routes')


class AppQuotaRegistry:
    """Coordinate only app quota metadata across this server's workspaces."""
    def __init__(self):
        self.lock = threading.RLock()
        self.members = {}
        self.send_locks = {}
        self.settings = {}
        self.cached_pauses = {}
        self.cached_pacing = {}

    def register(self, store, config):
        with self.lock:
            self.members[str(store.path)] = (store, config)
            with store.connect() as db:
                self.refresh(store, db)
            store.app_quota_registry = self

    def group(self, store):
        return self.members[str(store.path)][1].meta_app_id or str(store.path)

    def configuration_changed(self):
        with self.lock:
            self.cached_pauses.clear()
            self.cached_pacing.clear()

    def refresh(self, store, db):
        # Called after commit, before the writer returns. Unrelated heartbeats
        # do not invalidate the shared view. No peer database is opened here.
        with self.lock:
            rows = db.execute('SELECT key,value FROM settings WHERE key IN (?,?,?,?,?)', SHARED_KEYS)
            values = {r['key']: json.loads(r['value']) for r in rows}
            key = str(store.path)
            if self.settings.get(key) != values:
                self.settings[key] = values
                self.cached_pauses.pop(self.group(store), None)
                self.cached_pacing.pop(self.group(store), None)

    def setting(self, store, key, default):
        with self.lock:
            return copy.deepcopy(self.settings[str(store.path)].get(key, default))

    def pause(self, store):
        with self.lock:
            group = self.group(store)
            if group not in self.cached_pauses:
                pauses = [self.settings[str(p.path)].get('meta_quota_pauses', {}) for p in self.peers(store)]
                values = [p.get('app') for p in pauses if isinstance(p, dict)]
                values = [v for v in values if isinstance(v, dict) and type(v.get('until')) in (int,float) and not math.isnan(v['until'])]
                self.cached_pauses[group] = max(values, key=lambda v:v['until']) if values else None
            return copy.deepcopy(self.cached_pauses[group])

    def invalidate_pacing(self, store):
        with self.lock:
            self.cached_pacing.pop(self.group(store), None)

    def pacing(self, store, now):
        with self.lock:
            group = self.group(store)
            cached = self.cached_pacing.get(group)
            if cached and 0 <= now-cached[0] < 1:
                result = cached[1]
                return copy.deepcopy(result) if result and result['until'] > now else None
            # Metadata reads are memory only. Historical throughput is queried
            # only after proven exhaustion, at most once per group per second
            # unless a new provider observation requires immediate recomputation.
            result = _message_pacing(store, now, self.peers(store))
            self.cached_pacing[group] = (now, result)
            return copy.deepcopy(result)

    def peers(self, store):
        with self.lock:
            _, config = self.members[str(store.path)]
            return [other for other, settings in self.members.values()
                    if settings.meta_app_id == config.meta_app_id] if config.meta_app_id else [store]

    def sending_lock(self, store):
        with self.lock:
            _, config = self.members[str(store.path)]
            return self.send_locks.setdefault(config.meta_app_id or str(store.path), threading.RLock())


def app_stores(store):
    registry = getattr(store, 'app_quota_registry', None)
    return registry.peers(store) if registry else [store]


def message_lock(store, category):
    registry = getattr(store, 'app_quota_registry', None)
    return registry.sending_lock(store) if registry and category == 'messages' else nullcontext()


def message_pacing(store, now=None):
    """Use observed accepted throughput after proven exhaustion, not a claimed Meta allowance."""
    if not store or 'app' not in quota_scopes(store, 'messages'):
        return None
    now = time.time() if now is None else now
    registry = getattr(store, 'app_quota_registry', None)
    return registry.pacing(store, now) if registry else _message_pacing(store, now, [store])


def _message_pacing(store, now, peers):
    proven = False
    samples = []
    for peer in peers:
        pauses = peer.get_setting('meta_quota_pauses', {})
        previous = peer.get_setting('last_meta_limit', {})
        app_pause = pauses.get('app', {}) if isinstance(pauses, dict) else {}
        proven |= any(isinstance(value, dict) and value.get('code') == 4 and value.get('scope') == 'app'
                      for value in (previous, app_pause))
        if 'app' not in quota_scopes(peer, 'messages'):
            continue
        usage = peer.get_setting('meta_usage', {})
        sample = usage.get('app', {}) if isinstance(usage, dict) else {}
        stamp = sample.get('observed_at') if isinstance(sample, dict) else None
        if type(stamp) in (int, float) and 0 <= now - stamp < 3600:
            samples.append(sample)
    if not proven or not samples:
        return None
    sample = max(samples, key=lambda value:value['observed_at'])
    values = [sample.get(key) for key in ('call_count', 'total_cputime', 'total_time')]
    peak = max((value for value in values if type(value) in (int, float) and math.isfinite(value)), default=0)
    if peak < 50:
        return None
    accepted, latest = 0, 0
    for peer in peers:
        rows = peer.all("""SELECT completed_at,status_code,usage FROM meta_requests
            WHERE endpoint='messages' AND sending=1 AND completed_at>?""", (now-3600,))
        for row in rows:
            usage = json.loads(row['usage'])
            if 'app' not in usage or 'business' in usage:
                continue
            latest = max(latest, row['completed_at'])
            accepted += int(row['status_code'] == 200)
    # Sparse evidence retains provider backoff. One response is not a capacity estimate.
    if accepted < 5:
        return None
    interval = min(900, max(2, math.ceil(3600 * peak / (accepted * 75))))
    deadline = latest + interval
    if deadline <= now:
        return None
    return {'until':deadline, 'recorded_at':sample['observed_at'], 'scope':'app',
            'proactive':True, 'pacing':True, 'interval_seconds':interval,
            'reason':'Replies are being paced using recent successful sends and Meta usage to avoid another quota rejection.'}


def setting_dict(db, key):
    row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    value = json.loads(row['value']) if row else {}
    return value if isinstance(value, dict) else {}


def quota_scopes(store, category):
    routes = store.get_setting('meta_quota_routes', {}) if store else {}
    known = routes.get(category) if isinstance(routes, dict) else None
    if isinstance(known, list) and known and all(s in ('app', 'page', 'business') for s in known):
        return known
    # Defaults reflect this pilot's observed Unified Login responses. Actual
    # response headers refine each route, including sends governed by BUC.
    if category in ('comments', 'comment lookup', 'public replies', 'follow lookup',
                    'conversation list', 'conversation lookup', 'media list', 'account subscriptions'):
        return ['business', 'page']
    if category in ('messages', 'app subscriptions'):
        return ['app']
    return ['app', 'page', 'business']


def active(store, category='messages'):
    value = store.get_setting('meta_cooldown', {}) if store else {}
    if isinstance(value, dict) and isinstance(value.get('until'), (int, float)) and value['until'] > time.time():
        return value
    pauses = store.get_setting('meta_quota_pauses', {}) if store else {}
    scopes = quota_scopes(store, category)
    candidates = [pauses.get(scope) for scope in scopes] if isinstance(pauses, dict) else []
    if store and 'app' in scopes:
        registry = getattr(store, 'app_quota_registry', None)
        if registry:
            candidates.append(registry.pause(store))
    if category in ('messages', 'all'):
        candidates.append(message_pacing(store))
    candidates = [p for p in candidates if isinstance(p, dict) and isinstance(p.get('until'), (int, float)) and p['until'] > time.time()]
    return max(candidates, key=lambda p:p['until']) if candidates else None


def wait_seconds(headers, default=DEFAULT_WAIT):
    """Honor Retry-After and Meta's BUC recovery estimate (minutes)."""
    waits = [default]
    retry = headers.get('Retry-After')
    if retry:
        try:
            seconds = float(retry)
        except (ValueError, TypeError):
            try:seconds = parsedate_to_datetime(retry).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError):seconds = 0
        if math.isfinite(seconds) and seconds > 0:
            waits.append(seconds)
    try:
        usage = json.loads(headers.get('X-Business-Use-Case-Usage', '{}'))
        for values in usage.values():
            if not isinstance(values, list):continue
            for item in values:
                minutes = item.get('estimated_time_to_regain_access') if isinstance(item, dict) else None
                if type(minutes) in (float, int) and math.isfinite(minutes) and minutes > 0:
                    waits.append(minutes * 60)
    except (ValueError, TypeError, AttributeError):
        pass
    return math.ceil(max(waits))


def endpoint_name(path):
    if path.endswith('/conversations'):return 'conversation list'
    if path.endswith('/messages'):return 'messages'
    if path.endswith('/comments'):return 'comments'
    if path.endswith('/replies'):return 'public replies'
    if path.endswith('/subscriptions') or path.endswith('/subscribed_apps'):return 'subscriptions'
    return 'account or comment lookup'


def record(store, error):
    now = time.time()
    deadline = error.cooldown_until or now + max(DEFAULT_WAIT, error.retry_after)
    # Observing an existing scoped pause must not turn it into a global outage.
    if getattr(error, 'cooldown_scope', None):
        return deadline
    provider_scope = getattr(error, 'provider_scope', None)
    if provider_scope == 'app':
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            pauses = setting_dict(db, 'meta_quota_pauses')
            current = pauses.get(provider_scope, {})
            if not current.get('proactive') and current.get('until', 0) >= deadline:
                return current['until']
            deadline = max(deadline, current.get('until', 0))
            value = {'until':deadline, 'recorded_at':now, 'reason':str(error),
                     'code':error.provider_code, 'subcode':error.provider_subcode,
                     'endpoint':error.endpoint, 'scope':provider_scope, 'proactive':False,
                     'failure_count':getattr(error, 'recovery_attempt', 1)}
            if getattr(error, 'provider_trace_id', None):value['trace_id'] = error.provider_trace_id
            pauses[provider_scope] = value
            for key, saved in (('meta_quota_pauses', pauses), ('last_meta_limit', value)):
                db.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                           (key, json.dumps(saved)))
        return deadline
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        current = setting_dict(db, 'meta_cooldown')
        if current.get('until', 0) >= deadline:
            return current['until']
        # Observing a pause never extends it, and concurrent responses cannot shorten it.
        value = {'until': deadline, 'recorded_at':now, 'reason':str(error),
                 'code':error.provider_code, 'subcode':error.provider_subcode, 'endpoint':error.endpoint}
        if getattr(error, 'provider_trace_id', None):value['trace_id'] = error.provider_trace_id
        for key in ('meta_cooldown', 'last_meta_limit'):
            db.execute('INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                       (key, json.dumps(value)))
    return deadline


USAGE_PAUSE_AT = 100


def rejection_recovery(store, code, headers):
    """Identify proven app exhaustion; unknown limit types retain the shared policy."""
    samples = usage_samples(headers)
    if code != 4 or 'business' in samples or max(samples.get('app', {}).values(), default=0) < 100:
        return None, 1, wait_seconds(headers)
    pauses = store.get_setting('meta_quota_pauses', {}) if store else {}
    previous = pauses.get('app', {}) if isinstance(pauses, dict) else {}
    success = store.get_setting('last_meta_message_success_at', 0) if store else 0
    failures = previous.get('failure_count', 0) if isinstance(previous, dict) else 0
    stamp = previous.get('recorded_at', 0) if isinstance(previous, dict) else 0
    if (type(failures) is not int or failures < 0 or type(stamp) not in (int,float)
            or time.time()-stamp > 3600 or (type(success) in (int,float) and success >= stamp)):
        failures = 0
    attempt = min(failures + 1, 5)
    return 'app', attempt, wait_seconds(headers, default=min(900, 60 * 2 ** (attempt-1)))


def confirmed_message(store):
    if store:
        # Recovery bookkeeping must never replace a confirmed send result.
        try:store.set_setting('last_meta_message_success_at', time.time())
        except Exception:pass


def observe(store, headers, category=None):
    """Track warnings; pause only exhausted quotas, not every request in the workspace."""
    if not store:
        return
    samples = usage_samples(headers)
    if not samples:
        return
    now = time.time()
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        usage = setting_dict(db, 'meta_usage')
        for scope, metrics in samples.items():
            usage[scope] = dict(metrics, observed_at=now)
        db.execute("INSERT INTO settings(key,value) VALUES ('meta_usage',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (json.dumps(usage),))
        # Meta specifies BUC precedence when both Platform and BUC apply.
        effective = {scope:metrics for scope,metrics in samples.items()
                     if scope != 'app' or 'business' not in samples}
        if category:
            routes = setting_dict(db, 'meta_quota_routes')
            routes[category] = list(effective)
            db.execute("INSERT INTO settings VALUES ('meta_quota_routes',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(routes),))
        pauses = setting_dict(db, 'meta_quota_pauses')
        for scope, metrics in effective.items():
            if max(metrics.values()) < USAGE_PAUSE_AT:
                continue
            deadline = now + wait_seconds(headers, default=60)
            if pauses.get(scope, {}).get('until', 0) < deadline:
                pauses[scope] = {'until':deadline, 'recorded_at':now, 'proactive':True, 'scope':scope,
                    'reason':'Instagram reported an exhausted quota. Affected requests will retry shortly.'}
        db.execute("INSERT INTO settings VALUES ('meta_quota_pauses',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(pauses),))


def migrate_quota_settings(db):
    """Reclassify old locally imposed pauses without clearing a provider rejection."""
    legacy = setting_dict(db, 'meta_cooldown')
    if not legacy.get('proactive') or legacy.get('code') is not None:
        return
    usage = setting_dict(db, 'meta_usage')
    pauses = setting_dict(db, 'meta_quota_pauses')
    for scope in ('app', 'page', 'business'):
        metrics = usage.get(scope, {})
        if not isinstance(metrics, dict):continue
        values = [metrics.get(k) for k in ('call_count','total_cputime','total_time')]
        if any(type(v) in (int,float) and math.isfinite(v) and v >= 100 for v in values):
            if pauses.get(scope, {}).get('until', 0) < legacy.get('until', 0):
                pauses[scope] = dict(legacy, scope=scope)
    db.execute("INSERT INTO settings VALUES ('meta_quota_pauses',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(pauses),))
    db.execute("INSERT INTO settings VALUES ('meta_legacy_usage_pause',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(legacy),))
    db.execute("DELETE FROM settings WHERE key='meta_cooldown'")
    # These deadlines came from this exact local pause, not a delivery failure.
    for table in ('events', 'public_replies', 'dm_requests'):
        db.execute(f"UPDATE {table} SET next_attempt_at=0 WHERE status IN ('queued','retry') AND next_attempt_at=?", (legacy.get('until'),))


def usage_samples(headers):
    samples = {}
    for header, scope in (('X-App-Usage', 'app'), ('X-Page-Usage', 'page'),
                          ('X-Business-Use-Case-Usage', 'business')):
        try:
            value = json.loads(headers.get(header, '{}'))
            items = [value] if scope != 'business' else [item for group in value.values()
                    if isinstance(group, list) for item in group if isinstance(item, dict)]
            metrics = {}
            for key in ('call_count', 'total_cputime', 'total_time'):
                values = [item.get(key) for item in items if isinstance(item, dict)]
                values = [v for v in values if type(v) in (int, float) and math.isfinite(v) and v >= 0]
                if values:metrics[key] = max(values)
            if metrics:samples[scope] = metrics
        except (ValueError, TypeError, AttributeError):
            continue
    return samples


def request_category(method, path, params=None):
    fields = params.get('fields') if isinstance(params, dict) else None
    if method == 'GET' and isinstance(fields, str) and fields.startswith('messages.limit('):return 'conversation lookup'
    if method == 'GET' and fields == 'is_user_follow_business':return 'follow lookup'
    if method == 'GET' and fields in ('timestamp', 'id,timestamp,text,from'):return 'comment lookup'
    if path.endswith('/media'):return 'media list'
    if path.endswith('/subscribed_apps'):return 'account subscriptions'
    if path.endswith('/subscriptions'):return 'app subscriptions'
    return endpoint_name(path)


def record_request(store, category, method, sending, started_at, duration_ms, status_code, headers):
    """Bounded numeric telemetry, never raw URLs, tokens, messages or account IDs."""
    if not store:
        return
    now = time.time()
    try:
        with store.connect() as db:
            db.execute('''INSERT INTO meta_requests(started_at,completed_at,endpoint,method,sending,duration_ms,status_code,usage)
                VALUES (?,?,?,?,?,?,?,?)''',
                (started_at,now,category,method,int(sending),duration_ms,status_code,json.dumps(usage_samples(headers))))
            db.execute('DELETE FROM meta_requests WHERE completed_at<?',(now-7*86400,))
            db.execute('DELETE FROM meta_requests WHERE id <= (SELECT MAX(id)-20000 FROM meta_requests)')
        registry = getattr(store, 'app_quota_registry', None)
        if registry:
            registry.invalidate_pacing(store)
    except Exception:
        # Losing optional telemetry must not discard a provider's send confirmation.
        try:store.set_setting('telemetry_warning','Request measurements could not be saved.')
        except Exception:pass



def usage_peak(store, now=None):
    """Keep quotas separate; a quiet business quota cannot hide a busy app quota."""
    now = time.time() if now is None else now
    usage = store.get_setting('meta_usage', {}) if store else {}
    peak = 0
    if isinstance(usage, dict):
        for sample in usage.values():
            if not isinstance(sample, dict):continue
            observed = sample.get('observed_at')
            if type(observed) not in (int, float) or not 0 <= now-observed < 3600:continue
            values = [sample.get(k) for k in ('call_count','total_cputime','total_time')]
            values = [v for v in values if type(v) in (int, float) and math.isfinite(v) and v >= 0]
            peak = max([peak]+values)
    return peak


def request_interval(store, *, immediate=False):
    """Do not translate a quota percentage into an invented message allowance."""
    return 0 if immediate else 2


def recovery_interval(store, *, fresh=False, idle=False):
    peak = usage_peak(store)
    if peak >= 85:interval = 300 if fresh else 600
    elif peak >= 70:interval = 120 if fresh else 300
    elif peak >= 50:interval = 60 if fresh else 180
    else:interval = 30 if fresh else 120
    # Old cards with no recent send/interaction need only a periodic safety
    # scan. New openings and signed reply hints still expedite recovery.
    return max(300, interval) if idle and not fresh else interval


def recovery_hint_interval(store):
    """Coalesce repeated text hints. Verified button webhooks never use this scan."""
    peak = usage_peak(store)
    return 60 if peak >= 85 else 30 if peak >= 70 else 10


def reconciliation_interval(store, configured):
    peak = usage_peak(store)
    return max(configured, 900 if peak >= 70 else 600 if peak >= 50 else 300)


def reconciliation_pages(store):
    return 2 if usage_peak(store) >= 70 else 6


def bulk_interval(store, now=None):
    """Speed up catchup only with fresh headroom in every quota it may consume.

    These are pilot pacing choices, not a claimed Meta allowance. Callers and
    the API client still enforce provider pauses and measured message pacing.
    """
    now = time.time() if now is None else now
    usage = store.get_setting('meta_usage', {})
    samples = dict(usage) if isinstance(usage, dict) else {}

    def recent(sample, age):
        stamp = sample.get('observed_at') if isinstance(sample, dict) else None
        return type(stamp) in (int, float) and math.isfinite(stamp) and 0 <= now-stamp < age

    # App usage is shared. A newer observation from another creator takes
    # precedence, while their private business/page usage stays isolated.
    app_samples, recovering = [], False
    for peer in app_stores(store):
        usage = peer.get_setting('meta_usage', {})
        sample = usage.get('app') if isinstance(usage, dict) else None
        if recent(sample, 3600):
            app_samples.append(sample)
        limit = peer.get_setting('last_meta_limit', {})
        if isinstance(limit, dict) and (peer is store or limit.get('scope') == 'app'):
            stamps = [limit.get(key) for key in ('recorded_at', 'until')]
            recovering |= any(type(stamp) in (int, float) and math.isfinite(stamp)
                              and stamp > now-900 for stamp in stamps)
    if app_samples:
        samples['app'] = max(app_samples, key=lambda sample: sample['observed_at'])

    metrics = ('call_count', 'total_cputime', 'total_time')
    values = [sample.get(key) for sample in samples.values() if recent(sample, 3600) for key in metrics]
    peak = max((v for v in values if type(v) in (int, float) and math.isfinite(v) and v >= 0), default=0)
    if peak >= 70:
        return 900
    if peak >= 50:
        return 600
    scopes = {scope for category in ('messages', 'comment lookup', 'public replies')
              for scope in quota_scopes(store, category)}
    # Missing, partial, old or malformed readings never imply spare capacity.
    fresh = all(recent(samples.get(scope), 120) and all(
        type(samples[scope].get(key)) in (int, float)
        and math.isfinite(samples[scope][key]) and 0 <= samples[scope][key] < 50
        for key in metrics) for scope in scopes)
    return 60 if fresh and not recovering else 300


def bulk_ready_at(store, now=None):
    stamps = [store.get_setting(key,0) for key in ('last_bulk_send_at','last_earlier_send_at','last_older_invitation_at')]
    stamps = [v for v in stamps if type(v) in (int,float) and math.isfinite(v)]
    return max([0]+stamps) + bulk_interval(store,now)
