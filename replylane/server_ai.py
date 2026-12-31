"""CPU Qwen backend for the isolated, resource limited VPS AI container."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import time

from .local_ai import LocalAIConfig, LocalAIError, LocalAIDeferred, LocalBrandAssistant, MIB
from .private_service import request_service
from .qwen_worker import SYSTEM, DRAFT_SYSTEM, INTRO_SYSTEM, SCRIPT_SYSTEM, EXTRACTION_EXAMPLES


MODEL = 'qwen2.5:1.5b'


class ServerBrandAssistant(LocalBrandAssistant):
    def __init__(self):
        self._delegate = None
        data = Path(os.environ.get('DATA_DIR', '/app/data')).resolve()
        self.config = LocalAIConfig(Path(sys.executable), Path('/unused'), data / 'local-ai',
                                   data / (os.environ.get('APP_MODE', 'live') + '.sqlite3'),
                                   timeout_seconds=180, min_disk_bytes=256 * MIB)
        self.origin = os.environ.get('LOCAL_AI_URL', 'http://ai:11434')

    def _guard(self, starting=False):
        self.config.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if shutil.disk_usage(self.config.state_dir).free < self.config.min_disk_bytes:
            raise LocalAIDeferred('low_disk', 'AI is paused to preserve disk space for automations.')
        try:
            with closing(sqlite3.connect(self.config.live_database.as_uri() + '?mode=ro', uri=True, timeout=.5)) as db:
                row = db.execute("SELECT value FROM settings WHERE key='worker_heartbeat'").fetchone()
                stamp = json.loads(row[0]) if row else None
                if type(stamp) not in (float, int) or not 0 <= time.time() - stamp <= 20:
                    raise ValueError()
        except (OSError, sqlite3.Error, ValueError, TypeError):
            raise LocalAIDeferred('automation_health', 'AI is paused because the automation heartbeat is not healthy.') from None
        try:
            memory = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
            available = int(memory['MemAvailable'].split()[0]) * 1024
        except (OSError, KeyError, ValueError, IndexError):
            raise LocalAIDeferred('memory_unknown', 'AI memory headroom could not be checked.') from None
        # Docker separately caps AI at 2 GiB, leaving room for the app and OS.
        if available < 512 * MIB:
            raise LocalAIDeferred('memory_pressure', 'AI is paused to preserve memory for automations.')

    def check_ready(self):
        self._guard(starting=True)
        try:
            models = request_service(self.origin, '/api/tags').get('models', [])
            if not any(isinstance(item, dict) and item.get('name') == MODEL for item in models):
                raise ValueError()
        except Exception:
            raise LocalAIDeferred('runtime_missing', 'The server AI model is not ready.') from None

    def _chat(self, system, message, limit, examples, deadline, json_output=False, max_prompt_tokens=1900):
        self._guard()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LocalAIDeferred('timeout', 'AI took too long. This enquiry still needs review.')
        messages = [{'role': 'system', 'content': system}]
        for incoming, reply in examples:
            messages.extend([{'role': 'user', 'content': incoming},
                             {'role': 'assistant', 'content': json.dumps(reply) if isinstance(reply, dict) else reply}])
        messages.append({'role': 'user', 'content': message})
        payload = {'model': MODEL, 'messages': messages, 'stream': False, 'keep_alive': 0,
                   'options': {'temperature': 0, 'num_ctx': 2304, 'num_predict': limit,
                               'num_thread': 1, 'num_gpu': 0, 'seed': 0}}
        if json_output:
            payload['format'] = 'json'
        try:
            response = request_service(self.origin, '/api/chat', payload, timeout=remaining, limit=24000)
            text = response.get('message', {}).get('content')
            count = response.get('prompt_eval_count')
            if type(count) is not int or count >= max_prompt_tokens:
                raise LocalAIError('input_too_long', 'This message is too long for the local AI context.')
            if (response.get('done') is not True or response.get('done_reason') != 'stop'
                    or not isinstance(text, str)):
                raise LocalAIError('needs_manual_review', 'The AI draft was incomplete. Review this enquiry manually.')
            if time.monotonic() > deadline:
                raise LocalAIDeferred('timeout', 'AI took too long. This enquiry still needs review.')
            self._guard()
            return text, response.get('eval_count', 0)
        except LocalAIError:
            raise
        except Exception:
            raise LocalAIError('inference_failed', 'The server AI could not complete this enquiry.') from None

    def _generate(self, request, validate):
        with self._lock():
            self.check_ready()
            start = time.monotonic()
            deadline = start + self.config.timeout_seconds
            if request.get('task') == 'media_kit_intro':
                text, tokens = self._chat(INTRO_SYSTEM, request['message'], 100, [], deadline, True)
            elif request.get('task') == 'reel_script':
                text, tokens = self._chat(SCRIPT_SYSTEM, request['message'], 1000, [], deadline, True, max_prompt_tokens=1200)
            else:
                text, tokens = self._chat(SYSTEM, request['message'], 300, EXTRACTION_EXAMPLES, deadline, True)
                try:
                    facts = json.loads(text)
                    if not isinstance(facts, dict) or set(facts) != {
                            'is_campaign_request', 'reason_quote', 'brand', 'budget', 'deliverables', 'deadline'}:
                        raise ValueError()
                    facts['draft_reply'] = None
                    if facts['is_campaign_request'] is True:
                        draft, draft_tokens = self._chat(DRAFT_SYSTEM, request['message'], 180, [], deadline)
                        facts['draft_reply'] = draft.strip()
                        tokens += draft_tokens
                    text = json.dumps(facts)
                except (ValueError, TypeError):
                    raise LocalAIError('needs_manual_review', 'AI could not produce a verifiable draft.') from None
            result = validate(text)
            result['model'] = 'Qwen2.5-1.5B-Instruct-Q4_K_M'
            result['metrics'] = {'elapsed_seconds': round(time.monotonic() - start, 2),
                                 'generated_tokens': tokens, 'backend': 'ollama_cpu'}
            return result
