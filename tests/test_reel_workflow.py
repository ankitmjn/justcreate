import copy
import json
from unittest.mock import Mock

import pytest

from replylane.invoices import InvoiceError
from replylane.reel_content import clean_brief, creative_input, starter
from replylane.reel_workflow import (extraction_output, revision_input, revision_output,
                                     WORKFLOW_SYSTEM)
from replylane.script_ai import HostedScriptAssistant, ProviderFailure, ScriptGenerationError, request_spec
from test_script_ai import KEYS, response
from test_reel_scripts import (brief_data, prepare, review_brief, state, versions, url,
                              save_script, approve)


SOURCE = 'Campaign: Weekend plans. Dining: flat 2000 off. Movies: flat 500 off. Events: minimum 200 off. Keep it natural.'


def extraction():
    return dict(suggestion=dict(title='Weekend plans', product='', audience='', objective='Keep it natural.',
                cta='', avoid='', key_points=['Dining: flat 2000 off.', 'Movies: flat 500 off.',
                'Events: minimum 200 off.'], required_wording=[]), questions=['How will you film this Reel?'])


def concepts():
    return [dict(title='Angle '+word, hook='An opening '+word, story='A personal story '+word,
                 brand_bridge='A subtle transition '+word) for word in ('one', 'two', 'three')]


def raw(script):
    return json.dumps(dict(scenes=[{k:s[k] for k in ('spoken','visual','on_screen')} for s in script['scenes']],
                           caption=script['caption']))


def assistant_for(app, **methods):
    assistant = Mock(**methods)
    app.extensions['reel_scripts'].assistant_factory = lambda: assistant
    return assistant


def test_source_and_creator_context_persist_encrypted_but_source_is_not_sent_to_drafting(sandbox, client):
    did=prepare(sandbox,client,source_text='PRIVATE_SOURCE contact and payment instructions',
                creator_story='I plan our weekends.',filming_setup='Alone at home.',
                creative_angle='The planner friend.',selected_hook='Every group has a planner.')
    brief=state(client,did)['brief']['data']
    assert brief['source_text'].startswith('PRIVATE_SOURCE')
    creative=creative_input(brief,'Example Brand')
    assert 'source_text' not in creative and 'PRIVATE_SOURCE' not in json.dumps(creative)
    assert creative['filming_setup']=='Alone at home.'
    rows=sandbox.extensions['brands'].store.all('SELECT payload FROM reel_briefs')
    assert all(b'PRIVATE_SOURCE' not in row['payload'] for row in rows)
    script=save_script(client,did);approve(client,did)
    exported=client.post(url(did,'/export'),json=versions(client,did)).json['text']
    assert 'PRIVATE_SOURCE' not in exported and 'Alone at home.' not in exported


@pytest.mark.parametrize('field,limit',[('source_text',8000),('creator_story',600),('filming_setup',300),('creative_angle',800),('selected_hook',300)])
def test_new_fields_have_server_bounds(field,limit):
    with pytest.raises(InvoiceError):clean_brief(dict(brief_data(),**{field:'x'*(limit+1)}))


def test_extraction_is_only_a_suggestion_and_cannot_confirm_or_overwrite_a_brief(sandbox,client):
    did=prepare(sandbox,client);save_script(client,did);approve(client,did)
    before=state(client,did)
    assistant=assistant_for(sandbox,extract_brief=Mock(return_value=dict(provider='claude',extraction=extraction())))
    result=client.post(url(did,'/extract-brief'),json={**versions(client,did),'source_text':SOURCE})
    assert result.status_code==200 and result.json['requires_review'] and not result.json['saved']
    assert result.json['suggestion']['product']==''
    assert state(client,did)==before
    assistant.extract_brief.assert_called_once_with(SOURCE)


@pytest.mark.parametrize('change',['wrong_amount','paraphrased_fact','invented_required_line','extra_field'])
def test_extraction_rejects_untraceable_campaign_claims(change):
    data=extraction()
    if change=='wrong_amount':data['suggestion']['key_points'][1]='Movies: flat 5000 off.'
    if change=='paraphrased_fact':data['suggestion']['key_points'][0]='Up to 2000 off dining.'
    if change=='invented_required_line':data['suggestion']['required_wording']=['Best app ever.']
    if change=='extra_field':data['suggestion']['approved']=True
    with pytest.raises((ValueError,InvoiceError)):extraction_output(json.dumps(data),SOURCE)


