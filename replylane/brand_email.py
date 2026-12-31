"""Gmail OAuth and bounded polling. Tokens stay encrypted in the local ledger."""
import base64
import hashlib
import json
import re
import time
from email.message import EmailMessage
from email.utils import parseaddr
from html.parser import HTMLParser
from urllib.parse import urlencode

import requests

from .meta import MetaError


SCOPES = ('https://www.googleapis.com/auth/gmail.readonly',
          'https://www.googleapis.com/auth/gmail.send')


class EmailError(Exception):
    def __init__(self, message, unknown=False):
        super().__init__(message)
        self.unknown = unknown


class TextHTML(HTMLParser):
    def __init__(self, reply_only=False):
        super().__init__()
        self.parts, self.hidden = [], 0
        self.reply_only, self.finished = reply_only, False

    def handle_starttag(self, tag, attrs):
        if self.reply_only and (tag == 'blockquote' or any(
                re.search(r'gmail_quote|gmail_signature|moz-cite-prefix|divRplyFwdMsg|yahoo_quoted', value or '', re.I)
                for key, value in attrs if key in ('class', 'id'))):
            self.finished = True
        if tag in ('script', 'style'):
            self.hidden += 1
        if tag in ('br', 'p', 'div', 'li'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden and not self.finished:
            self.parts.append(data)


def decode(data):
    try:
        return base64.urlsafe_b64decode(data + '=' * (-len(data) % 4)).decode('utf-8', 'replace')
    except (ValueError, TypeError):
        return ''


def body_text(payload, *, reply_only=False):
    plain, html = [], []

    def walk(part, depth=0):
        if (depth > 12 or not isinstance(part, dict) or part.get('filename')
                or (reply_only and part.get('mimeType') == 'message/rfc822')):
            return
        content = decode(part.get('body', {}).get('data', ''))
        if part.get('mimeType') == 'text/plain':
            plain.append(content)
        elif part.get('mimeType') == 'text/html':
            parser = TextHTML(reply_only)
            parser.feed(content)
            html.append(''.join(parser.parts))
        for child in part.get('parts', []):
            walk(child, depth + 1)
    walk(payload)
    return '\n'.join(plain or html).strip()[:20000]


class GmailInbox:
    # Keep the original mailbox in its existing slot. Extra mailboxes have
    # their own settings and never replace or inherit the original credentials.
    FIELDS = ('email', 'tokens', 'page', 'last_sync', 'next_sync', 'error')

    def __init__(self, store, cipher, base_url, live=True):
        self.store, self.cipher, self.base_url, self.live = store, cipher, base_url, live
        self.http = requests.Session()

    def mailboxes(self, db=None):
        if db is None:
            with self.store.connect() as connection:
                return self.mailboxes(connection)
        rows = db.execute("""SELECT key,CASE WHEN key GLOB 'gmail_tokens*'
            THEN CASE WHEN value IN ('null','""') THEN 'false' ELSE 'true' END ELSE value END
            FROM settings WHERE key GLOB 'gmail_*'
            AND key NOT IN ('gmail_client','gmail_consent_name','gmail_expected_account')""")
        slots = {}
        for key, raw in rows:
            name, _, suffix = key[6:].partition(':')
            if name in self.FIELDS:
                slots.setdefault(suffix, {})[name] = json.loads(raw)
        return [dict(account=box['email'], last_sync=box.get('last_sync'), error=box.get('error', ''),
                     next_sync=box.get('next_sync', 0))
                for _, box in sorted(slots.items()) if box.get('email') and box.get('tokens')]

    def accounts(self, db=None):
        return [box['account'] for box in self.mailboxes(db)]

    def _suffix(self, account):
        if self.store.get('gmail_email') == account:
            return ''
        return ':' + account.casefold()

    def _write(self, suffix, **values):
        with self.store.connect() as db:
            db.executemany('INSERT OR REPLACE INTO settings VALUES (?,?)',
                           [('gmail_' + field + suffix, json.dumps(value)) for field, value in values.items()])

    def disconnect(self, db, account):
        suffix = self._suffix(account)
        db.executemany('DELETE FROM settings WHERE key=?', [('gmail_' + f + suffix,) for f in self.FIELDS])

    def status(self):
        boxes = self.mailboxes()
        for box in boxes:
            box.pop('next_sync')
        first = boxes[0] if boxes else {}
        return dict(configured=self.configured(), connected=bool(boxes), mailboxes=boxes,
                    account=first.get('account'), last_sync=first.get('last_sync'),
                    expected_account=self.store.get('gmail_expected_account'),
                    consent_name=self.store.get('gmail_consent_name'), callback=self.callback,
                    error=self.store.get('gmail_connect_error', ''))

    def private(self, key):
        value = self.store.get(key)
        return json.loads(self.cipher.decrypt(value)) if value else None

    def save_private(self, key, value):
        self.store.put(key, self.cipher.encrypt(json.dumps(value)))

    def configured(self):
        return bool(self.store.get('gmail_client'))

    def configure(self, client_id, client_secret):
        if not isinstance(client_id, str) or not re.fullmatch(r'[A-Za-z0-9._-]{10,200}\.apps\.googleusercontent\.com', client_id):
            raise ValueError('Enter a Google OAuth web client ID.')
        if not isinstance(client_secret, str) or not 10 <= len(client_secret) <= 300 or any(c.isspace() for c in client_secret):
            raise ValueError('Enter the Google OAuth client secret.')
        if self.accounts():
            raise ValueError('Disconnect all Gmail accounts before changing the Google app setup.')
        self.save_private('gmail_client', {'client_id': client_id, 'client_secret': client_secret})

    @property
    def callback(self):
        return self.base_url + '/auth/brands/gmail/callback'

    def authorize_url(self, state, verifier):
        config = self.private('gmail_client')
        if not config:
            raise ValueError('Set up the Google OAuth client first.')
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        return 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode({
            'client_id': config['client_id'], 'redirect_uri': self.callback,
            'response_type': 'code', 'scope': ' '.join(SCOPES), 'access_type': 'offline',
            'prompt': 'consent select_account', 'state': state,
            'code_challenge': challenge, 'code_challenge_method': 'S256',
        })

    def token_request(self, extra):
        config = self.private('gmail_client')
        if not config:
            raise EmailError('Set up Gmail before connecting.')
        try:
            response = self.http.post('https://oauth2.googleapis.com/token',
                                      data=dict(config, **extra), timeout=(5, 20), allow_redirects=False)
            value = response.json()
            if not response.ok or not isinstance(value, dict) or not value.get('access_token'):
                raise EmailError('Google could not authorize this mailbox. Connect Gmail again.')
            return value
        except (requests.RequestException, ValueError):
            raise EmailError('Google authorization is unavailable. Try again shortly.') from None

    def exchange(self, code, verifier, *, additional=False, reconnect=None):
        token = self.token_request({'grant_type': 'authorization_code', 'code': code,
                                    'redirect_uri': self.callback, 'code_verifier': verifier})
        if not all(scope in token.get('scope', '').split() for scope in SCOPES) or not token.get('refresh_token'):
            raise EmailError('Allow both reading email and sending reviewed replies when connecting Gmail.')
        profile = self.call('GET', 'profile', token=token['access_token'])
        address = profile.get('emailAddress', '')
        if not isinstance(address, str) or not re.fullmatch(r'[^@\s:]+@[^@\s:]+', address):
            raise EmailError('Google did not return a mailbox address.')
        accounts = self.accounts()
        if (additional and not accounts) or (reconnect and reconnect not in accounts):
            raise EmailError('Your connected accounts changed. Start the connection again.')
        expected = reconnect or (None if additional else self.store.get('gmail_expected_account'))
        if expected and address.casefold() != expected.casefold():
            raise EmailError('Choose the specified Gmail address when signing in to Google.')
        # Preserve the spelling used as the account key in existing threads.
        address = next((a for a in accounts if a.casefold() == address.casefold()), address)
        suffix = self._suffix(address) if accounts else ''
        token.update(expires_at=time.time() + token.get('expires_in', 3600), email=address)
        self._write(suffix, email=address, tokens=self.cipher.encrypt(json.dumps(token)),
                    error='', page=None, next_sync=0)
        return address

    def access_token(self, account):
        if not account:
            raise EmailError('Choose a connected Gmail account.')
        key = 'gmail_tokens' + self._suffix(account)
        try:
            token = self.private(key)
        except (MetaError, ValueError, TypeError, AttributeError) as exc:
            raise EmailError('Reconnect this Gmail account to restore access.') from exc
        if not isinstance(token, dict) or token.get('email') != account or not token.get('access_token'):
            raise EmailError('Reconnect the original Gmail account to continue.')
        if token.get('expires_at', 0) < time.time() + 60:
            if not token.get('refresh_token'):
                raise EmailError('Reconnect this Gmail account to restore access.')
            renewed = self.token_request({'grant_type': 'refresh_token', 'refresh_token': token['refresh_token']})
            token.update(renewed, expires_at=time.time() + renewed.get('expires_in', 3600), email=account)
            self.save_private(key, token)
        return token['access_token']

    def call(self, method, path, token=None, account=None, **kwargs):
        if not self.live:
            raise EmailError('Email sending is disabled in the sandbox.')
        sending = method == 'POST'
        try:
            response = self.http.request(method, 'https://gmail.googleapis.com/gmail/v1/users/me/' + path,
                headers={'Authorization': 'Bearer ' + (token or self.access_token(account))},
                timeout=(5, 20), allow_redirects=False, **kwargs)
            value = response.json()
        except requests.ConnectTimeout:
            raise EmailError('Gmail could not be reached. Your draft is saved.') from None
        except (requests.RequestException, ValueError):
            raise EmailError('Gmail did not confirm the result. Check your Sent folder before sending again.', sending) from None
        if not response.ok or not isinstance(value, dict):
            if response.status_code in (401, 403):
                raise EmailError('Gmail access needs attention. Reconnect the mailbox or check its permissions.')
            if response.status_code == 429:
                if account:
                    self._write(self._suffix(account), next_sync=time.time() + 900)
                raise EmailError('Google limited requests. Wait fifteen minutes before trying again.')
            raise EmailError('Gmail could not complete the request.', sending and response.status_code >= 500)
        return value

    def poll(self):
        if not self.live:
            return
        # One page per worker turn keeps extra inboxes from holding the send
        # lock across multiple scans. The oldest due mailbox goes first.
        box = min(self.mailboxes(), key=lambda b: b['next_sync'], default=None)
        if not box or box['next_sync'] > time.time():
            return
        account = box['account']
        suffix = self._suffix(account)
        self._write(suffix, next_sync=time.time() + 120)
        try:
            params = {'q': 'in:inbox newer_than:7d', 'maxResults': 20}
            cursor = self.store.get('gmail_page' + suffix)
            if cursor:
                params['pageToken'] = cursor
            page = self.call('GET', 'messages', account=account, params=params)
            for item in page.get('messages', []):
                mid = item.get('id')
                if not isinstance(mid, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', mid):
                    continue
                if self.store.one("SELECT id FROM messages WHERE channel='email' AND account=? AND external_id=?", (account, mid)):
                    continue
                message = self.call('GET', 'messages/' + mid, account=account, params={'format': 'full'})
                payload = message.get('payload', {})
                headers = {h['name'].lower(): h['value'] for h in payload.get('headers', [])}
                name, address = parseaddr(headers.get('from', ''))
                body = body_text(payload)
                if not body or '@' not in address or address.lower() == account.lower():
                    continue
                # Preserve the original sender. Do not follow arbitrary Reply-To addresses.
                self.store.ingest('email', account, message['threadId'], address, name,
                    headers.get('subject', '')[:500], mid, body, int(message.get('internalDate', 0)) / 1000,
                    {'message_id': headers.get('message-id', ''), 'references': headers.get('references', ''),
                     'gmail_labels': message.get('labelIds', []),
                     'list_unsubscribe': bool(headers.get('list-unsubscribe')),
                     'precedence': headers.get('precedence', ''),
                     'attachments_omitted': bool(any(p.get('filename') for p in payload.get('parts', [])))})
            self._write(suffix, page=page.get('nextPageToken'), last_sync=time.time(), error='')
        except EmailError as exc:
            self._write(suffix, error=str(exc), next_sync=time.time() + 900)

    def send(self, deal, incoming, text):
        if self.store.get('gmail_email' + self._suffix(deal['account'])) != deal['account']:
            raise EmailError('Connect the original mailbox to reply to this conversation.')
        message = EmailMessage()
        message['From'] = deal['account']
        message['To'] = deal['contact']
        message['Subject'] = reply_subject(deal['subject'])
        metadata = json.loads(incoming['metadata'])
        original = metadata.get('message_id', '')
        if original and not any(c in original for c in '\r\n'):
            message['In-Reply-To'] = original
            message['References'] = (metadata.get('references', '') + ' ' + original).replace('\r', '').replace('\n', '').strip()[-2000:]
        message.set_content(text)
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        result = self.call('POST', 'messages/send', account=deal['account'],
                           json={'raw': raw, 'threadId': deal['thread']})
        if not result.get('id'):
            raise EmailError('Gmail did not confirm this reply. Check Sent before sending again.', True)
        return str(result['id'])


def reply_subject(subject):
    return subject if subject.lower().startswith('re:') else 'Re: ' + subject
