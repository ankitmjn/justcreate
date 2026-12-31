import time
from unittest.mock import Mock

import pytest

from conftest import add_rule
from test_earlier_comments import comment, service
from replylane.earlier import EarlierComments
from replylane.older_invites import DEFAULT_TEXT, CLARIFY, receive
from replylane.meta import MetaError


def queue(app, comments=None, rule_id='rule-1'):
    store = app.extensions['store']
    store.set_setting('follow_app_ready', True)
    store.set_setting('follow_account_ready', True)
    api = service(app, comments or [comment(age=14*86400)])
    p = api.start(rule_id)
    p = api.update_filter(p['id'], ['link','links'], p['filter']['revision'], 'invite', DEFAULT_TEXT)
    assert api.confirm(p['id'], 'send', p['filter']['revision'])['queued']
    return p


def setup(app, follow=False):
    store, engine, meta = (app.extensions[k] for k in ('store','engine','meta'))
    store.execute('UPDATE rules SET require_follow=?', (follow,))
    meta.reply_to_comment = Mock(return_value='public-id')
    meta.send_message = Mock(return_value='dm-id')
    meta.follows = Mock(side_effect=AssertionError('This flow must not require a follow'))
    queue(app)
    assert engine.process_public_reply()
    return store, engine, meta


def dm(app, text='LINKS', mid='incoming-1', sender='person-1', stamp=None, **extra):
    account = app.extensions['store'].one('SELECT id FROM account')['id']
    item = {'sender':{'id':sender},'recipient':{'id':account},
            'timestamp':time.time()*1000 if stamp is None else stamp,
            'message':{'mid':mid, 'text':text, **extra}}
    return receive(app.extensions['store'], account, item)


def test_invitation_waits_for_fresh_dm_then_sends_details_without_follow(live):
    store, engine, meta = setup(live, follow=True)
    event = store.one('SELECT * FROM events')
    assert event['status'] == 'waiting' and event['require_follow'] == 0
    assert event['source'] == 'older_invite' and event['flow_step'] == 'invite'
    assert meta.reply_to_comment.call_args.args[0] == 'old-1'
    assert engine.process_one() is False and engine.process_incoming_dm() is False
    meta.send_message.assert_not_called()
    assert dm(live, 'Links please!')
    assert engine.process_incoming_dm()
    assert store.one('SELECT status,flow_step FROM events') == {'status':'accepted','flow_step':'complete'}
    assert meta.send_message.call_args.args[:3] == ('live-account', {'id':'person-1'}, {'text':'Here is the link\n\nhttps://example.com'})
    assert meta.sends == []
    meta.follows.assert_not_called()
    assert not dm(live, mid='another')
    assert not engine.process_incoming_dm()
    assert meta.send_message.call_count == 1


def test_preview_mode_copy_and_revision_require_explicit_review(live):
    api = service(live, [comment('older',age=14*86400),comment('recent'),comment('plural','p2','Love! Links please',age=10*86400)])
    p = api.start('rule-1')
    assert p['counts']['eligible'] == 1 and p['action'] == 'private_reply'
    filtered = api.update_filter(p['id'], ['link','links'], '', 'invite', DEFAULT_TEXT)
    assert filtered['counts']['eligible'] == 2 and filtered['counts']['outside_window'] == 1
    for revision in ('', None):
        with pytest.raises(ValueError):api.confirm(p['id'], 'send', revision)
    with pytest.raises(ValueError):api.update_filter(p['id'], None, filtered['filter']['revision'], 'invite', DEFAULT_TEXT)
    with pytest.raises(ValueError):api.update_filter(p['id'], ['link'], filtered['filter']['revision'], 'invite', 'Just sent a DM')
    assert live.extensions['store'].all('SELECT * FROM events') == []


@pytest.mark.parametrize('kwargs', [
    {'sender':'uninvited'}, {'text':'linktree'}, {'text':'blink'}, {'text':'LINK'},
    {'is_echo':True}, {'is_deleted':True}, {'is_self':True}, {'is_unsupported':True},
    {'quick_reply':{'payload':'anything'}}, {'stamp':float('nan')}, {'stamp':True},
    {'stamp':0}, {'stamp':time.time()-86401}, {'stamp':time.time()+3600}, {'mid':''},
])
def test_unrelated_invalid_or_expired_dms_do_not_send(live, kwargs):
    store, engine, meta = setup(live)
    assert not dm(live, **kwargs)
    assert not engine.process_incoming_dm()
    meta.send_message.assert_not_called()


