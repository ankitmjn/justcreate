import copy
import json
from unittest.mock import Mock

import pytest

from replylane.invoices import InvoiceError
from replylane.reel_content import clean_script, continuous, review_checks, starter
from replylane.reel_workflow import continuous_output, revision_input, revision_output
from replylane.script_ai import HostedScriptAssistant, ProviderFailure, ScriptGenerationError, request_spec
from test_script_ai import KEYS, response
from test_reel_scripts import brief_data, prepare, save_script, approve, versions, state, url, review_brief
from test_reel_workflow import assistant_for


def script():
    return continuous(starter(brief_data()), keep_shots=False)


def raw(value, reply=None):
    result = {k: value[k] for k in ('text', 'caption', 'disclosure')}
    if reply is not None:
        result['reply'] = reply
    return json.dumps(result)


@pytest.mark.parametrize('language', ['english', 'hinglish'])
def test_continuous_starter_and_full_approval_flow_without_shots(sandbox, client, language):
    did = prepare(sandbox, client, language=language)
    result = client.post(url(did, '/generate'), json={**versions(client, did), 'mode': 'starter', 'format': 'continuous'})
    assert result.status_code == 200
    generated = result.json['script']
    assert generated['text'] and not generated['shots'] and 'scenes' not in generated
    assert result.json['saved'] is False and state(client, did)['version'] == 0
    saved = save_script(client, did, generated)
    assert saved['approved_at'] is None
    assert client.post(url(did, '/export'), json=versions(client, did)).status_code == 409
    preview = client.post(url(did, '/preview'), json=versions(client, did)).json
    assert 'conversation' not in preview['document']
    assert client.post(url(did, '/approve'), json={'review_token': preview['review_token'], 'approved': False}).status_code == 400
    approve(client, did)
    exported = client.post(url(did, '/export'), json=versions(client, did)).json
    assert generated['text'] in exported['text'] and 'Scene 1' not in exported['text']
    assert 'Optional shot directions' not in exported['text'] and not exported['shared']
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


def test_legacy_version_remains_immutable_after_continuous_save(sandbox, client):
    did = prepare(sandbox, client)
    old = save_script(client, did)
    original_review = approve(client, did)
    converted = continuous(old['data'])
    assert len(converted['shots']) == len(old['data']['scenes'])
    saved = save_script(client, did, converted)
    assert saved['version'] == 2 and saved['approved_at'] is None
    history = client.get(url(did, '/versions/1')).json['script']
    assert history['data'] == old['data'] and history['approved_at']
    assert client.post(url(did, '/approve'), json={'review_token': original_review['review_token'], 'approved': True}).status_code == 409


@pytest.mark.parametrize('field', ['text', 'caption', 'disclosure', 'shots'])
def test_each_public_edit_requires_new_approval(sandbox, client, field):
    did = prepare(sandbox, client)
    current = script()
    save_script(client, did, current)
    old_review = approve(client, did)
    if field == 'shots':
        current[field] = [dict(direction='Film the bottle on my desk.', on_screen='Example Bottle')]
    else:
        current[field] += ' Edited.'
    changed = save_script(client, did, current)
    assert changed['version'] == 2 and changed['approved_at'] is None
    assert client.post(url(did, '/export'), json=versions(client, did)).status_code == 409
    assert client.post(url(did, '/approve'), json={'review_token': old_review['review_token'], 'approved': True}).status_code == 409
    approve(client, did)
    assert client.post(url(did, '/export'), json=versions(client, did)).status_code == 200


def test_revision_history_is_encrypted_persistent_and_never_shared(sandbox, client):
    did = prepare(sandbox, client)
    current = script()
    current['conversation'] = [dict(feedback='PRIVATE_REVISION_FEEDBACK', reply='PRIVATE_REVISION_SUMMARY')]
    current['shots'] = [dict(direction='Show the bottle.', on_screen='Colour options')]
    save_script(client, did, current)
    assert state(client, did)['script']['data']['conversation'] == current['conversation']
    preview = approve(client, did)
    assert 'PRIVATE_REVISION' not in json.dumps(preview['document'])
    exported = client.post(url(did, '/export'), json=versions(client, did)).json['text']
    assert 'PRIVATE_REVISION' not in exported and 'Show the bottle.' in exported
    assert 'Optional shot directions' in exported
    rows = sandbox.extensions['brands'].store.all('SELECT payload FROM reel_script_versions')
    assert all(b'PRIVATE_REVISION' not in row['payload'] for row in rows)


@pytest.mark.parametrize('change', ['text', 'caption', 'disclosure', 'shots', 'conversation', 'entry'])
def test_continuous_bounds(change):
    current = script()
    if change in ('text', 'caption', 'disclosure'):
        current[change] = 'x' * (dict(text=6000, caption=1200, disclosure=80)[change]+1)
    elif change == 'shots': current[change] = [dict(direction='', on_screen='')] * 9
    elif change == 'conversation': current[change] = [dict(feedback='a', reply='b')] * 21
    else: current['shots'] = [dict(direction='Missing on screen field')]
    with pytest.raises(InvoiceError): clean_script(current)


@pytest.mark.parametrize('change', ['missing_words', 'missing_disclosure', 'missing_mandatory'])
def test_continuous_review_blocks_incomplete_script(change):
    current = script()
    if change == 'missing_words': current['text'] = ''
    elif change == 'missing_disclosure': current['disclosure'] = ''
    else: current['text'] = current['text'].replace(brief_data()['required_wording'][0], '')
    assert review_checks(current, brief_data())['issues']


