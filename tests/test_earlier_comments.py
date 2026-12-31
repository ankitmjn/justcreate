import json
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from conftest import ingest
from replylane.earlier import EarlierComments
from replylane.meta import MetaError


def comment(identifier='old-1', sender='person-1', text='LINK please', age=86400):
    return {'id': identifier, 'from': {'id': sender, 'username': sender},
            'text': text, 'timestamp': time.time() - age}


def service(app, comments=None):
    app.extensions['meta'].comment_pages = [{'data': comments if comments is not None else [comment()]}]
    return EarlierComments(app.extensions['engine'])


def test_preview_does_not_send_and_confirmation_is_idempotent(live):
    api = service(live)
    store, engine, meta = (live.extensions[k] for k in ('store', 'engine', 'meta'))
    before = store.one('SELECT * FROM rules')
    preview = api.start('rule-1')
    assert preview['complete'] and preview['counts']['eligible'] == 1
    assert store.all('SELECT * FROM events') == [] and meta.sends == []
    result = api.confirm(preview['id'], 'send')
    assert result['queued'] == 1 and api.confirm(preview['id'], 'send') == result
    assert store.one('SELECT COUNT(*) AS n FROM events')['n'] == 1
    assert store.one('SELECT * FROM rules') == before
    meta.comment_time = time.time() - 86400
    engine.process_one()
    assert store.one('SELECT status,source FROM events') == {'status':'accepted', 'source':'earlier_comments'}
    assert len(meta.sends) == 1


def test_preview_filters_dates_keywords_self_invalid_and_repeated_people(live):
    api = service(live, [comment(), comment('again'), comment('other','p2','love this'),
                        comment('old','p3',age=8*86400), comment('self','live-account'),
                        {'id':'missing'}, comment('future','p4',age=-60),
                        comment('keyword-substring','p5','blink'), comment('second','p6','LiNk!')])
    preview = api.start('rule-1')
    assert preview['counts'] == {'eligible':2,'already_handled':0,'repeated_person':1,
                                 'outside_window':1,'no_match':2,'own_comment':1,'unavailable':1,'newer_comment':1}


def test_any_comment_rule_and_newest_matching_comment_per_person(live):
    store = live.extensions['store']
    store.execute("UPDATE rules SET match_mode='any'")
    preview = service(live, [comment('older',age=2*86400),comment('newest',text='Hello')]).start('rule-1')
    assert preview['counts']['eligible'] == 1 and preview['people'][0]['text'] == 'Hello'
    EarlierComments(live.extensions['engine']).confirm(preview['id'],'send')
    assert store.one('SELECT comment_id FROM events')['comment_id'] == 'newest'


def test_keyword_filter_matches_plural_requests_and_only_queues_reviewed_people(live):
    store = live.extensions['store']
    store.execute("UPDATE rules SET match_mode='any'")
    rule_before = store.one('SELECT * FROM rules')
    api = service(live, [comment('singular','p1','Can I get the LINK?'),
                        comment('plural','p2','Love! Links please'),
                        comment('general','p3','Love this!'), comment('substring','p4','blink linktree'),
                        comment('old','p5','Links',age=8*86400), comment('repeated','p2','LINK',age=2*86400)])
    preview = api.start('rule-1')
    assert preview['counts']['eligible'] == 4
    live.extensions['meta'].comments = Mock(side_effect=AssertionError('Filtering must reuse the preview'))
    filtered = api.update_filter(preview['id'], [' LINK ', 'LINKS', 'link'], '')
    assert filtered['counts']['eligible'] == 2 and filtered['counts']['no_match'] == 2
    assert {p['text'] for p in filtered['people']} == {'Can I get the LINK?', 'Love! Links please'}
    assert filtered['filter']['keywords'] == ['link','links']
    assert store.all('SELECT * FROM events') == [] and live.extensions['meta'].sends == []
    # A new service instance must apply the same stored filter during confirmation.
    result = EarlierComments(live.extensions['engine']).confirm(preview['id'], 'send', filtered['filter']['revision'])
    assert result['queued'] == 2
    assert {row['comment_id'] for row in store.all('SELECT comment_id FROM events')} == {'singular','plural'}
    assert store.one('SELECT * FROM rules') == rule_before


