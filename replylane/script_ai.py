"""Hosted Reel drafting with a bounded primary and fallback route.

Only explicitly submitted source text or reviewed creative input crosses this
boundary. This service never saves a script, approves it, or sends it to a brand.
"""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import http.client
import json
import logging
import math
import os
import time

from .invoices import InvoiceError, text
from .qwen_worker import SCRIPT_SYSTEM
from .reel_content import creative_input, model_output, review_checks
from .reel_workflow import (CREATOR_GUIDANCE, WORKFLOW_SYSTEM, source_input,
                            extraction_output, concepts_output, revision_input, revision_output, continuous_output)


LOG = logging.getLogger(__name__)
MODELS = {'claude': 'claude-sonnet-5-5', 'openai': 'gpt-6.1-terra'}
ENV_KEYS = {'claude': 'ANTHROPIC_API_KEY', 'openai': 'OPENAI_API_KEY'}
TOTAL_SECONDS = 45
PRIMARY_SECONDS = 12
FALLBACK_SECONDS = 18
MAX_RETRY_WAIT = 2
MAX_RESPONSE_BYTES = 256 * 1024


class ProviderFailure(Exception):
    def __init__(self, code, *, retryable=False, retry_after=0):
        super().__init__(code)
        self.code, self.retryable, self.retry_after = code, retryable, retry_after


class ScriptGenerationError(Exception):
    def __init__(self, code='unavailable'):
        self.code = code
        message = ('AI could not draft from this brief. Review the brief or use an editable starter.'
                   if code == 'refused' else
                   'AI drafting could not finish. Your saved work is unchanged. Try again or use an editable starter.')
        super().__init__(message)


