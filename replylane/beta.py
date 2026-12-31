"""A single process gateway with one private application and encryption key per creator.

Only the account registry selects a workspace. URLs, form data and client supplied
headers can never select the workspace used for an authenticated API request.
"""
import hashlib
import hmac
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse, urlencode

from flask import Flask, jsonify, redirect, request, send_from_directory, session
from itsdangerous import BadSignature
from werkzeug.wrappers import Request, Response

from . import instagram_events, rate_limits
from .beta_accounts import Accounts, CAPACITY, SESSION_SECONDS
from .meta import MetaError
from .web import WORKSPACE_CSP, create_app
from .push import PushHub
from .ai_jobs import AIJobs
from .scheduler import Scheduler, HealthWatch

COOKIE = 'jc_beta'


class BetaGateway:
    def __init__(self, config, start_worker=True, meta_factory=None):
        self.config = config
        self.start_worker = start_worker
        self.meta_factory = meta_factory
        self.lock = threading.RLock()
        signup_key = hmac.new(config.secret.encode(), b'beta-signup-link-v1', hashlib.sha256).digest()
        self.accounts = Accounts(config.data_dir / 'beta', signup_key)
        self.apps = {}
        self.routes = {}
        self.route_lock = threading.RLock()
        self.initializing = True
        self.quota_registry = rate_limits.AppQuotaRegistry()
        self.ai_jobs = AIJobs()
        self.scheduler = Scheduler()
        self.push_hub = PushHub(config)
        self.owner = create_app(config, start_worker=start_worker,
                                meta_client=meta_factory(config) if meta_factory else None,
                                quota_registry=self.quota_registry, push_hub=self.push_hub, defer_workers=True,
                                ai_jobs=self.ai_jobs)
        self.watch_account('owner', self.owner)
        self.extensions = self.owner.extensions
        self.owner.extensions['account_guard'] = lambda account: self.account_guard('owner', account)
        self.portal = Flask('replylane.beta', static_folder='static', static_url_path='/static')
        self.portal.config.update(
            SECRET_KEY=hmac.new(config.secret.encode(), b'beta-forms-v1', hashlib.sha256).hexdigest(),
            MAX_CONTENT_LENGTH=16 * 1024, SESSION_COOKIE_NAME='jc_beta_form',
            SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
            SESSION_COOKIE_SECURE=config.base_url.startswith('https://'),
        )
        self.register_portal()
        self.register_admin()
        # Eagerly load existing workspaces so reception and approved automations
        # continue after restart, even when the creator is signed out.
        for user in self.accounts.users():
            self.workspace_app(user)
        # Load every persisted quota pause before any workspace can send.
        # Starting workers while loading peers also caused a startup stampede.
        self.initializing = False
        if start_worker:
            self.start_services(self.owner)
            for user in self.accounts.users():
                if user['enabled']:
                    self.start_services(self.apps[user['id']])
            self.scheduler.start()

    def start_services(self, app):
        for key in ('engine', 'brands', 'business', 'push'):
            app.extensions[key].start(scheduler=self.scheduler)
        app.extensions['health_watch'] = HealthWatch(app, self.scheduler)

    @staticmethod
    def stop_services(app):
        app.extensions['engine'].stop()
        app.extensions['brands'].stop()
        for key in ('business', 'push'):
            thread = getattr(app.extensions[key], 'thread', None)
            if hasattr(thread, 'cancel'):
                thread.cancel()
        if 'health_watch' in app.extensions:
            app.extensions['health_watch'].stop()

    def watch_account(self, uid, app):
        store = app.extensions['store']
        previous = [None]
        def changed(db):
            row = db.execute('SELECT id FROM account WHERE singleton=1').fetchone()
            account = str(row['id']) if row else None
            with self.route_lock:
                if account == previous[0]:
                    return
                if previous[0] in self.routes:
                    self.routes[previous[0]].pop(uid, None)
                    if not self.routes[previous[0]]:
                        del self.routes[previous[0]]
                if account:
                    self.routes.setdefault(account, {})[uid] = app
                previous[0] = account
        store.commit_observer = changed
        with store.connect() as db:
            changed(db)

    def workspace_app(self, user):
        with self.lock:
            uid = user['id']
            if uid not in self.apps:
                directory = self.accounts.directory / 'workspaces' / uid
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                directory.chmod(0o700)
                key = hmac.new(self.config.secret.encode(), ('creator-workspace-v1:' + uid).encode(), hashlib.sha256).hexdigest()
                config = replace(self.config, data_dir=directory, secret=key, admin_password=secrets.token_urlsafe(48))
                config.workspace_id = uid
                app = create_app(config, start_worker=self.start_worker and bool(user['enabled']),
                                 meta_client=self.meta_factory(config) if self.meta_factory else None,
                                 workspace_id=uid, quota_registry=self.quota_registry, push_hub=self.push_hub,
                                 defer_workers=True, ai_jobs=self.ai_jobs)
                app.extensions['reel_scripts'].job_allowed = lambda: bool((self.accounts.user(uid) or {}).get('enabled'))
                app.extensions['workspace_logout'] = self.logout_response
                app.extensions['account_guard'] = lambda account: self.account_guard(uid, account)
                self.apps[uid] = app
                self.watch_account(uid, app)
                if not self.initializing and self.start_worker and user['enabled']:
                    self.start_services(app)
            return self.apps[uid]

    @contextmanager
    def account_guard(self, workspace_id, account_id):
        # The lock spans subscription and the account insert. Suspended accounts
        # remain reserved, preventing another workspace inheriting their webhook.
        with self.lock:
            with self.route_lock:
                owners = list(self.routes.get(str(account_id), {}))
            for uid in owners:
                if uid != workspace_id:
                    raise MetaError('This Instagram account is already connected to another workspace. Contact the beta operator.')
            yield

    def logout_response(self):
        self.accounts.logout(request.cookies.get(COOKIE))
        response = jsonify(ok=True, redirect='/beta')
        # Keep a signed out marker. An expired creator login must never silently
        # fall back to an existing operator login in the same browser.
        response.set_cookie(COOKIE, 'signed-out', httponly=True, samesite='Lax',
                            secure=self.config.base_url.startswith('https://'), max_age=30 * 86400)
        response.delete_cookie('jc_workspace')
        return response

    def login_response(self, uid):
        self.accounts.logout(request.cookies.get(COOKIE))
        token = self.accounts.start_session(uid)
        session.clear()
        response = jsonify(ok=True, redirect='/')
        response.set_cookie(COOKIE, token, httponly=True, samesite='Lax',
                            secure=self.config.base_url.startswith('https://'), max_age=SESSION_SECONDS)
        response.delete_cookie('session')
        response.delete_cookie('jc_workspace')
        return response

    def register_portal(self):
        app = self.portal

        @app.before_request
        def protect():
            if not self.config.allows_host(request.host, request.path, request.method):
                return jsonify(error='This host is not configured for the app.'), 400
            if request.path.startswith('/api/beta/') and request.method != 'GET':
                origin = request.headers.get('Origin')
                if origin and origin not in {self.config.base_url, request.host_url.rstrip('/')}:
                    return jsonify(error='This request came from a different site.'), 403
                token = request.headers.get('X-CSRF-Token', '')
                if not token or not hmac.compare_digest(token, session.get('csrf', '')):
                    return jsonify(error='Refresh this page and try again.'), 403

        @app.after_request
        def secure(response):
            response.headers.update({
                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                'X-Frame-Options': 'DENY', 'Referrer-Policy': 'no-referrer',
                'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            })
            # Owner login stays on this document when it reveals the workspace.
            # It needs the same image policy as the authenticated home page.
            if request.path == '/owner':
                response.headers['Content-Security-Policy'] = WORKSPACE_CSP
            return response

        @app.errorhandler(ValueError)
        def bad_request(error):
            return jsonify(error=str(error)), 400

        def body():
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                raise ValueError('Enter your account details.')
            return data

        def throttled(data):
            address = request.remote_addr or ''
            email = str(data.get('email', ''))[:254].strip().lower()
            return not (self.accounts.throttle('ip:' + address, 120) and self.accounts.throttle('email:' + email, 10))

        @app.get('/beta')
        @app.get('/beta/join')
        @app.get('/beta/signup')
        @app.get('/beta/reset')
        def page():
            return send_from_directory(app.static_folder, 'beta.html')

        @app.get('/beta/terms')
        def terms():
            return send_from_directory(app.static_folder, 'beta-terms.html')

        @app.get('/owner')
        def owner_page():
            self.accounts.logout(request.cookies.get(COOKIE))
            response = send_from_directory(app.static_folder, 'index.html')
            response.delete_cookie(COOKIE)
            response.delete_cookie('jc_workspace')
            return response

        @app.get('/api/beta/session')
        def current_session():
            if 'csrf' not in session:
                session['csrf'] = secrets.token_urlsafe(32)
            user = self.accounts.session_user(request.cookies.get(COOKIE))
            return jsonify(csrf=session['csrf'], user=user)

        @app.post('/api/beta/login')
        def login():
            data = body()
            if throttled(data):
                return jsonify(error='Too many attempts. Try again in ten minutes.'), 429
            uid = self.accounts.authenticate(data.get('email'), data.get('password'))
            if not uid:
                return jsonify(error='The email or password did not match an active account.'), 401
            self.workspace_app(self.accounts.user(uid))
            return self.login_response(uid)

        @app.post('/api/beta/accept')
        def accept():
            data = body()
            if throttled(data):
                return jsonify(error='Too many attempts. Try again in ten minutes.'), 429
            uid = self.accounts.accept(data.get('token'), data.get('email'), data.get('name'),
                                       data.get('password'), data.get('agreement'))
            self.workspace_app(self.accounts.user(uid))
            return self.login_response(uid)

        @app.post('/api/beta/signup/check')
        def check_signup():
            with self.accounts.connect() as db:
                self.accounts.check_signup(db, body().get('token'))
            return jsonify(ok=True)

        @app.post('/api/beta/signup')
        def signup():
            data = body()
            if throttled(data):
                return jsonify(error='Too many attempts. Try again in ten minutes.'), 429
            uid = self.accounts.signup(data.get('token'), data.get('email'), data.get('name'),
                                       data.get('instagram'), data.get('password'), data.get('agreement'))
            self.workspace_app(self.accounts.user(uid))
            return self.login_response(uid)

        @app.post('/api/beta/logout')
        def logout():
            return self.logout_response()

        @app.post('/webhooks/instagram')
        def receive_instagram():
            if not self.config.live or not self.config.meta_app_secret:
                return jsonify(error='Live webhook is not configured.'), 503
            request.max_content_length = 1024 * 1024
            raw = request.get_data()
            expected = 'sha256=' + hmac.new(self.config.meta_app_secret.encode(), raw, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(request.headers.get('X-Hub-Signature-256', ''), expected):
                return jsonify(error='Invalid webhook signature.'), 403
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict) or not isinstance(payload.get('entry', []), list):
                return jsonify(error='Invalid webhook payload.'), 400
            entries = [instagram_events.normalize(row) for row in payload.get('entry', []) if isinstance(row, dict)]
            with self.lock:
                grouped = {}
                for entry in entries:
                    grouped.setdefault(str(entry.get('id')), []).append(entry)
                for account_id, selected in grouped.items():
                    with self.route_lock:
                        targets = list(self.routes.get(account_id, {}).items())
                    target = targets[0] if len(targets) == 1 else None
                    user = self.accounts.user(target[0]) if target and target[0] != 'owner' else None
                    allowed = target and (target[0] == 'owner' or user and user['enabled'])
                    for entry in selected:
                        instagram_events.trace(entry, bool(allowed))
                    if not allowed:
                        continue
                    app = target[1]
                    scoped = dict(payload, entry=selected)
                    app.extensions['engine'].receive_webhook(scoped, signature_verified=True,
                                                              verified_app_id=self.config.meta_app_id)
                    app.extensions['brands'].receive(scoped)
            return jsonify(received=True)

        @app.get('/healthz')
        def health():
            active = {user['id'] for user in self.accounts.users() if user['enabled']}
            with self.lock:
                apps = [self.owner] + [app for uid, app in self.apps.items() if uid in active]
            healthy = database_ok = worker_ok = True
            pools_healthy = self.scheduler.healthy() if self.start_worker else None
            for workspace in apps:
                watch = workspace.extensions.get('health_watch')
                if watch:
                    database, worker = watch.snapshot(pools_healthy)
                    healthy = healthy and database and worker
                    database_ok = database_ok and database
                    worker_ok = worker_ok and worker
                else:
                    with workspace.test_request_context('/healthz'):
                        response, status = workspace.view_functions['healthz']()
                        healthy = healthy and status == 200
                        database_ok = database_ok and response.json['database'] == 'ok'
                        worker_ok = worker_ok and response.json['worker'] == 'ok'
            return jsonify(status='ok' if healthy else 'degraded', workspaces=len(apps),
                           database='ok' if database_ok else 'unavailable',
                           worker='ok' if worker_ok else 'unavailable'), 200 if healthy else 503

    def register_admin(self):
        app = self.owner

        def signup_info(action=None):
            token, public = self.accounts.signup_link(action)
            url = None
            if token:
                url = self.config.base_url + '/beta/signup'
                if not public:
                    url += '#' + token
                elif self.config.base_url == 'https://ports-vegetable-exercise-grip.trycloudflare.com':
                    # The short address forwards to this pilot only.
                    url = 'https://justcreate.up.railway.app'
            return dict(signup_url=url, public_signup=public)

        @app.get('/beta/admin')
        def admin_page():
            # No creator information is embedded in HTML. The API below requires
            # the existing operator session and CSRF protection.
            return send_from_directory(app.static_folder, 'beta-admin.html')

        @app.get('/api/beta-admin')
        def list_accounts():
            users, invites = self.accounts.users(), self.accounts.invitations()
            pending = [i for i in invites if not i['user_id'] and not i['used_at'] and not i['revoked_at'] and i['expires_at'] > time.time()]
            return jsonify(capacity=CAPACITY, reserved=len(users) + len(pending), users=users,
                           invitations=invites, **signup_info())

        def body():
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                raise ValueError('Enter the creator details.')
            return data

        @app.post('/api/beta-admin/signup-link')
        def manage_signup():
            return jsonify(**signup_info(body().get('action', '')))

        @app.post('/api/beta-admin/invites')
        def invite():
            data = body()
            token = self.accounts.invite(data.get('email'), data.get('name'))
            return jsonify(url=self.config.base_url + '/beta/join#' + token)

        @app.post('/api/beta-admin/invites/<invite_id>/revoke')
        def revoke(invite_id):
            self.accounts.revoke_invite(invite_id)
            return jsonify(ok=True)

        @app.post('/api/beta-admin/users/<user_id>/reset')
        def reset(user_id):
            user = self.accounts.user(user_id)
            if not user:
                raise ValueError('Creator account not found.')
            token = self.accounts.invite(user['email'], user['name'], user_id=user_id)
            return jsonify(url=self.config.base_url + '/beta/reset#' + token)

        @app.post('/api/beta-admin/users/<user_id>/suspend')
        def suspend(user_id):
            with self.lock:
                self.accounts.suspend(user_id)
                workspace = self.apps.get(user_id)
                if workspace:
                    self.stop_services(workspace)
            return jsonify(ok=True)

        @app.post('/api/beta-admin/users/<user_id>/resume')
        def resume(user_id):
            with self.lock:
                user = self.accounts.user(user_id)
                if not user:
                    raise ValueError('Creator account not found.')
                if user['enabled']:
                    return jsonify(ok=True)
                workspace = self.workspace_app(user)
                services = [workspace.extensions[name] for name in ('engine', 'brands', 'business', 'push')]
                scan = services[0].scan_thread
                reconcile = services[0].reconcile_job
                direct = services[1].reply_voice.direct
                if (scan and scan.is_alive()) or (reconcile and reconcile.is_alive()) or (direct and direct.running()) or any(getattr(service, 'thread', None) and service.thread.is_alive() for service in services):
                    return jsonify(error='Processing is still stopping. Try again shortly.'), 409
                self.accounts.resume(user_id)
                if self.start_worker:
                    services[0].stopped.clear()
                    services[1].stop_event.clear()
                    self.start_services(workspace)
            return jsonify(ok=True)

    def __call__(self, environ, start_response):
        environ.pop('replylane.workspace_id', None)
        environ.pop('replylane.workspace', None)
        req = Request(environ)
        path = req.path
        notification_args = {key: req.args[key][:100] for key in
                             ('push_workspace', 'push_deal', 'push_invoice', 'push_view') if key in req.args}
        sign_in = '/beta' + ('?' + urlencode(notification_args) if notification_args else '')
        if path in ('/beta', '/beta/join', '/beta/signup', '/beta/reset', '/beta/terms', '/owner', '/healthz') or path.startswith('/api/beta/') or (path == '/webhooks/instagram' and req.method == 'POST'):
            return self.portal(environ, start_response)
        if path.startswith('/webhooks/beta/'):
            parts = path.split('/')
            user = self.accounts.user(parts[3]) if len(parts) == 5 and parts[4] == 'whatsapp' else None
            if not user or not user['enabled']:
                return Response('Not found.', status=404)(environ, start_response)
            environ['PATH_INFO'] = '/webhooks/whatsapp'
            return self.workspace_app(user)(environ, start_response)
        if path.startswith('/webhooks/') or path in ('/healthz', '/privacy', '/data-deletion', '/sw.js', '/manifest.webmanifest') or path.startswith('/static/'):
            return self.owner(environ, start_response)
        token = req.cookies.get(COOKIE)
        if token:
            user = self.accounts.session_user(token)
            if not user:
                response = Response('{"error":"Sign in to your creator workspace.","redirect":"/beta"}', status=401, content_type='application/json') if path.startswith('/api/') else redirect(sign_in)
                response.headers['Cache-Control'] = 'no-store'
                return response(environ, start_response)
            if path.startswith('/api/beta-admin') or path == '/beta/admin':
                return Response('Operator access required.', status=403)(environ, start_response)
            environ['replylane.workspace_id'] = user['id']
            environ['replylane.workspace'] = {'name': user['name'], 'email': user['email']}
            return self.workspace_app(user)(environ, start_response)
        if path == '/':
            try:
                auth = self.owner.session_interface.get_signing_serializer(self.owner).loads(req.cookies.get('session', ''), max_age=SESSION_SECONDS)
            except BadSignature:
                auth = {}
            if not auth.get('authenticated'):
                return redirect(sign_in)(environ, start_response)
        return self.owner(environ, start_response)

    def stop(self):
        self.ai_jobs.stop()
        self.scheduler.stop()
        for app in [self.owner] + list(self.apps.values()):
            self.stop_services(app)


def create_beta_app(config, start_worker=True, meta_factory=None):
    return BetaGateway(config, start_worker=start_worker, meta_factory=meta_factory)
