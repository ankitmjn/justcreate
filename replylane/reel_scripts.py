"""One reviewed Reel brief per deal, immutable scripts and approved exports."""
import json
import time

from flask import Blueprint, jsonify, request
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .invoices import InvoiceError
from .reel_content import clean_brief, clean_script, creative_input, review_checks, sharing_text, starter, continuous
from .script_ai import HostedScriptAssistant, ScriptGenerationError
from .reel_workflow import source_input, revision_input, extraction_output, concepts_output, revision_output


SCHEMA = '''
CREATE TABLE IF NOT EXISTS reel_briefs (
 deal_id TEXT NOT NULL REFERENCES deals(id) ON DELETE CASCADE, version INTEGER NOT NULL,
 agreement_version INTEGER NOT NULL, payload BLOB NOT NULL, reviewed_at REAL NOT NULL,
 PRIMARY KEY(deal_id,version)
);
CREATE TABLE IF NOT EXISTS reel_script_versions (
 deal_id TEXT NOT NULL REFERENCES deals(id) ON DELETE CASCADE, version INTEGER NOT NULL,
 brief_version INTEGER NOT NULL, agreement_version INTEGER NOT NULL,
 payload BLOB NOT NULL, created_at REAL NOT NULL, PRIMARY KEY(deal_id,version)
);
CREATE TABLE IF NOT EXISTS reel_script_approvals (
 deal_id TEXT NOT NULL, version INTEGER NOT NULL, approved_at REAL NOT NULL,
 PRIMARY KEY(deal_id,version), FOREIGN KEY(deal_id,version)
 REFERENCES reel_script_versions(deal_id,version) ON DELETE CASCADE
);
'''


