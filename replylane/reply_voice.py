"""Bounded, private style memory for the workspace owner's sent replies.

This is example based personalization, not model weight training. Matching
enquiries can reuse the owner's wording. Examples never become instructions
or override the current media kit's commercial facts.
"""
import hashlib
import json
import re
import time
from collections import Counter

from .media_reply import personalize, punctuate_opening
from .reply_wording import WORDING_REVISION, matching_wording

MAX_EXAMPLES = 20
HISTORY_KEY = 'reply_voice_history_cutoff'
DIRECT_SETTINGS = '''
CREATE TABLE IF NOT EXISTS reply_direct_settings(
 channel TEXT NOT NULL, account_key TEXT NOT NULL, enabled INTEGER NOT NULL,
 since REAL NOT NULL, next_check REAL NOT NULL DEFAULT 0,
 cursor TEXT NOT NULL DEFAULT '', failed INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(channel,account_key))'''
SCHEMA = '''
CREATE TABLE IF NOT EXISTS reply_voice_state(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), enabled INTEGER NOT NULL DEFAULT 1,
 version INTEGER NOT NULL DEFAULT 1);
INSERT OR IGNORE INTO reply_voice_state(singleton) VALUES (1);
CREATE TABLE IF NOT EXISTS reply_voice_examples(
 draft_id TEXT PRIMARY KEY REFERENCES drafts(id) ON DELETE CASCADE,
 channel TEXT NOT NULL, payload TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS reply_voice_generated(
 digest TEXT PRIMARY KEY, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS reply_direct_examples(
 id TEXT PRIMARY KEY, channel TEXT NOT NULL, account_key TEXT NOT NULL,
 payload TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE VIEW IF NOT EXISTS reply_style_entries AS
 SELECT draft_id AS id,updated_at FROM reply_voice_examples
 UNION ALL SELECT id,updated_at FROM reply_direct_examples;
'''
THANKS = (r'(?:thanks|thank you)(?: so much| a lot)? for '
          r'(?:reaching out|getting in touch|thinking of me|considering me)'
          r'(?: for (?:this|the) (?:collaboration|opportunity|campaign))?')
GREETING = r'(?:hey|hi|hello)(?: there)?'
OPENING = re.compile(r'^((?:' + GREETING + r'[,.!\s]+)?' + THANKS + r')[.!]?', re.I)
CLOSING = re.compile(
    r'(?:^|[.!?\n]\s*)(?P<closing>(?:would love to talk further|'
    r'looking forward to hearing from you|looking forward to your reply|'
    r'let me know|talk soon|thanks|thank you|best regards|warm regards|cheers)'
    r'[.!]?(?:\s*[😊🙂✨🙏💛🤍💕])?)\s*$', re.I)
QUESTION = re.compile(r'\b(could you share|can you share|would you mind sharing)\b', re.I)
CONTRACTIONS = [('I am', "I'm"), ('I would', "I'd"), ('I will', "I'll"),
                ('I have', "I've"), ('do not', "don't"), ('cannot', "can't")]
DEFAULT_OPENINGS = (
    'Thanks for thinking of me for this collaboration.', 'Thanks for reaching out.',
    'Thank you for considering me for this opportunity.')


class ReplyVoiceError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def fingerprint(text):
    normalized = '\n'.join(line.rstrip() for line in text.strip().replace('\r\n', '\n').split('\n'))
    return hashlib.sha256(normalized.encode()).hexdigest()


def reply_context(enquiry, kit):
    result = personalize({'is_campaign_request': True}, enquiry, kit)
    return result.get('personalization', {}).get('reply_context')


