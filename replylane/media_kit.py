"""Creator supplied media kits, separate from private invoice identities."""
import io
import json
import re
import time
from decimal import Decimal
from urllib.parse import urlsplit

from flask import jsonify, request, send_file


FORMATS = {'instagram_collab_reel': 'Instagram Collab Reel',
           'instagram_non_collab_reel': 'Instagram Non collab Reel',
           'instagram_story': 'Instagram Story',
           'instagram_post': 'Instagram Post', 'youtube_video': 'YouTube video',
           'ugc_video': 'UGC video', 'usage': 'Day of usage rights',
           'custom': 'Custom package'}
# Keep existing saved prices readable without assigning them a different scope.
LEGACY_FORMATS = {'instagram_reel': 'Instagram Reel', 'event': 'Event appearance'}
RATE_LABELS = {**LEGACY_FORMATS, **FORMATS}
PLATFORMS = ('Instagram', 'YouTube', 'TikTok', 'Blog', 'Other')
PUBLIC_TEXT = {'name': 80, 'headline': 140, 'bio': 800, 'location': 100, 'languages': 150,
               'categories': 200, 'contact_email': 200, 'website': 500,
               'audience': 500, 'highlights': 600, 'terms': 500}
DEFAULT_PREFERENCES = {'tone': 'warm', 'collaborations': ['paid', 'gifted', 'affiliate', 'event'],
                       'quote_rates': 'when_asked', 'usage': 'ask', 'lead_days': '',
                       'opening_line': '', 'private_notes': '', 'use_billing_phone': True}


class MediaKitError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def text(value, label, limit, required=False):
    if (not isinstance(value, str) or len(value) > limit or
            any(ord(c) < 32 and c not in '\n\r\t' for c in value)):
        raise MediaKitError(f'Enter valid {label} within {limit} characters.')
    value = value.strip()
    if required and not value:
        raise MediaKitError(f'Enter {label}.')
    return value


def url(value, label):
    value = text(value, label, 500)
    if not value:
        return value
    try:
        parts = urlsplit(value)
    except ValueError:
        raise MediaKitError(f'Use a complete HTTPS URL for {label}.') from None
    if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password
            or any(c.isspace() for c in value)):
        raise MediaKitError(f'Use a complete HTTPS URL for {label}.')
    return value


def count(value, label, maximum, required=False):
    if value in ('', None) and not required:
        return ''
    if isinstance(value, bool) or not re.fullmatch(r'\d{1,10}', str(value)) or not 0 <= int(value) <= maximum:
        raise MediaKitError(f'Enter a whole number from 0 to {maximum} for {label}.')
    return int(value)


def blank_kit():
    return {**{key: '' for key in PUBLIC_TEXT}, 'currency': 'INR', 'channels': [], 'rates': [],
            'show_rates': True, 'use_for_replies': True, 'preferences': dict(DEFAULT_PREFERENCES)}


