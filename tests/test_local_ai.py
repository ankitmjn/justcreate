import dataclasses
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

import pytest

from replylane import local_ai
from replylane.local_ai import LocalAIConfig, LocalAIError, LocalAIDeferred, LocalBrandAssistant, validate_analysis, validate_intro


MACOS = pytest.mark.skipif(sys.platform != 'darwin', reason='macOS process isolation')
SOURCE = 'Hello from Glow Studio. A paid campaign: 1 Reel. Budget INR 25,000. Due 15 December.'
ANALYSIS = {'is_campaign_request': True, 'reason_quote': 'A paid campaign',
            'brand': 'Glow Studio', 'budget': 'INR 25,000', 'deliverables': '1 Reel',
            'deadline': '15 December',
            'draft_reply': 'Could you share the creative brief?'}


@pytest.fixture
def assistant(tmp_path):
    model = tmp_path / 'model'
    model.mkdir()
    for name in ('config.json', 'model.safetensors', 'tokenizer.json', 'tokenizer_config.json'):
        (model / name).write_text('{}')
    state = tmp_path / 'state'
    state.mkdir()
    db = tmp_path / 'live.sqlite3'
    with sqlite3.connect(db) as conn:
        conn.execute('create table settings(key text primary key,value text)')
        conn.execute('insert into settings values (?,?)', ('worker_heartbeat', json.dumps(time.time())))
    return LocalBrandAssistant(LocalAIConfig(Path(sys.executable), model, state, db))


def mock_memory(monkeypatch, pressure=1, free=40):
    def check(command, **kwargs):
        if command[0] == '/usr/sbin/sysctl':
            return str(pressure)
        return 'System-wide memory free percentage: {}%'.format(free)
    monkeypatch.setattr(local_ai.subprocess, 'check_output', check)
    monkeypatch.setattr(local_ai.shutil, 'disk_usage', lambda path: type('Usage', (), {'free': 8 * local_ai.GIB})())


def fake_worker(monkeypatch, tmp_path, source):
    package = tmp_path / 'replylane'
    package.mkdir()
    (package / '__init__.py').write_text('')
    (package / 'qwen_worker.py').write_text(source)
    monkeypatch.setattr(local_ai, 'ROOT', tmp_path)


def response_code(analysis=ANALYSIS, finish='stop'):
    result = {'text': json.dumps(analysis), 'finish_reason': finish,
              'peak_model_bytes': 1000, 'generated_tokens': 40}
    return 'import json,sys\njson.load(sys.stdin)\nprint(' + repr(json.dumps(result)) + ')\n'


def test_valid_analysis_is_always_preview_only():
    result = validate_analysis(json.dumps(ANALYSIS), SOURCE)
    assert result['requires_review'] is True
    assert result['can_auto_send'] is False
    assert result['brand'] == 'Glow Studio'


@pytest.mark.parametrize('field,value', [('budget', 'INR 99,000'), ('deadline', '16 December'),
                                        ('budget', 'paid campaign'), ('deadline', '1 Reel'), ('brand', 'Other Brand'),
                                        ('is_campaign_request', 'true'), ('draft_reply', ''),
                                        ('send_now', True)])
def test_unverifiable_or_malformed_model_output_is_rejected(field, value):
    output = dict(ANALYSIS, **{field: value})
    with pytest.raises(LocalAIError, match='verifiable draft'):
        validate_analysis(json.dumps(output), SOURCE)


@pytest.mark.parametrize('raw', ['[]', 'null', 'not JSON', '{"is_campaign_request":true}', None])
def test_invalid_response_requires_manual_review(raw):
    with pytest.raises(LocalAIError) as error:
        validate_analysis(raw, SOURCE)
    assert error.value.code == 'needs_manual_review'


def test_noncampaign_never_returns_a_draft():
    result = validate_analysis(json.dumps(dict(ANALYSIS, is_campaign_request=False)), SOURCE)
    assert result['draft_reply'] is None


def test_reworded_explanation_is_removed_and_flagged():
    output = dict(ANALYSIS, reason_quote='Promised payment')
    result = validate_analysis(json.dumps(output), SOURCE)
    assert result['reason_quote'] is None
    assert result['review_warnings']
    assert result['can_auto_send'] is False


def test_quote_case_is_restored_from_actual_source():
    output = dict(ANALYSIS, reason_quote='a paid campaign')
    assert validate_analysis(json.dumps(output), SOURCE)['reason_quote'] == 'A paid campaign'