def test_filter_can_expand_saved_keywords_and_restore_automation_settings(live):
    api = service(live, [comment(),comment('plural','p2','Links please'),comment('general','p3','Lovely')])
    preview = api.start('rule-1')
    assert preview['counts']['eligible'] == 1
    filtered = api.update_filter(preview['id'], ['link','links'], '')
    assert filtered['counts']['eligible'] == 2
    restored = api.update_filter(preview['id'], None, filtered['filter']['revision'])
    assert restored['counts']['eligible'] == 1 and restored['filter']['keywords'] is None
    assert restored['expires_at'] == preview['expires_at']
    assert live.extensions['store'].all('SELECT * FROM events') == []


@pytest.mark.parametrize('keywords', [[], ['  '], 'link,links', [123], ['x'*51], [str(n) for n in range(21)]])
def test_invalid_filter_never_changes_preview_or_sends(live, keywords):
    api = service(live); preview = api.start('rule-1')
    with pytest.raises(ValueError):api.update_filter(preview['id'], keywords, '')
    assert api.summary(preview['id'])['filter'] == preview['filter']
    assert live.extensions['store'].all('SELECT * FROM events') == []


def test_stale_preview_cannot_send_or_replace_a_newer_filter(live):
    api = service(live); preview = api.start('rule-1')
    filtered = api.update_filter(preview['id'], ['links'], '')
    for revision in (None, '', 'not-the-reviewed-filter'):
        with pytest.raises(ValueError):api.confirm(preview['id'], 'send', revision)
    with pytest.raises(ValueError):api.update_filter(preview['id'], ['link'], '')
    assert api.summary(preview['id'])['filter'] == filtered['filter']
    assert api.confirm(preview['id'], 'send', filtered['filter']['revision'])['queued'] == 0
    with pytest.raises(ValueError):api.update_filter(preview['id'], ['link'], filtered['filter']['revision'])
    assert live.extensions['store'].all('SELECT * FROM events') == []


def test_filter_requires_a_finished_unchanged_unexpired_preview(live):
    api = service(live)
    live.extensions['meta'].comment_pages = [{'data':[comment()], 'paging':{'next':'more','cursors':{'after':'next'}}}]
    preview = api.start('rule-1')
    with pytest.raises(ValueError):api.update_filter(preview['id'], ['link'], '')
    preview = api.scan(preview['id'])
    live.extensions['store'].execute('UPDATE rules SET active=0')
    with pytest.raises(ValueError):api.update_filter(preview['id'], ['link'], '')
    live.extensions['store'].execute('UPDATE rules SET active=1')
    live.extensions['store'].execute('UPDATE earlier_previews SET expires_at=0')
    with pytest.raises(ValueError):api.update_filter(preview['id'], ['link'], '')


def test_schema_five_previews_survive_filter_migration(live):
    from replylane.store import Store
    api = service(live); preview = api.start('rule-1'); store = live.extensions['store']
    with store.connect() as db:
        db.execute('ALTER TABLE earlier_previews DROP COLUMN filter_keywords')
        db.execute('ALTER TABLE earlier_previews DROP COLUMN filter_revision')
        db.execute('PRAGMA user_version=5')
    Store(store.path)
    migrated = api.summary(preview['id'])
    assert migrated['filter'] == {'keywords':None,'revision':''}
    assert migrated['people'] == preview['people']
    assert api.confirm(preview['id'], 'send')['queued'] == 1