def test_concepts_do_not_select_an_angle_or_invalidate_existing_approval(sandbox,client):
    did=prepare(sandbox,client);save_script(client,did);approve(client,did)
    before=state(client,did)
    assistant_for(sandbox,concepts=Mock(return_value=dict(provider='openai',concepts=concepts())))
    result=client.post(url(did,'/concepts'),json=versions(client,did))
    assert result.status_code==200 and len(result.json['concepts'])==3
    assert result.json['source']=='openai' and not result.json['saved']
    assert state(client,did)==before


def test_selected_angle_requires_new_brief_review_and_script_approval(sandbox,client):
    did=prepare(sandbox,client);save_script(client,did);approve(client,did)
    review_brief(client,did,creative_angle='Tell my own story.',selected_hook='A creator supplied hook.')
    assert not state(client,did)['script_current']
    assert client.post(url(did,'/export'),json=versions(client,did)).status_code==409
    save_script(client,did)
    assert state(client,did)['script']['approved_at'] is None


def test_revision_preserves_locked_and_out_of_scope_scenes_and_timing():
    brief=brief_data();original=starter(brief);candidate=copy.deepcopy(original)
    for s in candidate['scenes']:s.update(spoken='Changed words',visual='Changed shot',on_screen='Changed')
    candidate['scenes'][0]['on_screen']='Ad'
    candidate['caption']='Changed caption'
    revision=revision_input(dict(script=original,feedback='Change hook only.',scope='hook'))
    revised=revision_output(raw(candidate),brief,revision)
    assert revised['scenes'][0]['spoken']=='Changed words'
    assert revised['scenes'][1:]==original['scenes'][1:]
    assert revised['caption']==original['caption']
    assert [s['seconds'] for s in revised['scenes']]==[s['seconds'] for s in original['scenes']]
    candidate=copy.deepcopy(original);candidate['scenes'][0]['spoken']='AI ignored a lock'
    candidate['scenes'][1]['visual']='A closer shot'
    revision=revision_input(dict(script=original,feedback='Tighten it.',scope='all',locked_scenes=[0]))
    revised=revision_output(raw(candidate),brief,revision)
    assert revised['scenes'][0]==original['scenes'][0] and revised['scenes'][1]['visual']=='A closer shot'


@pytest.mark.parametrize('body',[{'scope':'unknown'},{'scope':True},{'scope':99},{'locked_scenes':[True]},
                                {'locked_scenes':[-1]},{'locked_scenes':'0'},{'scope':'hook','locked_scenes':[0]}])
def test_invalid_revision_scope_and_locks_fail_before_provider_call(body):
    with pytest.raises(InvoiceError):revision_input(dict(script=starter(brief_data()),feedback='Tighten.',**body))


@pytest.mark.parametrize('bad',['amount','mandatory','disclosure','count'])
def test_revision_rejects_changed_numeric_claims_or_required_elements(bad):
    brief=brief_data();script=starter(brief);candidate=copy.deepcopy(script)
    if bad=='amount':candidate['scenes'][1]['spoken']='Now 5000 off.'
    if bad=='mandatory':
        for s in candidate['scenes']:s['spoken']=s['spoken'].replace('Check care instructions before use.','')
    if bad=='disclosure':candidate['scenes'][0]['on_screen']='Hidden'
    if bad=='count':candidate['scenes'].pop()
    with pytest.raises((InvoiceError,ValueError)):
        revision_output(raw(candidate),brief,revision_input(dict(script=script,feedback='Do it.',scope='all')))


def test_scene_timing_is_not_a_source_of_product_numbers():
    brief=brief_data();script=starter(brief);candidate=copy.deepcopy(script)
    candidate['scenes'][1]['spoken']='Now '+str(script['scenes'][0]['seconds'])+' percent off.'
    with pytest.raises(ValueError):
        revision_output(raw(candidate),brief,revision_input(dict(script=script,feedback='Add a discount.',scope='all')))


