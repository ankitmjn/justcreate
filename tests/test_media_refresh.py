from unittest.mock import Mock

import pytest

from replylane.meta import MetaError


def post(media_id, *, video=False):
    return {
        'id': media_id, 'caption': 'Refreshed ' + media_id,
        'media_type': 'VIDEO' if video else 'IMAGE',
        'media_url': 'https://cdn.example/' + media_id + ('.mp4' if video else '.jpg'),
        **({'thumbnail_url': 'https://cdn.example/' + media_id + '-thumb.jpg'} if video else {}),
        'permalink': 'https://www.instagram.com/p/' + media_id + '/',
        'timestamp': '2026-11-01T12:00:00+00:00',
    }


def page(items, after=None):
    result = {'data': items}
    if after:
        result['paging'] = {'cursors': {'after': after},
                            'next': 'https://graph.facebook.com/account/media?after=' + after}
    return result


def live_client(app):
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(authenticated=True, csrf='test-csrf')
    client.environ_base['HTTP_X_CSRF_TOKEN'] = 'test-csrf'
    return client


def test_refresh_reaches_older_active_and_paused_automations(live):
    store, meta = live.extensions['store'], live.extensions['meta']
    store.execute("UPDATE media SET image_url='https://cdn.example/expired.jpg'")
    store.execute("INSERT INTO media VALUES ('old-paused','Old paused post','VIDEO','https://cdn.example/expired-paused.jpg','',1)")
    store.execute("""INSERT INTO rules(id,media_id,keywords,match_mode,message,active,activated_at,updated_at)
                     VALUES ('paused-rule','old-paused','["link"]','keywords','A paused reply',0,1,1)""")
    original_rules = store.all('SELECT * FROM rules ORDER BY id')
    # The active post is beyond the first 50; the paused post is on page three.
    meta.request = Mock(side_effect=[
        page([post(str(i)) for i in range(50)], 'second'),
        page([post('sample-edit', video=True)], 'third'),
        page([post('old-paused', video=True)], 'unneeded-fourth'),
    ])
    client = live_client(live)
    result = client.post('/api/media/refresh', json={}, base_url='https://localhost')
    assert result.status_code == 200
    assert meta.request.call_count == 3
    assert [call.args[3].get('after') for call in meta.request.call_args_list] == [None, 'second', 'third']
    state = client.get('/api/state', base_url='https://localhost').json
    assert {rule['image_url'] for rule in state['rules']} == {
        'https://cdn.example/sample-edit-thumb.jpg',
        'https://cdn.example/old-paused-thumb.jpg',
    }
    assert len(state['media']) == 52
    assert store.all('SELECT * FROM rules ORDER BY id') == original_rules
    assert meta.sends == []


@pytest.mark.parametrize('required_ids', [(), ('recent',)])
def test_recent_posts_only_need_one_request(live, required_ids):
    meta = live.extensions['meta']
    meta.request = Mock(return_value=page([post('recent')], 'unneeded'))
    assert meta.media('account', 'token', required_ids=required_ids) == [post('recent')]
    meta.request.assert_called_once()


def test_deleted_post_does_not_prevent_refreshing_available_posts(live):
    meta = live.extensions['meta']
    final_page = page([post('old')])
    final_page['paging'] = {'cursors': {'after': 'end-without-next'}}
    meta.request = Mock(side_effect=[page([post('recent')], 'second'), final_page])
    assert meta.media('account', 'token', required_ids={'old', 'deleted'}) == [post('recent'), post('old')]
    assert meta.request.call_count == 2


def test_empty_page_with_next_is_followed_and_duplicate_posts_are_merged(live):
    meta = live.extensions['meta']
    meta.request = Mock(side_effect=[
        page([post('recent')], 'second'), page([], 'third'),
        page([post('recent'), post('old')]),
    ])
    assert meta.media('account', 'token', required_ids={'old'}) == [post('recent'), post('old')]
    assert meta.request.call_count == 3


@pytest.mark.parametrize('after', [None, 'second'])
def test_invalid_pagination_cannot_loop(live, after):
    meta = live.extensions['meta']
    bad_page = {'data': [], 'paging': {'next': 'https://example.com/untrusted', 'cursors': {'after': after}}}
    meta.request = Mock(side_effect=[page([post('recent')], 'second'), bad_page])
    with pytest.raises(MetaError, match='older posts'):
        meta.media('account', 'token', required_ids={'old'})
    assert meta.request.call_count == 2
    assert all(call.args[1] == 'account/media' for call in meta.request.call_args_list)


def test_later_page_failure_keeps_existing_media(live):
    store, meta = live.extensions['store'], live.extensions['meta']
    original = store.all('SELECT * FROM media')
    meta.request = Mock(side_effect=[
        page([post('recent')], 'second'), MetaError('Quota cooldown', 'retry', rate_limited=True),
    ])
    result = live_client(live).post('/api/media/refresh', json={}, base_url='https://localhost')
    assert result.status_code == 502
    assert store.all('SELECT * FROM media') == original


def test_sandbox_refresh_does_not_call_instagram(sandbox, client):
    meta = sandbox.extensions['meta']
    meta.request = Mock(side_effect=AssertionError('Unexpected Instagram request'))
    assert client.post('/api/media/refresh', json={}).status_code == 200
    meta.request.assert_not_called()
