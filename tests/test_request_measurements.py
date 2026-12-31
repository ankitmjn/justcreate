import json
import time
from unittest.mock import Mock

import pytest
import requests

from test_meta import response
from replylane import rate_limits
from replylane.meta import MetaError


def test_request_measurements_exclude_credentials_paths_and_people(live):
    meta,store=live.extensions['meta'],live.extensions['store']
    meta.http.request=Mock(return_value=response({'is_user_follow_business':False},headers={
        'X-App-Usage':'{"call_count":12,"total_time":40}',
        'X-Business-Use-Case-Usage':'{"private-account":[{"call_count":1,"total_time":1}]}' }))
    assert meta.follows('private-person','private-token') is False
    row=store.one('SELECT * FROM meta_requests')
    assert row['endpoint']=='follow lookup' and row['method']=='GET' and row['sending']==0
    assert row['duration_ms']>=0 and row['status_code']==200
    assert json.loads(row['usage'])['app']['total_time']==40
    assert not any(secret in json.dumps(row) for secret in ('private-person','private-token','private-account','is_user_follow_business'))
    assert meta.http.request.call_count==1


def test_rejected_request_measurements_keep_status_and_usage(live):
    meta,store=live.extensions['meta'],live.extensions['store']
    meta.http.request=Mock(return_value=response({'error':{'code':4,'message':'private-error'}},403,{'X-App-Usage':'{"total_time":110}'}))
    with pytest.raises(MetaError):meta.request('GET','private-person','private-token',{'fields':'is_user_follow_business'})
    row=store.one('SELECT * FROM meta_requests')
    assert row['status_code']==403 and json.loads(row['usage'])['app']['total_time']==110
    assert 'private-error' not in json.dumps(row)
    with pytest.raises(MetaError):meta.request('GET','private-person','private-token')
    assert store.one('SELECT COUNT(*) AS n FROM meta_requests')['n']==1


def test_ambiguous_transport_outcome_remains_unknown(live):
    meta,store=live.extensions['meta'],live.extensions['store']
    meta.http.request=Mock(side_effect=requests.ReadTimeout())
    with pytest.raises(MetaError) as exc:meta.send_message('private-account',{'id':'private-person'},{'text':'private-text'},'private-token')
    assert exc.value.kind=='unknown'
    row=store.one('SELECT * FROM meta_requests')
    assert row['status_code'] is None and row['sending']==1 and row['endpoint']=='messages'
    assert 'private-' not in json.dumps(row)


def test_optional_measurement_failure_preserves_send_confirmation(live,monkeypatch):
    meta,store=live.extensions['meta'],live.extensions['store']
    meta.http.request=Mock(return_value=response({'message_id':'confirmed'}))
    monkeypatch.setattr(store,'connect',Mock(side_effect=OSError('Storage error')))
    monkeypatch.setattr(store,'get_setting',lambda *args:None)
    # Disable only pacing persistence to exercise optional measurement failure.
    monkeypatch.setattr(store,'set_setting',Mock())
    assert meta.send_message('account',{'id':'person'},{'text':'details'},'token')=='confirmed'
    assert any(call.args[0]=='telemetry_warning' for call in store.set_setting.call_args_list)


def test_measurement_retention_is_bounded(live):
    store=live.extensions['store'];now=time.time()
    store.execute("INSERT INTO meta_requests(id,started_at,completed_at,endpoint,method,sending,duration_ms,usage) VALUES(1,?,?,'messages','POST',1,1,'{}')",(now-8*86400,now-8*86400))
    store.execute("INSERT INTO meta_requests(id,started_at,completed_at,endpoint,method,sending,duration_ms,usage) VALUES(20001,?,?,'messages','POST',1,1,'{}')",(now,now))
    rate_limits.record_request(store,'comment lookup','GET',False,now,12,200,{})
    assert store.one('SELECT COUNT(*) AS n FROM meta_requests')['n']==2
    assert store.one('SELECT id FROM meta_requests WHERE id=1') is None
