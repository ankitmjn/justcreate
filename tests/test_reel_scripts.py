import copy
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from replylane.invoices import InvoiceError
from replylane.script_ai import ScriptGenerationError
from replylane.reel_content import clean_brief, clean_script, creative_input, model_output, review_checks, starter
from replylane.reel_scripts import ReelScripts
from test_brands import live_client
from test_business import deal, save as save_plan
from test_deal_workspace import confirm


def brief_data(**changes):
    return dict(title='Everyday bottle Reel', product='Example Bottle', audience='Indian commuters',
                objective='Show how the bottle fits in a work bag.', cta='Explore the colours on the brand website.',
                key_points=['Available in three colours.', 'Capacity: 500 ml.'],
                required_wording=['Check care instructions before use.'], language='english', duration=30,
                avoid='PRIVATE_AVOID exaggerated health claims', creator_notes='PRIVATE_STYLE conversational', **changes)


def url(did, suffix=''):
    return '/api/deal-workspace/' + did + '/reel' + suffix


def state(client, did):
    response = client.get(url(did))
    assert response.status_code == 200, response.json
    return response.json


def versions(client, did):
    current = state(client, did)
    return dict(version=current['version'], brief_version=current['brief']['version'] if current['brief'] else 0,
                agreement_version=current['agreement']['version'])


def brief_body(client, did, **changes):
    current = state(client, did)
    return dict(brief={**brief_data(), **changes}, reviewed=True, reel_confirmed=True,
                agreement_version=current['agreement']['version'], deal_version=current['deal']['version'],
                brief_version=current['brief']['version'] if current['brief'] else 0,
                message_id=current['latest_message']['id'] if current['latest_message'] else None)


def review_brief(client, did, **changes):
    response = client.put(url(did, '/brief'), json=brief_body(client, did, **changes))
    assert response.status_code == 200, response.json
    return response.json['brief']


def prepare(app, client, **changes):
    did = deal(app)
    confirm(client, did)
    review_brief(client, did, **changes)
    return did


def draft(client, did):
    response = client.post(url(did, '/generate'), json={**versions(client, did), 'mode': 'starter'})
    assert response.status_code == 200, response.json
    assert response.json['saved'] is False
    return response.json['script']


def save_script(client, did, script=None):
    response = client.post(url(did, '/versions'), json={**versions(client, did), 'script': script or draft(client, did)})
    assert response.status_code == 200, response.json
    return response.json['script']


def approve(client, did):
    response = client.post(url(did, '/preview'), json=versions(client, did))
    assert response.status_code == 200, response.json
    result = client.post(url(did, '/approve'), json=dict(approved=True, review_token=response.json['review_token']))
    assert result.status_code == 200, result.json
    assert result.json['shared'] is False
    return response.json


@pytest.mark.parametrize('language', ['english', 'hinglish'])
def test_end_to_end_review_edit_save_approve_export_without_sending(sandbox, client, language):
    did = prepare(sandbox, client, language=language)
    business_before = sandbox.extensions['business'].read_deal(did)
    generated = draft(client, did)
    assert state(client, did)['version'] == 0
    assert ('Aaj' if language == 'hinglish' else "Let's") in generated['scenes'][0]['spoken']
    generated['scenes'][0]['visual'] = 'Creator holds the blue bottle next to a work bag.'
    saved = save_script(client, did, generated)
    assert saved['version'] == 1 and saved['approved_at'] is None
    assert client.post(url(did, '/export'), json=versions(client, did)).status_code == 409
    preview = approve(client, did)
    exported = client.post(url(did, '/export'), json=versions(client, did))
    assert exported.status_code == 200
    assert 'no-store' in exported.headers['Cache-Control']
    assert exported.json['shared'] is False
    assert 'Version 1' in exported.json['text'] and 'Creator holds the blue bottle' in exported.json['text']
    assert 'PRIVATE_' not in exported.json['text'] and '12000' not in exported.json['text']
    assert set(preview['document']) == {'title', 'brand', 'version', 'language', 'duration', 'scenes', 'caption'}
    assert sandbox.extensions['business'].read_deal(did) == business_before
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


def test_confirmed_agreement_and_review_are_required(sandbox, client):
    did = deal(sandbox)
    assert client.put(url(did, '/brief'), json=brief_body(client, did)).status_code == 409
    confirm(client, did)
    assert client.post(url(did, '/generate'), json={**versions(client, did), 'mode': 'starter'}).status_code == 409
    for field in ('reviewed', 'reel_confirmed'):
        for value in (False, 'true', 1, None):
            assert client.put(url(did, '/brief'), json={**brief_body(client, did), field: value}).status_code == 400
    assert state(client, did)['brief'] is None