def features(text):
    """Extract only known neutral phrases; never reuse names, prices or policies."""
    text = text.strip()
    opening = OPENING.match(text)
    greeting = re.match(r'^(' + GREETING + r')(?=[\s,.!])', text, re.I)
    closing = CLOSING.search(text)
    question = QUESTION.search(text)
    letters = re.findall(r'[A-Za-z]', re.sub(r'\b[A-Z]{2,}\b', '', text))
    capitals = sum(c.isupper() for c in letters)
    contractions = re.findall(r"\b(?:i['’](?:m|d|ll|ve)|don['’]t|can['’]t)\b", text, re.I)
    expanded = any(re.search(r'\b' + re.escape(a) + r'\b', text, re.I) for a, _ in CONTRACTIONS)
    return {
        'opening': (opening[0].rstrip(' .!') + ('!' if opening[0].endswith('!') else '.')
                    if opening else greeting[1] + ',' if greeting else ''),
        'closing': closing['closing'] if closing else '',
        'lowercase': bool(letters) and capitals / len(letters) < .012,
        'paragraphs': '\n' in text,
        'contractions': True if contractions else False if expanded else None,
        'apostrophe': "'" if "'" in text else '’' if '’' in text else None,
        'question': question[1].lower() if question else None,
    }


def profile(examples):
    if not examples:
        return {}
    # Recent distinct replies have more influence. Revisions replace an example.
    result = {}
    for key in features(''):
        votes = Counter()
        for index, example in enumerate(examples[:8]):
            value = example['features'].get(key)
            if value is not None:
                votes[value] += 2 if index < 3 else 1
        result[key] = votes.most_common(1)[0][0] if votes else None
    return result


def describe(style):
    result = []
    if style.get('opening'):
        result.append('Opens with “' + style['opening'] + '”')
    if style.get('lowercase'):
        result.append('Casual lowercase sentence openings')
    if style.get('contractions') is True:
        result.append('Uses contractions')
    elif style.get('contractions') is False:
        result.append('Uses expanded wording')
    if style:
        result.append('Short paragraphs' if style.get('paragraphs') else 'One compact paragraph')
    if style.get('question'):
        result.append('Asks with “' + style['question'] + '”')
    if style.get('closing'):
        result.append('Closes with “' + style['closing'] + '”')
    return result


def style_reply(text, style, kit=None, limit=10000):
    if not style:
        return text
    original = text
    # An explicit media kit opening takes precedence over inferred preferences.
    explicit = punctuate_opening((kit or {}).get('preferences', {}).get('opening_line', ''))
    opening = ''
    if explicit and text.startswith(explicit):
        opening, text = explicit, text[len(explicit):].strip()
    else:
        for known in DEFAULT_OPENINGS:
            if text.startswith(known) and style.get('opening'):
                text = style['opening'] + ' ' + text[len(known):].strip()
                break
    # Keep exact creator facts and address strings intact during presentation edits.
    protected = []
    facts = [str((kit or {}).get(key) or '') for key in
             ('name', 'headline', 'categories', 'location', 'currency')]
    facts += re.findall(r'https?://[^\s]+|[\w.+]+@[\w.]+|@[\w.]+', text)
    for fact in sorted(set(filter(None, facts)), key=len, reverse=True):
        if fact in text:
            token = '\ufff0' + str(len(protected)) + '\ufff1'
            text = text.replace(fact, token)
            protected.append((token, fact))
    if style.get('question'):
        text = re.sub(r'\bCould you share\b', lambda _: style['question'][0].upper() + style['question'][1:], text)
    if style.get('contractions') is not None:
        for expanded, contracted in CONTRACTIONS:
            source, target = (expanded, contracted) if style['contractions'] else (contracted, expanded)
            source = re.escape(source).replace("'", "['’]")
            text = re.sub(r'\b' + source + r'\b', target, text, flags=re.I)
    if style.get('apostrophe'):
        text = re.sub(r"(?<=\w)['’](?=\w)", style['apostrophe'], text)
    if style.get('lowercase'):
        # Lowercase sentence openings and I without changing names, currency
        # codes, saved rate labels, links or other factual spans in the reply.
        text = re.sub(r'(^|[.!?]\s+)(Thanks|Thank|My|I|You|For|Could|Can|Would|Is|Are|Which|Usage|Looking|Please)\b',
                      lambda m: m[1] + m[2].lower(), text)
        text = re.sub(r'\bI\b', 'i', text)
    separator = '\n\n' if style.get('paragraphs') else ' '
    text = separator.join(re.split(r'(?<=[.!?])\s+', text))
    for token, fact in protected:
        text = text.replace(token, fact)
    if opening:
        text = opening + separator + text
    closing = style.get('closing', '')
    # A friendly invitation must not turn a final decline into an invitation.
    if closing and '?' in text and not text.endswith(closing) and len(text) + len(closing) + len(separator) <= limit:
        text += separator + closing
    return text if len(text) <= limit else original


