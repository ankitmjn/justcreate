"""Local campaign analysis, isolated from the Instagram automation worker.

This module uses only the standard library. MLX is imported exclusively in a
short lived child process. Nothing here sends messages or writes the live DB.
"""

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time

from .campaign_filter import MISSING_EVIDENCE, campaign_evidence


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / 'data/local-ai/config.json'
MIB = 1024 ** 2
GIB = 1024 ** 3


class LocalAIError(Exception):
    """A safe error containing no source messages or model output."""

    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class LocalAIDeferred(LocalAIError):
    """Keep the enquiry for review and try later, without automatic sending."""


@dataclass(frozen=True)
class LocalAIConfig:
    python: Path
    model: Path
    state_dir: Path
    live_database: Path
    timeout_seconds: int = 60
    max_rss_bytes: int = 1600 * MIB
    min_disk_bytes: int = 5 * GIB

    @classmethod
    def read(cls, path=DEFAULT_CONFIG):
        try:
            data = json.loads(Path(path).read_text())
            if not isinstance(data, dict):
                raise ValueError('Configuration must be an object')
            if data.get('enabled') is not True:
                raise LocalAIDeferred('disabled', 'Local AI is disabled.')
            fields = {key: Path(data[key]) for key in
                      ('python', 'model', 'state_dir', 'live_database')}
            if not all(value.is_absolute() for value in fields.values()):
                raise ValueError('Absolute paths required')
            return cls(**fields)
        except (OSError, ValueError, KeyError, TypeError):
            raise LocalAIError('not_configured', 'Local Qwen is not configured.') from None


def validate_request(message, creator_name, channel):
    if not isinstance(message, str) or not message.strip() or len(message) > 4000:
        raise LocalAIError('invalid_input', 'Use a message between 1 and 4,000 characters.')
    if not isinstance(creator_name, str) or not creator_name.strip() or len(creator_name) > 80:
        raise LocalAIError('invalid_input', 'Use a creator name between 1 and 80 characters.')
    if channel not in ('email', 'instagram', 'whatsapp'):
        raise LocalAIError('invalid_input', 'Choose email, Instagram or WhatsApp.')
    return {'message': message.strip(), 'creator_name': creator_name.strip(), 'channel': channel}


def _deliverable_list(item, source):
    # A list joined with commas may be spread over lines in the brief. Only
    # accept consecutive, verbatim items in their original order and quantity.
    items = [part.strip() for part in item.split(',')]
    if not 2 <= len(items) <= 15 or not all(items):
        return None
    separator = r'(?:[ \t]*,[ \t]*|[ \t]*\r?\n\s*)'
    match = re.search(r'(?<!\w)' + separator.join(map(re.escape, items)) + r'(?!\w)', source, re.I)
    return match.group() if match and len(match.group()) <= 500 else None