@pytest.mark.parametrize('stage', ['paid', 'declined', 'archived', 'not_campaign', 'dismissed'])
def test_closed_deal_preserves_history_but_blocks_edits_and_exports(sandbox, client, stage):
    did = prepare(sandbox, client)
    script = save_script(client, did)
    approval = approve(client, did)
    store = sandbox.extensions['brands'].store
    store.execute('UPDATE deals SET dismissed_at=1 WHERE id=?' if stage == 'dismissed' else 'UPDATE deals SET stage=? WHERE id=?',
                  (did,) if stage == 'dismissed' else (stage, did))
    current = state(client, did)
    assert current['blocker'] and not current['script_current']
    assert client.get(url(did, '/versions/1')).json['script'] == script | {'approved_at': current['script']['approved_at']}
    for suffix, body in [('/generate', dict(mode='starter')), ('/versions', dict(script=script['data'])),
                         ('/preview', {}), ('/export', {})]:
        assert client.post(url(did, suffix), json={**versions(client, did), **body}).status_code == 409
    assert client.post(url(did, '/approve'), json=dict(approved=True, review_token=approval['review_token'])).status_code == 409


@pytest.mark.parametrize('change', ['message', 'deal', 'agreement', 'brief'])
def test_brief_review_detects_concurrent_changes(sandbox, client, change):
    did = prepare(sandbox, client)
    payload = brief_body(client, did, cta='A new call to action')
    store = sandbox.extensions['brands'].store
    if change == 'message':
        row = state(client, did)['deal']
        store.ingest(row['channel'], row['account'], row['thread'], row['contact'], '', '', uuid.uuid4().hex,
                     'New instructions to review', time.time())
    elif change == 'deal':
        store.execute('UPDATE deals SET version=version+1 WHERE id=?', (did,))
    elif change == 'agreement':
        confirm(client, did, deliverables='One Reel and one Story')
    else:
        review_brief(client, did, objective='A changed objective')
    before = state(client, did)
    assert client.put(url(did, '/brief'), json=payload).status_code == 409
    assert state(client, did) == before


def test_versions_are_immutable_encrypted_and_survive_restart(sandbox, client):
    did = prepare(sandbox, client)
    one = save_script(client, did)
    script = copy.deepcopy(one['data'])
    script['caption'] = 'PRIVATE_SCRIPT_CAPTION'
    two = save_script(client, did, script)
    assert two['version'] == 2 and two['approved_at'] is None
    assert client.get(url(did, '/versions/1')).json['script'] == one
    assert save_script(client, did, script) == two
    restored = save_script(client, did, one['data'])
    assert restored['version'] == 3
    assert client.get(url(did, '/versions/2')).json['script'] == two
    rows = sandbox.extensions['brands'].store.all('SELECT payload FROM reel_briefs UNION ALL SELECT payload FROM reel_script_versions')
    assert all(b'PRIVATE_' not in row['payload'] for row in rows)
    service = ReelScripts(sandbox.extensions['deal_workspace'])
    assert [v['version'] for v in service.read(did)['history']] == [3, 2, 1]
    assert service.read(did)['script'] == restored


def test_two_saves_cannot_overwrite_each_other(sandbox, client):
    did = prepare(sandbox, client)
    payload = {**versions(client, did), 'script': draft(client, did)}
    service = sandbox.extensions['reel_scripts']
    def attempt():
        try:
            return service.save(did, payload)['version']
        except InvoiceError as exc:
            return exc.status
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: attempt(), range(2))) == [1, 409]
    assert len(state(client, did)['history']) == 1


@pytest.mark.parametrize('change', ['script', 'brief', 'agreement', 'unconfirmed'])
def test_old_review_and_approval_cannot_export_changed_work(sandbox, client, change):
    did = prepare(sandbox, client)
    saved = save_script(client, did)
    old = approve(client, did)
    if change == 'script':
        script = saved['data']; script['caption'] += '\nUpdated wording'
        save_script(client, did, script)
    elif change == 'brief':
        review_brief(client, did, cta='New CTA')
    elif change == 'agreement':
        confirm(client, did, brand='New brand')
    else:
        sandbox.extensions['brands'].store.execute('UPDATE deals SET deliverables=? WHERE id=?', ('Two Reels', did))
    assert client.post(url(did, '/approve'), json=dict(approved=True, review_token=old['review_token'])).status_code == 409
    assert client.post(url(did, '/export'), json=versions(client, did)).status_code == 409
    assert client.get(url(did, '/versions/1')).json['brand'] == 'Example Brand'


