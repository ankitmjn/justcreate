"""Receive WhatsApp Cloud API enquiries. This integration never sends messages."""
import hashlib
import hmac
import json
import math
import re
import secrets
import threading
import time

import requests
from flask import jsonify, request


class WhatsAppError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def obj(value):
    return value if isinstance(value, dict) else {}


def rows(value):
    return value if isinstance(value, list) else []


def text(value, limit=20000):
    return value[:limit].strip() if isinstance(value, str) else ''


def numeric_id(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9]{3,40}', value)


def user_id(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9._:+-]{3,200}', value)


class WhatsAppInbox:
    def __init__(self, service):
        self.service, self.store, self.config = service, service.store, service.config
        self.cipher = service.meta.cipher
        self.lock = threading.RLock()
        self.http = requests.Session()

    @property
    def callback(self):
        workspace = getattr(self.config, 'workspace_id', '')
        return self.config.base_url + ('/webhooks/beta/' + workspace if workspace else '/webhooks') + '/whatsapp'

    def read(self):
        value = self.store.get('whatsapp_connection')
        if not value:
            return {'version': 0}
        try:
            return json.loads(self.cipher.decrypt(value.encode()))
        except Exception:
            raise WhatsAppError('Saved WhatsApp setup cannot be read. Restore the workspace encryption key.', 503) from None

    def save(self, value):
        self.store.put('whatsapp_connection', self.cipher.encrypt(json.dumps(value).encode()).decode())

    def status(self, setup=False):
        with self.lock:
            c = self.read()
            configured = bool(c.get('access_token'))
            verified = c.get('verified_url') == self.callback
            subscribed = bool(c.get('subscribed'))
            state = ('not_connected' if not configured else 'needs_webhook' if not verified
                     else 'needs_subscription' if not subscribed else 'receiving' if c.get('last_received')
                     else 'waiting_for_message')
            result = dict(configured=configured, connected=configured and verified and subscribed,
                          state=state, account=c.get('display_phone', ''), name=c.get('name', ''),
                          last_received=c.get('last_received'), incoming_only=True)
            if setup:
                result.update(version=c['version'], app_id=c.get('app_id', self.config.meta_app_id),
                              can_reuse_meta_secret=bool(self.config.meta_app_secret),
                              waba_id=c.get('waba_id', ''), phone_id=c.get('phone_id', ''),
                              callback=self.callback, verify_token=c.get('verify_token', ''),
                              webhook_verified=verified, subscribed=subscribed, live=self.config.live)
            return result

    def graph(self, method, path, token, params=None):
        # Fixed provider origin, no redirect following, and no provider error text
        # returned to the browser: Graph errors can contain supplied credentials.
        try:
            response = self.http.request(method, 'https://graph.facebook.com/' + self.config.meta_api_version + '/' + path,
                headers={'Authorization': 'Bearer ' + token}, params=params, timeout=(5, 20), allow_redirects=False)
            result = response.json()
        except (requests.RequestException, ValueError):
            raise WhatsAppError('WhatsApp could not be reached. Check the connection and try again.', 502) from None
        if not isinstance(result, dict) or not 200 <= response.status_code < 300 or result.get('error'):
            code = obj(obj(result).get('error')).get('code')
            if code == 190:
                raise WhatsAppError('The WhatsApp access token expired or was revoked. Save a new token.', 409)
            if code in (4, 17, 32, 613, 80007, 80008) or response.status_code == 429:
                raise WhatsAppError('Meta is limiting WhatsApp setup requests. Wait a few minutes and try again.', 429)
            raise WhatsAppError('Meta could not verify WhatsApp access. Check the app, account IDs and token permissions.', 502)
        return result

    def check_version(self, data, current):
        if type(data.get('version')) is not int or data['version'] != current['version']:
            raise WhatsAppError('WhatsApp setup changed. Refresh this page before trying again.', 409)

    def configure(self, data):
        if not self.config.live:
            raise WhatsAppError('Connect WhatsApp in the live workspace. Sandbox connections are not sent to Meta.', 409)
        with self.lock:
            old = self.read()
            self.check_version(data, old)
            app_id, waba_id, phone_id = (data.get(k, '') for k in ('app_id', 'waba_id', 'phone_id'))
            if not all(numeric_id(v) for v in (app_id, waba_id, phone_id)):
                raise WhatsAppError('Enter numeric Meta app, WhatsApp account and phone number IDs.')
            secret = data.get('app_secret', '')
            if not secret:
                secret = (old.get('app_secret') if app_id == old.get('app_id') else None) or (
                    self.config.meta_app_secret if app_id == self.config.meta_app_id else '')
            token = data.get('access_token', '')
            if not isinstance(secret, str) or not re.fullmatch(r'[a-fA-F0-9]{32}', secret):
                raise WhatsAppError('Enter the 32 character Meta app secret for the WhatsApp app.')
            if not isinstance(token, str) or not 20 <= len(token) <= 4096 or re.search(r'\s', token):
                raise WhatsAppError('Enter a WhatsApp access token with messaging and management permissions.')
            info = obj(self.graph('GET', 'debug_token', app_id + '|' + secret, {'input_token': token}).get('data'))
            if not info.get('is_valid') or str(info.get('app_id')) != app_id:
                raise WhatsAppError('The access token must belong to this Meta app.', 409)
            scopes = {scope for scope in rows(info.get('scopes')) if isinstance(scope, str)}
            if not {'whatsapp_business_management', 'whatsapp_business_messaging'} <= scopes:
                raise WhatsAppError('The token needs whatsapp_business_management and whatsapp_business_messaging permissions.', 409)
            for key in ('expires_at', 'data_access_expires_at'):
                expiry = info.get(key, 0)
                if type(expiry) not in (int, float) or not math.isfinite(expiry) or (expiry and expiry <= time.time()):
                    raise WhatsAppError('The WhatsApp token has expired. Generate a new token.', 409)
            phone, after = None, None
            for _ in range(20):
                params = {'fields': 'id,display_phone_number,verified_name', 'limit': 100}
                if after:
                    params['after'] = after
                page = self.graph('GET', waba_id + '/phone_numbers', token, params)
                phone = next((r for r in rows(page.get('data')) if obj(r).get('id') == phone_id), None)
                if phone:
                    break
                paging = obj(page.get('paging'))
                after = obj(paging.get('cursors')).get('after') if paging.get('next') else None
                if not isinstance(after, str) or not after:
                    break
            if not phone:
                raise WhatsAppError('That phone number ID is not available under this WhatsApp account.', 409)
            health = self.graph('GET', phone_id, token, {'fields': 'status'})
            if health.get('status') != 'CONNECTED':
                raise WhatsAppError('Register this number for Cloud API and confirm its Connected status in WhatsApp Manager first.', 409)
            same = all(old.get(k) == v for k, v in [('app_id', app_id), ('waba_id', waba_id), ('phone_id', phone_id)])
            c = dict(version=old['version'] + 1, app_id=app_id, waba_id=waba_id, phone_id=phone_id,
                     app_secret=secret, access_token=token, display_phone=text(phone.get('display_phone_number'), 100),
                     name=text(phone.get('verified_name'), 200), verify_token=old.get('verify_token') if same else secrets.token_urlsafe(32),
                     verified_url=old.get('verified_url', '') if same else '',
                     subscribed=old.get('subscribed', False) if same else False,
                     last_received=old.get('last_received') if same else None)
            self.save(c)
            return self.status(setup=True)

    def subscribe(self, data):
        with self.lock:
            c = self.read()
            self.check_version(data, c)
            if not self.config.live or not c.get('access_token') or c.get('verified_url') != self.callback:
                raise WhatsAppError('Save your WhatsApp setup and verify the callback in Meta first.', 409)
            result = self.graph('POST', c['waba_id'] + '/subscribed_apps', c['access_token'])
            if result.get('success') is not True:
                raise WhatsAppError('Meta did not confirm the WhatsApp subscription. Try again.', 502)
            c.update(subscribed=True, version=c['version'] + 1)
            self.save(c)
            return self.status(setup=True)

    def disconnect(self, data):
        with self.lock:
            c = self.read()
            self.check_version(data, c)
            # Do not unsubscribe this Meta app across other numbers sharing a WABA.
            self.save({'version': c['version'] + 1, 'disconnected': True})
            return self.status(setup=True)

    def verify(self, args):
        with self.lock:
            c = self.read()
            if not self.config.live or not c.get('verify_token'):
                raise WhatsAppError('WhatsApp is not configured.', 503)
            if (args.get('hub.mode') != 'subscribe' or not args.get('hub.challenge')
                or not hmac.compare_digest(args.get('hub.verify_token', '').encode(), c['verify_token'].encode())):
                raise WhatsAppError('WhatsApp verification failed.', 403)
            c['verified_url'] = self.callback
            self.save(c)
            return args['hub.challenge']

    def receive(self, raw, signature):
        with self.lock:
            c = self.read()
            if c.get('disconnected'):
                return 0
            if not self.config.live or not c.get('app_secret'):
                raise WhatsAppError('WhatsApp is not configured.', 503)
            expected = 'sha256=' + hmac.new(c['app_secret'].encode(), raw, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature.encode(), expected.encode()):
                raise WhatsAppError('Invalid WhatsApp webhook signature.', 403)
            try:
                payload = json.loads(raw)
            except (ValueError, UnicodeError):
                raise WhatsAppError('Invalid WhatsApp webhook payload.') from None
            if not isinstance(payload, dict):
                raise WhatsAppError('Invalid WhatsApp webhook payload.')
            if payload.get('object') != 'whatsapp_business_account':
                return 0
            count, seen = 0, 0
            for entry in rows(payload.get('entry')):
                if obj(entry).get('id') != c['waba_id']:
                    continue
                for change in rows(entry.get('changes')):
                    value = obj(obj(change).get('value'))
                    if (obj(change).get('field') != 'messages' or value.get('messaging_product') != 'whatsapp'
                        or obj(value.get('metadata')).get('phone_number_id') != c['phone_id']):
                        continue
                    for message in rows(value.get('messages')):
                        own_phone = re.sub(r'\D', '', c.get('display_phone', ''))
                        if own_phone and obj(message).get('from') == own_phone:
                            continue
                        parsed = parse_message(obj(message), rows(value.get('contacts')))
                        if not parsed:
                            continue
                        person, name, mid, body, stamp, metadata, manual = parsed
                        _, created = self.store.ingest('whatsapp', c['phone_id'], person, person, name, '',
                            mid, body, stamp, metadata, manual_review=manual)
                        count += int(created)
                        seen += 1
            if seen:
                c['last_received'] = time.time()
                self.save(c)
                self.service.wake.set()
            return count