def validate_analysis(raw, source):
    """Treat model output as untrusted text, and retain evidence for each field."""
    try:
        text = raw.strip()
        if text.startswith('```json\n') and text.endswith('\n```'):
            text = text[8:-4]
        value = json.loads(text)
        expected = {'is_campaign_request', 'reason_quote', 'brand', 'budget',
                    'deliverables', 'deadline', 'draft_reply'}
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError()
        if type(value['is_campaign_request']) is not bool:
            raise ValueError()
        warnings = []
        for key in ('reason_quote', 'brand', 'budget', 'deliverables', 'deadline'):
            item = value[key]
            if item is not None and (not isinstance(item, str) or not item.strip()
                                     or len(item) > 500):
                raise ValueError()
            if item is not None and item not in source:
                match = re.search(re.escape(item), source, re.IGNORECASE)
                if match:
                    # Return the actual source spelling, never an invented quote.
                    value[key] = match.group(0)
                elif key == 'deliverables' and (original := _deliverable_list(item, source)):
                    value[key] = original
                elif key == 'reason_quote':
                    value[key] = None
                    warnings.append('The AI explanation was not a source quote. Review the campaign classification.')
                else:
                    raise ValueError()
        if value['budget'] is not None and not re.search(r'\d|hundred|thousand|lakh|crore', value['budget'], re.IGNORECASE):
            raise ValueError()
        if value['deadline'] is not None and not re.search(
                r'\d[./-]\d|\d(?:st|nd|rd|th)\b|\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|today|tomorrow|tonight|days?|weeks?|months?|hours?|ASAP|EOD)\b',
                value['deadline'], re.IGNORECASE):
            raise ValueError()
        draft = value['draft_reply']
        if value['is_campaign_request']:
            evidence = campaign_evidence(source)
            if not evidence:
                raise LocalAIError('campaign_evidence_missing', MISSING_EVIDENCE)
            value['campaign_evidence'] = evidence
            if not isinstance(draft, str) or not draft.strip() or len(draft) > 1200:
                raise ValueError()
            if value['reason_quote'] is None and not warnings:
                warnings.append('The AI did not supply a source quote. Review the campaign classification.')
        else:
            # A noncampaign message must never acquire an automatic reply.
            value['draft_reply'] = None
        if isinstance(value['draft_reply'], str):
            question = value['draft_reply'].strip()
            # A small model can confuse the brand and creator roles. Keep its
            # scope to one question, and use a factual creator voice opening.
            question_ok = (question.endswith('?') and question.count('?') == 1 and len(question) <= 300
                           and not re.search(r'\n|https?://|our products|our services|media kit|rate card|your availability|your rates|your followers|your audience|your insights|we accept|I accept|confirm|guarantee|\bwill\b|[.!]', question, re.IGNORECASE))
            if not question_ok:
                question = 'Could you share the campaign brief so I can review the details?'
                warnings.append('Used a saved follow up question because the AI wording needed review.')
            value['draft_reply'] = 'Thanks for thinking of me for this collaboration. ' + question
    except (ValueError, TypeError, AttributeError):
        raise LocalAIError('needs_manual_review',
                           'Qwen could not produce a verifiable draft. Review this enquiry manually.') from None
    value.update(requires_review=True, can_auto_send=False, provider='local_qwen',
                 model='Qwen2.5-1.5B-Instruct-4bit', review_warnings=warnings,
                 draft_style='creator_opening_with_suggested_question')
    return value


def validate_intro(raw):
    """A short editable description, never an instruction or generated markup."""
    try:
        text = raw.strip()
        if text.startswith('```json\n') and text.endswith('\n```'):
            text = text[8:-4]
        value = json.loads(text)
        if not isinstance(value, dict) or set(value) != {'headline'}:
            raise ValueError()
        headline = value['headline']
        if (not isinstance(headline, str) or not 10 <= len(headline.strip()) <= 140
                or not re.match(r'^an?\s', headline.strip(), re.I)
                or re.search(r'[\d<>\n\r\x00-\x1f]|https?://|\b(?:followers|award|certified|based in)\b', headline, re.I)):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise LocalAIError('invalid_intro', 'AI could not create a short introduction. Try again or write your own.') from None
    return {'headline': headline.strip().rstrip('.'), 'provider': 'local_qwen',
            'requires_review': True, 'can_auto_send': False}


