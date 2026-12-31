"""Production scripting route: bounded calls, safe failures and unapproved drafts."""
import copy
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
import logging

import pytest

from replylane import script_ai as ai
from replylane.reel_content import starter
from test_reel_scripts import brief_data, prepare, versions, url, state, save_script, approve


KEYS = {'claude': 'CLAUDE_SECRET_CANARY', 'openai': 'OPENAI_SECRET_CANARY'}


def payload():
    return dict(brief_data(), brand='Example Brand')


def raw_script(brief=None):
    script = starter(brief or brief_data())
    for scene in script['scenes']:
        scene.pop('seconds')
    return json.dumps(script)


def response(provider, raw=None):
    raw = raw_script() if raw is None else raw
    if provider == 'claude':
        return dict(stop_reason='end_turn', content=[{'type':'thinking','thinking':'PRIVATE_THOUGHT'}, {'type':'text','text':raw}])
    return dict(status='completed', output=[{'type':'reasoning','summary':['PRIVATE_THOUGHT']},
        {'type':'message','content':[{'type':'output_text','text':raw}]}])


@pytest.mark.parametrize('code', ['http_503','http_429','timeout','network_error'])
def test_primary_retries_once_then_fallback_with_same_reviewed_input(code):
    calls, waits = [], []
    supplied = dict(payload(), private_notes='DO_NOT_SEND', fee='DO_NOT_SEND')
    original = copy.deepcopy(supplied)
    def transport(provider, key, prompt, timeout):
        calls.append((provider,prompt,timeout))
        assert 'DO_NOT_SEND' not in prompt
        if provider == 'claude':
            raise ai.ProviderFailure(code,retryable=True)
        return response(provider)
    result = ai.HostedScriptAssistant(keys=KEYS,transport=transport,sleep=waits.append).reel_script(supplied)
    assert [x[0] for x in calls] == ['claude','claude','openai']
    assert len({x[1] for x in calls}) == 1
    assert waits == [1]
    assert result['provider']=='openai' and result['fallback_used']
    assert result['requires_review'] and not result['can_auto_send']
    assert len(result['attempts'])==3 and supplied==original


def test_primary_success_does_not_contact_fallback():
    calls=[]
    def transport(provider,*args):
        calls.append(provider);return response(provider)
    result=ai.HostedScriptAssistant(keys=KEYS,transport=transport).reel_script(payload())
    assert calls==['claude'] and not result['fallback_used']
    assert 'PRIVATE_THOUGHT' not in json.dumps(result)


@pytest.mark.parametrize('kind',['auth','long_cooldown','malformed','missing_wording','truncated','empty'])
def test_permanent_or_invalid_primary_output_falls_back_without_retry(kind):
    calls=[]
    def transport(provider,*args):
        calls.append(provider)
        if provider=='openai':return response(provider)
        if kind=='auth':raise ai.ProviderFailure('http_401')
        if kind=='long_cooldown':raise ai.ProviderFailure('http_429',retryable=True,retry_after=30)
        if kind=='malformed':return response(provider,'{}')
        if kind=='missing_wording':return response(provider,raw_script().replace('Check care instructions before use.','Omitted'))
        if kind=='truncated':return dict(response(provider),stop_reason='max_tokens')
        return dict(response(provider),content=[])
    result=ai.HostedScriptAssistant(keys=KEYS,transport=transport,sleep=lambda _:pytest.fail('No retry')).reel_script(payload())
    assert calls==['claude','openai'] and result['provider']=='openai'


@pytest.mark.parametrize('bad_response',[
    {'stop_reason':'refusal','content':[]},
])
def test_explicit_refusal_is_not_routed_to_another_provider(bad_response):
    calls=[]
    def transport(provider,*args):calls.append(provider);return bad_response
    with pytest.raises(ai.ScriptGenerationError,match='Review the brief'):
        ai.HostedScriptAssistant(keys=KEYS,transport=transport).reel_script(payload())
    assert calls==['claude']