def test_filter_route_requires_auth_csrf_and_a_reviewed_revision(live):
    api = service(live); preview = api.start('rule-1'); client = live.test_client()
    url = '/api/earlier-comments/'+preview['id']+'/filter'
    payload = {'keywords':['link','links'],'revision':''}
    assert client.post(url,json=payload,base_url='https://localhost').status_code == 401
    with client.session_transaction() as session:session.update(authenticated=True,csrf='test')
    assert client.post(url,json=payload,base_url='https://localhost').status_code == 403
    headers = {'X-CSRF-Token':'test','Origin':'https://localhost'}
    assert client.post(url,json={},headers=headers,base_url='https://localhost').status_code == 400
    filtered = client.post(url,json=payload,headers=headers,base_url='https://localhost')
    assert filtered.status_code == 200
    send_url = '/api/earlier-comments/'+preview['id']+'/send'
    assert client.post(send_url,json={'confirm':'send'},headers=headers,base_url='https://localhost').status_code == 400
    result = client.post(send_url,json={'confirm':'send','filter_revision':filtered.json['filter']['revision']},headers=headers,base_url='https://localhost')
    assert result.status_code == 200 and result.json['queued'] == 1


@pytest.mark.parametrize('status', ['accepted','waiting','queued','unknown','resolved','blocked','failed'])
def test_preview_skips_people_already_handled_or_attempted(live, status):
    event = ingest(live, comment_id='already')
    live.extensions['store'].execute('UPDATE events SET status=?,attempts=1 WHERE id=?',(status,event['id']))
    preview = service(live).start('rule-1')
    assert preview['counts']['eligible'] == 0
    assert preview['counts']['already_handled'] == 1


def test_old_skipped_webhook_can_be_queued_without_replacing_history_id(live):
    event = ingest(live, comment_id='old-1', created=time.time()-86400)
    assert event['status'] == 'skipped'
    api = service(live)
    assert api.confirm(api.start('rule-1')['id'],'send')['queued'] == 1
    row = live.extensions['store'].one('SELECT * FROM events')
    assert row['id'] == event['id'] and row['status'] == 'queued'


def test_empty_list_recovers_verified_webhook_comment_only_after_confirmation(live):
    event = ingest(live, comment_id='missed', created=time.time()-86400)
    meta = live.extensions['meta']
    meta.comment_details = Mock(return_value={**comment('missed'), 'media': {'id':'sample-edit'}})
    api = service(live, [])
    preview = api.start('rule-1')
    assert preview['scanned'] == preview['counts']['eligible'] == preview['recovered'] == 1
    assert not preview['limited']
    assert meta.sends == []
    assert live.extensions['store'].one('SELECT status FROM events')['status'] == 'skipped'
    assert api.confirm(preview['id'], 'send')['queued'] == 1
    assert live.extensions['store'].one('SELECT id FROM events')['id'] == event['id']


@pytest.mark.parametrize('override', [
    {'id':'different'}, {'from':{'id':'other-person'}}, {'media':{'id':'other-post'}}, {'timestamp':None},
])
def test_webhook_recovery_requires_verified_identity_media_and_timestamp(live, override):
    ingest(live, comment_id='missed', created=time.time()-86400)
    live.extensions['meta'].comment_details = Mock(return_value={
        **comment('missed'), 'media':{'id':'sample-edit'}, **override})
    preview = service(live, []).start('rule-1')
    assert preview['counts']['eligible'] == 0 and preview['limited']
    assert live.extensions['meta'].sends == []


def test_webhook_recovery_uses_fresh_text_and_original_age(live):
    ingest(live, comment_id='edited', created=time.time()-86400)
    ingest(live, comment_id='old', sender='p2', created=time.time()-86400)
    live.extensions['meta'].comment_details = Mock(side_effect=lambda cid, token:
        {**comment(cid, sender='p2' if cid == 'old' else 'person-1',
                   text='no matching word' if cid == 'edited' else 'LINK',
                   age=8*86400 if cid == 'old' else 86400), 'media':{'id':'sample-edit'}})
    preview = service(live, []).start('rule-1')
    assert preview['counts']['eligible'] == 0
    assert preview['counts']['outside_window'] == preview['counts']['no_match'] == 1


