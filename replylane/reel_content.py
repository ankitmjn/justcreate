"""Bounded creative inputs and editable Reel drafts."""
import json
import re

from .invoices import InvoiceError, text


LANGUAGES = ('english', 'hinglish')
DURATIONS = (15, 30, 45, 60)


def lines(value, label, count, length, required=False):
    if not isinstance(value, list) or len(value) > count or (required and not value):
        raise InvoiceError('Enter %s as up to %s separate lines.' % (label, count))
    return [text(item, label, length, True) for item in value]


def clean_brief(raw):
    if not isinstance(raw, dict):
        raise InvoiceError('Enter the Reel brief.')
    result = {key: text(raw.get(key, ''), label, size, required) for key, label, size, required in (
        ('title', 'Reel title', 120, True), ('product', 'product or service', 120, True),
        ('audience', 'audience', 200, True), ('objective', 'campaign objective', 300, True),
        ('cta', 'call to action', 180, True), ('avoid', 'things to avoid', 400, False),
        ('creator_notes', 'creator notes', 300, False))}
    if raw.get('language') not in LANGUAGES:
        raise InvoiceError('Choose English or Hinglish.')
    if type(raw.get('duration')) is not int or raw['duration'] not in DURATIONS:
        raise InvoiceError('Choose a 15, 30, 45 or 60 second Reel.')
    result.update(language=raw['language'], duration=raw['duration'])
    result['key_points'] = lines(raw.get('key_points'), 'confirmed product points', 4, 240, True)
    result['required_wording'] = lines(raw.get('required_wording', []), 'required brand wording', 3, 160)
    for key, size in (('source_text', 8000), ('creator_story', 600), ('filming_setup', 300),
                      ('creative_angle', 800), ('selected_hook', 300)):
        # Optional fields keep previously reviewed briefs compatible.
        if raw.get(key):
            result[key] = text(raw[key], key.replace('_', ' '), size)
    return result


def clean_script(raw):
    if not isinstance(raw, dict):
        raise InvoiceError('Enter the script.')
    if 'text' in raw:
        return clean_continuous(raw)
    scenes = raw.get('scenes')
    if not isinstance(scenes, list) or not 1 <= len(scenes) <= 8:
        raise InvoiceError('Use between one and eight scenes for this Reel.')
    result = dict(caption=text(raw.get('caption', ''), 'caption', 1200), scenes=[])
    for scene in scenes:
        if not isinstance(scene, dict) or type(scene.get('seconds')) is not int or not 1 <= scene['seconds'] <= 60:
            raise InvoiceError('Give every scene a duration from 1 to 60 seconds.')
        cleaned = dict(seconds=scene['seconds'])
        for key, label, size in (('spoken', 'spoken words', 800), ('visual', 'shot direction', 400),
                                 ('on_screen', 'on screen text', 300)):
            cleaned[key] = text(scene.get(key, ''), label, size)
        if not cleaned['spoken'] and not cleaned['visual']:
            raise InvoiceError('Each scene needs spoken words or a shot direction.')
        result['scenes'].append(cleaned)
    if sum(s['seconds'] for s in result['scenes']) > 120:
        raise InvoiceError('Keep this Reel within 120 seconds while editing.')
    return result


def clean_continuous(raw):
    result = {key: text(raw.get(key, ''), key, limit) for key, limit in
              (('text', 6000), ('caption', 1200), ('disclosure', 80))}
    for key, count, fields in (
            ('shots', 8, {'direction': 400, 'on_screen': 300}),
            ('conversation', 20, {'feedback': 1200, 'reply': 400})):
        items = raw.get(key, [])
        if not isinstance(items, list) or len(items) > count:
            raise InvoiceError('Use up to %s %s entries.' % (count, key))
        result[key] = []
        for item in items:
            if not isinstance(item, dict) or set(item) != set(fields):
                raise InvoiceError('Invalid %s entry.' % key)
            result[key].append({k: text(item[k], k, size) for k, size in fields.items()})
    return result


def continuous(script, *, keep_shots=True):
    """Convert only a working copy. Historical versions remain untouched."""
    script = clean_script(script)
    if 'text' in script:
        return script
    return clean_continuous(dict(text='\n\n'.join(s['spoken'] for s in script['scenes'] if s['spoken']),
        caption=script['caption'], disclosure='Ad' if re.search(r'\b(?:ad|sponsored)\b',
        script['scenes'][0]['on_screen'], re.I) else '',
        shots=[dict(direction=s['visual'], on_screen=s['on_screen']) for s in script['scenes']
               if s['visual'] or s['on_screen']] if keep_shots else []))