def test_missing_primary_configuration_uses_fallback_and_needs_no_other_keys():
    calls=[]
    def transport(provider,*args):calls.append(provider);return response(provider)
    result=ai.HostedScriptAssistant(keys={'openai':KEYS['openai']},transport=transport).reel_script(payload())
    assert calls==['openai'] and result['fallback_used']
    with pytest.raises(ai.ScriptGenerationError):
        ai.HostedScriptAssistant(keys={},transport=lambda *a:pytest.fail('No configured key')).reel_script(payload())


def test_failed_fallback_is_never_retried_and_exposes_no_provider_body():
    calls=[]
    def transport(provider,*args):
        calls.append(provider);raise ai.ProviderFailure('http_503',retryable=True)
    with pytest.raises(ai.ScriptGenerationError,match='saved work is unchanged'):
        ai.HostedScriptAssistant(keys=KEYS,transport=transport,sleep=lambda _:None).reel_script(payload())
    assert calls==['claude','claude','openai']


def test_deadline_reserves_fallback_and_rejects_late_responses():
    now=[0.0];calls=[]
    def transport(provider,key,prompt,timeout):
        calls.append((provider,timeout));now[0]+=timeout
        if provider=='claude':raise ai.ProviderFailure('timeout',retryable=True)
        now[0]+=.1  # A response after its per attempt deadline is not accepted.
        return response(provider)
    with pytest.raises(ai.ScriptGenerationError):
        ai.HostedScriptAssistant(keys=KEYS,transport=transport,clock=lambda:now[0],sleep=lambda t:now.__setitem__(0,now[0]+t)).reel_script(payload())
    assert calls==[('claude',12),('claude',12),('openai',18)]
    assert now[0]<ai.TOTAL_SECONDS


def test_exhausted_overall_deadline_stops_all_remaining_calls():
    now=[0];calls=[]
    def transport(provider,*args):calls.append(provider);now[0]=46;return response(provider)
    with pytest.raises(ai.ScriptGenerationError):
        ai.HostedScriptAssistant(keys=KEYS,transport=transport,clock=lambda:now[0]).reel_script(payload())
    assert calls==['claude']


def test_echoed_secret_is_rejected_and_never_logged(caplog):
    caplog.set_level(logging.INFO,logger='replylane.script_ai')
    def transport(provider,*args):
        return response(provider,raw_script().replace('A shot','unused').replace('Example Bottle',KEYS['claude'])) if provider=='claude' else response(provider)
    result=ai.HostedScriptAssistant(keys=KEYS,transport=transport).reel_script(payload())
    assert result['provider']=='openai'
    assert all(secret not in caplog.text+json.dumps(result) for secret in KEYS.values())
    assert 'sensitive_output' in caplog.text and 'PRIVATE_AVOID' not in caplog.text


def test_retry_after_dates_and_invalid_values():
    assert ai.retry_delay('2')==2
    assert ai.retry_delay('0')==0
    assert ai.retry_delay('NaN')>ai.MAX_RETRY_WAIT
    assert ai.retry_delay('unexpected')>ai.MAX_RETRY_WAIT
    assert ai.retry_delay(format_datetime(datetime.now(timezone.utc)+timedelta(seconds=60)))>50


class Socket:
    def fileno(self):return 1
    def settimeout(self,value):assert value>0


class Connection:
    def __init__(self,reply):self.sock=Socket();self.reply=reply;self.closed=False;self.sent=[]
    def connect(self):pass
    def request(self,*args):self.sent.append(args)
    def getresponse(self):return self.reply
    def close(self):self.closed=True


class Response:
    def __init__(self,status=200,raw=b'{}',retry=None):self.status=status;self.raw=raw;self.retry=retry;self.closed=False;self.reads=0
    def getheader(self,name):return self.retry
    def read1(self,n):self.reads+=1;chunk=self.raw[:n];self.raw=self.raw[n:];return chunk
    def close(self):self.closed=True


