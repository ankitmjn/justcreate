"""Offline checks for the live evaluation guard and labelled routing drills."""
import copy
import json

import pytest

from scripts import reel_reliability as reliability


def valid(provider='claude'):
    return dict(provider=provider, success=True, http_status=200, elapsed_seconds=1,
                tokens={'estimated_usd': .001},
                assessment=dict(schema_valid=True, issues=[], script={'scenes': ['fixture']}))


def brief_rows():
    return json.loads((reliability.compare.ROOT/'evals/reel_scripts/briefs.json').read_text())['briefs'][:2]


@pytest.mark.parametrize('failure', [
    dict(success=False, http_status=503),
    dict(success=False, http_status=429),
    dict(success=False, error='timeout'),
])
def test_transient_primary_retries_once_then_fallback_preserves_input_and_review(failure):
    row = brief_rows()[0]
    original = copy.deepcopy(row)
    calls, sleeps = [], []
    def invoke(provider, supplied):
        assert supplied == original
        calls.append(provider)
        return dict(failure, provider=provider) if provider=='claude' else valid(provider)
    result = reliability.route_draft(row, invoke, sleeps.append)
    assert calls == ['claude','claude','openai']
    assert sleeps == [2]
    assert result['status']=='draft' and result['selected_provider']=='openai'
    assert result['requires_review'] and not result['approved']
    assert row == original


@pytest.mark.parametrize('failure', [
    dict(success=False, http_status=401),
    dict(success=True, http_status=200, assessment={'schema_valid':False}),
    dict(success=True, http_status=200, assessment={'schema_valid':True,'issues':['Missing disclosure']}),
    dict(success=False, http_status=429, retry_after_seconds=60),
])
def test_permanent_validation_and_long_cooldown_skip_primary_retry(failure):
    calls=[]
    def invoke(provider, row):
        calls.append(provider)
        return failure if provider=='claude' else valid(provider)
    result=reliability.route_draft(brief_rows()[0], invoke, lambda _:pytest.fail('Unexpected sleep'))
    assert calls==['claude','openai']
    assert result['selected_provider']=='openai'


def test_both_providers_failing_never_returns_an_approved_or_placeholder_draft():
    calls=[]
    def invoke(provider,row):
        calls.append(provider)
        return dict(provider=provider,success=False,http_status=503)
    result=reliability.route_draft(brief_rows()[0],invoke,lambda _:None)
    assert calls==['claude','claude','openai']
    assert result['status']=='generation_failed' and result['script'] is None
    assert not result['approved'] and result['requires_review']


def test_primary_success_does_not_call_fallback():
    calls=[]
    def invoke(provider,row):
        calls.append(provider)
        return valid(provider)
    result=reliability.route_draft(brief_rows()[0],invoke)
    assert calls==['claude'] and result['selected_provider']=='claude'


def test_resume_preserves_first_failure_and_does_not_repeat_completed_work(tmp_path,monkeypatch):
    calls=[]
    def invoke(provider,keys,row):
        pair=(provider,row['id'])
        calls.append(pair)
        if provider=='claude' and calls.count(pair)==1:
            return dict(provider=provider,success=False,http_status=503,elapsed_seconds=1)
        return valid(provider)
    monkeypatch.setattr(reliability,'perform',invoke)
    monkeypatch.setattr(reliability.time,'sleep',lambda _:None)
    reliability.run_phase(tmp_path,'serial',brief_rows(),{})
    before=(tmp_path/'attempts.jsonl').read_bytes()
    reliability.run_phase(tmp_path,'serial',brief_rows(),{})
    assert (tmp_path/'attempts.jsonl').read_bytes()==before
    assert len(calls)==8
    metrics=reliability.summarize(tmp_path)['claude']
    assert metrics['first_attempt_valid']==0 and metrics['eventual_valid']==2
    assert metrics['retry_requests']==2 and metrics['usage_missing_attempts']==2
    assert not metrics['short_test_gate_passed']


def test_budget_includes_inflight_reservations(tmp_path,monkeypatch):
    calls=[]
    monkeypatch.setattr(reliability,'reserve',lambda *a: .6)
    def invoke(provider,keys,row):
        calls.append(provider)
        return dict(provider=provider,success=False,http_status=400,elapsed_seconds=1)
    monkeypatch.setattr(reliability,'perform',invoke)
    with pytest.raises(ValueError,match='cost ceiling'):
        reliability.run_phase(tmp_path,'concurrent',brief_rows(),{},ceiling=1)
    assert len(calls)==1
    assert len(reliability.load(tmp_path))==1


def test_circuit_pauses_failed_provider_but_other_providers_continue(tmp_path,monkeypatch):
    rows=json.loads((reliability.compare.ROOT/'evals/reel_scripts/briefs.json').read_text())['briefs'][:4]
    def invoke(provider,keys,row):
        if provider=='claude':
            return dict(provider=provider,success=False,http_status=503,elapsed_seconds=1)
        return valid(provider)
    monkeypatch.setattr(reliability,'perform',invoke)
    monkeypatch.setattr(reliability.time,'sleep',lambda _:None)
    reliability.run_phase(tmp_path,'serial',rows,{})
    saved=reliability.load(tmp_path)
    assert sum(r['provider']=='claude' for r in saved)==3
    assert sum(reliability.accepted(r) for r in saved)==8


def test_fingerprint_tracks_gate_and_request_settings():
    first=reliability.manifest_for(brief_rows())
    assert first['fingerprint']==reliability.manifest_for(brief_rows())['fingerprint']
    assert 'gemini' not in first['providers']
    assert not first['production_routing_changed']