class ReplyVoice:
    def __init__(self, store, cipher):
        self.store, self.cipher = store, cipher
        self.direct = None
        with store.connect() as db:
            db.executescript(SCHEMA)
            db.execute('BEGIN IMMEDIATE')
            db.execute(DIRECT_SETTINGS)
            if not any(row['pk'] and row['name'] == 'account_key'
                       for row in db.execute('PRAGMA table_info(reply_direct_settings)')):
                db.execute('ALTER TABLE reply_direct_settings RENAME TO previous_direct_settings')
                db.execute(DIRECT_SETTINGS)
                db.execute('INSERT INTO reply_direct_settings SELECT * FROM previous_direct_settings')
                db.execute('DROP TABLE previous_direct_settings')

    def learn_history_once(self, media_kits):
        """Handle both upgrades from older apps and pending manual imports."""
        # Commit the original cutoff before any processing. A later retry must
        # never pick up new sends, including those made while learning was off.
        with self.store.connect() as db:
            self._prepare_history(db)
            if not self.history_cutoff(db):
                return
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            cutoff = self.history_cutoff(db)
            if not cutoff:
                return
            if self.state(db)['enabled']:
                self._learn_history(db, media_kits.read(db), cutoff)
            self.close_history(db)

    def _prepare_history(self, db):
        """An existing zero cutoff means completed, empty, or explicitly closed."""
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM settings WHERE key=?', (HISTORY_KEY,)).fetchone():
            return
        state = self.state(db)
        count = db.execute('SELECT count(*) FROM reply_voice_examples').fetchone()[0]
        # Old versions recorded no individual pause or deletion timestamps.
        # Each addition increments version once from 1. Extra changes could
        # mean a forgotten example or a past pause, so skip that history.
        cutoff = 0
        if state['enabled'] and state['version'] == count + 1:
            cutoff = db.execute("""SELECT coalesce(max(updated_at),0) FROM outbox
                WHERE channel IN ('instagram','email') AND status IN ('accepted','reviewed_sent')""").fetchone()[0]
        db.execute('INSERT INTO settings VALUES (?,?)', (HISTORY_KEY, json.dumps(cutoff)))

    def history_cutoff(self, db):
        row = db.execute('SELECT value FROM settings WHERE key=?', (HISTORY_KEY,)).fetchone()
        return json.loads(row[0]) if row else 0

    def close_history(self, db):
        db.execute("UPDATE settings SET value='0' WHERE key=?", (HISTORY_KEY,))

    def state(self, db):
        row = dict(db.execute('SELECT * FROM reply_voice_state WHERE singleton=1').fetchone())
        return {'enabled': bool(row['enabled']), 'version': row['version']}

    def examples(self, db, channel, account=None):
        # Joining the original enquiry also makes examples saved before context
        # matching was introduced usable without asking the owner to save again.
        rows = db.execute('''SELECT v.*,m.body AS incoming,d.name || ' ' || d.brand AS identity
            FROM reply_voice_examples v JOIN drafts r ON r.id=v.draft_id
            JOIN messages m ON m.id=r.message_id JOIN deals d ON d.id=r.deal_id
            WHERE v.channel=? ORDER BY v.updated_at DESC,v.draft_id''', (channel,)).fetchall()
        if self.direct:
            key = self.direct.active_key(db, channel, account)
            if key:
                rows += db.execute("""SELECT id AS draft_id,channel,payload,updated_at
                    FROM reply_direct_examples WHERE channel=? AND account_key=?""", (channel, key)).fetchall()
                rows.sort(key=lambda row: (-row['updated_at'], row['draft_id']))
        try:
            return [{**dict(row), **json.loads(self.cipher.decrypt(row['payload'].encode()).decode())}
                    for row in rows]
        except Exception:
            raise ReplyVoiceError('Your saved reply style could not be read. Check the workspace encryption key.', 503) from None

    def summary(self, channel, db=None, account=None):
        if db is None:
            with self.store.connect() as connection:
                return self.summary(channel, connection, account)
        state = self.state(db)
        examples = self.examples(db, channel, account)
        return {**state, 'channel': channel, 'count': len(examples), 'wording_revision': WORDING_REVISION,
                'total': db.execute('SELECT count(*) FROM reply_style_entries').fetchone()[0],
                'direct': self.direct.status(db, channel, account) if self.direct else None,
                'traits': describe(profile(examples)),
                'examples': [{'draft_id': e['draft_id'], 'updated_at': e['updated_at'],
                              **({'direct': True, 'traits': describe(e['features'])}
                                 if e.get('direct') else {'body': e['body']})}
                             for e in examples]}

    def trim(self, db):
        excess = db.execute('''SELECT id FROM reply_style_entries
            ORDER BY updated_at DESC,id LIMIT -1 OFFSET ?''', (MAX_EXAMPLES,)).fetchall()
        if excess:
            db.executemany('DELETE FROM reply_voice_examples WHERE draft_id=?', excess)
            db.executemany('DELETE FROM reply_direct_examples WHERE id=?', excess)

    def duplicate(self, db, channel, text, account=None):
        digest = fingerprint(text)
        return any((e['digest'] if e.get('direct') else fingerprint(e['body'])) == digest
                   for e in self.examples(db, channel, account))

    def generated(self, db, text):
        if not text:
            return
        db.execute('INSERT OR REPLACE INTO reply_voice_generated VALUES (?,?)', (fingerprint(text), time.time()))
        db.execute('DELETE FROM reply_voice_generated WHERE digest NOT IN (SELECT digest FROM reply_voice_generated ORDER BY created_at DESC LIMIT 2000)')

    def is_generated(self, db, text, incoming, previous=None):
        digest = fingerprint(text)
        if db.execute('SELECT 1 FROM reply_voice_generated WHERE digest=?', (digest,)).fetchone():
            return True
        analysis = json.loads(incoming['analysis'])
        if analysis.get('draft_reply') and digest == fingerprint(analysis['draft_reply']):
            return True
        return bool(previous and previous['source'] in ('local_qwen', 'claude_haiku', 'suggested')
                    and digest == fingerprint(previous['body']))

    def eligible(self, db, draft, incoming):
        """Check authorship and consent while the exact reviewed version is locked."""
        return (draft['source'] in ('manual', 'edited') and self.state(db)['enabled']
                and len(draft['body']) >= 30 and len(draft['body'].split()) >= 6
                and not self.is_generated(db, draft['body'], incoming, draft))

    def learn(self, db, reply, enquiry, kit, *, sent_at=None):
        # Check again at acceptance, including when the creator resolves an
        # uncertain result later. Never use the current editor's body here.
        if not self.state(db)['enabled']:
            return False
        text = reply['body']
        digest = fingerprint(text)
        if digest == fingerprint(enquiry) or self.duplicate(db, reply['channel'], text):
            return False
        example = {'body': text, 'features': features(text), 'context': reply_context(enquiry, kit),
                   'opening_line': kit['preferences'].get('opening_line', '')}
        payload = self.cipher.encrypt(json.dumps(example, ensure_ascii=False).encode()).decode()
        db.execute('INSERT OR REPLACE INTO reply_voice_examples VALUES (?,?,?,?)',
                   (reply['id'], reply['channel'], payload, time.time() if sent_at is None else sent_at))
        self.trim(db)
        db.execute('UPDATE reply_voice_state SET version=version+1 WHERE singleton=1')
        return True

    def _learn_history(self, db, kit, cutoff):
        """Import only verified sends in the same transaction as closing the cutoff."""
        existing = {e['draft_id']: e for channel in ('instagram', 'email')
                    for e in self.examples(db, channel)}
        room = MAX_EXAMPLES - db.execute('SELECT count(*) FROM reply_style_entries').fetchone()[0]
        imported = set()
        enriched = False
        rows = db.execute("""SELECT o.draft_id AS id,o.body,o.channel,o.created_at,o.learn_style,
                d.source,d.version=o.draft_version AND d.body=o.body AS same_draft,
                m.body AS enquiry,m.analysis
            FROM outbox o JOIN drafts d ON d.id=o.draft_id AND d.deal_id=o.deal_id
            JOIN messages m ON m.id=d.message_id AND m.deal_id=o.deal_id AND m.channel=o.channel
            WHERE o.channel IN ('instagram','email') AND o.status IN ('accepted','reviewed_sent')
              AND o.updated_at<=? AND d.suppressed=0 ORDER BY o.created_at DESC,o.id""", (cutoff,))
        for row in rows:
            if row['id'] in imported:
                continue
            prior = existing.get(row['id'])
            if prior:
                # A creator's own saved wording can later appear in the generated
                # cache. Preserve it and only enrich the exact original example.
                if (prior['channel'] != row['channel'] or 'context' in prior
                        or fingerprint(prior['body']) != fingerprint(row['body'])):
                    continue
                context = reply_context(row['enquiry'], kit)
                if context:
                    payload = json.loads(self.cipher.decrypt(prior['payload'].encode()))
                    payload['context'] = context
                    encrypted = self.cipher.encrypt(json.dumps(payload, ensure_ascii=False).encode()).decode()
                    db.execute('UPDATE reply_voice_examples SET payload=? WHERE draft_id=?', (encrypted, row['id']))
                    enriched = True
                    prior['context'] = context
                continue
            if len(imported) >= room:
                continue
            # Before the send recorded eligibility, the editor also labelled
            # untouched suggestions "edited". Check the exact version and both
            # the original suggestion and generated text fingerprints.
            if not row['learn_style'] and not (row['same_draft'] and self.eligible(db, row, row)):
                continue
            if self.learn(db, row, row['enquiry'], kit, sent_at=row['created_at']):
                imported.add(row['id'])
        # learn() already invalidates stale suggestions for each new example.
        if enriched and not imported:
            db.execute('UPDATE reply_voice_state SET version=version+1 WHERE singleton=1')

    def forget(self, db, draft_id=None):
        self.close_history(db)
        if draft_id is None:
            count = db.execute('DELETE FROM reply_voice_examples').rowcount
            count += db.execute('DELETE FROM reply_direct_examples').rowcount
        else:
            count = db.execute('DELETE FROM reply_voice_examples WHERE draft_id=?', (draft_id,)).rowcount
            count += db.execute('DELETE FROM reply_direct_examples WHERE id=?', (draft_id,)).rowcount
        if self.direct and (count or draft_id is None):
            self.direct.advance_floor(db)
        if count:
            db.execute('UPDATE reply_voice_state SET version=version+1 WHERE singleton=1')
        return bool(count)

    def apply(self, analysis, channel, kit=None, db=None, message='', account=None):
        if db is None:
            with self.store.connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                return self.apply(analysis, channel, kit, connection, message, account)
        result = dict(analysis)
        text = result.get('draft_reply')
        if not result.get('is_campaign_request') or not text:
            return result
        state = self.state(db)
        examples = self.examples(db, channel, account) if state['enabled'] else []
        match = None
        if examples:
            limit = 1000 if channel == 'instagram' else 10000
            # Direct inbox replies only contribute neutral style traits.
            match = matching_wording(result, [e for e in examples if not e.get('direct')], message, kit, limit)
            # Price and contact enquiries need fresh facts, but can still use
            # the creator's tone from replies to the same kind of request.
            context = result.get('personalization', {}).get('reply_context')
            similar = [e for e in examples if context and e.get('context') == context]
            result['draft_reply'] = match['body'] if match else style_reply(text, profile(similar or examples), kit, limit)
        result['reply_voice'] = {'applied': bool(examples), 'count': len(examples), 'version': state['version'],
            'wording_revision': WORDING_REVISION, 'method': 'example' if match else 'style' if examples else 'none',
            'example_draft_id': match['draft_id'] if match else None}
        result.update(requires_review=True, can_auto_send=False)
        self.generated(db, result['draft_reply'])
        return result