def test_revision_preserves_shots_kept_words_and_bounded_conversation():
    current = script()
    current['shots'] = [dict(direction='Keep this filming note.', on_screen='Ad')]
    current['conversation'] = [dict(feedback='Earlier request '+str(n), reply='Applied.') for n in range(20)]
    keep = current['text'].split('\n')[0]
    revision = revision_input(dict(script=current, feedback='Add a friendly ending.', keep_lines=[keep]))
    candidate = copy.deepcopy(current);candidate['text'] += '\nSee you soon!'
    result = revision_output(raw(candidate, 'Added a friendly signoff.'), brief_data(), revision)
    assert result['shots'] == current['shots'] and keep in result['text']
    assert len(result['conversation']) == 20 and result['conversation'][0] == current['conversation'][1]
    assert result['conversation'][-1]['feedback'] == revision['feedback']
    assert current['text'] != result['text']


@pytest.mark.parametrize('invalid', ['protected', 'numbers', 'mandatory', 'disclosure', 'extra', 'summary'])
def test_invalid_continuous_ai_revision_rejected(invalid):
    current = script();keep=current['text'].split('\n')[0]
    revision = revision_input(dict(script=current, feedback='Change this.', keep_lines=[keep]))
    data = json.loads(raw(current, 'Updated the ending.'))
    if invalid == 'protected':data['text']=data['text'].replace(keep, 'New opening.')
    if invalid == 'numbers':data['text']+=' Get 9000 off.'
    if invalid == 'mandatory':data['text']=data['text'].replace(brief_data()['required_wording'][0], '')
    if invalid == 'disclosure':data['disclosure']=''
    if invalid == 'extra':data['shots']=[]
    if invalid == 'summary':data['reply']='x'*401
    with pytest.raises((ValueError, InvoiceError)):
        revision_output(json.dumps(data), brief_data(), revision)


def test_keep_passage_must_exist_in_editor():
    with pytest.raises(InvoiceError):
        revision_input(dict(script=script(), feedback='Change it.', keep_lines=['Invented protected line']))


def test_continuous_generation_and_revision_use_bounded_fallback_and_correct_prompt():
    calls=[]
    def transport(provider, key, prompt, timeout):
        calls.append((provider, json.loads(prompt)))
        if provider == 'claude': raise ProviderFailure('timeout', retryable=True)
        return response(provider, raw(script()))
    assistant=HostedScriptAssistant(keys=KEYS, transport=transport, sleep=lambda _:None)
    result=assistant.continuous_script(dict(brief_data(), brand='Example Brand'))
    assert result['provider']=='openai' and len(calls)==3
    assert all(c[1]['task']=='draft_text' for c in calls)
    seen=[]
    current=script();current['conversation']=[dict(feedback='Earlier creative request',reply='Kept the opening.')]
    current['shots']=[dict(direction='PRIVATE_SHOT_NOTE',on_screen='Ad')]
    def revise_transport(provider,key,prompt,timeout):
        seen.append(json.loads(prompt))
        return response(provider,raw(current,'Kept your opening and ending.'))
    result=HostedScriptAssistant(keys=KEYS,transport=revise_transport).revise(dict(brief_data(),brand='Brand'),dict(script=current,feedback='Keep it natural.'))
    assert seen[0]['task']=='revise_text' and seen[0]['conversation']==current['conversation']
    assert 'PRIVATE_SHOT_NOTE' not in json.dumps(seen[0])
    assert len(result['script']['conversation'])==2
    assert 'ONE continuous spoken script' in request_spec('claude',json.dumps(seen[0]))[2]['system']


def test_continuous_revision_preview_does_not_save_and_service_preserves_private_state(sandbox,client):
    did=prepare(sandbox,client);current=script()
    current['shots']=[dict(direction='My original shot.',on_screen='Ad')]
    save_script(client,did,current);approve(client,did);before=state(client,did)
    candidate=copy.deepcopy(current);candidate['text']+=' See you soon.'
    candidate['shots']=[]
    candidate['conversation']=[dict(feedback='MODEL_CANNOT_REPLACE_FEEDBACK',reply='Added a signoff.')]
    assistant_for(sandbox,revise=Mock(return_value=dict(provider='claude',script=candidate)))
    response=client.post(url(did,'/revise'),json={**versions(client,did),'script':current,'feedback':'Make the ending friendly.'})
    assert response.status_code==200 and response.json['saved'] is False
    result=response.json['script']
    assert result['shots']==current['shots']
    assert result['conversation'][-1]['feedback']=='Make the ending friendly.'
    assert state(client,did)==before
    saved=save_script(client,did,result)
    assert saved['approved_at'] is None and saved['version']==2


def test_continuous_generation_service_dispatch_and_stale_revision(sandbox,client):
    did=prepare(sandbox,client)
    assistant=assistant_for(sandbox,continuous_script=Mock(return_value=dict(provider='claude',script=script())))
    result=client.post(url(did,'/generate'),json={**versions(client,did),'mode':'ai','format':'continuous'})
    assert result.status_code==200
    assistant.continuous_script.assert_called_once()
    assistant.reel_script.assert_not_called()
    save_script(client,did,script())
    before=state(client,did)
    def race(*args):
        review_brief(client,did,objective='Changed reviewed objective.')
        updated=script();updated['conversation']=[dict(feedback='x',reply='Updated.')]
        return dict(provider='claude',script=updated)
    assistant.revise=Mock(side_effect=race)
    result=client.post(url(did,'/revise'),json={**versions(client,did),'script':script(),'feedback':'Make it shorter.'})
    assert result.status_code==409
    assert state(client,did)['script']==before['script']