def clean_kit(data):
    if not isinstance(data, dict):
        raise MediaKitError('Enter your media kit details.')
    result = {key: text(data.get(key, ''), key.replace('_', ' '), limit, key == 'name')
              for key, limit in PUBLIC_TEXT.items()}
    if result['contact_email'] and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', result['contact_email']):
        raise MediaKitError('Enter a valid contact email.')
    result['website'] = url(result['website'], 'portfolio or website')
    currency = data.get('currency', 'INR')
    if not isinstance(currency, str) or not re.fullmatch('[A-Z]{3}', currency):
        raise MediaKitError('Use a three letter currency, such as INR or USD.')
    result['currency'] = currency
    for key in ('show_rates', 'use_for_replies'):
        if type(data.get(key, True)) is not bool:
            raise MediaKitError('Choose whether to use rates and personalized replies.')
        result[key] = data.get(key, True)
    channels, rates = data.get('channels', []), data.get('rates', [])
    if not isinstance(channels, list) or len(channels) > 6:
        raise MediaKitError('Add up to six audience channels.')
    if not isinstance(rates, list) or len(rates) > 12:
        raise MediaKitError('Add up to twelve rates or packages.')
    result['channels'], result['rates'] = [], []
    for channel in channels:
        if not isinstance(channel, dict) or channel.get('platform') not in PLATFORMS:
            raise MediaKitError('Choose a platform for each audience channel.')
        result['channels'].append({'platform': channel['platform'],
            'handle': text(channel.get('handle', ''), 'channel name or handle', 100, True),
            'url': url(channel.get('url', ''), 'channel link'),
            'followers': count(channel.get('followers', ''), 'followers', 2_000_000_000),
            'average_views': count(channel.get('average_views', ''), 'average views', 2_000_000_000)})
    for rate in rates:
        if not isinstance(rate, dict) or rate.get('format') not in RATE_LABELS:
            raise MediaKitError('Choose a content format for each rate.')
        quantity = count(rate.get('quantity'), 'rate quantity', 365, True)
        if quantity < 1:
            raise MediaKitError('Rate quantities must be at least one.')
        amount = text(rate.get('amount', ''), 'rate amount', 15, True)
        if not re.fullmatch(r'\d{1,9}(?:\.\d{1,2})?', amount) or Decimal(amount) <= 0:
            raise MediaKitError('Enter a positive rate with at most two decimal places.')
        notes = text(rate.get('notes', ''), 'rate inclusions', 240, rate['format'] == 'custom')
        result['rates'].append({'format': rate['format'], 'quantity': quantity,
                                'amount': format(Decimal(amount), '.2f'), 'notes': notes})
    prefs = data.get('preferences', DEFAULT_PREFERENCES)
    if not isinstance(prefs, dict):
        raise MediaKitError('Choose your reply preferences.')
    preferences = {}
    for key, allowed in [('tone', ('warm', 'concise', 'professional')),
                         ('quote_rates', ('when_asked', 'always', 'ask_first')),
                         ('usage', ('ask', 'separate', 'included'))]:
        value = prefs.get(key, DEFAULT_PREFERENCES[key])
        if value not in allowed:
            raise MediaKitError('Choose a valid ' + key.replace('_', ' ') + ' preference.')
        preferences[key] = value
    collaborations = prefs.get('collaborations', DEFAULT_PREFERENCES['collaborations'])
    if (not isinstance(collaborations, list) or not collaborations or len(collaborations) > 4
            or any(item not in ('paid', 'gifted', 'affiliate', 'event') for item in collaborations)
            or len(set(collaborations)) != len(collaborations)):
        raise MediaKitError('Choose at least one collaboration type you are open to.')
    preferences['collaborations'] = collaborations
    preferences['use_billing_phone'] = prefs.get('use_billing_phone', DEFAULT_PREFERENCES['use_billing_phone'])
    if type(preferences['use_billing_phone']) is not bool:
        raise MediaKitError('Choose whether to include your saved phone number in drafts.')
    preferences['lead_days'] = count(prefs.get('lead_days', ''), 'production notice in days', 365)
    preferences['opening_line'] = text(prefs.get('opening_line', ''), 'opening sentence', 180)
    preferences['private_notes'] = text(prefs.get('private_notes', ''), 'private review notes', 800)
    result['preferences'] = preferences
    return result


def public_kit(kit):
    """Only this allowlist can reach an exported kit."""
    # Old audience details remain stored but are no longer part of the kit.
    return {**{key: kit.get(key, '') for key in PUBLIC_TEXT if key not in ('bio', 'audience', 'highlights')},
            'currency': kit['currency'], 'rates': kit['rates'] if kit['show_rates'] else []}