class ReelScripts:
    def __init__(self, workspace):
        self.workspace = workspace
        self.store, self.invoices = workspace.store, workspace.invoices
        self.brands = workspace.business.brands
        self.assistant_factory = HostedScriptAssistant
        self.signer = URLSafeTimedSerializer(workspace.business.config.secret, salt='reel-script-review')
        with self.store.connect() as db:
            db.executescript(SCHEMA)

    def context(self, db, deal_id):
        row = db.execute('SELECT * FROM deals WHERE id=?', (deal_id,)).fetchone()
        if not row:
            raise InvoiceError('Deal not found.', 404)
        deal = dict(row)
        plan, _ = self.workspace.business.read_plan(db, deal_id)
        agreement = self.workspace.agreement(db, deal, plan)
        brief = db.execute('SELECT * FROM reel_briefs WHERE deal_id=? ORDER BY version DESC LIMIT 1', (deal_id,)).fetchone()
        head = db.execute('SELECT COALESCE(MAX(version),0) FROM reel_script_versions WHERE deal_id=?', (deal_id,)).fetchone()[0]
        reason = ''
        if deal['dismissed_at'] or deal['stage'] in ('declined', 'archived', 'paid', 'not_campaign'):
            reason = 'Restore this deal to an active stage before working on its script.'
        elif agreement['status'] != 'confirmed':
            reason = 'Confirm the current agreement before reviewing the Reel brief.'
        return dict(deal=deal, agreement=agreement, brief=brief, version=head, blocker=reason)

    def brief_record(self, row):
        return dict(version=row['version'], agreement_version=row['agreement_version'],
                    data=self.invoices.unpack(row['payload']), reviewed_at=row['reviewed_at']) if row else None

    def version_record(self, db, deal_id, version):
        row = db.execute('SELECT * FROM reel_script_versions WHERE deal_id=? AND version=?', (deal_id, version)).fetchone()
        if not row:
            raise InvoiceError('Script version not found.', 404)
        approval = db.execute('SELECT approved_at FROM reel_script_approvals WHERE deal_id=? AND version=?',
                              (deal_id, version)).fetchone()
        return dict(version=row['version'], brief_version=row['brief_version'], agreement_version=row['agreement_version'],
                    data=self.invoices.unpack(row['payload']), created_at=row['created_at'],
                    approved_at=approval['approved_at'] if approval else None)

    def read(self, deal_id):
        with self.store.connect() as db:
            db.execute('BEGIN')
            current = self.context(db, deal_id)
            brief = self.brief_record(current['brief'])
            version = self.version_record(db, deal_id, current['version']) if current['version'] else None
            history = [dict(row) for row in db.execute('''SELECT s.version,s.brief_version,s.agreement_version,s.created_at,a.approved_at
                FROM reel_script_versions s LEFT JOIN reel_script_approvals a ON a.deal_id=s.deal_id AND a.version=s.version
                WHERE s.deal_id=? ORDER BY s.version DESC''', (deal_id,))]
            latest = db.execute('SELECT id,body FROM messages WHERE deal_id=? ORDER BY happened_at DESC,id DESC LIMIT 1', (deal_id,)).fetchone()
            brief_current = bool(brief and brief['agreement_version'] == current['agreement']['version'] and not current['blocker'])
            script_current = bool(brief_current and version and version['brief_version'] == brief['version'])
            return dict(deal=current['deal'], agreement=current['agreement'], blocker=current['blocker'],
                        brief=brief, brief_current=brief_current, script_current=script_current,
                        version=current['version'], script=version, history=history,
                        latest_message=dict(latest) if latest else None,
                        checks=review_checks(version['data'], brief['data']) if version and brief else None)

    @staticmethod
    def expected(body, key, value):
        if type(body.get(key)) is not int or body[key] != value:
            raise InvoiceError('This deal, brief or script changed. Reload and review the latest version.', 409)

    def current_brief(self, db, deal_id, body):
        current = self.context(db, deal_id)
        if current['blocker']:
            raise InvoiceError(current['blocker'], 409)
        brief = current['brief']
        if not brief or brief['agreement_version'] != current['agreement']['version']:
            raise InvoiceError('Review the Reel brief against the latest confirmed agreement first.', 409)
        self.expected(body, 'agreement_version', current['agreement']['version'])
        self.expected(body, 'brief_version', brief['version'])
        self.expected(body, 'version', current['version'])
        return current, self.invoices.unpack(brief['payload'])

    def review_brief(self, deal_id, body):
        data = clean_brief(body.get('brief'))
        if body.get('reviewed') is not True or body.get('reel_confirmed') is not True:
            raise InvoiceError('Review the brief and confirm this Reel is included in the agreed deliverables.')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current = self.context(db, deal_id)
            if current['blocker']:
                raise InvoiceError(current['blocker'], 409)
            self.expected(body, 'brief_version', current['brief']['version'] if current['brief'] else 0)
            self.expected(body, 'agreement_version', current['agreement']['version'])
            self.expected(body, 'deal_version', current['deal']['version'])
            latest = db.execute('SELECT id FROM messages WHERE deal_id=? ORDER BY happened_at DESC,id DESC LIMIT 1', (deal_id,)).fetchone()
            if body.get('message_id') != (latest['id'] if latest else None):
                raise InvoiceError('A new message arrived. Review it before confirming this brief.', 409)
            if (current['brief'] and current['brief']['agreement_version'] == current['agreement']['version']
                    and self.invoices.unpack(current['brief']['payload']) == data):
                return self.brief_record(current['brief'])
            version = (current['brief']['version'] if current['brief'] else 0) + 1
            db.execute('INSERT INTO reel_briefs VALUES (?,?,?,?,?)',
                       (deal_id, version, current['agreement']['version'], self.invoices.pack(data), time.time()))
        return self.read(deal_id)['brief']

    def validate_ai(self, deal_id, action, body):
        permitted = getattr(self, 'job_allowed', None)
        if permitted and not permitted():
            raise InvoiceError('This workspace is no longer active.', 403)
        with self.store.connect() as db:
            if action == 'extract':
                current = self.context(db, deal_id)
                if current['blocker']:
                    raise InvoiceError(current['blocker'], 409)
                for key, value in (('version',current['version']), ('agreement_version',current['agreement']['version']),
                                   ('brief_version',current['brief']['version'] if current['brief'] else 0)):
                    self.expected(body, key, value)
                source_input(body.get('source_text'))
            else:
                self.current_brief(db, deal_id, body)
                if action == 'revise':
                    revision_input(body)
                if action == 'generate' and (body.get('mode') != 'ai' or body.get('format') not in (None,'continuous')):
                    raise InvoiceError('Choose a supported AI script format.')

    def generate(self, deal_id, body):
        mode = body.get('mode')
        if mode not in ('ai', 'starter'):
            raise InvoiceError('Choose an AI draft or an editable starter.')
        continuous_format = body.get('format') == 'continuous'
        if body.get('format') not in (None, 'continuous'):
            raise InvoiceError('Choose a supported script format.')
        with self.store.connect() as db:
            current, brief = self.current_brief(db, deal_id, body)
            creative = creative_input(brief, current['agreement']['terms']['brand'])
        if mode == 'starter':
            script, source = starter(brief), 'starter'
            if continuous_format:
                script = continuous(script, keep_shots=False)
        else:
            try:
                assistant = self.assistant_factory()
                result = assistant.continuous_script(creative) if continuous_format else assistant.reel_script(creative)
                script, source = clean_script(result['script']), result['provider']
                if continuous_format and 'text' not in script:
                    raise ValueError()
                if source not in ('claude', 'openai') or review_checks(script, brief)['issues']:
                    raise ValueError()
            except ScriptGenerationError as exc:
                raise InvoiceError(str(exc), 503) from None
            except (InvoiceError, KeyError, TypeError, ValueError):
                raise InvoiceError('AI drafting is unavailable or could not finish. Your saved work is unchanged. Try again or use an editable starter.', 503) from None
        # The model holds no database transaction and cannot overwrite an edit
        # or a newer brief that arrived during inference.
        with self.store.connect() as db:
            self.current_brief(db, deal_id, body)
        return dict(script=script, source=source, fallback_used=source == 'openai', requires_review=True, saved=False,
                    checks=review_checks(script, brief))

    def suggest(self, deal_id, body, task):
        """Suggestions are transient. Only explicit brief/version saves persist them."""
        with self.store.connect() as db:
            if task == 'extract':
                current = self.context(db, deal_id)
                if current['blocker']:
                    raise InvoiceError(current['blocker'], 409)
                self.expected(body, 'version', current['version'])
                self.expected(body, 'brief_version', current['brief']['version'] if current['brief'] else 0)
                self.expected(body, 'agreement_version', current['agreement']['version'])
                source = source_input(body.get('source_text'))
            else:
                current, brief = self.current_brief(db, deal_id, body)
                creative = creative_input(brief, current['agreement']['terms']['brand'])
                if task == 'revise':
                    revision = revision_input(body)
        try:
            assistant = self.assistant_factory()
            if task == 'extract':
                result = assistant.extract_brief(source)
                payload = extraction_output(json.dumps(result['extraction']), source)
            elif task == 'concepts':
                result = assistant.concepts(creative)
                payload = dict(concepts=concepts_output(json.dumps({'concepts': result['concepts']})))
            else:
                result = assistant.revise(creative, body)
                candidate = clean_script(result['script'])
                # Validate again at the application boundary, keeping private history and shots under application control.
                if 'text' in revision['current_script']:
                    raw = {k: candidate[k] for k in ('text', 'caption', 'disclosure')}
                    raw['reply'] = candidate['conversation'][-1]['reply'] if candidate['conversation'] else ''
                else:
                    raw = dict(scenes=[{k: s[k] for k in ('spoken', 'visual', 'on_screen')} for s in candidate['scenes']], caption=candidate['caption'])
                payload = dict(script=revision_output(json.dumps(raw), brief, revision))
            if result['provider'] not in ('claude', 'openai'):
                raise ValueError()
        except ScriptGenerationError as exc:
            raise InvoiceError(str(exc), 503) from None
        except (InvoiceError, KeyError, TypeError, ValueError, RecursionError):
            raise InvoiceError('AI could not finish this suggestion. Your saved work is unchanged. Try again or edit manually.', 503) from None
        with self.store.connect() as db:
            latest = self.context(db, deal_id)
            if latest['blocker']:
                raise InvoiceError(latest['blocker'], 409)
            for key, value in (('version', latest['version']), ('agreement_version', latest['agreement']['version']),
                               ('brief_version', latest['brief']['version'] if latest['brief'] else 0)):
                self.expected(body, key, value)
        return dict(**payload, source=result['provider'], requires_review=True, saved=False)

    def save(self, deal_id, body):
        script = clean_script(body.get('script'))
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current, _ = self.current_brief(db, deal_id, body)
            if current['version']:
                previous = self.version_record(db, deal_id, current['version'])
                if previous['brief_version'] == current['brief']['version'] and previous['data'] == script:
                    return previous
            version = current['version'] + 1
            db.execute('INSERT INTO reel_script_versions VALUES (?,?,?,?,?,?)',
                       (deal_id, version, current['brief']['version'], current['agreement']['version'],
                        self.invoices.pack(script), time.time()))
            return self.version_record(db, deal_id, version)

    def reviewed_document(self, db, deal_id, body):
        current, brief = self.current_brief(db, deal_id, body)
        if not current['version']:
            raise InvoiceError('Save a script version before reviewing it.', 409)
        version = self.version_record(db, deal_id, current['version'])
        if version['brief_version'] != current['brief']['version']:
            raise InvoiceError('The brief changed. Review the script and save a version for the current brief.', 409)
        checks = review_checks(version['data'], brief)
        if checks['issues']:
            raise InvoiceError(' '.join(checks['issues']), 409)
        return dict(title=brief['title'], brand=current['agreement']['terms']['brand'], version=version['version'],
                    language=brief['language'], duration=brief['duration'],
                    **{k: v for k, v in version['data'].items() if k != 'conversation'})

    def preview(self, deal_id, body):
        with self.store.connect() as db:
            db.execute('BEGIN')
            document = self.reviewed_document(db, deal_id, body)
        snapshot = dict(deal_id=deal_id, version=body['version'], brief_version=body['brief_version'],
                        agreement_version=body['agreement_version'])
        return dict(document=document, review_token=self.signer.dumps(snapshot))

    def approve(self, deal_id, body):
        if body.get('approved') is not True:
            raise InvoiceError('Review the exact script and explicitly approve it for sharing.')
        try:
            token = body.get('review_token')
            if not isinstance(token, str):
                raise ValueError()
            snapshot = self.signer.loads(token, max_age=600)
            if not isinstance(snapshot, dict) or snapshot.get('deal_id') != deal_id:
                raise ValueError()
        except (BadSignature, ValueError, TypeError):
            raise InvoiceError('This review expired or belongs to another deal. Preview the script again.', 409) from None
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.reviewed_document(db, deal_id, snapshot)
            db.execute('INSERT OR IGNORE INTO reel_script_approvals VALUES (?,?,?)',
                       (deal_id, snapshot['version'], time.time()))
        return dict(approved=True, version=snapshot['version'], shared=False)

    def export(self, deal_id, body):
        with self.store.connect() as db:
            db.execute('BEGIN')
            document = self.reviewed_document(db, deal_id, body)
            if not db.execute('SELECT 1 FROM reel_script_approvals WHERE deal_id=? AND version=?', (deal_id, body['version'])).fetchone():
                raise InvoiceError('Review and approve this version before preparing a sharing copy.', 409)
        return dict(text=sharing_text(document), filename='reel-script-v%s.txt' % document['version'],
                    version=document['version'], shared=False)