def test_webhook_recovery_does_not_duplicate_list_or_retry_handled_people(live):
    ingest(live, comment_id='listed', created=time.time()-86400)
    ingest(live, comment_id='handled', sender='p2', created=time.time()-86400)
    live.extensions['store'].execute("UPDATE events SET attempts=1,status='unknown' WHERE comment_id='handled'")
    live.extensions['meta'].comment_details = Mock(side_effect=AssertionError('Unexpected lookup'))
    preview = service(live, [comment('listed')]).start('rule-1')
    assert preview['scanned'] == 1 and preview['recovered'] == 0


def test_webhook_recovery_is_bounded_and_does_not_hide_quota_errors(live, monkeypatch):
    monkeypatch.setattr('replylane.earlier.MAX_WEBHOOK_LOOKUPS', 1)
    for cid in ('one','two'):
        ingest(live, comment_id=cid, created=time.time()-86400)
    meta = live.extensions['meta']
    meta.comment_details = Mock(side_effect=lambda cid, token: {**comment(cid),'media':{'id':'sample-edit'}})
    preview = service(live, []).start('rule-1')
    assert preview['limited'] and preview['recovered'] == 1
    assert meta.comment_details.call_count == 1
    meta.comment_details = Mock(side_effect=MetaError('Quota exhausted', 'retry', rate_limited=True))
    with pytest.raises(MetaError): service(live, []).start('rule-1')
    assert meta.sends == []


def test_confirmation_rechecks_people_queued_after_preview(live):
    api = service(live); preview = api.start('rule-1')
    ingest(live, comment_id='newer-live-comment')
    assert api.confirm(preview['id'],'send')['queued'] == 0
    assert live.extensions['store'].one('SELECT COUNT(*) AS n FROM events')['n'] == 1


@pytest.mark.parametrize('change', ["UPDATE rules SET message='Changed'", 'UPDATE rules SET active=0',
                                   'DELETE FROM rules', "UPDATE account SET id='different'", 'UPDATE earlier_previews SET expires_at=0'])
def test_changed_or_expired_preview_cannot_send(live, change):
    api = service(live); preview = api.start('rule-1')
    live.extensions['store'].execute(change)
    with pytest.raises(ValueError):api.confirm(preview['id'],'send')
    assert live.extensions['store'].all('SELECT * FROM events') == []


def test_pagination_is_read_only_and_requires_a_finished_preview(live):
    api = service(live)
    live.extensions['meta'].comment_pages = [
        {'data':[comment()], 'paging':{'next':'unused-provider-url','cursors':{'after':'page2'}}},
        {'data':[comment(),comment('second','p2')]},
    ]
    preview = api.start('rule-1')
    assert not preview['complete']
    with pytest.raises(ValueError):api.confirm(preview['id'],'send')
    preview = api.scan(preview['id'])
    assert preview['complete'] and preview['scanned'] == 2 and preview['counts']['eligible'] == 2
    assert live.extensions['meta'].sends == []


def test_page_limit_and_missing_cursor_are_reported_as_partial(live, monkeypatch):
    monkeypatch.setattr('replylane.earlier.MAX_PAGES', 1)
    api = service(live)
    live.extensions['meta'].comment_pages = [{'data':[comment()], 'paging':{'next':'more'}}]
    preview = api.start('rule-1')
    assert preview['complete'] and preview['limited'] and preview['counts']['eligible'] == 1


def test_scan_error_never_queues_comments(live):
    api = service(live)
    live.extensions['meta'].comments = Mock(side_effect=MetaError('Read unavailable','retry'))
    with pytest.raises(MetaError):api.start('rule-1')
    assert live.extensions['store'].all('SELECT * FROM events') == []