def test_revision_from_unsaved_editor_is_preview_only_then_requires_save_review_and_approval(sandbox,client):
    did=prepare(sandbox,client);one=save_script(client,did);old_review=approve(client,did)
    before=state(client,did)
    unsaved=copy.deepcopy(one['data']);unsaved['scenes'][0]['spoken']='My opening stays exactly.'
    candidate=copy.deepcopy(unsaved);candidate['scenes'][-1]['spoken']='A friendlier ending.'
    assistant=assistant_for(sandbox,revise=Mock(return_value=dict(provider='claude',script=candidate)))
    result=client.post(url(did,'/revise'),json={**versions(client,did),'script':unsaved,'feedback':'Change ending.',
                                               'scope':'ending','locked_scenes':[0]})
    assert result.status_code==200 and not result.json['saved']
    assert result.json['script']['scenes'][0]['spoken']=='My opening stays exactly.'
    assert state(client,did)==before
    assert assistant.revise.call_args.args[1]['script']==unsaved
    two=save_script(client,did,result.json['script'])
    assert two['version']==2 and two['approved_at'] is None
    assert client.post(url(did,'/approve'),json=dict(approved=True,review_token=old_review['review_token'])).status_code==409
    assert client.post(url(did,'/export'),json=versions(client,did)).status_code==409
    approve(client,did)
    assert client.post(url(did,'/export'),json=versions(client,did)).status_code==200
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


@pytest.mark.parametrize('action',['extract-brief','concepts','revise'])
def test_ai_failure_preserves_entire_workspace(action,sandbox,client):
    did=prepare(sandbox,client);saved=save_script(client,did);approve(client,did);before=state(client,did)
    method={'extract-brief':'extract_brief','concepts':'concepts','revise':'revise'}[action]
    assistant_for(sandbox,**{method:Mock(side_effect=ScriptGenerationError())})
    result=client.post(url(did,'/'+action),json={**versions(client,did),'source_text':SOURCE,
        'script':saved['data'],'feedback':'Shorter please.'})
    assert result.status_code==503 and 'saved work is unchanged' in result.json['error']
    assert state(client,did)==before


@pytest.mark.parametrize('action',['extract-brief','concepts','revise'])
def test_concurrent_brief_change_rejects_late_suggestion(action,sandbox,client):
    did=prepare(sandbox,client);saved=save_script(client,did)
    def change(*args):
        review_brief(client,did,objective='New campaign requirements.')
        return dict(provider='claude',extraction=extraction(),concepts=concepts(),script=saved['data'])
    method={'extract-brief':'extract_brief','concepts':'concepts','revise':'revise'}[action]
    assistant_for(sandbox,**{method:Mock(side_effect=change)})
    result=client.post(url(did,'/'+action),json={**versions(client,did),'source_text':SOURCE,
        'script':saved['data'],'feedback':'Shorter please.'})
    assert result.status_code==409 and state(client,did)['version']==1


@pytest.mark.parametrize('task',['extract','concepts','revise'])
def test_all_workflow_tasks_reuse_bounded_fallback_and_strip_noncreative_context(task):
    calls=[];brief=dict(brief_data(),brand='Example Brand',source_text='DO_NOT_SEND',fee='DO_NOT_SEND')
    script=starter(brief)
    def transport(provider,key,prompt,timeout):
        calls.append(provider);assert 'DO_NOT_SEND' not in prompt
        assert request_spec(provider,prompt)[2].get('system',request_spec(provider,prompt)[2].get('instructions'))==WORKFLOW_SYSTEM
        if provider=='claude':raise ProviderFailure('http_503',retryable=True)
        value=json.dumps(extraction()) if task=='extract' else json.dumps({'concepts':concepts()}) if task=='concepts' else raw(script)
        return response(provider,value)
    assistant=HostedScriptAssistant(keys=KEYS,transport=transport,sleep=lambda _:None)
    result=assistant.extract_brief(SOURCE) if task=='extract' else assistant.concepts(brief) if task=='concepts' else assistant.revise(brief,dict(script=script,feedback='Keep it.',scope='all'))
    assert calls==['claude','claude','openai'] and result['provider']=='openai'
    assert result['requires_review'] and not result['can_auto_send']