def register_reel_scripts(app, workspace):
    service = ReelScripts(workspace)
    app.extensions['reel_scripts'] = service
    jobs = app.extensions.get('ai_jobs')
    if jobs:
        jobs.register(service)
    bp = Blueprint('reel_scripts', __name__, url_prefix='/api/deal-workspace/<deal_id>/reel')

    def body():
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            raise InvoiceError('Send the Reel details as a JSON object.')
        return value

    @bp.after_request
    def private(response):
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @bp.get('')
    def read(deal_id):
        return jsonify(service.read(deal_id))

    @bp.get('/versions/<int:version>')
    def version(deal_id, version):
        with service.store.connect() as db:
            db.execute('BEGIN')
            service.context(db, deal_id)
            record = service.version_record(db, deal_id, version)
            brief = db.execute('SELECT * FROM reel_briefs WHERE deal_id=? AND version=?', (deal_id, record['brief_version'])).fetchone()
            agreement = db.execute('SELECT payload FROM deal_agreement_history WHERE deal_id=? AND version=?',
                                   (deal_id, record['agreement_version'])).fetchone()
            brand = service.invoices.unpack(agreement['payload'])['brand']
        return jsonify(script=record, brief=service.brief_record(brief), brand=brand)

    @bp.put('/brief')
    def brief(deal_id):
        return jsonify(brief=service.review_brief(deal_id, body()))

    @bp.post('/generate')
    def generate(deal_id):
        data = body()
        if jobs and data.get('mode') == 'ai':
            return jsonify(jobs.submit(service, deal_id, 'generate', data, request.headers.get('Idempotency-Key'))), 202
        return jsonify(service.generate(deal_id, data))

    @bp.get('/jobs/<job_id>')
    def job(deal_id, job_id):
        if not jobs:
            raise InvoiceError('AI jobs are unavailable.', 404)
        return jsonify(jobs.read(service, deal_id, job_id))

    def suggest(deal_id, action):
        data = body()
        if jobs:
            return jsonify(jobs.submit(service, deal_id, action, data, request.headers.get('Idempotency-Key'))), 202
        return jsonify(service.suggest(deal_id, data, action))

    @bp.post('/extract-brief')
    def extract(deal_id):
        return suggest(deal_id, 'extract')

    @bp.post('/concepts')
    def concepts(deal_id):
        return suggest(deal_id, 'concepts')

    @bp.post('/revise')
    def revise(deal_id):
        return suggest(deal_id, 'revise')

    @bp.post('/versions')
    def save(deal_id):
        return jsonify(script=service.save(deal_id, body()))

    @bp.post('/preview')
    def preview(deal_id):
        return jsonify(service.preview(deal_id, body()))

    @bp.post('/approve')
    def approve(deal_id):
        return jsonify(service.approve(deal_id, body()))

    @bp.post('/export')
    def export(deal_id):
        return jsonify(service.export(deal_id, body()))

    app.register_blueprint(bp)
    return service
