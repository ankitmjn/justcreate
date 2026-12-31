import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, jsonify, redirect, request, send_from_directory, session

from .config import Settings
from .engine import Engine, timestamp, validate_rule
from .earlier import EarlierComments
from .follow_copy import FIELDS as FOLLOW_FIELDS, defaults, saved_copy, validate_copy
from . import public_replies, dm_shares, rate_limits, demo_mode
from .meta import MetaClient, MetaError
from .store import Store
from .setup import load_setup, save_setup
from .invoices import register_invoices
from .brands import register_brands
from .business import register_business
from .deal_workspace import register_deal_workspace
from .push import register_push


WORKSPACE_CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https: data: blob:; connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"


def create_app(config=None, start_worker=True, meta_client=None, workspace_id=None, quota_registry=None, push_hub=None,
               defer_workers=False, ai_jobs=None):
    config = config or Settings.from_env()
    load_setup(config)
    app = Flask(__name__, static_folder='static', static_url_path='/static')
    if ai_jobs is None and start_worker:
        from .ai_jobs import AIJobs
        ai_jobs = AIJobs()
    if ai_jobs is not None:
        app.extensions['ai_jobs'] = ai_jobs
    app.config.update(
        SECRET_KEY=config.secret, MAX_CONTENT_LENGTH=1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=config.base_url.startswith('https://'),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        SESSION_COOKIE_NAME='jc_workspace' if workspace_id else 'session',
    )
    store = Store(config.data_dir / (config.mode + '.sqlite3'))
    meta = meta_client or MetaClient(config)
    meta.rate_store = store
    if quota_registry is not None:
        quota_registry.register(store, config)
    engine = Engine(store, config, meta)
    earlier = EarlierComments(engine)
    app.extensions.update(store=store, engine=engine, settings=config, meta=meta)
    register_invoices(app, store, config)
    brands = register_brands(app, store, config, meta, engine, start_worker=False)
    business = register_business(app, brands, app.extensions['invoices'], config)
    register_deal_workspace(app, business)
    push = register_push(app, brands, business, config, push_hub, workspace_id or 'owner')
    if not config.live:
        store.seed_sandbox()
    login_attempts = {}
    login_lock = threading.Lock()
    setup_lock = threading.Lock()

    def authenticated():
        if workspace_id:
            return request.environ.get('replylane.workspace_id') == workspace_id
        return bool(session.get('authenticated')) or (
            not config.live and not config.admin_password and
            request.remote_addr in ('127.0.0.1', '::1') and
            request.host.split(':')[0] in ('127.0.0.1', 'localhost'))

    def csrf():
        if 'csrf' not in session:
            session['csrf'] = secrets.token_urlsafe(32)
        return session['csrf']

    def password_error(password):
        key = request.remote_addr or 'unknown'
        with login_lock:
            recent = [stamp for stamp in login_attempts.get(key, []) if stamp > time.time() - 600]
            if len(recent) >= 5:
                return jsonify(error='Too many attempts. Try again in ten minutes.'), 429
            if not isinstance(password, str) or not config.admin_password or not hmac.compare_digest(password, config.admin_password):
                login_attempts[key] = recent + [time.time()]
                return jsonify(error='That password did not match.'), 401
            login_attempts.pop(key, None)
        return None

    @app.before_request
    def protect():
        if workspace_id and request.path in ('/api/login', '/api/setup'):
            return jsonify(error='This setting is managed by the beta operator.'), 403
        if request.path == '/api/invoices/extract':
            request.max_content_length = 8 * 1024 * 1024
        if not config.allows_host(request.host, request.path, request.method):
            return jsonify(error='This host is not configured for the app.'), 400
        if request.path.startswith('/api/') and request.path not in ('/api/session', '/api/login'):
            if not authenticated():
                return jsonify(error='Sign in to your workspace.'), 401
        if request.path.startswith('/api/') and request.method not in ('GET', 'HEAD', 'OPTIONS'):
            if request.headers.get('Origin') and request.headers['Origin'] not in {config.base_url, request.host_url.rstrip('/')}:
                return jsonify(error='This request came from a different site.'), 403
            provided = request.headers.get('X-CSRF-Token', '')
            if not provided or not hmac.compare_digest(provided, session.get('csrf', '')):
                return jsonify(error='Refresh this page and try again.'), 403

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = WORKSPACE_CSP
        if request.path.startswith('/api/') or request.path.startswith('/auth/') or request.path == '/':
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.errorhandler(MetaError)
    def meta_error(error):
        return jsonify(error=str(error)), 502

    @app.errorhandler(ValueError)
    def validation_error(error):
        return jsonify(error=str(error)), 400

    @app.errorhandler(413)
    def payload_too_large(error):
        return jsonify(error='This request is too large.'), 413

    @app.get('/')
    def index():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/manifest.webmanifest')
    def manifest():
        response = send_from_directory(app.static_folder, 'manifest.webmanifest', mimetype='application/manifest+json')
        response.headers['Cache-Control'] = 'no-cache'
        return response

    @app.get('/sw.js')
    def service_worker():
        response = send_from_directory(app.static_folder, 'sw.js', mimetype='application/javascript')
        response.headers['Cache-Control'] = 'no-cache'
        response.headers['Service-Worker-Allowed'] = '/'
        return response

    @app.get('/healthz')
    def healthz():
        watch = app.extensions.get('health_watch')
        if watch:
            database_ok, worker_ok = watch.snapshot()
            healthy = database_ok and worker_ok
            return jsonify(status='ok' if healthy else 'degraded',
                           database='ok' if database_ok else 'unavailable',
                           worker='ok' if worker_ok else 'unavailable'), 200 if healthy else 503
        database_ok = True
        heartbeat = None
        try:
            store.one('SELECT COUNT(*) AS n FROM settings')
            heartbeat = store.get_setting('worker_heartbeat')
        except (sqlite3.Error, OSError, ValueError):
            database_ok = False
        worker_ok = not start_worker or bool(
            engine.thread and engine.thread.is_alive() and not engine.loop_error
            and isinstance(heartbeat, (int, float)) and time.time() - heartbeat < 300)
        healthy = database_ok and worker_ok
        return jsonify(status='ok' if healthy else 'degraded',
                       database='ok' if database_ok else 'unavailable',
                       worker='ok' if worker_ok else 'unavailable'), 200 if healthy else 503

    @app.get('/privacy')
    def privacy():
        return send_from_directory(app.static_folder, 'privacy.html')

    @app.get('/data-deletion')
    def data_deletion():
        return send_from_directory(app.static_folder, 'data-deletion.html')

    @app.get('/api/session')
    def get_session():
        return jsonify(authenticated=authenticated(), csrf=csrf(), mode=config.mode,
                       password_required=bool(config.admin_password),
                       workspace=request.environ.get('replylane.workspace'))

    @app.post('/api/login')
    def login():
        body = request.get_json(silent=True) or {}
        password = body.get('password', '') if isinstance(body, dict) else ''
        error = password_error(password)
        if error is not None:
            return error
        session.clear()
        session['authenticated'] = True
        session.permanent = True
        return jsonify(authenticated=True, csrf=csrf())

    @app.post('/api/logout')
    def logout():
        if session.get('push_device'):
            push.hub.disable(session['push_device'], push.owner)
        session.clear()
        if workspace_id:
            return app.extensions['workspace_logout']()
        return jsonify(ok=True)

    @app.get('/api/setup')
    def setup_status():
        if not config.live:
            return jsonify(error='Meta setup is available in the live workspace.'), 403
        return jsonify(app_id=config.meta_app_id, config_id=config.meta_config_id,
                       app_secret_saved=bool(config.meta_app_secret),
                       verify_token=config.meta_verify_token,
                       locked=bool(store.one('SELECT id FROM account WHERE singleton=1')),
                       callback_url=config.redirect_url,
                       webhook_url=config.base_url + '/webhooks/instagram',
                       privacy_url=config.base_url + '/privacy',
                       deletion_url=config.base_url + '/data-deletion')

    @app.post('/api/setup')
    def configure_meta():
        if not config.live:
            return jsonify(error='Meta setup is available in the live workspace.'), 403
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValueError('Enter your Meta app details.')
        error = password_error(body.get('workspace_password'))
        if error is not None:
            return error
        with setup_lock, engine.operation_lock:
            if store.one('SELECT id FROM account WHERE singleton=1'):
                return jsonify(error='Meta setup is locked while an Instagram account is connected.'), 409
            save_setup(config, body)
            if quota_registry:
                quota_registry.configuration_changed()
        session.pop('oauth_state', None)
        session.pop('oauth_started_at', None)
        return jsonify(ok=True)

    def state():
        account = store.one('SELECT id,username,status,detail,connected_at,checked_at,expires_at,subscribed FROM account WHERE singleton=1')
        rules = store.all('SELECT rules.*,media.caption,media.image_url,media.kind FROM rules JOIN media ON media.id=rules.media_id WHERE rules.demo_rule=0 ORDER BY rules.updated_at DESC')
        # Follow flows reach check only after a confirmed opening send. Keep that
        # cumulative milestone when a later check fails or the final reply succeeds.
        metrics_by_rule = {row['rule_id']: row for row in store.all('''
            SELECT rule_id,
                SUM(CASE WHEN require_follow=1 AND flow_step IN ('check','complete') THEN 1 ELSE 0 END) AS opening_accepted,
                SUM(CASE WHEN require_follow=1 AND flow_step='check' AND status='waiting' THEN 1 ELSE 0 END) AS awaiting_follow_or_tap,
                SUM(CASE WHEN status='accepted' THEN 1 ELSE 0 END) AS final_accepted
            FROM events GROUP BY rule_id''')}
        reply_counts = {key: sum(row[key] for row in metrics_by_rule.values())
                        for key in ('opening_accepted', 'awaiting_follow_or_tap', 'final_accepted')}
        for rule in rules:
            rule['keywords'] = json.loads(rule['keywords'])
            rule['active'] = bool(rule['active'])
            rule['require_follow'] = bool(rule['require_follow'])
            rule['dm_share_enabled'] = bool(rule['dm_share_enabled'])
            rule['public_reply_enabled'] = bool(rule['public_reply_enabled'])
            rule['public_reply_options'] = json.loads(rule['public_reply_options'])
            rule['follow_copy'] = saved_copy(rule['follow_copy'], account['username'] if account else 'yourstudio')
            rule['reply_counts'] = {key: metrics_by_rule.get(rule['id'], {}).get(key, 0) for key in reply_counts}
            rule['accepted'] = rule['reply_counts']['final_accepted']
        counts = {row['status']: row['n'] for row in store.all('SELECT status,COUNT(*) AS n FROM events GROUP BY status')}
        events = store.all('''SELECT events.*,media.caption,
                              (events.rule_id IS NOT NULL AND rules.id IS NULL) AS automation_deleted
                              FROM events LEFT JOIN media ON media.id=events.media_id LEFT JOIN rules ON rules.id=events.rule_id
                              ORDER BY events.received_at DESC LIMIT 100''')
        for event in events:
            event['public_reply'] = store.one('SELECT * FROM public_replies WHERE event_id=?', (event['id'],))
        public_counts = {row['status']: row['n'] for row in store.all('SELECT status,COUNT(*) AS n FROM public_replies GROUP BY status')}
        delivery_backlog = store.one('''SELECT COUNT(*) AS pending_dm_jobs,MIN(queued_at) AS oldest_pending_at FROM (
            SELECT CASE WHEN flow_step='check' THEN COALESCE(last_interaction_at,received_at)
                        ELSE received_at END AS queued_at
                FROM events WHERE status IN ('queued','retry','sending')
            UNION ALL SELECT happened_at FROM dm_requests WHERE status IN ('queued','retry','sending'))''')
        required = [('META_APP_ID', bool(config.meta_app_id)), ('META_APP_SECRET', bool(config.meta_app_secret)),
                    ('META_CONFIG_ID', bool(config.meta_config_id)), ('META_VERIFY_TOKEN', bool(config.meta_verify_token))]
        return {
            'mode': config.mode, 'account': account, 'rules': rules,
            'media': store.all('SELECT * FROM media ORDER BY published_at DESC'),
            'events': events, 'counts': counts, 'reply_counts': reply_counts,
            'public_reply_counts': public_counts,
            'public_reply_editor': {'max_options': public_replies.MAX_OPTIONS, 'max_length': public_replies.MAX_LENGTH},
            'follow_editor': {'defaults': defaults(account['username'] if account else 'yourstudio'),
                              'limits': {key: limit for key, (_, limit) in FOLLOW_FIELDS.items()}},
            'connection': {'oauth_ready': config.oauth_ready and config.live, 'configuration': [{'name': key, 'ready': value} for key, value in required],
                           'follow_ready': not config.live or bool(store.get_setting('follow_app_ready') and store.get_setting('follow_account_ready')),
                           'callback_url': config.redirect_url, 'webhook_url': config.base_url + '/webhooks/instagram'},
            'health': {**{key: store.get_setting(key) for key in ('worker_heartbeat', 'last_webhook_at', 'last_reconcile_at',
                       'reconcile_warning', 'health_warning', 'worker_error', 'recovered_comments', 'recovered_follow_replies', 'follow_recovery_warning', 'connection_error', 'last_meta_limit', 'meta_usage')},
                       'meta_cooldown': rate_limits.active(store, 'all'), 'delivery_backlog': delivery_backlog},
        }

    @app.get('/api/state')
    def get_state():
        return jsonify(state())

    @app.post('/api/rules')
    @app.post('/api/rules/<duplicate_id>/duplicate')
    def save_rule(duplicate_id=None):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise ValueError('Enter the details for your automation.')
        # Serialize the destination check and save, including requests from other
        # processes, so a duplicate can never replace another automation.
        with engine.operation_lock, store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if duplicate_id:
                source = db.execute('SELECT * FROM rules WHERE id=?', (duplicate_id,)).fetchone()
                if source and source['demo_rule']:
                    raise ValueError('Demo settings cannot be copied into a normal campaign.')
                if not source:
                    return jsonify(error='The original automation no longer exists. Refresh your automations.'), 404
                batch = 'media_ids' in payload
                if batch and 'media_id' in payload:
                    raise ValueError('Choose either one destination or a list of destinations.')
                media_ids = payload.get('media_ids') if batch else [payload.get('media_id')]
                if (not isinstance(media_ids, list) or not 1 <= len(media_ids) <= 100
                        or any(not isinstance(item, str) or not item for item in media_ids)):
                    raise ValueError('Choose between 1 and 100 posts or Reels from your connected account.')
                if len(set(media_ids)) != len(media_ids):
                    raise ValueError('Select each post or Reel only once.')
                # Check the whole selection before inserting anything. A conflict
                # rejects the entire batch without leaving partial copies active.
                for media_id in media_ids:
                    if media_id == source['media_id']:
                        raise ValueError('Choose different posts or Reels for the copies.')
                    destination = db.execute('SELECT caption FROM media WHERE id=?', (media_id,)).fetchone()
                    if not destination:
                        raise ValueError('One selected post is no longer available. Refresh posts and choose again.')
                    if db.execute('SELECT id FROM rules WHERE media_id=?', (media_id,)).fetchone():
                        caption = destination['caption'][:80] or 'The selected post'
                        return jsonify(error=f'“{caption}” already has an automation. No copies were created. Refresh and choose other posts or Reels.'), 409
                copied = {key: source[key] for key in ('match_mode', 'message', 'link')}
                copied.update({key: bool(source[key]) for key in ('require_follow', 'public_reply_enabled', 'dm_share_enabled')})
                copied.update({key: json.loads(source[key]) for key in ('keywords', 'follow_copy', 'public_reply_options')})
                copies = [{'media_id': media_id, 'id': persist_rule(db, {**copied, **payload, 'media_id': media_id})}
                          for media_id in media_ids]
                if batch:
                    return jsonify(copies=copies, count=len(copies)), 201
                return jsonify(id=copies[0]['id']), 201
            return jsonify(id=persist_rule(db, payload))

    def persist_rule(db, payload):
        mode, keywords, message, link, composed = validate_rule(payload)
        if config.live and payload.get('require_follow') and not (store.get_setting('follow_app_ready') and store.get_setting('follow_account_ready')):
            raise ValueError('Follow checks need a connection update. Complete the messaging webhook setup first.')
        media_id = payload.get('media_id')
        if not isinstance(media_id, str) or not store.one('SELECT id FROM media WHERE id=?', (media_id,)):
            raise ValueError('Choose a post from your connected account.')
        account = store.one('SELECT status,username FROM account WHERE singleton=1')
        if not account or account['status'] != 'connected':
            raise ValueError('Connect your Instagram account before activating an automation.')
        existing = db.execute('SELECT * FROM rules WHERE media_id=?', (media_id,)).fetchone()
        if existing and existing['demo_rule']:
            raise ValueError('This post is reserved for demo mode. Manage it in Settings.')
        dm_share_enabled = payload.get('dm_share_enabled', bool(existing and existing['dm_share_enabled']))
        if config.live and dm_share_enabled and not (store.get_setting('follow_app_ready') and store.get_setting('follow_account_ready')):
            raise ValueError('DM share replies need a connection update. Complete the messaging webhook setup first.')
        public_enabled, public_options = public_replies.validate_public_replies(payload, existing)
        follow_copy = validate_copy(payload.get('follow_copy', {}),
                                    saved_copy(existing['follow_copy'] if existing else '{}', account['username']))
        now = time.time()
        rule_id = existing['id'] if existing else uuid.uuid4().hex
        # Editing an active rule changes future comments. Already queued messages keep their snapshot.
        activation = existing['activated_at'] if existing and existing['active'] else now
        share_activation = (existing['dm_share_enabled_at'] if existing and existing['dm_share_enabled'] else now) if dm_share_enabled else None
        db.execute('''INSERT INTO rules(id,media_id,keywords,match_mode,message,link,active,activated_at,updated_at,require_follow,follow_copy,public_reply_enabled,public_reply_options,dm_share_enabled,dm_share_enabled_at)
                           VALUES (?,?,?,?,?,?,1,?,?,?,?,?,?,?,?)
                           ON CONFLICT(media_id) DO UPDATE SET keywords=excluded.keywords,match_mode=excluded.match_mode,
                           message=excluded.message,link=excluded.link,active=1,activated_at=excluded.activated_at,
                           updated_at=excluded.updated_at,require_follow=excluded.require_follow,follow_copy=excluded.follow_copy,
                           public_reply_enabled=excluded.public_reply_enabled,public_reply_options=excluded.public_reply_options,
                           dm_share_enabled=excluded.dm_share_enabled,dm_share_enabled_at=excluded.dm_share_enabled_at''',
                          (rule_id, media_id, json.dumps(keywords), mode, message, link, activation, now, payload.get('require_follow', False), json.dumps(follow_copy), public_enabled, json.dumps(public_options), dm_share_enabled, share_activation))
        if not dm_share_enabled:
            db.execute("""UPDATE events SET status='skipped',detail='Cancelled when DM share replies were turned off.'
                WHERE rule_id=? AND source='dm_share' AND status IN ('queued','retry','blocked','waiting','failed')""", (rule_id,))
        if not public_enabled:
            public_replies.cancel_for_rule(db, rule_id, include_invites=False)
        return rule_id

    @app.patch('/api/rules/<rule_id>')
    def toggle_rule(rule_id):
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict) or type(payload.get('active')) is not bool:
            raise ValueError('Choose whether the automation is active.')
        rule = store.one('SELECT * FROM rules WHERE id=?', (rule_id,))
        if rule and rule['demo_rule']:
            raise ValueError('Manage this demo in Settings.')
        if not rule:
            return jsonify(error='Automation not found.'), 404
        active = payload['active']
        if active:
            account = store.one('SELECT status FROM account WHERE singleton=1')
            if not account or account['status'] != 'connected':
                raise ValueError('Reconnect Instagram before resuming.')
        activation = time.time() if active and not rule['active'] else rule['activated_at']
        with engine.operation_lock, store.connect() as db:
            db.execute('UPDATE rules SET active=?,activated_at=?,updated_at=? WHERE id=?', (active, activation, time.time(), rule_id))
            if not active:
                db.execute("UPDATE events SET status='skipped',detail='Cancelled when the automation was paused.' WHERE rule_id=? AND status IN ('queued','retry','blocked','waiting')", (rule_id,))
                public_replies.cancel_for_rule(db, rule_id)
        return jsonify(ok=True)

    @app.post('/api/rules/<rule_id>/earlier-comments')
    def preview_earlier_comments(rule_id):
        return jsonify(earlier.start(rule_id))

    @app.post('/api/earlier-comments/<preview_id>/scan')
    def scan_earlier_comments(preview_id):
        return jsonify(earlier.scan(preview_id))

    @app.post('/api/earlier-comments/<preview_id>/filter')
    def filter_earlier_comments(preview_id):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or 'keywords' not in payload:
            raise ValueError('Choose the keywords for this preview.')
        return jsonify(earlier.update_filter(preview_id, payload['keywords'], payload.get('revision'), payload.get('action'), payload.get('invite_text')))

    @app.post('/api/earlier-comments/<preview_id>/send')
    def send_earlier_comments(preview_id):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise ValueError('Confirm the earlier replies before sending.')
        return jsonify(earlier.confirm(preview_id, payload.get('confirm'), payload.get('filter_revision')))

    @app.delete('/api/rules/<rule_id>')
    def delete_rule(rule_id):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or payload.get('confirm') != 'delete':
            raise ValueError('Confirm that you want to delete this automation.')
        # Wait for the current send to finish, then serialize with webhook ingestion.
        with engine.operation_lock, store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            rule = db.execute('SELECT id,demo_rule FROM rules WHERE id=?', (rule_id,)).fetchone()
            if rule and rule['demo_rule']:
                raise ValueError('Disable this demo in Settings. Its post stays reserved to prevent replay.')
            if not rule:
                return jsonify(error='Automation not found. It may already have been deleted.'), 404
            db.execute("""UPDATE events SET status='skipped',detail='Cancelled when the automation was deleted.'
                WHERE rule_id=? AND status IN ('queued','retry','blocked','waiting','failed')""", (rule_id,))
            db.execute("""UPDATE public_replies SET status='skipped',detail='Cancelled when the automation was deleted.'
                WHERE event_id IN (SELECT id FROM events WHERE rule_id=?)
                  AND status IN ('waiting','not_sent','queued','retry','blocked','failed')""", (rule_id,))
            # A sending row left behind by a previous crash may have reached Instagram.
            # Preserve the uncertainty and duplicate reservation rather than claiming cancellation.
            db.execute("""UPDATE events SET status='unknown',detail='Automation deleted. An earlier send was unconfirmed; check the conversation.'
                WHERE rule_id=? AND status='sending'""", (rule_id,))
            db.execute("""UPDATE public_replies SET status='unknown',detail='Automation deleted. An earlier public reply was unconfirmed; check the post.'
                WHERE event_id IN (SELECT id FROM events WHERE rule_id=?) AND status='sending'""", (rule_id,))
            db.execute('UPDATE follow_interactions SET consumed=1 WHERE event_id IN (SELECT id FROM events WHERE rule_id=?)', (rule_id,))
            db.execute('DELETE FROM rules WHERE id=?', (rule_id,))
            db.execute('DELETE FROM earlier_previews WHERE rule_id=? AND confirmed_at IS NULL', (rule_id,))
        return jsonify(ok=True, id=rule_id)

    @app.post('/api/simulate')
    def simulate():
        if config.live:
            return jsonify(error='Simulation is available only in the sandbox.'), 403
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            raise ValueError('Enter a test comment.')
        text, username = body.get('comment', ''), body.get('username', 'sample_follower')
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise ValueError('Enter a test comment under 2,000 characters.')
        if not isinstance(username, str) or not username.strip() or len(username) > 50:
            raise ValueError('Enter a sample username under 50 characters.')
        media_id = body.get('media_id')
        if not isinstance(media_id, str) or not store.one('SELECT id FROM media WHERE id=?', (media_id,)):
            raise ValueError('Choose a post first.')
        account = store.one('SELECT id FROM account WHERE singleton=1')
        result = engine.ingest(account['id'], 'test-' + uuid.uuid4().hex, media_id,
                               'sample-' + username.casefold().strip(), username.strip(), text.strip(), time.time(), 'sandbox')
        return jsonify(result)

    @app.post('/api/simulate/share')
    def simulate_share():
        if config.live:
            return jsonify(error='Simulation is available only in the sandbox.'), 403
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ValueError('Choose a post to share in a sample DM.')
        username, media_id = body.get('username', 'sample_follower'), body.get('media_id')
        if not isinstance(username, str) or not username.strip() or len(username) > 50:
            raise ValueError('Enter a sample username under 50 characters.')
        if not isinstance(media_id, str):
            raise ValueError('Choose a post first.')
        rule = store.one('SELECT * FROM rules WHERE media_id=?', (media_id,))
        if not rule or not rule['active'] or not rule['dm_share_enabled']:
            raise ValueError('Enable DM share replies and activate this automation before testing.')
        account = store.one('SELECT id FROM account WHERE singleton=1')
        results = dm_shares.receive(store, account['id'], {
            'sender': {'id': 'sample-' + username.casefold().strip(), 'username': username.strip()},
            'recipient': {'id': account['id']}, 'timestamp': time.time() * 1000,
            'message': {'mid': uuid.uuid4().hex, 'attachments': [
                {'type': 'ig_post', 'payload': {'ig_post_media_id': media_id}}]},
        })
        if not results:
            raise ValueError('This DM share did not match an active automation. Refresh and try again.')
        engine.wake.set()
        return jsonify(results[0])

    @app.post('/api/simulate/dm')
    def simulate_dm():
        if config.live:
            return jsonify(error='Simulation is available only in the sandbox.'), 403
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict) or not isinstance(body.get('event_id'), str):
            raise ValueError('Choose a sample invitation.')
        event = store.one("SELECT * FROM events WHERE id=? AND source='older_invite'", (body['event_id'],))
        if not event or event['status'] != 'waiting':
            raise ValueError('Wait for the invitation before simulating their DM.')
        count = engine.receive_webhook({'object': 'instagram', 'entry': [{'id': event['account_id'], 'messaging': [{
            'sender': {'id': event['sender_id']}, 'recipient': {'id': event['account_id']},
            'timestamp': int(time.time() * 1000), 'message': {'mid': uuid.uuid4().hex, 'text': 'LINKS'},
        }]}]})
        return jsonify(ok=bool(count))

    @app.post('/api/simulate/follow')
    def simulate_follow():
        if config.live:
            return jsonify(error='Simulation is available only in the sandbox.'), 403
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or type(body.get('following')) is not bool or not isinstance(body.get('event_id'), str):
            raise ValueError('Choose a sample follow status.')
        event = store.one('SELECT * FROM events WHERE id=? AND require_follow=1', (body['event_id'],))
        if not event or event['status'] != 'waiting':
            raise ValueError('Wait for the opening message before simulating a tap.')
        store.set_setting('sandbox_follow:' + event['sender_id'], body['following'])
        engine.receive_webhook({'object': 'instagram', 'entry': [{'id': event['account_id'], 'messaging': [{
            'sender': {'id': event['sender_id']}, 'recipient': {'id': event['account_id']},
            'timestamp': int(time.time() * 1000), 'postback': {'mid': uuid.uuid4().hex,
            'payload': 'replylane:follow:' + event['id']},
        }]}]})
        return jsonify(ok=True)

    @app.post('/api/events/<event_id>/retry')
    def retry_event(event_id):
        with engine.operation_lock, store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            event = db.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone()
            if not event or event['status'] != 'failed':
                raise ValueError('Only a confirmed failed reply can be retried. Uncertain replies require a manual conversation check.')
            if not demo_mode.allowed(db, event, app_id=config.meta_app_id):
                raise ValueError(demo_mode.BLOCKED)
            if event['source'] == 'dm_picker':
                raise ValueError('The Reel picker was removed. This menu cannot be retried.')
            account = db.execute('SELECT status FROM account WHERE singleton=1').fetchone()
            if not account or account['status'] != 'connected':
                raise ValueError('Reconnect Instagram first.')
            if event['source'] == 'older_invite':
                raise ValueError('For this flow, a fresh DM of LINKS is needed to try again.')
            try:
                db.execute("UPDATE events SET status='queued',detail='A manual retry was requested.',attempts=0,next_attempt_at=? WHERE id=? AND status='failed'", (time.time(), event_id))
            except sqlite3.IntegrityError:
                raise ValueError('Another reply already exists for this person and post.') from None
            public_replies.sync_public_replies(db, event_id)
        engine.wake.set()
        return jsonify(ok=True)

    @app.post('/api/events/<event_id>/resolve')
    def resolve_event(event_id):
        event = store.one('SELECT status FROM events WHERE id=?', (event_id,))
        if not event or event['status'] != 'unknown':
            raise ValueError('This reply does not need an uncertainty review.')
        engine.finish(event_id, 'resolved', 'Manually reviewed and closed without resending.')
        return jsonify(ok=True)

    @app.post('/api/events/<event_id>/public-reply/retry')
    def retry_public_reply(event_id):
        with engine.operation_lock, store.connect() as db:
            event = db.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone()
            if event and not demo_mode.allowed(db, event, 'public', app_id=config.meta_app_id):
                raise ValueError(demo_mode.BLOCKED)
            row = db.execute('''SELECT p.status,e.rule_activated_at,e.message_id,e.source,e.status AS event_status,r.active,r.activated_at,r.public_reply_enabled
                FROM public_replies p JOIN events e ON e.id=p.event_id JOIN rules r ON r.id=e.rule_id
                WHERE p.event_id=?''', (event_id,)).fetchone()
            if not row or row['status'] not in ('failed', 'blocked'):
                raise ValueError('Only a confirmed public reply failure can be retried.')
            if not row['active'] or row['activated_at'] != row['rule_activated_at'] or (row['source'] == 'older_invite' and row['event_status'] != 'waiting') or (row['source'] != 'older_invite' and (not row['public_reply_enabled'] or not row['message_id'])):
                raise ValueError('This public reply is no longer eligible. New comments will use the current settings.')
            account = db.execute('SELECT status FROM account WHERE singleton=1').fetchone()
            if not account or account['status'] != 'connected':
                raise ValueError('Reconnect Instagram first.')
            db.execute("UPDATE public_replies SET status='queued',detail='A public reply retry was requested.',attempts=0,next_attempt_at=? WHERE event_id=?", (time.time(), event_id))
        engine.wake.set()
        return jsonify(ok=True)

    @app.post('/api/events/<event_id>/public-reply/resolve')
    def resolve_public_reply(event_id):
        changed = store.execute("UPDATE public_replies SET status='resolved',detail='Public reply reviewed and closed without reposting.' WHERE event_id=? AND status='unknown'", (event_id,))
        if not changed:
            raise ValueError('This public reply does not need an uncertainty review.')
        store.execute("UPDATE events SET status='resolved',detail='Invitation reviewed and closed without reposting.' WHERE id=? AND source='older_invite' AND status='waiting'", (event_id,))
        return jsonify(ok=True)

    def save_media(account, token):
        # Paused automations also need current thumbnails, even when their posts
        # have moved beyond Instagram's first page of recent media.
        required_ids = {row['media_id'] for row in store.all('SELECT DISTINCT media_id FROM rules')}
        media = meta.media(account['id'], token, required_ids=required_ids)
        with store.connect() as db:
            for item in media:
                db.execute('''INSERT INTO media VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                              caption=excluded.caption,kind=excluded.kind,image_url=excluded.image_url,permalink=excluded.permalink''',
                           (item['id'], item.get('caption', 'Untitled post'), item.get('media_type', 'IMAGE'),
                            item.get('thumbnail_url') or item.get('media_url', ''), item.get('permalink', ''), timestamp(item.get('timestamp'))))

    @app.post('/api/media/refresh')
    def refresh_media():
        if config.live:
            account = store.one('SELECT * FROM account WHERE singleton=1')
            if not account:
                raise ValueError('Connect Instagram first.')
            save_media(account, meta.decrypt(account['token']))
        return jsonify(ok=True)

    @app.post('/api/connection/start')
    def connection_start():
        if not config.live or not config.oauth_ready:
            raise ValueError('Complete the Meta setup and switch the server to live mode first.')
        state_value = secrets.token_urlsafe(32)
        session['oauth_state'] = state_value
        session['oauth_started_at'] = time.time()
        return jsonify(url=meta.authorization_url(state_value))

    @app.get('/auth/meta/callback')
    def connection_callback():
        expected = session.pop('oauth_state', '')
        started = session.pop('oauth_started_at', 0)
        if not authenticated() or not expected or time.time() - started > 600 or not hmac.compare_digest(expected, request.args.get('state', '')):
            return redirect('/?connection=invalid')
        if request.args.get('error') or not request.args.get('code'):
            return redirect('/?connection=cancelled')
        try:
            result = meta.exchange_code(request.args['code'])
            token = result.get('access_token')
            if not isinstance(token, str) or not token:
                raise MetaError('Meta did not return an access token. Try connecting again.')
            account = meta.discover_account(token)
            guard = app.extensions.get('account_guard', lambda account_id: nullcontext())
            with guard(account['id']):
                previous = store.one('SELECT id FROM account WHERE singleton=1')
                if previous and previous['id'] != account['id']:
                    raise MetaError('Each workspace supports one account. Disconnect the previous account before choosing another.')
                meta.subscribe(account['id'], token)
                now = time.time()
                expiry = now + int(result['expires_in']) if result.get('expires_in') else None
                with store.connect() as db:
                    db.execute('''INSERT INTO account(singleton,id,username,business_id,token,expires_at,status,detail,connected_at,checked_at,subscribed)
                                  VALUES(1,?,?,?,?,?,'connected','',?,?,1)
                                  ON CONFLICT(singleton) DO UPDATE SET id=excluded.id,username=excluded.username,business_id=excluded.business_id,
                                  token=excluded.token,expires_at=excluded.expires_at,status='connected',detail='',checked_at=excluded.checked_at,subscribed=1''',
                               (account['id'], account['username'], account.get('business_id', ''), meta.encrypt(token), expiry, now, now))
                    db.execute("UPDATE events SET status='queued',detail='Connection restored. Waiting to send.',next_attempt_at=? WHERE status='blocked'", (now,))
            save_media(account, token)
            engine.check_connection()
            store.set_setting('connection_error', None)
            engine.wake.set()
            return redirect('/?connection=success')
        except (MetaError, ValueError) as exc:
            store.set_setting('connection_error', str(exc))
            return redirect('/?connection=failed')

    @app.post('/api/connection/check')
    def connection_check():
        engine.check_connection()
        return jsonify(ok=True)

    @app.post('/api/connection/disconnect')
    def disconnect():
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict) or body.get('confirm') != 'disconnect':
            raise ValueError('Confirm that you want to disconnect and delete workspace data.')
        warning = None
        with engine.operation_lock:
            account = store.one('SELECT * FROM account WHERE singleton=1')
            if config.live and account:
                try:
                    meta.unsubscribe(account['id'], meta.decrypt(account['token']))
                except MetaError:
                    warning = 'Local data was deleted. Also remove this app from your Instagram app permissions to revoke any remaining Meta access.'
            with store.connect() as db:
                for table in ('demo_receipts', 'demo_config', 'dm_requests', 'earlier_previews', 'public_replies', 'follow_interactions', 'events', 'attempts', 'rules', 'media', 'account', 'settings'):
                    db.execute('DELETE FROM ' + table)
            if brands.reply_voice.direct:
                brands.reply_voice.direct.disconnect('instagram')
            if not config.live:
                store.seed_sandbox()
        return jsonify(ok=True, warning=warning)

    @app.get('/webhooks/instagram')
    def verify_webhook():
        if not config.live or not config.meta_verify_token:
            return 'Live webhook is not configured.', 503
        if request.args.get('hub.mode') != 'subscribe' or not hmac.compare_digest(request.args.get('hub.verify_token', ''), config.meta_verify_token):
            return 'Verification failed.', 403
        return request.args.get('hub.challenge', ''), 200, {'Content-Type': 'text/plain'}

    @app.post('/webhooks/instagram')
    def receive_webhook():
        if not config.live or not config.meta_app_secret:
            return jsonify(error='Live webhook is not configured.'), 503
        raw = request.get_data()
        expected = 'sha256=' + hmac.new(config.meta_app_secret.encode(), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(request.headers.get('X-Hub-Signature-256', ''), expected):
            return jsonify(error='Invalid webhook signature.'), 403
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(error='Invalid webhook payload.'), 400
        # Receipt only follows a successful SQLite commit. Meta can redeliver on any failure.
        engine.receive_webhook(payload, signature_verified=True, verified_app_id=config.meta_app_id)
        brands.receive(payload)
        return jsonify(received=True)

    @app.get('/api/demo')
    def demo_status():
        return jsonify(demo_mode.read(store))

    @app.put('/api/demo')
    def demo_save():
        return jsonify(demo_mode.save(engine, request.get_json(silent=True)))

    @app.post('/api/demo/enabled')
    def demo_enabled():
        result = demo_mode.set_enabled(engine, request.get_json(silent=True))
        engine.wake.set()
        return jsonify(result)

    if start_worker and not defer_workers:
        engine.start()
        brands.start()
        business.start()
        push.start()
    return app