def retry_delay(value):
    """Respect numeric and HTTP date cooldowns, including delays too long to retry."""
    if not value:
        return 0
    try:
        seconds = float(value)
        return max(0, seconds) if math.isfinite(seconds) else math.inf
    except (ValueError, TypeError):
        try:
            stamp = parsedate_to_datetime(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return max(0, (stamp - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return math.inf  # An unreadable cooldown is not permission to retry early.


def request_spec(provider, prompt):
    try:
        supplied = json.loads(prompt)
        task = supplied.get('task') if isinstance(supplied, dict) else None
    except ValueError:
        task = None
    system = WORKFLOW_SYSTEM if task in ('extract_brief', 'concepts', 'revise', 'draft_text', 'revise_text') else SCRIPT_SYSTEM + CREATOR_GUIDANCE
    if provider == 'claude':
        return 'api.anthropic.com', '/v1/messages', dict(model=MODELS[provider], system=system,
            messages=[dict(role='user', content=prompt)], max_tokens=4096,
            thinking={'type': 'adaptive'}, output_config={'effort': 'low'})
    return 'api.openai.com', '/v1/responses', dict(model=MODELS[provider], instructions=system,
        input=prompt, reasoning={'effort': 'none'}, max_output_tokens=4096,
        store=False, service_tier='default')


def request_provider(provider, key, prompt, timeout):
    """Fixed TLS endpoints, no redirects/proxies, bounded reads, no raw error bodies."""
    host, path, payload = request_spec(provider, prompt)
    deadline = time.monotonic() + timeout
    connection = http.client.HTTPSConnection(host, timeout=min(3, timeout))
    response, wire_socket = None, None

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise ProviderFailure('timeout', retryable=True)
        if wire_socket is not None and wire_socket.fileno() >= 0:
            wire_socket.settimeout(seconds)
        return seconds

    try:
        headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key}
        if provider == 'claude':
            headers['anthropic-version'] = '2026-10-21'
        connection.connect()
        wire_socket = connection.sock
        remaining()
        connection.request('POST', path, json.dumps(payload).encode(), headers)
        remaining()
        response = connection.getresponse()
        if response.status != 200:
            raise ProviderFailure('http_%s' % response.status,
                retryable=response.status in (408, 429) or 500 <= response.status < 600,
                retry_after=retry_delay(response.getheader('Retry-After')))
        raw = bytearray()
        while True:
            remaining()
            chunk = response.read1(min(8192, MAX_RESPONSE_BYTES + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ProviderFailure('response_too_large')
        remaining()
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ProviderFailure('invalid_response')
        return data
    except ProviderFailure:
        raise
    except (TimeoutError,):
        raise ProviderFailure('timeout', retryable=True) from None
    except (OSError, http.client.HTTPException):
        raise ProviderFailure('network_error', retryable=True) from None
    except (ValueError, TypeError, RecursionError):
        raise ProviderFailure('invalid_response') from None
    finally:
        if response is not None:
            response.close()
        connection.close()


def response_text(provider, data):
    try:
        if provider == 'claude':
            if data.get('stop_reason') == 'refusal':
                raise ProviderFailure('refused')
            if data.get('stop_reason') != 'end_turn':
                raise ProviderFailure('incomplete_output')
            blocks = data['content']
        else:
            blocks = [block for item in data['output'] if item.get('type') == 'message'
                      for block in item['content']]
            if any(b.get('type') == 'refusal' for b in blocks):
                raise ProviderFailure('refused')
            if data.get('status') != 'completed' or data.get('error'):
                raise ProviderFailure('incomplete_output')
        result = ''.join(b['text'] for b in blocks if b.get('type') == ('text' if provider == 'claude' else 'output_text'))
        if not result:
            raise ProviderFailure('empty_output')
        return result
    except (KeyError, TypeError, AttributeError):
        raise ProviderFailure('invalid_response') from None


class HostedScriptAssistant:
    def __init__(self, *, keys=None, transport=None, clock=None, sleep=None):
        self.keys = ({p: os.environ.get(name, '').strip() for p, name in ENV_KEYS.items()}
                     if keys is None else dict(keys))
        self.transport = transport or request_provider
        self.clock, self.sleep = clock or time.monotonic, sleep or time.sleep

    def reel_script(self, supplied):
        brand = text(supplied.get('brand'), 'brand', 200, True)
        creative = creative_input(supplied, brand)
        def parse(raw):
            script = model_output(raw, creative)
            if review_checks(script, creative)['issues']:
                raise ValueError('Invalid script')
            return script
        return self._run(creative, parse, 'script')

    def extract_brief(self, source):
        source = source_input(source)
        return self._run(dict(task='extract_brief', source_text=source),
                         lambda raw: extraction_output(raw, source), 'extraction')

    def continuous_script(self, supplied):
        creative = creative_input(supplied, text(supplied.get('brand'), 'brand', 200, True))
        return self._run(dict(task='draft_text', brief=creative),
                         lambda raw: continuous_output(raw, creative), 'script')

    def concepts(self, supplied):
        creative = creative_input(supplied, text(supplied.get('brand'), 'brand', 200, True))
        return self._run(dict(task='concepts', brief=creative), concepts_output, 'concepts')

    def revise(self, supplied, body):
        creative = creative_input(supplied, text(supplied.get('brand'), 'brand', 200, True))
        revision = revision_input(body)
        prompt = dict(task='revise', brief=creative, **revision)
        if 'text' in revision['current_script']:
            # Shot plans are a later optional step, not part of dialogue revision.
            prompt['task'] = 'revise_text'
            prompt['conversation'] = revision['current_script']['conversation']
            prompt['current_script'] = {k: revision['current_script'][k] for k in ('text', 'caption', 'disclosure')}
        return self._run(prompt,
                         lambda raw: revision_output(raw, creative, revision), 'script')

    def _run(self, supplied, parse, result_key):
        prompt = json.dumps(supplied, ensure_ascii=False)
        deadline = self.clock() + TOTAL_SECONDS
        attempts = []
        for provider, max_attempts in (('claude', 2), ('openai', 1)):
            key = self.keys.get(provider)
            if not key:
                LOG.warning('reel_script_provider provider=%s outcome=not_configured', provider)
                continue
            for attempt in range(1, max_attempts + 1):
                # Reserve fallback time even after a slow primary attempt.
                available = deadline - self.clock() - (FALLBACK_SECONDS if provider == 'claude' else 0)
                timeout = min(PRIMARY_SECONDS if provider == 'claude' else FALLBACK_SECONDS, available)
                if timeout <= 0:
                    break
                start = self.clock()
                try:
                    data = self.transport(provider, key, prompt, timeout)
                    if self.clock() - start > timeout or self.clock() >= deadline:
                        raise ProviderFailure('timeout', retryable=True)
                    raw = response_text(provider, data)
                    if any(secret and secret in raw for secret in self.keys.values()):
                        raise ProviderFailure('sensitive_output')
                    try:
                        result = parse(raw)
                    except (InvoiceError, ValueError, TypeError, RecursionError):
                        raise ProviderFailure('invalid_script') from None
                except ProviderFailure as failure:
                    outcome = failure.code
                    self._record(attempts, provider, attempt, outcome, start)
                    if outcome == 'refused':
                        raise ScriptGenerationError('refused') from None
                    delay = max(1, failure.retry_after)
                    if (not failure.retryable or attempt == max_attempts or delay > MAX_RETRY_WAIT
                            or deadline - self.clock() - delay <= FALLBACK_SECONDS):
                        break
                    self.sleep(delay)
                    continue
                self._record(attempts, provider, attempt, 'valid', start)
                return dict(**{result_key: result}, provider=provider, model=MODELS[provider],
                            fallback_used=provider == 'openai', attempts=attempts,
                            requires_review=True, can_auto_send=False)
        raise ScriptGenerationError() from None

    def _record(self, attempts, provider, attempt, outcome, start):
        # Operational metadata only. Never record brief, text, key, headers or provider exceptions.
        item = dict(provider=provider, attempt=attempt, outcome=outcome,
                    elapsed_ms=round((self.clock() - start) * 1000))
        attempts.append(item)
        log = LOG.info if outcome == 'valid' else LOG.warning
        log('reel_script_attempt provider=%s attempt=%s outcome=%s elapsed_ms=%s',
            provider, attempt, outcome, item['elapsed_ms'])