@pytest.mark.parametrize('status,retryable',[(301,False),(400,False),(401,False),(408,True),(429,True),(500,True),(529,True)])
def test_http_error_body_is_not_read_or_exposed_and_redirects_are_not_followed(monkeypatch,status,retryable):
    reply=Response(status,raw=b'PRIVATE_ERROR_BODY',retry='20');conn=Connection(reply);hosts=[]
    monkeypatch.setattr(ai.http.client,'HTTPSConnection',lambda host,**kw:hosts.append(host) or conn)
    with pytest.raises(ai.ProviderFailure) as caught:ai.request_provider('claude',KEYS['claude'],'REVIEWED',12)
    assert caught.value.retryable==retryable and caught.value.retry_after==20
    assert hosts==['api.anthropic.com'] and reply.reads==0 and conn.closed and reply.closed
    assert 'PRIVATE_ERROR_BODY' not in str(caught.value)


def test_http_response_size_limit_and_connection_cleanup(monkeypatch):
    reply=Response(raw=b'x'*(ai.MAX_RESPONSE_BYTES+1));conn=Connection(reply)
    monkeypatch.setattr(ai.http.client,'HTTPSConnection',lambda *a,**kw:conn)
    with pytest.raises(ai.ProviderFailure,match='response_too_large'):
        ai.request_provider('openai',KEYS['openai'],'brief',18)
    assert conn.closed and reply.closed


def test_http_transport_uses_expected_api_settings_and_does_not_store_openai_response(monkeypatch):
    reply=Response(raw=json.dumps(response('openai')).encode());conn=Connection(reply)
    monkeypatch.setattr(ai.http.client,'HTTPSConnection',lambda *a,**kw:conn)
    result=ai.request_provider('openai',KEYS['openai'],'brief',18)
    method,path,body,headers=conn.sent[0]
    assert (method,path)==('POST','/v1/responses')
    assert json.loads(body)['store'] is False
    assert json.loads(body)['model']=='gpt-6.1-terra' and result['status']=='completed'
    assert headers['Authorization']=='Bearer '+KEYS['openai']
    assert conn.closed and reply.closed


@pytest.mark.parametrize('fallback',[False,True])
def test_production_route_requires_save_preview_and_approval_before_export(sandbox,client,fallback):
    did=prepare(sandbox,client);calls=[]
    def transport(provider,*args):
        calls.append(provider)
        if fallback and provider=='claude':raise ai.ProviderFailure('http_503',retryable=True)
        return response(provider)
    sandbox.extensions['reel_scripts'].assistant_factory=lambda:ai.HostedScriptAssistant(keys=KEYS,transport=transport,sleep=lambda _:None)
    result=client.post(url(did,'/generate'),json=dict(versions(client,did),mode='ai'))
    assert result.status_code==200 and result.json['requires_review'] and not result.json['saved']
    assert result.json['source']==('openai' if fallback else 'claude')
    assert result.json['fallback_used']==fallback and state(client,did)['history']==[]
    assert client.post(url(did,'/export'),json=versions(client,did)).status_code==409
    saved=save_script(client,did,result.json['script']);assert saved['approved_at'] is None
    assert client.post(url(did,'/export'),json=versions(client,did)).status_code==409
    approve(client,did)
    assert client.post(url(did,'/export'),json=versions(client,did)).status_code==200
    assert not sandbox.extensions['brands'].store.all('SELECT * FROM outbox')


def test_total_failure_preserves_saved_approved_version_and_does_not_leak_details(sandbox,client):
    did=prepare(sandbox,client);save_script(client,did);approve(client,did);before=state(client,did)
    def transport(*args):raise ai.ProviderFailure('http_503',retryable=True)
    sandbox.extensions['reel_scripts'].assistant_factory=lambda:ai.HostedScriptAssistant(keys=KEYS,transport=transport,sleep=lambda _:None)
    result=client.post(url(did,'/generate'),json=dict(versions(client,did),mode='ai'))
    assert result.status_code==503 and 'Try again or use an editable starter' in result.json['error']
    assert state(client,did)==before
    assert all(x not in json.dumps(result.json) for x in KEYS.values())