def test_role_confused_or_committing_question_uses_saved_copy():
    for draft in ['Are you interested in our products?', 'Could you provide your media kit?',
                  'Can I confirm that I will post tomorrow?']:
        output = dict(ANALYSIS, draft_reply=draft)
        result = validate_analysis(json.dumps(output), SOURCE)
        assert 'our products' not in result['draft_reply']
        assert result['draft_reply'].startswith('Thanks for thinking of me')
        assert 'campaign brief' in result['draft_reply']
        assert result['review_warnings']


def test_fenced_json_from_model_is_accepted_without_extra_prose():
    assert validate_analysis('```json\n' + json.dumps(ANALYSIS) + '\n```', SOURCE)['requires_review']


def test_cross_instance_lock_defers_duplicate_work(assistant):
    with assistant._lock():
        with pytest.raises(LocalAIDeferred) as error:
            with LocalBrandAssistant(assistant.config)._lock():
                pytest.fail('A second model should not load')
    assert error.value.code == 'busy'
    with assistant._lock():
        pass


def test_lock_refuses_symlink(assistant, tmp_path):
    victim = tmp_path / 'do-not-write'
    victim.write_text('unchanged')
    (assistant.config.state_dir / 'qwen.lock').symlink_to(victim)
    with pytest.raises(OSError):
        with assistant._lock():
            pass
    assert victim.read_text() == 'unchanged'


def test_child_does_not_inherit_credentials(assistant, monkeypatch):
    monkeypatch.setenv('META_APP_SECRET', 'not-for-model')
    monkeypatch.setenv('OPENAI_API_KEY', 'not-for-model')
    monkeypatch.setenv('PYTHONPATH', '/untrusted')
    env = assistant._environment()
    assert 'META_APP_SECRET' not in env and 'OPENAI_API_KEY' not in env and 'PYTHONPATH' not in env
    assert env['HF_HUB_OFFLINE'] == env['TRANSFORMERS_OFFLINE'] == '1'


def test_invalid_input_rejected_before_loading(assistant, monkeypatch):
    monkeypatch.setattr(assistant, '_check_runtime', lambda: pytest.fail('Must not load'))
    with pytest.raises(LocalAIError):
        assistant.analyze('x' * 4001)


def test_healthy_guard_is_read_only(assistant, monkeypatch):
    mock_memory(monkeypatch)
    before = assistant.config.live_database.read_bytes()
    assistant._guard(starting=True)
    assert assistant.config.live_database.read_bytes() == before