def test_reconfirm_brief_and_save_after_new_agreement(sandbox, client):
    did = prepare(sandbox, client)
    one = save_script(client, did)
    approve(client, did)
    review_brief(client, did)
    assert client.post(url(did, '/export'), json=versions(client, did)).status_code == 200
    confirm(client, did, usage_rights='Organic use for 30 days.')
    review_brief(client, did)
    current = state(client, did)
    assert current['brief_current'] and not current['script_current']
    assert current['brief']['version'] == 2
    new = save_script(client, did, one['data'])
    assert new['version'] == 2 and new['brief_version'] == 2 and new['approved_at'] is None
    approve(client, did)
    assert client.post(url(did, '/export'), json=versions(client, did)).status_code == 200


def test_approval_requires_exact_review_explicit_boolean_and_current_token(sandbox, client, monkeypatch):
    did = prepare(sandbox, client)
    save_script(client, did)
    reviewed = client.post(url(did, '/preview'), json=versions(client, did)).json
    for value in (False, 'true', 1, None):
        assert client.post(url(did, '/approve'), json=dict(approved=value, review_token=reviewed['review_token'])).status_code == 400
    for token in (None, '', reviewed['review_token'] + 'x'):
        assert client.post(url(did, '/approve'), json=dict(approved=True, review_token=token)).status_code == 409
    other = prepare(sandbox, client)
    assert client.post(url(other, '/approve'), json=dict(approved=True, review_token=reviewed['review_token'])).status_code == 409
    import itsdangerous.timed
    now = time.time()
    with monkeypatch.context() as m:
        m.setattr(itsdangerous.timed.time, 'time', lambda: now + 700)
        assert client.post(url(did, '/approve'), json=dict(approved=True, review_token=reviewed['review_token'])).status_code == 409
    assert state(client, did)['script']['approved_at'] is None


@pytest.mark.parametrize('change,expected', [('duration', 'durations'), ('required', 'wording'), ('disclosure', 'disclosure'), ('silent', 'spoken')])
def test_incomplete_drafts_can_be_saved_but_not_approved(sandbox, client, change, expected):
    did = prepare(sandbox, client)
    script = draft(client, did)
    if change == 'duration':
        script['scenes'][0]['seconds'] += 1
    elif change == 'required':
        for scene in script['scenes']:
            scene['spoken'] = scene['spoken'].replace('Check care instructions before use.', '')
    elif change == 'disclosure':
        script['scenes'][0]['on_screen'] = 'Product overview'
    else:
        for scene in script['scenes']:
            scene['spoken'] = ''
        script['caption'] += '\nCheck care instructions before use.'
    save_script(client, did, script)
    response = client.post(url(did, '/preview'), json=versions(client, did))
    assert response.status_code == 409 and expected in response.json['error']


def test_ai_gets_only_reviewed_creative_fields_and_never_saves(sandbox, client):
    did = prepare(sandbox, client)
    save_plan(sandbox, client, did, notes='PRIVATE_FINANCIAL_NOTES')
    assistant = Mock()
    assistant.reel_script.return_value = {'script': draft(client, did), 'provider': 'claude'}
    sandbox.extensions['reel_scripts'].assistant_factory = lambda: assistant
    result = client.post(url(did, '/generate'), json={**versions(client, did), 'mode': 'ai', 'notes': 'UNREVIEWED'})
    assert result.status_code == 200 and result.json['source'] == 'claude'
    supplied = assistant.reel_script.call_args.args[0]
    assert supplied == creative_input(brief_data(), 'Example Brand')
    assert not any(word in json.dumps(supplied) for word in ('PRIVATE_FINANCIAL', 'UNREVIEWED', '12000', 'payment_terms'))
    assert state(client, did)['history'] == []


@pytest.mark.parametrize('failure', ['unavailable', 'invalid', 'missing'])
def test_ai_failure_leaves_work_unchanged_and_starter_available(sandbox, client, failure):
    did = prepare(sandbox, client)
    save_script(client, did)
    before = state(client, did)
    assistant = Mock()
    if failure == 'unavailable':
        assistant.reel_script.side_effect = ScriptGenerationError()
    else:
        assistant.reel_script.return_value = {'script': {}} if failure == 'invalid' else {}
    sandbox.extensions['reel_scripts'].assistant_factory = lambda: assistant
    result = client.post(url(did, '/generate'), json={**versions(client, did), 'mode': 'ai'})
    assert result.status_code == 503 and 'internals' not in result.json['error']
    assert state(client, did) == before
    assert draft(client, did)