def register_reply_voice(app, service):
    from flask import jsonify, request
    voice = service.reply_voice

    def channel_value(value):
        if value not in ('instagram', 'email', 'whatsapp', 'manual'):
            raise ReplyVoiceError('Choose a valid reply channel.')
        return value

    @app.errorhandler(ReplyVoiceError)
    def voice_error(exc):
        return jsonify(error=str(exc)), exc.status

    @app.get('/api/reply-voice')
    def get_voice():
        channel = channel_value(request.args.get('channel', 'instagram'))
        account = request.args.get('account')
        if request.args.get('deal'):
            deal = voice.store.one('SELECT account FROM deals WHERE id=? AND channel=?',
                                   (request.args['deal'], channel))
            if not deal:
                raise ReplyVoiceError('This enquiry was not found.', 404)
            account = deal['account']
        return jsonify(voice.summary(channel, account=account))

    @app.post('/api/reply-voice/settings')
    def voice_settings():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or type(data.get('enabled')) is not bool:
            raise ReplyVoiceError('Choose whether to learn and use your reply style.')
        channel = channel_value(data.get('channel'))
        with voice.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if type(data.get('version')) is not int or data['version'] != voice.state(db)['version']:
                raise ReplyVoiceError('Your reply style changed. Refresh its settings and try again.', 409)
            if not data['enabled']:
                voice.close_history(db)
            if voice.direct and data['enabled'] != voice.state(db)['enabled']:
                voice.direct.advance_floor(db)
            db.execute('UPDATE reply_voice_state SET enabled=?,version=version+1 WHERE singleton=1', (data['enabled'],))
            return jsonify(voice.summary(channel, db, data.get('account')))

    @app.post('/api/reply-voice/direct')
    def direct_settings():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not voice.direct or type(data.get('enabled')) is not bool:
            raise ReplyVoiceError('Choose whether to use replies sent directly from this account.')
        channel = channel_value(data.get('channel'))
        with voice.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if type(data.get('version')) is not int or data['version'] != voice.state(db)['version']:
                raise ReplyVoiceError('Your reply style changed. Refresh and try again.', 409)
            account = voice.direct.configure(db, channel, data)
            result = voice.summary(channel, db, account)
        service.wake.set()
        return jsonify(result)

    @app.post('/api/reply-voice/forget')
    def forget_voice():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ReplyVoiceError('Choose the reply style example to forget.')
        channel = channel_value(data.get('channel'))
        draft_id = data.get('draft_id')
        if not isinstance(draft_id, str) or not draft_id:
            raise ReplyVoiceError('Choose a saved reply example, or all examples.')
        with voice.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if type(data.get('version')) is not int or data['version'] != voice.state(db)['version']:
                raise ReplyVoiceError('Your reply style changed. Refresh its settings and try again.', 409)
            voice.forget(db, None if draft_id == 'all' else draft_id)
            return jsonify(voice.summary(channel, db, data.get('account')))

    @app.post('/api/brands/drafts/<draft_id>/learn-tone')
    def learn_saved_reply(draft_id):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ReplyVoiceError('Save your customized reply before learning its style.')
        with voice.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT r.*,d.channel FROM drafts r JOIN deals d ON d.id=r.deal_id
                WHERE r.id=? AND r.suppressed=0 AND d.dismissed_at=0''', (draft_id,)).fetchone()
            if not row:
                raise ReplyVoiceError('This saved reply was not found.', 404)
            if type(data.get('version')) is not int or data['version'] != row['version']:
                raise ReplyVoiceError('This reply changed. Refresh it before learning its style.', 409)
            if not voice.state(db)['enabled']:
                raise ReplyVoiceError('Resume reply style learning first.', 409)
            incoming = db.execute('SELECT * FROM messages WHERE id=?', (row['message_id'],)).fetchone()
            if not voice.eligible(db, row, incoming) or not voice.learn(db, row, incoming['body'], service.media_kits.read(db)):
                raise ReplyVoiceError('Use a customized reply of at least six words. Unchanged generated replies are not style examples.')
            return jsonify(voice.summary(row['channel'], db, incoming['account']))