def test_dm_before_invitation_and_failed_or_unknown_invitation_do_not_unlock(live):
    store, engine, meta = (live.extensions[k] for k in ('store','engine','meta'))
    queue(live)
    assert not dm(live)
    for status in ('failed','unknown','skipped','queued'):
        store.execute('UPDATE public_replies SET status=?,started_at=?', (status,time.time()-10))
        assert not dm(live,mid=status)
    assert not engine.process_incoming_dm()


def test_duplicate_webhooks_and_distinct_repeated_dms_send_once(live):
    store, engine, meta = setup(live)
    assert dm(live)
    assert not dm(live)
    assert dm(live, mid='second')
    assert engine.process_incoming_dm()
    assert engine.process_incoming_dm()
    assert not engine.process_incoming_dm()
    assert meta.send_message.call_count == 1


def test_user_response_racing_public_api_response_is_preserved(live):
    store, engine, meta = (live.extensions[k] for k in ('store','engine','meta'))
    queue(live)
    def reply(*args, immediate=False):
        assert dm(live)
        return 'public-id'
    meta.reply_to_comment = Mock(side_effect=reply)
    meta.send_message = Mock(return_value='dm-id')
    assert engine.process_public_reply()
    assert engine.process_incoming_dm()
    assert store.one('SELECT status FROM events')['status'] == 'accepted'


def test_multiple_posts_ask_for_link_instead_of_guessing(live):
    store, engine, meta = setup(live)
    store.execute("UPDATE media SET permalink='https://www.instagram.com/reel/FirstPost/'")
    store.execute("INSERT INTO media VALUES ('second-post','Second','VIDEO','','https://www.instagram.com/reel/SecondPost/',?)", (time.time(),))
    store.execute("INSERT INTO rules(id,media_id,keywords,match_mode,message,active,activated_at,updated_at) VALUES ('rule-2','second-post','[\"link\"]','keywords','Second details',1,?,?)", (time.time(),time.time()))
    queue(live, [comment('second-comment',age=10*86400)], 'rule-2')
    store.set_setting('last_older_invitation_at',0)
    store.set_setting('last_bulk_send_at',0)
    assert engine.process_public_reply()
    assert dm(live) and engine.process_incoming_dm()
    assert meta.send_message.call_args.args[2] == {'text':CLARIFY}
    assert dm(live, 'LINKS https://www.instagram.com/reel/SecondPost/?igsh=x',mid='choose-second')
    assert engine.process_incoming_dm()
    assert meta.send_message.call_args.args[2] == {'text':'Second details'}
    assert store.one("SELECT status FROM events WHERE rule_id='rule-1'")['status'] == 'waiting'
    assert store.one("SELECT status FROM events WHERE rule_id='rule-2'")['status'] == 'accepted'


def test_explicit_wrong_post_never_sends_other_details(live):
    _, engine, meta = setup(live)
    assert dm(live,'LINKS https://www.instagram.com/reel/AnotherPost/')
    engine.process_incoming_dm()
    assert meta.send_message.call_args.args[2] == {'text':CLARIFY}


def test_retry_does_not_extend_response_window_and_fresh_dm_can_continue(live):
    store, engine, meta = setup(live)
    meta.send_message.side_effect = MetaError('Slow down','retry')
    assert dm(live) and engine.process_incoming_dm()
    assert store.one('SELECT status FROM dm_requests')['status'] == 'retry'
    store.execute('UPDATE dm_requests SET happened_at=?,next_attempt_at=0', (time.time()-86401,))
    assert engine.process_incoming_dm()
    assert meta.send_message.call_count == 1
    assert store.one('SELECT status FROM events')['status'] == 'waiting'
    meta.send_message.side_effect = None
    assert dm(live,mid='fresh-next-day') and engine.process_incoming_dm()
    assert store.one('SELECT status FROM events')['status'] == 'accepted'


def test_uncertain_dm_is_never_blindly_retried(live):
    store, engine, meta = setup(live)
    meta.send_message.side_effect = MetaError('Timed out','unknown')
    assert dm(live) and engine.process_incoming_dm()
    assert store.one('SELECT status FROM events')['status'] == 'unknown'
    assert not dm(live,mid='fresh')
    assert not engine.process_incoming_dm()
    assert meta.send_message.call_count == 1


@pytest.mark.parametrize('change', ["UPDATE rules SET active=0", "DELETE FROM rules", "UPDATE rules SET activated_at=activated_at+1"])
def test_pause_delete_or_restart_cancels_pending_details(live, change):
    store, engine, meta = setup(live)
    assert dm(live)
    store.execute(change)
    assert engine.process_incoming_dm()
    meta.send_message.assert_not_called()


def test_invitation_pacing_does_not_block_regular_dm(live):
    store, engine, meta = setup(live)
    queue(live,[comment('different','p2',age=10*86400)])
    assert not engine.process_public_reply()
    assert meta.reply_to_comment.call_count == 1
    assert dm(live) and engine.process_incoming_dm()
    assert meta.send_message.call_count == 1