def parse_message(message, contacts):
    kind, mid = message.get('type'), message.get('id')
    person = message.get('from_user_id') or message.get('from')
    if (not isinstance(kind, str) or kind in ('reaction', 'system') or message.get('is_echo') or message.get('is_self')
        or not user_id(person) or not isinstance(mid, str) or not 1 <= len(mid) <= 2000):
        return None
    try:
        stamp = int(message.get('timestamp', ''))
    except (ValueError, TypeError, OverflowError):
        return None
    if not time.time() - 30 * 86400 <= stamp <= time.time() + 60:
        return None
    contact = next((obj(c) for c in contacts if obj(c).get('user_id') == person or obj(c).get('wa_id') == person), {})
    name = text(obj(contact.get('profile')).get('name'), 200) or text(obj(contact.get('profile')).get('username'), 200)
    metadata = {'whatsapp_type': text(kind, 40), 'phone': text(message.get('from'), 40)}
    manual = ''
    if kind == 'text':
        body = text(obj(message.get('text')).get('body'))
        if not body:
            return None
    elif kind == 'button':
        body = text(obj(message.get('button')).get('text'))
        if not body:
            return None
    elif kind == 'interactive':
        interactive = obj(message.get('interactive'))
        body = text(obj(interactive.get('button_reply')).get('title')) or text(obj(interactive.get('list_reply')).get('title'))
        if not body:
            body, manual = 'Interactive WhatsApp message received.', 'Review this interactive message in your WhatsApp inbox.'
    else:
        labels = {'image': 'Image', 'video': 'Video', 'audio': 'Voice or audio message', 'document': 'Document',
                  'sticker': 'Sticker', 'location': 'Location', 'contacts': 'Contact card', 'order': 'Order'}
        label = labels.get(kind, 'Unsupported WhatsApp message')
        attachment = obj(message.get(kind)) if isinstance(kind, str) else {}
        caption = text(attachment.get('caption'))
        body = (caption + '\n\n' if caption else '') + label + ' received. Open your WhatsApp inbox to review it.'
        manual = 'This message includes content JustCreate cannot read. Review it in your WhatsApp inbox before classifying or replying.'
        # Store a receipt only. No download of media, arbitrary links, or voice transcription.
        metadata['filename'] = text(attachment.get('filename'), 200)
    return person, name, mid, body, min(stamp, time.time()), metadata, manual


def register_whatsapp(app, service):
    inbox = service.whatsapp

    @app.errorhandler(WhatsAppError)
    def whatsapp_error(error):
        return jsonify(error=str(error)), error.status

    @app.get('/api/brands/whatsapp')
    def whatsapp_status():
        return jsonify(inbox.status(setup=True))

    def data():
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            raise WhatsAppError('Enter your WhatsApp setup details.')
        return value

    @app.post('/api/brands/whatsapp/configure')
    def whatsapp_configure():
        return jsonify(inbox.configure(data()))

    @app.post('/api/brands/whatsapp/subscribe')
    def whatsapp_subscribe():
        return jsonify(inbox.subscribe(data()))

    @app.post('/api/brands/whatsapp/disconnect')
    def whatsapp_disconnect():
        return jsonify(inbox.disconnect(data()))

    @app.get('/webhooks/whatsapp')
    def whatsapp_verify():
        return inbox.verify(request.args), 200, {'Content-Type': 'text/plain', 'Cache-Control': 'no-store'}

    @app.post('/webhooks/whatsapp')
    def whatsapp_receive():
        inbox.receive(request.get_data(), request.headers.get('X-Hub-Signature-256', ''))
        return jsonify(received=True)
