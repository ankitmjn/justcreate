"""Normalize signed Instagram events before dispatching them to a workspace."""
import hashlib
import logging
import time

log = logging.getLogger(__name__)


def normalize(entry):
    # Keep the envelope account boundary. Never route using an untrusted button ID.
    items = entry.get('messaging')
    items = list(items) if isinstance(items, list) else []
    changes = entry.get('changes')
    changes = changes if isinstance(changes, list) else []
    for change in changes:
        if not isinstance(change, dict) or change.get('field') not in ('messaging_postbacks', 'messages'):
            continue
        value = change.get('value')
        if isinstance(value, dict) and ('postback' in value or 'message' in value):
            items.append(value)
    return dict(entry, messaging=items, changes=changes)


def trace(entry, routed):
    """Keep receipt evidence without storing message text, payloads or user IDs."""
    items = entry.get('messaging', [])
    changes = entry.get('changes', [])
    fields = {'messages', 'messaging_postbacks', 'comments', 'standby', 'messaging_handover'}
    kinds = {c['field'] for c in changes if isinstance(c, dict)
             and isinstance(c.get('field'), str) and c['field'] in fields}
    if entry.get('standby'):
        kinds.add('standby')
    for item in items:
        if not isinstance(item, dict):
            continue
        if 'postback' in item:
            kinds.add('postback')
        elif isinstance(item.get('message'), dict):
            msg = item['message']
            kinds.add('echo' if msg.get('is_echo') else 'quick_reply' if msg.get('quick_reply') else 'message')
        else:
            kinds.add('other')
    if kinds == {'comments'} and routed:
        return
    tag = hashlib.sha256(str(entry.get('id', '')).encode()).hexdigest()[:12]
    log.warning('ig_receipt time=%d account=%s routed=%s types=%s', time.time(), tag, routed,
                ','.join(sorted(kinds)) or 'unrecognized')