class MediaKits:
    def __init__(self, store, cipher):
        self.store, self.cipher = store, cipher
        with store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS media_kit(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload TEXT NOT NULL,
                version INTEGER NOT NULL, updated_at REAL NOT NULL)''')

    def read(self, db=None):
        row = (dict(db.execute('SELECT * FROM media_kit WHERE singleton=1').fetchone() or {})
               if db is not None else self.store.one('SELECT * FROM media_kit WHERE singleton=1'))
        if not row:
            return {**blank_kit(), 'version': 0, 'updated_at': None}
        try:
            kit = json.loads(self.cipher.decrypt(row['payload'].encode()).decode())
        except Exception:
            raise MediaKitError('The saved media kit could not be read. Check the workspace encryption key.', 503) from None
        kit['preferences'].setdefault('use_billing_phone', DEFAULT_PREFERENCES['use_billing_phone'])
        return {**kit, 'version': row['version'], 'updated_at': row['updated_at']}

    def save(self, data):
        kit = clean_kit(data)
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current = self.read(db)
            if type(data.get('version')) is not int or data['version'] != current['version']:
                raise MediaKitError('Your media kit changed in another tab. Reload it before saving.', 409)
            # Older editors omit this field. Keep any choice the creator already saved.
            if 'use_billing_phone' not in data.get('preferences', {}):
                kit['preferences']['use_billing_phone'] = current['preferences']['use_billing_phone']
            stamp, version = time.time(), current['version'] + 1
            payload = self.cipher.encrypt(json.dumps(kit, ensure_ascii=False).encode()).decode()
            db.execute('''INSERT INTO media_kit VALUES (1,?,?,?) ON CONFLICT(singleton)
                DO UPDATE SET payload=excluded.payload,version=excluded.version,updated_at=excluded.updated_at''',
                       (payload, version, stamp))
        return {**kit, 'version': version, 'updated_at': stamp}


def register_media_kit(app, service):
    kits = service.media_kits

    @app.errorhandler(MediaKitError)
    def error(exc):
        return jsonify(error=str(exc)), exc.status

    @app.get('/api/media-kit')
    def get_kit():
        return jsonify(kit=kits.read(), formats=FORMATS, legacy_formats=LEGACY_FORMATS,
                       platforms=PLATFORMS)

    @app.put('/api/media-kit')
    def save_kit():
        return jsonify(kit=kits.save(request.get_json(silent=True)))

    @app.post('/api/media-kit/generate-intro')
    def generate_intro():
        from .local_ai import LocalAIError, LocalAIDeferred
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise MediaKitError('Enter your content specialties first.')
        specialties = text(data.get('categories', ''), 'content specialties', 200, True)
        try:
            result = service.assistant_factory().introduce(specialties)
        except LocalAIDeferred as exc:
            raise MediaKitError(str(exc) + ' You can try again or write your own introduction.', 503) from None
        except LocalAIError as exc:
            raise MediaKitError('The introduction could not be generated. Try again or write your own.',
                                400 if exc.code == 'invalid_input' else 502) from None
        return jsonify(headline=result['headline'], provider=result['provider'], requires_review=True)

    @app.get('/api/media-kit/pdf')
    def export_kit():
        kit = kits.read()
        if not kit['version']:
            raise MediaKitError('Save your media kit before downloading it.')
        if request.args.get('version') != str(kit['version']):
            raise MediaKitError('Your media kit changed. Refresh it before downloading.', 409)
        from .media_kit_pdf import render_pdf
        response = send_file(io.BytesIO(render_pdf(public_kit(kit))), mimetype='application/pdf',
                             as_attachment=True, download_name='creator-media-kit.pdf', max_age=0)
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.post('/api/media-kit/preview-reply')
    def preview_reply():
        from .campaign_filter import campaign_evidence
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise MediaKitError('Enter an enquiry to try.')
        kit = kits.read()
        if not kit['version'] or not kit['use_for_replies']:
            raise MediaKitError('Save your media kit and enable personalized replies first.')
        if type(data.get('version')) is not int or data['version'] != kit['version']:
            raise MediaKitError('Your media kit changed. Reload it before trying a reply.', 409)
        message = text(data.get('message'), 'sample enquiry', 4000, True)
        if not campaign_evidence(message):
            raise MediaKitError('Use an enquiry with a creator invitation, requested content, or a request for your rates.')
        channel = data.get('channel', 'instagram')
        if channel not in ('instagram', 'email', 'whatsapp', 'manual'):
            raise MediaKitError('Choose a valid reply channel.')
        return jsonify(service.draft_reply({'is_campaign_request': True}, message, channel, kit))
