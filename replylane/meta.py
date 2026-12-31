import base64
import hashlib
import math
import re
import time
import threading
from urllib.parse import urlencode

import requests
from cryptography.fernet import Fernet

from . import rate_limits


class MetaError(Exception):
    def __init__(self, detail, kind='failed', retry_after=60, *, rate_limited=False, provider_code=None, provider_subcode=None, endpoint=None, cooldown_until=None, cooldown_scope=None, provider_scope=None, recovery_attempt=1, provider_trace_id=None):
        super().__init__(detail)
        self.kind = kind
        self.retry_after = retry_after
        self.rate_limited = rate_limited
        self.provider_code, self.provider_subcode = provider_code, provider_subcode
        self.endpoint, self.cooldown_until = endpoint, cooldown_until
        self.cooldown_scope = cooldown_scope
        self.provider_scope, self.recovery_attempt = provider_scope, recovery_attempt
        self.provider_trace_id = (provider_trace_id if isinstance(provider_trace_id, str)
            and re.fullmatch(r'[A-Za-z0-9_-]{8,128}', provider_trace_id) else None)


class MetaClient:
    def __init__(self, config):
        self.config = config
        self.rate_store = None
        self.request_lock = threading.Lock()
        self.inbox_lock = threading.Lock()
        self.inbox_http = requests.Session()
        self.base = 'https://graph.facebook.com/' + config.meta_api_version
        self.http = requests.Session()
        self.cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(config.secret.encode()).digest()))

    def encrypt(self, value):
        return self.cipher.encrypt(value.encode()).decode()

    def decrypt(self, value):
        try:
            return self.cipher.decrypt(value.encode()).decode()
        except Exception:
            raise MetaError('Saved connection cannot be read. Connect Instagram again.', 'blocked') from None

    def request(self, method, path, token=None, params=None, body=None, sending=False, *, immediate=False):
        # Fresh comments skip idle pacing, but honor their quota's cooldowns.
        category = rate_limits.request_category(method, path, params)
        with self.request_lock, rate_limits.message_lock(self.rate_store, category):
            self.check_cooldown(category)
            if self.config.live and self.rate_store:
                interval = rate_limits.request_interval(self.rate_store, immediate=immediate)
                if interval:
                    last = self.rate_store.get_setting('last_meta_request_at', 0)
                    if type(last) in (float, int) and math.isfinite(last):
                        delay = min(interval, max(0, last + interval - time.time()))
                        if delay:
                            time.sleep(delay)
                    self.check_cooldown(category)
                self.rate_store.set_setting('last_meta_request_at', time.time())
                if method == 'POST' and path.endswith('/messages') and sending:
                    self.rate_store.set_setting('last_meta_message_at', time.time())
            return self._request(method, path, token, params, body, sending)

    def check_cooldown(self, category='messages'):
        cooldown = rate_limits.active(self.rate_store, category)
        if cooldown:
            raise MetaError('Instagram requests are on cooldown. Pending replies will wait.', 'retry',
                            math.ceil(cooldown['until'] - time.time()), rate_limited=True,
                            cooldown_until=cooldown['until'], cooldown_scope=cooldown.get('scope'))

    def _inbox_get(self, path, token, params):
        """One read at a time. Foreground requests never take this lock or use this session."""
        with self.inbox_lock:
            category = rate_limits.request_category('GET', path, params)
            self.check_cooldown(category)
            if self.config.live and self.rate_store:
                # Let a recent foreground request go first. Never reserve a send slot for a scan.
                times = [self.rate_store.get_setting(k, 0)
                         for k in ('last_inbox_request_at', 'last_meta_request_at')]
                last = max((v for v in times if type(v) in (float, int) and math.isfinite(v)), default=0)
                interval = rate_limits.request_interval(self.rate_store)
                delay = min(interval, max(0, last + interval - time.time()))
                if delay:
                    time.sleep(delay)
                self.check_cooldown(category)
                self.rate_store.set_setting('last_inbox_request_at', time.time())
            return self._request('GET', path, token, params, None, False, session=self.inbox_http)

    def _request(self, method, path, token, params, body, sending, *, session=None):
        headers = {'Authorization': 'Bearer ' + token} if token else {}
        started_at, started_clock = time.time(), time.monotonic()
        category = rate_limits.request_category(method,path,params)
        response = None
        try:
            response = (session or self.http).request(method, self.base + '/' + path,
                                         headers=headers, params=params, json=body,
                                         timeout=(5, 20), allow_redirects=False)
        except requests.ConnectTimeout:
            raise MetaError('Instagram could not be reached. A retry is scheduled.', 'retry') from None
        except requests.RequestException:
            kind = 'unknown' if sending else 'retry'
            detail = 'Instagram did not confirm the result. Check the conversation before resolving this reply.' if sending else 'Instagram could not be reached. Try again shortly.'
            raise MetaError(detail, kind) from None
        finally:
            rate_limits.record_request(self.rate_store,category,method,sending,started_at,
                round((time.monotonic()-started_clock)*1000),
                response.status_code if response is not None else None,
                response.headers if response is not None else {})
        # Rejections carry the exhausted quota too. Keep diagnostics current
        # instead of leaving the last successful response's lower usage visible.
        # Record error usage below, after calculating recovery from the prior
        # rejection. A fresh usage sample must not reset consecutive failures.
        def limited(error=None):
            error = error if isinstance(error, dict) else {}
            code = error.get('code') if type(error.get('code')) is int else None
            subcode = error.get('error_subcode') if type(error.get('error_subcode')) is int else None
            label = ' (code ' + str(code) + ')' if code is not None else ''
            scope, attempt, delay = rate_limits.rejection_recovery(self.rate_store, code, response.headers)
            rate_limits.observe(self.rate_store, response.headers, category)
            detail = ('Instagram exhausted the app processing or call quota' + label + '. Affected replies are queued for a recovery attempt.'
                      if scope else 'Instagram limited requests' + label + '. Pending replies are waiting for a shared cooldown.')
            exc = MetaError(detail,
                            'retry', delay, rate_limited=True, provider_code=code, provider_subcode=subcode,
                            endpoint=rate_limits.endpoint_name(path), cooldown_until=time.time() + delay,
                            provider_scope=scope, recovery_attempt=attempt, provider_trace_id=error.get('fbtrace_id'))
            if self.rate_store:
                rate_limits.record(self.rate_store, exc)
            raise exc
        try:
            result = response.json()
        except ValueError:
            if response.status_code == 429:limited()
            raise MetaError('Instagram returned an unreadable response.', 'unknown' if sending else 'retry') from None
        if response.status_code == 429:
            limited(result.get('error') if isinstance(result, dict) else None)
        if not isinstance(result, dict):
            raise MetaError('Instagram returned an unexpected response.', 'unknown' if sending else 'retry')
        error = result.get('error')
        if error:
            code = error.get('code')
            if code in (190, 102):
                raise MetaError('Instagram access expired or was revoked. Reconnect your account.', 'blocked')
            if code in (10, 200):
                raise MetaError('Instagram permissions need attention. Check message access and app approval, then reconnect.', 'blocked')
            if code in (4, 17, 32, 613, 80001, 80002, 80006):
                limited(error)
            rate_limits.observe(self.rate_store, response.headers, category)
            # Keep numeric evidence only. Raw messages can contain personal data or tokens.
            code = code if type(code) is int else None
            subcode = error.get('error_subcode')
            subcode = subcode if type(subcode) is int else None
            label = str(code) if code is not None else 'unavailable'
            if subcode is not None:
                label += ', subcode ' + str(subcode)
            from .comment_delivery import rejection_detail
            recipient = body.get('recipient') if isinstance(body, dict) else None
            detail = rejection_detail(code, subcode,
                private_reply=(method == 'POST' and path.endswith('/messages')
                               and isinstance(recipient, dict) and bool(recipient.get('comment_id'))),
                comment_lookup=(method == 'GET' and category == 'comment lookup'))
            if detail:
                raise MetaError(detail, 'skipped', provider_code=code, provider_subcode=subcode, endpoint=category)
            if error.get('is_transient'):
                raise MetaError('Instagram reported a temporary error. A retry is scheduled.', 'retry')
            raise MetaError('Instagram rejected this request (code ' + label + '). Check account settings and message eligibility.',
                            provider_code=code, provider_subcode=subcode, endpoint=category)
        if not response.ok:
            raise MetaError('Instagram did not confirm this request.', 'unknown' if sending else 'retry')
        rate_limits.observe(self.rate_store, response.headers, category)
        if method == 'POST' and path.endswith('/messages') and result.get('message_id'):
            rate_limits.confirmed_message(self.rate_store)
        return result

    def authorization_url(self, state):
        return 'https://www.facebook.com/dialog/oauth?' + urlencode({
            'client_id': self.config.meta_app_id, 'config_id': self.config.meta_config_id,
            'redirect_uri': self.config.redirect_url, 'response_type': 'code',
            'display': 'page', 'prompt': 'login', 'state': state,
        })

    def exchange_code(self, code):
        return self.request('GET', 'oauth/access_token', params={
            'client_id': self.config.meta_app_id, 'client_secret': self.config.meta_app_secret,
            'redirect_uri': self.config.redirect_url, 'code': code,
        })

    def discover_account(self, token):
        accounts = self.request('GET', 'me/assigned_instagram_accounts', token, {'fields': 'id,username'})
        items = accounts.get('data', [])
        if len(items) != 1 or accounts.get('paging', {}).get('next'):
            raise MetaError('Share exactly one Instagram account with this pilot app, then reconnect.')
        business = self.request('GET', 'me', token, {'fields': 'client_business_id'})
        account = items[0]
        account['business_id'] = business.get('client_business_id', '')
        return account

    def subscribe(self, account_id, token):
        self.request('POST', account_id + '/subscribed_apps', token,
                     body={'subscribed_fields': 'comments,messages,messaging_postbacks'})

    def follows(self, sender_id, token):
        result = self.request('GET', sender_id, token, {'fields': 'is_user_follow_business'})
        value = result.get('is_user_follow_business')
        if type(value) is not bool:
            raise MetaError('Instagram could not confirm whether this person follows you. The details were withheld.')
        return value

    def instagram_username(self, sender_id, token):
        # A messaging scoped ID is not an Instagram web thread ID. Resolve the
        # actual recipient through Meta before constructing an ig.me link.
        result = self.request('GET', sender_id, token, {'fields': 'id,username'})
        username = result.get('username')
        if (str(result.get('id', '')) != sender_id or not isinstance(username, str)
                or not re.fullmatch(r'[A-Za-z0-9._]{1,30}', username)):
            raise MetaError('Instagram could not identify this conversation. Try again shortly.')
        return username

    def follow_app_ready(self):
        result = self.request('GET', self.config.meta_app_id + '/subscriptions',
                              self.config.meta_app_id + '|' + self.config.meta_app_secret)
        for subscription in result.get('data', []):
            if subscription.get('object') == 'instagram' and subscription.get('active'):
                if subscription.get('callback_url') != self.config.base_url + '/webhooks/instagram':
                    raise MetaError('Instagram webhook address does not match this server. Update the callback URL in Meta app settings.')
                names = {field.get('name') for field in subscription.get('fields', []) if isinstance(field, dict)}
                return {'comments', 'messages', 'messaging_postbacks'}.issubset(names)
        return False

    def send_message(self, account_id, recipient, message, token, tag=None, *, immediate=False):
        body = {'recipient': recipient, 'message': message}
        if tag is not None:
            if tag != 'HUMAN_AGENT' or 'id' not in recipient or not self.config.human_agent_approved:
                raise MetaError('Human Agent access is not enabled for this Meta app.', 'blocked')
            body.update(messaging_type='MESSAGE_TAG', tag=tag)
        elif 'id' in recipient:
            body['messaging_type'] = 'RESPONSE'
        result = self.request('POST', account_id + '/messages', token, body=body, sending=True,
                              immediate=immediate and 'comment_id' in recipient)
        if not result.get('message_id'):
            raise MetaError('Instagram did not confirm this message. Check the conversation before resolving it.', 'unknown')
        return str(result['message_id'])

    def recent_threads(self, account_id, token):
        return self._inbox_get(account_id + '/conversations', token, {
            'platform': 'instagram', 'fields': 'id,updated_time,participants', 'limit': 50,
        }).get('data', [])

    def campaign_thread(self, account_id, person, token):
        """Resolve one known brand contact before requesting any message bodies."""
        threads = self._inbox_get(account_id + '/conversations', token, {
            'platform': 'instagram', 'user_id': person, 'fields': 'id,participants',
        }).get('data', [])
        for thread in threads:
            members = thread.get('participants', {}).get('data', [])
            tid = thread.get('id')
            if (len(members) == 2 and {p.get('id') for p in members} == {account_id, person}
                    and isinstance(tid, str) and re.fullmatch(r'[A-Za-z0-9_=:.-]{3,2048}', tid)):
                return tid
        return None

    def thread_messages(self, thread_id, token):
        result = self._inbox_get(thread_id, token, {
            'fields': 'messages.limit(10){id,created_time,from,message}',
        })
        return result.get('messages', {}).get('data', [])

    def media(self, account_id, token, *, required_ids=()):
        params = {'fields': 'id,caption,media_type,media_url,thumbnail_url,permalink,timestamp', 'limit': 50}
        pending = set(required_ids)
        media = {}
        cursors = set()
        while True:
            page = self.request('GET', account_id + '/media', token, dict(params))
            for item in page.get('data', []):
                media[item['id']] = item
                pending.discard(item['id'])
            paging = page.get('paging') or {}
            if not pending or not paging.get('next'):
                return list(media.values())
            after = (paging.get('cursors') or {}).get('after')
            if not isinstance(after, str) or not after or after in cursors:
                raise MetaError('Instagram could not finish refreshing older posts. Try again shortly.', 'retry')
            # Keep requests on our configured Graph endpoint and use its normal
            # quota handling. The next URL can contain credentials.
            cursors.add(after)
            params['after'] = after

    def comment(self, comment_id, token, *, immediate=False):
        return self.request('GET', comment_id, token, {'fields': 'timestamp'}, immediate=immediate)

    def demo_comment(self, comment_id, token):
        # Unsupported or omitted identity fields must hold the demo, never fall
        # back to a display name, event receipt time or the text of the comment.
        return self.request('GET', comment_id, token, {'fields': 'id,from,media,timestamp,text'})

    def comment_details(self, comment_id, token):
        return self.request('GET', comment_id, token, {'fields': 'id,from,media,timestamp,text'})

    def comments(self, media_id, token, after=None):
        params = {'fields': 'id,text,timestamp,from', 'limit': 100}
        if after:
            params['after'] = after
        return self.request('GET', media_id + '/comments', token, params)

    def send(self, account_id, comment_id, message, token, *, immediate=False):
        response = self.request('POST', account_id + '/messages', token,
                                body={'recipient': {'comment_id': comment_id}, 'message': {'text': message}},
                                sending=True, immediate=immediate)
        if not response.get('message_id'):
            raise MetaError('Instagram returned no message confirmation. Check the conversation before resolving this reply.', 'unknown')
        return str(response['message_id'])

    def reply_to_comment(self, comment_id, message, token, *, immediate=False):
        try:
            result = self.request('POST', comment_id + '/replies', token,
                                  body={'message': message}, sending=True, immediate=immediate)
        except MetaError as rejected:
            if rejected.kind != 'failed' or rejected.provider_code != 100:
                raise
            # Code 100 alone is ambiguous. Check only the original object, never
            # retry the write or redirect a public acknowledgement to another thread.
            try:
                self.request('GET', comment_id, token, {'fields': 'id'})
            except MetaError as lookup:
                if (lookup.provider_code, lookup.provider_subcode) == (100, 33):
                    raise MetaError(
                        'Instagram rejected the public reply (code 100). The original comment is no longer accessible '
                        '(lookup code 100, subcode 33). No further reply will be attempted.',
                        'skipped', provider_code=100, provider_subcode=rejected.provider_subcode,
                        endpoint='public replies') from None
                # A failed diagnostic read cannot turn a rejected write into a retry.
            raise
        if not result.get('id'):
            raise MetaError('Instagram did not confirm the public reply. Check the post before resolving it.', 'unknown')
        return str(result['id'])

    def health(self, account_id, token):
        self.request('GET', account_id, token, {'fields': 'id,username'})
        result = self.request('GET', account_id + '/subscribed_apps', token)
        own = [app for app in result.get('data', []) if str(app.get('app_id') or app.get('id')) == self.config.meta_app_id]
        if not own or 'comments' not in own[0].get('subscribed_fields', []):
            raise MetaError('Comment notifications are not connected. Reconnect Instagram to restore the subscription.', 'blocked')
        return own[0].get('subscribed_fields', [])

    def unsubscribe(self, account_id, token):
        self.request('DELETE', account_id + '/subscribed_apps', token)
