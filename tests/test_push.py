import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import Mock, patch

import pytest
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pywebpush import WebPushException

from replylane.push import PushHub, b64, subscription_data
from replylane.business import now_local
from test_brands import incoming, live_client
from test_business import deal, save, date
from test_invoices import create, draft_data, issue, save_profile


def subscription(suffix='test-device'):
    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    return dict(endpoint='https://fcm.googleapis.com/fcm/send/' + suffix,
                keys={'p256dh': b64(key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)),
                      'auth': b64(b'0123456789abcdef')})


def enable(app, sub=None, **prefs):
    client = live_client(app)
    sub = sub or subscription()
    response = client.post('/api/push/device', json=dict(action='subscribe', subscription=sub,
                           brand_enquiries=prefs.get('brand', True), payment_reminders=prefs.get('payment', True)))
    assert response.status_code == 200, response.json
    assert response.json['enabled']
    return client, sub


def accepted():
    result = requests.Response()
    result.status_code = 201
    return result


@pytest.mark.parametrize('endpoint', ['http://fcm.googleapis.com/x', 'https://localhost/x', 'https://127.0.0.1/x',
    'https://fcm.googleapis.com.evil.example/x', 'https://user@fcm.googleapis.com/x',
    'https://fcm.googleapis.com:444/x', 'https://fcm.googleapis.com/x#fragment', 'https://evil.example/x'])
def test_subscription_rejects_arbitrary_network_targets(endpoint):
    with pytest.raises(ValueError):
        subscription_data({**subscription(), 'endpoint': endpoint})


def test_invalid_keys_do_not_register(live):
    sub = subscription()
    sub['keys']['p256dh'] = b64(b'x' * 65)
    response = live_client(live).post('/api/push/device', json=dict(action='subscribe', subscription=sub,
                                brand_enquiries=True, payment_reminders=True))
    assert response.status_code == 400
    assert not live.extensions['push'].hub.devices('owner')


def test_opt_in_authentication_csrf_sandbox_and_encrypted_storage(live, sandbox, client):
    assert live.test_client().get('/api/push').status_code == 401
    authorized = live_client(live)
    assert authorized.post('/api/push/device', json={}, headers={'X-CSRF-Token': 'wrong'}).status_code == 403
    assert not client.get('/api/push').json['available']
    sub = subscription()
    assert client.post('/api/push/device', json=dict(action='subscribe', subscription=sub,
                     brand_enquiries=True, payment_reminders=True)).status_code == 409
    assert not live.extensions['push'].hub.devices('owner')
    authorized, sub = enable(live, sub)
    hub = live.extensions['push'].hub
    assert sub['endpoint'].encode() not in hub.path.read_bytes()
    assert hub.private_key.encode() not in hub.path.read_bytes()
    assert PushHub(live.extensions['settings']).public_key == hub.public_key
    assert authorized.post('/api/logout', json={}).status_code == 200
    assert not hub.devices('owner')


def test_new_enquiry_once_and_no_historical_backfill(live):
    brands = live.extensions['brands']
    brands.receive(incoming(live, mid='old'))
    client, sub = enable(live)
    with patch('replylane.push.webpush', return_value=accepted()) as send:
        live.extensions['push'].scan()
        send.assert_not_called()
        fresh = incoming(live, mid='new')
        fresh['entry'][0]['messaging'][0]['sender']['id'] = 'another-brand'
        brands.receive(fresh)
        service = live.extensions['push']
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda _: service.scan(), range(3)))
        assert send.call_count == 1
        payload = json.loads(send.call_args.kwargs['data'])
        assert payload['title'] == 'New brand enquiry'
        assert 'push_deal=' in payload['url']
        assert 'Aster' not in send.call_args.kwargs['data']
        assert send.call_args.kwargs['timeout'] == 10
        brands.receive(fresh)
        service.scan()
        assert send.call_count == 1


def test_non_campaigns_imports_and_disabled_category_do_not_alert(live):
    client, sub = enable(live, brand=False)
    live.extensions['brands'].receive(incoming(live))
    with patch('replylane.push.webpush', return_value=accepted()) as send:
        live.extensions['push'].scan()
        send.assert_not_called()
    enable(live, sub)
    store = live.extensions['brands'].store
    store.ingest('email', 'a', 'retail', 'shop', 'Shop', 'Sale', 'mail', 'Save 20% on our clearance sale.', time.time())
    deal(live)
    with patch('replylane.push.webpush', return_value=accepted()) as send:
        live.extensions['push'].scan()
        send.assert_not_called()


def test_enquiries_after_the_first_hundred_are_not_starved(live):
    enable(live)
    store = live.extensions['brands'].store
    for index in range(101):
        store.ingest('instagram', 'test-account', str(index), 'brand', 'Brand', '', str(index),
                     'Can we collaborate on a paid campaign?', time.time())
    with patch('replylane.push.webpush', return_value=accepted()) as send:
        live.extensions['push'].scan()
        assert send.call_count == 101
        live.extensions['push'].scan()
        assert send.call_count == 101