@pytest.mark.parametrize('change', ['brief', 'agreement', 'script'])
def test_late_ai_result_is_rejected(sandbox, client, change):
    did = prepare(sandbox, client)
    initial = draft(client, did)
    def generate(_):
        if change == 'brief':
            review_brief(client, did, objective='Changed while model ran')
        elif change == 'agreement':
            confirm(client, did, usage_rights='Revised usage')
        else:
            save_script(client, did, initial)
        return {'script': initial, 'provider': 'openai'}
    sandbox.extensions['reel_scripts'].assistant_factory = lambda: Mock(reel_script=generate)
    result = client.post(url(did, '/generate'), json={**versions(client, did), 'mode': 'ai'})
    assert result.status_code == 409
    assert state(client, did)['version'] == (1 if change == 'script' else 0)


@pytest.mark.parametrize('field,value', [('language', 'hindi'), ('duration', True), ('duration', 90), ('key_points', []),
                                      ('key_points', ['x'] * 5), ('required_wording', ['x'] * 4), ('title', ''), ('product', 'x' * 121)])
def test_invalid_brief_is_not_saved(sandbox, client, field, value):
    did = prepare(sandbox, client)
    before = state(client, did)
    assert client.put(url(did, '/brief'), json=brief_body(client, did, **{field: value})).status_code == 400
    assert state(client, did) == before


@pytest.mark.parametrize('script', [None, {}, {'scenes': []}, {'scenes': [{}]},
    {'scenes': [{'seconds': True, 'spoken': 'Words'}]}, {'scenes': [{'seconds': 5}]},
    {'scenes': [{'seconds': 60, 'spoken': 'Words'}] * 3},
    {'scenes': [{'seconds': 1, 'spoken': 'Words'}] * 9},
    {'scenes': [{'seconds': 1, 'spoken': 'x' * 801}]}])
def test_invalid_script_is_not_saved(sandbox, client, script):
    did = prepare(sandbox, client)
    response = client.post(url(did, '/versions'), json={**versions(client, did), 'script': script})
    assert response.status_code == 400
    assert not state(client, did)['history']


@pytest.mark.parametrize('field,value', [('version', True), ('version', None), ('version', '0'), ('brief_version', 0), ('agreement_version', 0)])
def test_stale_or_invalid_version_cannot_generate(sandbox, client, field, value):
    did = prepare(sandbox, client)
    response = client.post(url(did, '/generate'), json={**versions(client, did), 'mode': 'starter', field: value})
    assert response.status_code == 409


def test_auth_csrf_and_private_history(live):
    did = deal(live)
    anon = live.test_client()
    assert anon.get(url(did)).status_code == 401
    assert anon.get(url(did, '/versions/1')).status_code == 401
    client = live_client(live)
    confirm(client, did)
    review_brief(client, did)
    client.environ_base.pop('HTTP_X_CSRF_TOKEN')
    for suffix in ('/generate', '/versions', '/preview', '/approve', '/export'):
        assert client.post(url(did, suffix), json={}).status_code == 403
    assert client.put(url(did, '/brief'), json={}).status_code == 403


def test_bad_json_unknown_deal_and_cross_deal_version(client, sandbox):
    did = prepare(sandbox, client)
    save_script(client, did)
    other = prepare(sandbox, client)
    assert client.get(url(other, '/versions/1')).status_code == 404
    assert client.get(url('absent')).status_code == 404
    assert client.get(url('absent', '/versions/1')).status_code == 404
    for body in ([], None, 'text'):
        assert client.post(url(did, '/versions'), json=body).status_code == 400


@pytest.mark.parametrize('language', ['english', 'hinglish'])
@pytest.mark.parametrize('duration', [15, 30, 45, 60])
def test_starter_accepts_maximum_reviewed_wording(language, duration):
    brief = {**brief_data(), 'language': language, 'duration': duration, 'key_points': ['x' * 240] * 4,
             'required_wording': ['y' * 160] * 3, 'product': 'p' * 120, 'cta': 'c' * 180}
    script = starter(clean_brief(brief))
    assert len(script['scenes']) <= 8
    assert review_checks(script, brief)['issues'] == []


def model_json():
    return json.dumps({'scenes': [dict(spoken='A spoken line', visual='A shot', on_screen='Ad')] * 3, 'caption': 'Ad'})


def test_model_output_assigns_exact_timing():
    script = model_output(model_json(), {**brief_data(), 'duration': 45})
    assert sum(scene['seconds'] for scene in script['scenes']) == 45
    assert clean_script(script) == script


@pytest.mark.parametrize('raw', ['not json', '[]', '{}', '{"scenes":[],"caption":"Ad"}',
                              '{"scenes":[1,2,3],"caption":"Ad"}', model_json().replace('"spoken"', '"seconds"'),
                              model_json().replace('"caption": "Ad"', '"caption": "Ad", "private": "leak"')])
def test_invalid_model_output_never_becomes_a_script(raw):
    with pytest.raises(InvoiceError):
        model_output(raw, brief_data())