def test_sandbox_route_runs_full_flow_and_live_route_is_closed(client, sandbox, live):
    add_rule(sandbox)
    api = EarlierComments(sandbox.extensions['engine']);p=api.start('rule-1')
    p=api.update_filter(p['id'],['link','links'],'','invite',DEFAULT_TEXT)
    api.confirm(p['id'],'send',p['filter']['revision'])
    engine=sandbox.extensions['engine'];engine.process_public_reply()
    event=sandbox.extensions['store'].one('SELECT * FROM events')
    assert client.post('/api/simulate/dm',json={'event_id':event['id']}).json['ok']
    engine.process_incoming_dm()
    assert sandbox.extensions['store'].one('SELECT status FROM events')['status']=='accepted'
    c=live.test_client()
    with c.session_transaction() as session:session.update(authenticated=True,csrf='test')
    assert c.post('/api/simulate/dm',json={'event_id':'anything'},base_url='https://localhost',headers={'X-CSRF-Token':'test','Origin':'https://localhost'}).status_code==403


def test_older_cutoff_is_frozen_so_confirmation_cannot_add_unreviewed_people(live, monkeypatch):
    store=live.extensions['store'];store.set_setting('follow_app_ready',True);store.set_setting('follow_account_ready',True)
    api=service(live,[comment('almost-old',age=7*86400-30),comment('old',sender='p2',age=10*86400)])
    p=api.start('rule-1');p=api.update_filter(p['id'],['link'],'','invite',DEFAULT_TEXT)
    assert p['counts']['eligible']==1
    later=time.time()+60
    monkeypatch.setattr('replylane.earlier.time.time',lambda:later)
    assert api.confirm(p['id'],'send',p['filter']['revision'])['queued']==1
    assert store.one('SELECT comment_id FROM events')['comment_id']=='old'


def test_edits_keep_invitation_batch_independent_of_regular_public_reply_setting(live):
    store,engine,meta=setup(live)
    queue(live,[comment('second','p2',age=10*86400)])
    client=live.test_client()
    with client.session_transaction() as session:session.update(authenticated=True,csrf='test')
    headers={'X-CSRF-Token':'test','Origin':'https://localhost'}
    result=client.post('/api/rules',base_url='https://localhost',headers=headers,json={
        'media_id':'sample-edit','keywords':['link'],'message':'Changed future message','public_reply_enabled':False})
    assert result.status_code==200
    assert store.one("SELECT status FROM public_replies WHERE event_id IN (SELECT id FROM events WHERE comment_id='second')")['status']=='queued'
    store.set_setting('last_older_invitation_at',0)
    store.set_setting('last_bulk_send_at',0)
    engine.process_public_reply()
    assert meta.reply_to_comment.call_count==2
    assert dm(live) and engine.process_incoming_dm()
    assert meta.send_message.call_args.args[2]['text'].startswith('Here is the link')


def test_disconnect_removes_pending_dm_requests(client,sandbox):
    add_rule(sandbox);api=EarlierComments(sandbox.extensions['engine'])
    p=api.start('rule-1');p=api.update_filter(p['id'],['link'],'','invite',DEFAULT_TEXT)
    api.confirm(p['id'],'send',p['filter']['revision']);sandbox.extensions['engine'].process_public_reply()
    event=sandbox.extensions['store'].one('SELECT * FROM events')
    assert client.post('/api/simulate/dm',json={'event_id':event['id']}).json['ok']
    assert client.post('/api/connection/disconnect',json={'confirm':'disconnect'}).status_code==200
    assert sandbox.extensions['store'].all('SELECT * FROM dm_requests')==[]


def test_pending_invite_cannot_be_reused_by_another_preview(live):
    store,engine,meta=setup(live)
    api=service(live,[comment(age=14*86400)])
    p=api.start('rule-1');p=api.update_filter(p['id'],['link'],'','invite',DEFAULT_TEXT)
    assert p['counts']['eligible']==0 and p['counts']['already_handled']==1


def test_crashed_dm_is_preserved_as_uncertain_and_not_replayed(live):
    store,engine,meta=setup(live)
    assert dm(live)
    event=store.one('SELECT * FROM events')
    store.execute("UPDATE dm_requests SET status='sending',started_at=?,event_id=?",(time.time()-121,event['id']))
    store.execute("UPDATE events SET status='sending',started_at=?",(time.time()-121,))
    assert not engine.process_incoming_dm()
    assert store.one('SELECT status FROM events')['status']=='unknown'
    assert store.one('SELECT status FROM dm_requests')['status']=='unknown'
    meta.send_message.assert_not_called()
