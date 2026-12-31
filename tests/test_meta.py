from unittest.mock import Mock

import pytest
import requests

from replylane.config import Settings
from replylane.meta import MetaClient, MetaError


@pytest.fixture
def meta():
    return MetaClient(Settings(secret='strong-test-secret-for-encryption'))


def response(body, status=200, headers=None):
    result = Mock(status_code=status, ok=200 <= status < 300, headers=headers or {})
    result.json.return_value = body
    return result


@pytest.mark.parametrize('code,kind', [(190,'blocked'),(200,'blocked'),(10,'blocked'),(4,'retry'),(613,'retry'),(100,'failed')])
def test_provider_errors_are_classified_without_echoing_provider_text(meta, code, kind):
    meta.http.request = Mock(return_value=response({'error':{'code':code,'message':'private-value-must-not-appear'}},400))
    with pytest.raises(MetaError) as exc:
        meta.send('account','comment','message','token')
    assert exc.value.kind == kind
    assert 'private-value-must-not-appear' not in str(exc.value)


@pytest.mark.parametrize('error,kind', [(requests.ConnectTimeout(),'retry'),(requests.ReadTimeout(),'unknown'),(requests.ConnectionError(),'unknown')])
def test_network_failure_safety(meta, error, kind):
    meta.http.request = Mock(side_effect=error)
    with pytest.raises(MetaError) as exc:
        meta.send('account','comment','message','token')
    assert exc.value.kind == kind


def test_missing_message_confirmation_is_unknown(meta):
    meta.http.request = Mock(return_value=response({'recipient_id':'person'}))
    with pytest.raises(MetaError) as exc:
        meta.send('account','comment','message','token')
    assert exc.value.kind == 'unknown'


def test_success_uses_comment_recipient_and_bearer_token(meta):
    meta.http.request = Mock(return_value=response({'message_id':'message-1'}))
    assert meta.send('account','comment','Hi','secret-token') == 'message-1'
    args, kwargs = meta.http.request.call_args
    assert args[0] == 'POST' and args[1].endswith('/account/messages')
    assert kwargs['json'] == {'recipient':{'comment_id':'comment'},'message':{'text':'Hi'}}
    assert kwargs['headers']['Authorization'] == 'Bearer secret-token'
    assert kwargs['allow_redirects'] is False


def test_encrypted_token_round_trip_and_wrong_key(meta):
    encrypted = meta.encrypt('a-private-access-token')
    assert 'a-private-access-token' not in encrypted
    assert meta.decrypt(encrypted) == 'a-private-access-token'
    another = MetaClient(Settings(secret='another-unrelated-secret'))
    with pytest.raises(MetaError) as exc:
        another.decrypt(encrypted)
    assert exc.value.kind == 'blocked'


def test_public_reply_uses_comment_replies_endpoint(meta):
    meta.http.request = Mock(return_value=response({'id':'public-comment-1'}))
    assert meta.reply_to_comment('comment-1', 'Check your DMs 💌', 'secret-token') == 'public-comment-1'
    args, kwargs = meta.http.request.call_args
    assert args == ('POST', meta.base + '/comment-1/replies')
    assert kwargs['json'] == {'message':'Check your DMs 💌'}
    assert kwargs['headers']['Authorization'] == 'Bearer secret-token'


@pytest.mark.parametrize('result', [{}, {'success':True}])
def test_public_reply_without_id_is_unknown(meta, result):
    meta.http.request = Mock(return_value=response(result))
    with pytest.raises(MetaError) as exc:
        meta.reply_to_comment('comment', 'Reply', 'token')
    assert exc.value.kind == 'unknown'


def test_missing_subscription_requires_reconnection(meta):
    meta.http.request = Mock(side_effect=[response({'id':'account'}),response({'data':[]})])
    with pytest.raises(MetaError) as exc:
        meta.health('account','token')
    assert exc.value.kind == 'blocked'


@pytest.mark.parametrize('value', [None, 'true', 1, {}, []])
def test_follow_lookup_requires_an_actual_boolean(meta, value):
    meta.http.request = Mock(return_value=response({'is_user_follow_business': value}))
    with pytest.raises(MetaError):
        meta.follows('person', 'token')


def test_follow_lookup_and_button_send_use_correct_recipient(meta):
    meta.http.request = Mock(return_value=response({'is_user_follow_business': True}))
    assert meta.follows('person', 'token') is True
    assert meta.http.request.call_args.kwargs['params'] == {'fields': 'is_user_follow_business'}
    meta.http.request = Mock(return_value=response({'message_id': 'next'}))
    assert meta.send_message('account', {'id': 'person'}, {'text': 'Details'}, 'token') == 'next'
    assert meta.http.request.call_args.kwargs['json'] == {
        'recipient': {'id': 'person'}, 'message': {'text': 'Details'}, 'messaging_type': 'RESPONSE'}


def test_unified_login_subscription_uses_app_id(meta):
    meta.config.meta_app_id = '123'
    meta.http.request = Mock(side_effect=[response({'id': 'account'}), response({'data': [
        {'app_id': '123', 'subscribed_fields': ['comments', 'messages', 'messaging_postbacks']} ]})])
    assert meta.health('account', 'token') == ['comments', 'messages', 'messaging_postbacks']
    assert meta.http.request.call_args.kwargs['params'] is None