def test_payment_uses_real_balance_snooze_and_phase(live):
    client, _ = enable(live)
    save_profile(client)
    row = issue(client, create(client, draft_data(due_date=date(1))))
    service = live.extensions['push']
    service.business.save_preferences(dict(version=0, enabled=False, hour=0, lead_days=5))
    with patch('replylane.push.webpush', return_value=accepted()) as send:
        service.scan(); service.scan()
        assert send.call_count == 1
        assert 'push_invoice=' + row['id'] in json.loads(send.call_args.kwargs['data'])['url']
        note = next(n for n in service.business.notifications() if n['invoice_id'] == row['id'])
        service.business.notification_action(dict(action='snooze', ids=[note['id']], days=3))
        with patch('replylane.business.now_local', return_value=now_local() + timedelta(days=1)):
            service.scan()
        assert send.call_count == 1
        with patch('replylane.business.now_local', return_value=now_local() + timedelta(days=3)):
            service.scan(); service.scan()
        assert send.call_count == 2
        assert json.loads(send.call_args.kwargs['data'])['title'] == 'Payment overdue'
        response = client.post('/api/invoices/' + row['id'] + '/actions', json=dict(action='payment', version=row['version'],
            payment_id=str(uuid.uuid4()), amount='12000', withheld='0', date=date(), reference='Settled'))
        assert response.status_code == 200, response.json
        with patch('replylane.business.now_local', return_value=now_local() + timedelta(days=4)):
            service.scan()
        assert send.call_count == 2


def test_payment_read_and_hour_are_respected(live):
    client, _ = enable(live)
    did = deal(live)
    save(live, client, did, payment_due=date())
    service = live.extensions['push']
    with patch('replylane.push.webpush', return_value=accepted()) as send:
        with patch('replylane.push.now_local', return_value=now_local().replace(hour=8)):
            service.scan()
        send.assert_not_called()
        note = next(n for n in service.business.notifications() if n['kind'] == 'payment')
        service.business.notification_action(dict(action='read', ids=[note['id']]))
        with patch('replylane.push.now_local', return_value=now_local().replace(hour=10)):
            service.scan()
        send.assert_not_called()


@pytest.mark.parametrize('code,expected', [(410, 'expired'), (404, 'expired'), (429, 'retry'), (503, 'retry'), (403, 'failed')])
def test_provider_errors_are_bounded_and_expired_devices_disabled(live, code, expected):
    enable(live)
    service = live.extensions['push']
    live.extensions['brands'].receive(incoming(live))
    response = requests.Response(); response.status_code = code
    with patch('replylane.push.webpush', side_effect=WebPushException('test', response=response)) as send:
        service.scan(); service.scan()
        assert send.call_count == 1
    with service.hub.connect() as db:
        assert db.execute('SELECT status FROM deliveries').fetchone()['status'] == expected
    if code in (404, 410):
        assert not service.hub.devices('owner')


def test_network_ambiguity_and_restart_never_duplicate(live):
    enable(live)
    service = live.extensions['push']
    live.extensions['brands'].receive(incoming(live))
    with patch('replylane.push.webpush', side_effect=requests.Timeout()) as send:
        service.scan(); service.scan()
        assert send.call_count == 1
    with service.hub.connect() as db:
        assert db.execute('SELECT status FROM deliveries').fetchone()['status'] == 'unknown'
        db.execute("UPDATE deliveries SET status='sending'")
    service.hub = PushHub(live.extensions['settings'])
    with patch('replylane.push.webpush', return_value=accepted()) as send:
        service.scan()
        send.assert_not_called()


def test_test_notification_requires_enabled_device_and_is_throttled(live):
    client, sub = enable(live)
    data = dict(action='test', subscription=sub)
    with patch('replylane.push.webpush', return_value=accepted()) as send:
        assert client.post('/api/push/device', json=data).json['status'] == 'accepted'
        assert client.post('/api/push/device', json=data).status_code == 400
        assert send.call_count == 1
        assert client.post('/api/push/device', json={**data, 'action': 'unsubscribe'}).status_code == 200
        assert client.post('/api/push/device', json=data).status_code == 400


def test_real_webpush_library_encodes_and_signs_with_saved_vapid_key(live):
    client, sub = enable(live)
    # Exercise the library integration, replacing only the outbound HTTP call.
    with patch('replylane.push.NoRedirectSession.post', return_value=accepted()) as http:
        result = client.post('/api/push/device', json=dict(action='test', subscription=sub))
    assert result.json['status'] == 'accepted', result.json
    assert http.call_count == 1
    assert http.call_args.args[0] == sub['endpoint']
    assert http.call_args.kwargs['headers']['content-encoding'] == 'aes128gcm'


def test_public_pwa_routes_do_not_expose_or_cache_workspace_data(live):
    client = live.test_client()
    manifest = client.get('/manifest.webmanifest')
    assert manifest.status_code == 200
    assert manifest.json['display'] == 'standalone'
    assert manifest.json['scope'] == '/'
    for icon in manifest.json['icons']:
        assert client.get(icon['src']).status_code == 200
    worker = client.get('/sw.js')
    assert worker.status_code == 200
    assert worker.headers['Service-Worker-Allowed'] == '/'
    assert worker.headers['Cache-Control'] == 'no-cache'
    assert client.get('/api/push').status_code == 401