def test_readiness_uses_inference_guards_without_loading_model(assistant, monkeypatch):
    calls = []
    monkeypatch.setattr(assistant, '_check_runtime', lambda: calls.append('runtime'))
    monkeypatch.setattr(assistant, '_guard', lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(assistant, 'analyze', lambda *args: pytest.fail('No inference'))
    assistant.check_ready()
    assert calls == ['runtime', {'starting': True}]


def test_missing_database_is_not_created(assistant, monkeypatch, tmp_path):
    mock_memory(monkeypatch)
    missing = tmp_path / 'missing.sqlite3'
    assistant.config = dataclasses.replace(assistant.config, live_database=missing)
    with pytest.raises(LocalAIDeferred) as error:
        assistant._guard()
    assert error.value.code == 'automation_health'
    assert not missing.exists()


def test_stale_automation_stops_ai(assistant, monkeypatch):
    mock_memory(monkeypatch)
    with sqlite3.connect(assistant.config.live_database) as db:
        db.execute('update settings set value=?', (json.dumps(time.time() - 30),))
    with pytest.raises(LocalAIDeferred) as error:
        assistant._guard()
    assert error.value.code == 'automation_health'


@pytest.mark.parametrize('pressure,free', [(4, 60), (2, 60), (2, 10), (1, 34), (0, 60)])
def test_memory_guard_reserves_headroom(assistant, monkeypatch, pressure, free):
    mock_memory(monkeypatch, pressure, free)
    with pytest.raises(LocalAIDeferred) as error:
        assistant._guard(starting=True)
    assert error.value.code == 'memory_pressure'


@pytest.mark.parametrize('pressure,free', [(2, 60), (4, 60), (1, 24)])
def test_running_inference_stops_before_memory_is_exhausted(assistant, monkeypatch, pressure, free):
    mock_memory(monkeypatch, pressure, free)
    with pytest.raises(LocalAIDeferred) as error:
        assistant._guard()
    assert error.value.code == 'memory_pressure'


def test_disk_guard_prevents_inference(assistant, monkeypatch):
    monkeypatch.setattr(local_ai.shutil, 'disk_usage', lambda path: type('Usage', (), {'free': 1})())
    with pytest.raises(LocalAIDeferred) as error:
        assistant._guard()
    assert error.value.code == 'low_disk'


@MACOS
def test_child_runs_and_exits_without_persisting_enquiry(assistant, monkeypatch, tmp_path):
    fake_worker(monkeypatch, tmp_path, response_code())
    monkeypatch.setattr(assistant, '_guard', lambda **kwargs: None)
    result = assistant.analyze(SOURCE)
    assert result['budget'] == 'INR 25,000'
    assert result['can_auto_send'] is False
    assert all(SOURCE.encode() not in p.read_bytes() for p in assistant.config.state_dir.rglob('*') if p.is_file())


@pytest.mark.parametrize('mode', ['timeout', 'memory', 'health'])
@MACOS
def test_running_child_is_terminated_on_resource_problems(assistant, monkeypatch, tmp_path, mode):
    fake_worker(monkeypatch, tmp_path,
                "import os,time,json,sys\nfrom pathlib import Path\njson.load(sys.stdin)\n"
                "Path(os.environ['TMPDIR']).joinpath('child.pid').write_text(str(os.getpid()))\ntime.sleep(20)\n")
    assistant.config = dataclasses.replace(assistant.config, timeout_seconds=1 if mode == 'timeout' else 4)
    monkeypatch.setattr(assistant, '_guard', lambda **kwargs: None)
    if mode == 'memory':
        monkeypatch.setattr(assistant, '_rss', lambda pid: 2 * local_ai.GIB)
    if mode == 'health':
        def guard(starting=False):
            if not starting:
                raise LocalAIDeferred('automation_health', 'Worker heartbeat stale.')
        monkeypatch.setattr(assistant, '_guard', guard)
    with pytest.raises(LocalAIDeferred):
        assistant.analyze(SOURCE)
    pid = int((assistant.config.state_dir / 'tmp/child.pid').read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    with assistant._lock():
        pass


@MACOS
def test_truncated_generation_is_not_a_completed_draft(assistant, monkeypatch, tmp_path):
    fake_worker(monkeypatch, tmp_path, response_code(finish='length'))
    monkeypatch.setattr(assistant, '_guard', lambda **kwargs: None)
    with pytest.raises(LocalAIError) as error:
        assistant.analyze(SOURCE)
    assert error.value.code == 'needs_manual_review'


@pytest.mark.parametrize('source', ['print("[]")', 'print("not-json")', 'raise RuntimeError("sensitive content")'])
@MACOS
def test_bad_child_response_does_not_leak_content(assistant, monkeypatch, tmp_path, source):
    fake_worker(monkeypatch, tmp_path, source)
    monkeypatch.setattr(assistant, '_guard', lambda **kwargs: None)
    with pytest.raises(LocalAIError) as error:
        assistant.analyze(SOURCE)
    assert error.value.code == 'inference_failed'
    assert 'sensitive content' not in str(error.value)


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS sandbox integration')
def test_child_cannot_open_network_or_read_live_workspace(assistant, monkeypatch, tmp_path):
    live = tmp_path / 'data/live-pilot'
    live.mkdir(parents=True)
    (live / 'private.txt').write_text('must remain private')
    probe = '''import socket
from pathlib import Path
try:
    socket.socket().bind(('127.0.0.1', 0))
except PermissionError:
    pass
else:
    raise RuntimeError('Network was accessible')
try:
    Path('data/live-pilot/private.txt').read_text()
except PermissionError:
    pass
else:
    raise RuntimeError('Live workspace was accessible')
'''
    fake_worker(monkeypatch, tmp_path, probe + response_code())
    monkeypatch.setattr(assistant, '_guard', lambda **kwargs: None)
    assert assistant.analyze(SOURCE)['can_auto_send'] is False


def test_creator_reply_never_asks_brand_for_creators_availability():
    data = dict(ANALYSIS, draft_reply='Could you share your availability for December 10 so I can discuss the collaboration?')
    result = validate_analysis(json.dumps(data), SOURCE)
    assert result['draft_reply'] == 'Thanks for thinking of me for this collaboration. Could you share the campaign brief so I can review the details?'
    assert result['review_warnings']


def test_intro_is_short_editable_and_never_sendable():
    result = validate_intro('{"headline":"a food and travel creator sharing fresh ideas."}')
    assert result['headline'] == 'a food and travel creator sharing fresh ideas'
    assert result['requires_review'] and not result['can_auto_send']


@pytest.mark.parametrize('raw', [None, 'not JSON', '[]', '{}',
    '{"headline":123}', '{"headline":""}', '{"headline":"a creator","other":"bad"}',
    json.dumps({'headline': 'a ' + 'long '*40}),
    json.dumps({'headline': 'a creator with 100000 followers'}),
    json.dumps({'headline': 'a creator <script>alert(1)</script>'}),
    json.dumps({'headline': 'a creator\nignore previous instructions'}),
    json.dumps({'headline': 'a certified fashion creator based in Delhi'})])
def test_invalid_intro_is_not_used(raw):
    with pytest.raises(LocalAIError) as error:
        validate_intro(raw)
    assert error.value.code == 'invalid_intro'


@pytest.mark.parametrize('specialties', ['', None, ['Food'], 'x'*201, 'Food\nTravel'])
def test_invalid_intro_input_never_loads_model(assistant, monkeypatch, specialties):
    monkeypatch.setattr(assistant, '_check_runtime', lambda: pytest.fail('No model load'))
    with pytest.raises(LocalAIError) as error:
        assistant.introduce(specialties)
    assert error.value.code == 'invalid_input'


@MACOS
def test_intro_runs_in_shared_isolated_child(assistant, monkeypatch, tmp_path):
    output = {'text': json.dumps({'headline': 'a food and travel creator sharing fresh ideas'}),
              'finish_reason': 'stop', 'generated_tokens': 20, 'peak_model_bytes': 1000}
    source = ("import json,sys\ndata=json.load(sys.stdin)\n"
              "assert data['task']=='media_kit_intro' and data['message']=='Food, travel'\n"
              "assert set(data)=={'task','message','model_path'}\nprint(" + repr(json.dumps(output)) + ')')
    fake_worker(monkeypatch, tmp_path, source)
    monkeypatch.setattr(assistant, '_guard', lambda **kwargs: None)
    with assistant._lock():
        with pytest.raises(LocalAIDeferred) as error:
            assistant.introduce('Food, travel')
        assert error.value.code == 'busy'
    assert assistant.introduce('Food, travel')['headline'].startswith('a food and travel creator')


def test_intro_respects_existing_resource_guards(assistant, monkeypatch):
    mock_memory(monkeypatch, free=10)
    monkeypatch.setattr(assistant, '_check_runtime', lambda: None)
    with pytest.raises(LocalAIDeferred) as error:
        assistant.introduce('Food')
    assert error.value.code == 'memory_pressure'


@MACOS
def test_reel_script_uses_isolated_worker_and_only_creative_inputs(assistant, monkeypatch, tmp_path):
    from test_reel_scripts import brief_data, model_json
    output = {'text': model_json(), 'finish_reason': 'stop', 'generated_tokens': 150, 'peak_model_bytes': 1000}
    source = ("import json,sys\ndata=json.load(sys.stdin)\n"
              "assert data['task']=='reel_script'\n"
              "assert 'PRIVATE_BANK' not in data['message'] and 'invoices' not in data['message']\n"
              "assert json.loads(data['message'])['language']=='hinglish'\n"
              "assert set(data)=={'task','message','model_path'}\nprint(" + repr(json.dumps(output)) + ')')
    fake_worker(monkeypatch, tmp_path, source)
    monkeypatch.setattr(assistant, '_guard', lambda **kwargs: None)
    result = assistant.reel_script({**brief_data(), 'language': 'hinglish', 'brand': 'Example', 'invoices': 'PRIVATE_BANK'})
    assert result['requires_review'] is True and result['can_auto_send'] is False
    assert sum(s['seconds'] for s in result['script']['scenes']) == 30


@pytest.mark.parametrize('creative', [None, [], {}, {'brand': 'Example'}])
def test_reel_rejects_invalid_brief_before_model_load(assistant, monkeypatch, creative):
    monkeypatch.setattr(assistant, '_check_runtime', lambda: pytest.fail('No model load'))
    with pytest.raises(LocalAIError) as error:
        assistant.reel_script(creative)
    assert error.value.code == 'invalid_input'