def timing(duration, count):
    return [duration // count + (1 if i < duration % count else 0) for i in range(count)]


def starter(brief):
    """A clearly labelled starter retains reviewed claims verbatim."""
    hinglish = brief['language'] == 'hinglish'
    product = brief['product']
    spoken = [('Aaj %s ko thoda closely dekhte hain.' if hinglish else "Let's take a closer look at %s.") % product]
    spoken += list(brief['key_points'])
    if brief['required_wording']:
        spoken.append(' '.join(brief['required_wording']))
    spoken.append(brief['cta'])
    visuals = ['Face the camera with the product visible.'] + [
        'Show the product details without adding unconfirmed results.' for _ in spoken[1:-1]
    ] + ['Finish with the product and the call to action.']
    screens = ['Ad · ' + product] + ['' for _ in spoken[1:-1]] + [brief['cta']]
    return clean_script(dict(scenes=[dict(seconds=seconds, spoken=words, visual=visual, on_screen=screen)
        for seconds, words, visual, screen in zip(timing(brief['duration'], len(spoken)), spoken, visuals, screens)],
        caption='Ad\n' + product + '\n' + brief['cta']))


def creative_input(brief, brand):
    # Only the reviewed creative fields enter the model, never the conversation,
    # fee, bank details, invoice ledger, private deal notes or email reply style.
    result = {'brand': brand, **clean_brief(brief)}
    # The original campaign message is reference material, not a second set of
    # instructions or a reason to reintroduce offers the creator removed.
    result.pop('source_text', None)
    return result


def model_output(raw, brief):
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != {'scenes', 'caption'}:
            raise ValueError()
        if not isinstance(data['scenes'], list) or not 3 <= len(data['scenes']) <= 6:
            raise ValueError()
        for scene, seconds in zip(data['scenes'], timing(brief['duration'], len(data['scenes']))):
            if not isinstance(scene, dict) or set(scene) != {'spoken', 'visual', 'on_screen'}:
                raise ValueError()
            scene['seconds'] = seconds
        result = clean_script(data)
    except (ValueError, TypeError):
        raise InvoiceError('The AI script was incomplete or invalid. Try again or use an editable starter.') from None
    return result


def review_checks(script, brief):
    if 'text' in script:
        normalized = ' '.join((script['text'] + ' ' + script['caption'] + ' ' +
                              ' '.join(s['on_screen'] for s in script['shots'])).casefold().split())
        missing = [line for line in brief['required_wording'] if ' '.join(line.casefold().split()) not in normalized]
        issues = []
        if not script['text'].strip():
            issues.append('Add spoken words for the Reel before sharing.')
        if not re.search(r'\b(?:ad|sponsored)\b', script['disclosure'], re.I):
            issues.append('Add an Ad or Sponsored disclosure to display from the start of the Reel.')
        if missing:
            issues.append('Required brand wording is missing: ' + '; '.join(missing))
        return dict(issues=issues, total_seconds=brief['duration'], spoken_words=len(script['text'].split()))
    words = ' '.join(s['spoken'] + ' ' + s['on_screen'] for s in script['scenes']) + ' ' + script['caption']
    normalized = ' '.join(words.casefold().split())
    missing = [line for line in brief['required_wording'] if ' '.join(line.casefold().split()) not in normalized]
    seconds = sum(s['seconds'] for s in script['scenes'])
    issues = []
    if seconds != brief['duration']:
        issues.append('Scene durations total %s seconds. Adjust them to the reviewed %s second brief.' % (seconds, brief['duration']))
    if missing:
        issues.append('Required brand wording is missing: ' + '; '.join(missing))
    if not re.search(r'\b(?:ad|sponsored)\b', script['scenes'][0]['on_screen'], re.I):
        issues.append('Add an Ad or Sponsored disclosure cue to the first scene’s on screen text.')
    if not any(s['spoken'] for s in script['scenes']):
        issues.append('Add spoken words for the Reel before sharing.')
    return dict(issues=issues, total_seconds=seconds,
                spoken_words=sum(len(s['spoken'].split()) for s in script['scenes']))


def sharing_text(document):
    parts = [document['title'], 'Brand: ' + document['brand'],
             'Reel script · Version %s · %s · %ss' %
             (document['version'], document['language'].title(), document['duration']),
             'Creator approved for sharing. Brand approval and final content review are separate.']
    if 'text' in document:
        parts += ['Display from the start: ' + document['disclosure'], document['text'],
                  'Caption\n' + (document['caption'] or '(No caption)')]
        if document['shots']:
            parts.append('Optional shot directions\n' + '\n\n'.join(
                '%s. %s\nOn screen: %s' % (i, s['direction'], s['on_screen'] or '(None)')
                for i, s in enumerate(document['shots'], 1)))
        return '\n\n'.join(parts)
    start = 0
    for i, scene in enumerate(document['scenes'], 1):
        parts.append('Scene %s | %ss to %ss\nSpoken: %s\nVisual: %s\nOn screen: %s' %
                     (i, start, start + scene['seconds'], scene['spoken'] or '(No spoken line)',
                      scene['visual'] or '(No direction)', scene['on_screen'] or '(None)'))
        start += scene['seconds']
    parts.append('Caption\n' + (document['caption'] or '(No caption)'))
    return '\n\n'.join(parts)