def test_expiry_is_checked_again_in_worker(live):
    api = service(live); api.confirm(api.start('rule-1')['id'],'send')
    live.extensions['meta'].comment_time = time.time()-8*86400
    live.extensions['engine'].process_one()
    assert live.extensions['store'].one('SELECT status FROM events')['status'] == 'skipped'
    assert live.extensions['meta'].sends == []


@pytest.mark.parametrize('change', ['UPDATE rules SET active=0','UPDATE rules SET activated_at=activated_at+1',
                                   'DELETE FROM earlier_previews'])
def test_worker_rejects_paused_resumed_or_unconfirmed_earlier_events(live, change):
    api = service(live); api.confirm(api.start('rule-1')['id'],'send')
    live.extensions['store'].execute(change)
    live.extensions['engine'].process_one()
    assert live.extensions['store'].one('SELECT status FROM events')['status'] == 'skipped'
    assert live.extensions['meta'].sends == []


def test_same_preview_confirmed_concurrently_queues_only_once(live):
    api = service(live); preview = api.start('rule-1')
    with ThreadPoolExecutor(max_workers=3) as pool:
        results=list(pool.map(lambda _: api.confirm(preview['id'],'send'),range(3)))
    assert all(r==results[0] for r in results)
    assert live.extensions['store'].one('SELECT COUNT(*) AS n FROM events')['n'] == 1


def test_follow_and_public_reply_use_existing_flow(sandbox, client):
    rid=client.post('/api/rules',json={'media_id':'sample-edit','keywords':['LINK'],'message':'Protected details',
        'require_follow':True,'public_reply_enabled':True,'public_reply_options':['Check your DMs','Sent a message']}).json['id']
    preview=client.post('/api/rules/'+rid+'/earlier-comments',json={}).json
    result=client.post('/api/earlier-comments/'+preview['id']+'/send',json={'confirm':'send'})
    assert result.status_code==200 and result.json['queued']==2
    engine,store=sandbox.extensions['engine'],sandbox.extensions['store']
    engine.process_one();engine.process_public_reply()
    event=store.one("SELECT * FROM events WHERE status='waiting'")
    assert event and store.one('SELECT status FROM public_replies WHERE event_id=?',(event['id'],))['status']=='accepted'
    client.post('/api/simulate/follow',json={'event_id':event['id'],'following':False})
    for _ in range(3):engine.process_one()
    assert store.one('SELECT follow_verified_at FROM events WHERE id=?',(event['id'],))['follow_verified_at'] is None
    client.post('/api/simulate/follow',json={'event_id':event['id'],'following':True})
    for _ in range(3):engine.process_one()
    assert store.one('SELECT status FROM events WHERE id=?',(event['id'],))['status']=='accepted'
    assert store.one('SELECT COUNT(*) AS n FROM public_replies WHERE event_id=?',(event['id'],))['n']==1


def test_earlier_routes_require_authentication_csrf_and_confirmation(live):
    client=live.test_client();url='/api/rules/rule-1/earlier-comments'
    assert client.post(url,json={},base_url='https://localhost').status_code==401
    with client.session_transaction() as session:session.update(authenticated=True,csrf='test')
    assert client.post(url,json={},base_url='https://localhost').status_code==403
    headers={'X-CSRF-Token':'test','Origin':'https://elsewhere.example'}
    assert client.post(url,json={},headers=headers,base_url='https://localhost').status_code==403
    headers['Origin']='https://localhost'
    live.extensions['meta'].comment_pages=[{'data':[comment()]}]
    preview=client.post(url,json={},headers=headers,base_url='https://localhost').json
    assert client.post('/api/earlier-comments/'+preview['id']+'/send',json={},headers=headers,base_url='https://localhost').status_code==400
    assert live.extensions['store'].all('SELECT * FROM events')==[]


def test_regular_ingestion_cannot_bypass_activation_with_a_source_label(live):
    result=live.extensions['engine'].ingest('live-account','old','sample-edit','p','p','LINK',time.time()-86400,source='earlier_comments')
    assert result['status']=='skipped'
