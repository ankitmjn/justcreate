"""Safe comment error explanations and local public reply dependency repair."""


def rejection_detail(code, subcode, *, private_reply=False, comment_lookup=False):
    if private_reply and code in (-1, 100) and subcode == 2534023:
        return ('Instagram says this comment already has a private reply (subcode 2534023). '
                'This attempt was skipped. Check the conversation; delivery by JustCreate is not confirmed.')
    if (private_reply or comment_lookup) and (code, subcode) == (100, 33):
        return ('Instagram could not access the original comment (code 100, subcode 33). '
                'It may have been deleted or become unavailable, or the app may lack access. '
                'This comment was skipped.')
    return None


def repair_legacy_failures(db):
    """Reclassify only exact known failures before a confirmed opening DM."""
    for code, subcode in ((-1, 2534023), (100, 2534023), (100, 33)):
        old = (f'Instagram rejected this request (code {code}, subcode {subcode}). '
               'Check account settings and message eligibility.')
        db.execute("""UPDATE events SET status='skipped',detail=?,next_attempt_at=0
            WHERE status='failed' AND message_id IS NULL AND flow_step IN ('opening','reply')
              AND source IN ('webhook','reconciliation','earlier_comments','sandbox') AND detail=?""",
                   (rejection_detail(code, subcode, private_reply=True), old))


def sync_public_replies(db, event_id=None):
    """Close dependent work without sending; revive it only when its DM resumes.

    Never alter attempted public writes, confirmed replies, or public invitations
    that intentionally precede a DM. Explicit rule cancellations remain skipped.
    """
    scope = ' AND event_id=?' if event_id is not None else ''
    args = (event_id,) if event_id is not None else ()
    untouched = " AND attempts=0 AND reply_id IS NULL"
    db.execute("""UPDATE public_replies SET status='skipped',next_attempt_at=0,
        detail='Not posted because the triggering DM was cancelled or skipped.'
        WHERE status IN ('waiting','not_sent','queued','retry','blocked')""" + untouched + """
          AND event_id IN (SELECT id FROM events WHERE source!='older_invite' AND status='skipped')""" + scope, args)
    stopped_detail = """CASE (SELECT status FROM events WHERE id=event_id)
          WHEN 'failed' THEN 'Not posted because the opening DM failed. Retry the DM first if its cause can be fixed.'
          WHEN 'blocked' THEN 'Not posted because the opening DM needs an Instagram connection update.'
          WHEN 'unknown' THEN 'Not posted because the opening DM result is unconfirmed. Review the conversation; this public reply will not be posted automatically.'
          ELSE 'Not posted because the DM was closed without confirmed acceptance.' END"""
    db.execute("""UPDATE public_replies SET status='not_sent',next_attempt_at=0,
        detail=""" + stopped_detail + """
        WHERE status IN ('waiting','not_sent','queued','retry','blocked')""" + untouched + """
          AND event_id IN (SELECT id FROM events WHERE source!='older_invite' AND message_id IS NULL
            AND status IN ('failed','blocked','unknown','resolved'))
          AND (status!='not_sent' OR detail!=""" + stopped_detail + ')' + scope, args)
    db.execute("""UPDATE public_replies SET status='waiting',
        detail='Waiting for Instagram to accept the opening DM.'
        WHERE status='not_sent'""" + untouched + """
          AND event_id IN (SELECT id FROM events WHERE source!='older_invite' AND message_id IS NULL
            AND status IN ('queued','retry','sending'))""" + scope, args)
    db.execute("""UPDATE public_replies SET status='queued',
        detail='Waiting to reply under the comment.'
        WHERE status IN ('waiting','not_sent')""" + untouched + """
          AND event_id IN (SELECT id FROM events WHERE source!='older_invite'
            AND message_id IS NOT NULL AND status!='skipped')""" + scope, args)
