import importlib.util
import json
from pathlib import Path
import sqlite3
import time
from unittest.mock import patch

import pytest

from replylane import local_ai, private_service, server_ai
from replylane.invoice_extract import read_pdf, read_screenshot
from replylane.invoices import InvoiceError
from test_local_ai import SOURCE, ANALYSIS


@pytest.fixture
def assistant(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCAL_AI_BACKEND', 'ollama')
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('APP_MODE', 'live')
    with sqlite3.connect(tmp_path / 'live.sqlite3') as db:
        db.execute('CREATE TABLE settings(key TEXT, value TEXT)')
        db.execute('INSERT INTO settings VALUES (?, ?)', ('worker_heartbeat', json.dumps(time.time())))
    original = Path.read_text
    def read(path, *args, **kwargs):
        if str(path) == '/proc/meminfo':
            return 'MemAvailable: 2097152 kB\n'
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', read)
    return local_ai.LocalBrandAssistant()


def responses(monkeypatch, *, finish='stop', prompt_tokens=1100):
    calls = []
    def request(origin, path, payload=None, **kwargs):
        calls.append((path, payload))
        if path == '/api/tags':
            return {'models': [{'name': server_ai.MODEL}]}
        if payload.get('format') == 'json':
            facts = {k: v for k, v in ANALYSIS.items() if k != 'draft_reply'}
            text = json.dumps(facts)
        else:
            text = 'Could you share the campaign brief?'
        return {'message': {'content': text}, 'done': True, 'done_reason': finish,
                'prompt_eval_count': prompt_tokens, 'eval_count': 20}
    monkeypatch.setattr(server_ai, 'request_service', request)
    return calls


def test_server_backend_preserves_source_validation_and_never_sends(assistant, monkeypatch):
    calls = responses(monkeypatch)
    result = assistant.analyze(SOURCE)
    assert result['budget'] == 'INR 25,000'
    assert result['can_auto_send'] is False and result['requires_review'] is True
    assert result['metrics']['backend'] == 'ollama_cpu'
    for path, payload in calls:
        if path == '/api/chat':
            assert payload['model'] == 'qwen2.5:1.5b'
            assert payload['keep_alive'] == 0
            assert payload['options']['num_thread'] == 1
            assert payload['options']['num_ctx'] == 2304
    assert len([call for call in calls if call[0] == '/api/chat']) == 2


@pytest.mark.parametrize('valid,prompt_tokens', [(True, 600), (False, 600), (True, 1300)])
def test_server_reel_uses_bounded_json_generation(assistant, monkeypatch, valid, prompt_tokens):
    from test_reel_scripts import brief_data, model_json
    calls = []
    def request(origin, path, payload=None, **kwargs):
        if path == '/api/tags':
            return {'models': [{'name': server_ai.MODEL}]}
        calls.append(payload)
        return {'message': {'content': model_json() if valid else '{"scenes":[]}'}, 'done': True,
                'done_reason': 'stop', 'prompt_eval_count': prompt_tokens, 'eval_count': 150}
    monkeypatch.setattr(server_ai, 'request_service', request)
    creative = {**brief_data(), 'brand': 'Example', 'payment': 'PRIVATE_PAYMENT'}
    if valid and prompt_tokens < 1200:
        result = assistant.reel_script(creative)
        assert result['can_auto_send'] is False and result['requires_review'] is True
        assert result['metrics']['backend'] == 'ollama_cpu'
    else:
        with pytest.raises(local_ai.LocalAIError) as error:
            assistant.reel_script(creative)
        assert error.value.code == ('input_too_long' if prompt_tokens >= 1200 else 'invalid_script')
    assert len(calls) == 1
    assert calls[0]['format'] == 'json' and calls[0]['options']['num_predict'] == 1000
    assert calls[0]['options']['num_ctx'] == 2304
    assert calls[0]['messages'][0]['content'] == server_ai.SCRIPT_SYSTEM
    assert 'PRIVATE_PAYMENT' not in calls[0]['messages'][1]['content']


@pytest.mark.parametrize('finish,count,code', [('length', 1000, 'needs_manual_review'), ('stop', 2304, 'input_too_long')])
def test_incomplete_or_truncated_context_cannot_produce_a_draft(assistant, monkeypatch, finish, count, code):
    responses(monkeypatch, finish=finish, prompt_tokens=count)
    with pytest.raises(local_ai.LocalAIError) as error:
        assistant.analyze(SOURCE)
    assert error.value.code == code


def test_server_global_lock_prevents_parallel_model_requests(assistant, monkeypatch):
    responses(monkeypatch)
    with assistant._delegate._lock():
        with pytest.raises(local_ai.LocalAIDeferred) as error:
            assistant.analyze(SOURCE)
    assert error.value.code == 'busy'


def test_stale_automation_prevents_model_call(assistant, monkeypatch):
    calls = responses(monkeypatch)
    with sqlite3.connect(assistant._delegate.config.live_database) as db:
        db.execute('UPDATE settings SET value=?', (json.dumps(time.time() - 60),))
    with pytest.raises(local_ai.LocalAIDeferred) as error:
        assistant.analyze(SOURCE)
    assert error.value.code == 'automation_health' and not calls


def test_server_low_memory_defers_and_releases_lock(assistant, monkeypatch):
    monkeypatch.setattr(Path, 'read_text', lambda *args, **kwargs: 'MemAvailable: 100000 kB\n')
    calls = responses(monkeypatch)
    with pytest.raises(local_ai.LocalAIDeferred) as error:
        assistant.analyze(SOURCE)
    assert error.value.code == 'memory_pressure' and not calls
    with assistant._delegate._lock():
        pass


def test_server_error_does_not_disclose_private_source(assistant, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError(SOURCE)
    monkeypatch.setattr(server_ai, 'request_service', fail)
    with pytest.raises(local_ai.LocalAIError) as error:
        assistant.analyze(SOURCE)
    assert SOURCE not in str(error.value)


@pytest.mark.parametrize('origin', ['https://ai:11434', 'http://example.com', 'http://ai.evil.test',
                                   'http://user:password@ai', 'http://ai/path', 'http://ai?secret=x'])
def test_private_documents_and_prompts_cannot_be_routed_to_a_public_host(origin):
    with patch.object(private_service.http.client, 'HTTPConnection', side_effect=AssertionError('No connection')):
        with pytest.raises(ValueError):
            private_service.request_service(origin, '/api/chat', {})


@pytest.mark.parametrize('status,size', [(302, 1), (500, 1), (200, 100001)])
def test_service_redirects_errors_and_large_responses_are_rejected(status, size):
    class Response:
        def read(self, maximum):
            return b'x' * min(size, maximum)
    response = Response()
    response.status = status
    with patch.object(private_service.http.client, 'HTTPConnection') as connect:
        connect.return_value.getresponse.return_value = response
        with pytest.raises(ValueError):
            private_service.request_service('http://ocr:8050', '/pdf', b'%PDF-')
        connect.return_value.close.assert_called_once()


def test_server_ocr_routes_bounded_input_and_retains_uncertainty(monkeypatch):
    monkeypatch.setenv('INVOICE_OCR_URL', 'http://ocr:8050')
    with patch.object(private_service, 'request_service', return_value={'text': 'Bill to: Aster', 'uncertain': True}) as service:
        assert read_pdf(b'%PDF-1.7') == ('Bill to: Aster', True)
        assert service.call_args.args[1] == '/pdf'
        with pytest.raises(InvoiceError):
            read_screenshot(b'x' * (6 * 1024**2 + 1))
        assert service.call_count == 1


@pytest.mark.parametrize('result,message', [({'error': 'encrypted'}, 'password protected'),
                                           ({'error': 'pages'}, 'more than 10 pages'),
                                           ({'text': 'x' * 12001, 'uncertain': False}, 'could not finish'),
                                           ({'text': 'valid', 'uncertain': 'false'}, 'could not finish')])
def test_server_ocr_rejects_unsafe_or_unusable_output(monkeypatch, result, message):
    monkeypatch.setenv('INVOICE_OCR_URL', 'http://ocr:8050')
    with patch.object(private_service, 'request_service', return_value=result):
        with pytest.raises(InvoiceError, match=message):
            read_pdf(b'%PDF-1.7')


def ocr_module():
    path = Path(__file__).resolve().parents[1] / 'deploy/vps/ocr_worker.py'
    spec = importlib.util.spec_from_file_location('vps_ocr', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_linux_pdf_reader_rejects_encryption_and_page_limit_before_extraction(tmp_path, monkeypatch):
    reader = ocr_module()
    for info, code in [('Pages: 11\nEncrypted: no', 'pages'), ('Pages: 1\nEncrypted: yes', 'encrypted')]:
        calls = []
        def run(command):
            calls.append(command)
            return info
        monkeypatch.setattr(reader, 'run', run)
        with pytest.raises(reader.DocumentError, match=code):
            reader.extract(b'%PDF-1.7', 'pdf', tmp_path)
        assert len(calls) == 1 and calls[0][0] == 'pdfinfo'


def test_linux_reader_uses_text_then_ocr_for_blank_pages(tmp_path, monkeypatch):
    reader = ocr_module()
    calls = []
    def run(command, timeout=12):
        calls.append(command)
        if command[0] == 'pdfinfo':
            return 'Pages: 2\nEncrypted: no'
        if command[0] == 'pdftotext':
            return 'Bill to: Aster' if command[2] == '1' else ''
        if command[0] == 'pdftoppm':
            (tmp_path / 'page.png').write_bytes(b'image')
            return ''
        return 'page_num\tblock_num\tpar_num\tline_num\tconf\ttext\n1\t1\t1\t1\t70\tAmount:\n1\t1\t1\t1\t90\t5000\n'
    monkeypatch.setattr(reader, 'run', run)
    text, uncertain = reader.extract(b'%PDF-1.7', 'pdf', tmp_path)
    assert text == 'Bill to: Aster\n\nAmount: 5000' and uncertain
    assert not (tmp_path / 'page.png').exists()
    assert len([x for x in calls if x[0] == 'pdftoppm']) == 1


def test_vps_recovery_requires_repeated_failures_and_cooldown():
    path = Path(__file__).resolve().parents[1] / 'deploy/vps/maintain.py'
    spec = importlib.util.spec_from_file_location('vps_maintain', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    state = {}
    assert not module.should_restart(state, 'starting', 10000)
    assert not module.should_restart(state, 'unhealthy', 10060)
    assert not module.should_restart(state, 'unhealthy', 10120)
    assert module.should_restart(state, 'unhealthy', 10180)
    state['last_restart'] = 10180
    assert not module.should_restart(state, 'unhealthy', 10240)
    assert not module.should_restart(state, 'healthy', 10300)
    assert state['unhealthy_checks'] == 0