class LocalBrandAssistant:
    """Call from a separate dashboard job, never a webhook or message worker."""

    def __init__(self, config=None):
        self._delegate = None
        if config is None and os.getenv('LOCAL_AI_BACKEND') == 'ollama':
            from .server_ai import ServerBrandAssistant
            self._delegate = ServerBrandAssistant()
            return
        self.config = config or LocalAIConfig.read()

    @contextmanager
    def _lock(self):
        directory = self.config.state_dir
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(directory / 'qwen.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise LocalAIDeferred('busy', 'Qwen is processing another enquiry. Try again later.') from None
            yield
        finally:
            os.close(fd)

    def _check_runtime(self):
        if not Path('/usr/bin/sandbox-exec').is_file():
            raise LocalAIError('runtime_missing', 'The macOS offline process sandbox is unavailable.')
        if not self.config.python.is_file() or not os.access(self.config.python, os.X_OK):
            raise LocalAIError('runtime_missing', 'The isolated Qwen runtime is missing.')
        for name in ('config.json', 'model.safetensors', 'tokenizer.json', 'tokenizer_config.json'):
            if not (self.config.model / name).is_file():
                raise LocalAIError('model_missing', 'The local Qwen model is incomplete.')

    def check_ready(self):
        """Check current availability without loading the model or claiming a job."""
        if self._delegate is not None:
            return self._delegate.check_ready()
        self._check_runtime()
        self._guard(starting=True)

    def _guard(self, starting=False):
        if shutil.disk_usage(self.config.state_dir).free < self.config.min_disk_bytes:
            raise LocalAIDeferred('low_disk', 'AI is paused to preserve disk space for automations.')
        try:
            with closing(sqlite3.connect(self.config.live_database.as_uri() + '?mode=ro', uri=True, timeout=0.5)) as db:
                row = db.execute("SELECT value FROM settings WHERE key='worker_heartbeat'").fetchone()
                stamp = json.loads(row[0]) if row else None
                age = time.time() - stamp if type(stamp) in (int, float) else float('inf')
                if not 0 <= age <= 20:
                    raise ValueError()
        except (OSError, sqlite3.Error, ValueError, TypeError):
            raise LocalAIDeferred('automation_health',
                                  'AI is paused because the automation heartbeat is not healthy.') from None
        try:
            pressure = int(subprocess.check_output(
                ['/usr/sbin/sysctl', '-n', 'kern.memorystatus_vm_pressure_level'], timeout=2, text=True).strip())
            report = subprocess.check_output(['/usr/bin/memory_pressure', '-Q'], timeout=2, text=True)
            match = re.search(r'System-wide memory free percentage:\s*(\d+)%', report)
            if not match:
                raise ValueError()
            headroom = int(match.group(1))
        except (OSError, ValueError, subprocess.SubprocessError):
            raise LocalAIDeferred('memory_unknown', 'AI is paused because memory headroom could not be checked.') from None
        if pressure != 1 or headroom < (35 if starting else 25):
            raise LocalAIDeferred('memory_pressure', 'AI is paused to preserve memory for automations.')

    def _environment(self):
        tmp = self.config.state_dir / 'tmp'
        tmp.mkdir(mode=0o700, exist_ok=True)
        # Deliberately omit Meta, email, cloud AI keys, and arbitrary Python paths.
        return {'PATH': '/usr/bin:/bin', 'HOME': str(Path.home()), 'TMPDIR': str(tmp),
                'LANG': 'en_US.UTF-8', 'PYTHONUNBUFFERED': '1', 'PYTHONNOUSERSITE': '1',
                'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1',
                'HF_HUB_DISABLE_TELEMETRY': '1', 'DO_NOT_TRACK': '1',
                'TOKENIZERS_PARALLELISM': 'false', 'OMP_NUM_THREADS': '2',
                'OPENBLAS_NUM_THREADS': '1', 'VECLIB_MAXIMUM_THREADS': '2'}

    def _rss(self, pid):
        try:
            value = subprocess.check_output(['/bin/ps', '-p', str(pid), '-o', 'rss='], timeout=2, text=True).strip()
            return int(value) * 1024 if value else 0
        except subprocess.CalledProcessError:
            return 0  # Process may have finished between poll and ps.
        except (OSError, ValueError, subprocess.SubprocessError):
            raise LocalAIDeferred('memory_unknown', 'AI memory usage could not be checked.') from None

    def analyze(self, message, creator_name='Creator', channel='email'):
        request = validate_request(message, creator_name, channel)
        return self._generate(request, lambda raw: validate_analysis(raw, request['message']))

    def introduce(self, specialties):
        if (not isinstance(specialties, str) or not specialties.strip() or len(specialties) > 200
                or any(ord(c) < 32 for c in specialties)):
            raise LocalAIError('invalid_input', 'Enter content specialties within 200 characters.')
        return self._generate({'task': 'media_kit_intro', 'message': specialties.strip()}, validate_intro)

    def reel_script(self, creative):
        from .reel_content import clean_brief, creative_input, model_output
        from .invoices import InvoiceError, text
        try:
            if not isinstance(creative, dict):
                raise InvoiceError('Enter a reviewed brief.')
            brief = clean_brief(creative)
            brand = text(creative.get('brand'), 'brand', 200, True)
            message = json.dumps(creative_input(brief, brand), ensure_ascii=False)
            if len(message) > 4500:
                raise InvoiceError('Shorten the creative brief before generating.')
        except InvoiceError:
            raise LocalAIError('invalid_input', 'Enter a valid reviewed Reel brief.') from None

        def validate(raw):
            try:
                script = model_output(raw, brief)
            except InvoiceError:
                raise LocalAIError('invalid_script', 'The AI script needs another draft or manual editing.') from None
            return dict(script=script, provider='local_qwen', requires_review=True, can_auto_send=False)

        return self._generate({'task': 'reel_script', 'message': message}, validate)

    def _generate(self, request, validate):
        if self._delegate is not None:
            return self._delegate._generate(request, validate)
        with self._lock():
            self._check_runtime()
            self._guard(starting=True)
            request['model_path'] = str(self.config.model)
            payload = json.dumps(request, ensure_ascii=False).encode('utf-8')
            start, peak_rss, last_guard = time.monotonic(), 0, 0
            # OS level network denial supplements the libraries' offline flags.
            # The child cannot read the live database, tokens or workspace secret.
            policy = '(version 1) (allow default) (deny network*) (deny file-read* (subpath {}))'.format(
                json.dumps(str(ROOT / 'data/live-pilot')))
            process = subprocess.Popen(
                ['/usr/bin/sandbox-exec', '-p', policy, str(self.config.python), '-m', 'replylane.qwen_worker'], cwd=str(ROOT),
                env=self._environment(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                while True:
                    remaining = self.config.timeout_seconds - (time.monotonic() - start)
                    if remaining <= 0:
                        raise LocalAIDeferred('timeout', 'AI took too long. This enquiry still needs review.')
                    try:
                        output, _ = process.communicate(input=payload, timeout=min(0.5, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        payload = None
                    rss = self._rss(process.pid)
                    peak_rss = max(peak_rss, rss)
                    if rss > self.config.max_rss_bytes:
                        raise LocalAIDeferred('memory_budget', 'AI exceeded its memory budget and was stopped.')
                    if time.monotonic() - last_guard >= 2:
                        self._guard()
                        last_guard = time.monotonic()
                if process.returncode or len(output) > 24000:
                    raise LocalAIError('inference_failed', 'The local model could not complete this enquiry.')
                try:
                    response = json.loads(output)
                    if not isinstance(response, dict):
                        raise ValueError()
                except (ValueError, UnicodeError):
                    raise LocalAIError('inference_failed', 'The local model returned an invalid result.') from None
                if response.get('error'):
                    code = response['error']
                    if code == 'input_too_long':
                        raise LocalAIError(code, 'This message is too long for the local AI context.')
                    raise LocalAIError('inference_failed', 'The local model could not complete this enquiry.')
                if response.get('finish_reason') != 'stop':
                    raise LocalAIError('needs_manual_review', 'The AI draft was incomplete. Review this enquiry manually.')
                self._guard()
                result = validate(response.get('text'))
                result['metrics'] = {'elapsed_seconds': round(time.monotonic() - start, 2),
                                     'peak_rss_bytes': peak_rss,
                                     'peak_model_bytes': response.get('peak_model_bytes'),
                                     'generated_tokens': response.get('generated_tokens')}
                return result
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
                for pipe in (process.stdin, process.stdout):
                    if pipe and not pipe.closed:
                        pipe.close()


def main():
    parser = argparse.ArgumentParser(description='Review one campaign enquiry with local Qwen. Never sends messages.')
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--input', type=Path, help='Read JSON with message, creator_name and channel. Otherwise use stdin.')
    parser.add_argument('--check', action='store_true', help='Check local setup and host headroom without loading the model.')
    args = parser.parse_args()
    try:
        assistant = LocalBrandAssistant(LocalAIConfig.read(args.config))
        if args.check:
            assistant._check_runtime()
            assistant._guard(starting=True)
            print(json.dumps({'status': 'ready', 'provider': 'local_qwen', 'loads_on_demand': True,
                              'requires_review': True, 'can_auto_send': False}))
            return 0
        if args.input:
            with args.input.open() as source:
                text = source.read(24001)
        else:
            text = sys.stdin.read(24001)
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError()
        result = assistant.analyze(data.get('message'), data.get('creator_name', 'Creator'), data.get('channel', 'email'))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except LocalAIError as error:
        print(json.dumps({'error': error.code, 'detail': str(error), 'requires_review': True, 'can_auto_send': False}))
        return 2
    except (ValueError, OSError):
        print(json.dumps({'error': 'invalid_input', 'detail': 'Provide a readable JSON enquiry.'}))
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
