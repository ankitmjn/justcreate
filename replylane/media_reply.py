"""Ground reply wording in saved creator facts and explicit enquiry signals."""
import re
from decimal import Decimal

from .campaign_filter import FEE_AMOUNT, PRICE_EXCHANGE, RATE_REQUEST, RATE_TERMS, visible_text
from .media_kit import DEFAULT_PREFERENCES, RATE_LABELS
from .reply_budget import compare_budget, read_offer


REEL_FORMATS = ('instagram_collab_reel', 'instagram_non_collab_reel')
REPLY_REVISION = 7
REEL_TYPE = r'(?:non[\s-]*)?collab(?:oration|orative)?'
REEL_PATTERN = re.compile(
    r'\b(?:(?P<quantity>one|two|three|four|five|\d+)\s+)?'
    r'(?:(?:instagram|ig)\s+)?(?:(?P<prefix>' + REEL_TYPE + r')\s+)?'
    r'(?:(?:instagram|ig)\s+)?reels?\b'
    r'(?:\s*(?:\(\s*)?(?P<suffix>' + REEL_TYPE +
    r'|(?:with|without)\s+(?:a\s+)?collab(?:oration)?)(?!\w))?', re.I)


def reel_scopes(message):
    scopes = []
    for match in REEL_PATTERN.finditer(visible_text(message)):
        scope = (match['prefix'] or match['suffix'] or '').lower()
        # "A Reel collaboration" describes a project, not necessarily a joint post.
        if not match['prefix'] and scope == 'collaboration' and '(' not in match[0]:
            scope = ''
        kind = ('instagram_non_collab_reel' if scope.startswith(('non', 'without')) else
                'instagram_collab_reel' if scope else 'instagram_reel')
        scopes.append((kind, match['quantity']))
    return scopes


CONTACT_FIELD = re.compile(
    r'\b(?P<city>(?:current\s+|base\s+)?city|(?:current|base|your)\s+location)'
    r'\b|\b(?P<phone>(?:contact|mobile|phone|whats\s*app)(?:\s+phone)?\s*(?:number\b|no\b|#)'
    r'|your\s+number\b(?!\s+of)|your\s+(?:mobile|phone|whats\s*app)\b(?=\s*(?:$|,|please\b)))', re.I)
CONTACT_REQUEST = re.compile(
    r"\b(?:share|send|provide|confirm|mention|tell\s+(?:me|us)|let\s+(?:me|us)\s+know|"
    r"help\s+(?:me|us)\s+with|(?:can|could|may)\s+(?:i|we)\s+(?:get|have|know)|"
    r"what(?:['’]s|\s+(?:is|are))|we\s+need|please\s+include)\b", re.I)


def current_text(message):
    """Ignore signatures, links and quoted mail when looking for new requests or offers."""
    return re.split(r'(?im)^[ \t]*(?:>+|on .{1,300} wrote:|[- ]*original message[- ]*$|--[ \t]*$|'
                    r'(?:best regards|kind regards|regards|sincerely)[,!]?[ \t]*\r?$)', visible_text(message), 1)[0]


def requested_contacts(message):
    text = current_text(message)
    # Keep a list of requested fields with its lead in, without joining unrelated lines.
    text = re.sub(r'(?:[:,][ \t]*)?\r?\n[ \t]*(?:\d+[.)]|[•*-])[ \t]+', ', ', text)
    requested = set()
    for clause in re.split(r"[.!?;\n]+|,\s*(?=not\b|no need\b|without\b|don['’]t\b|do not\b)", text.lower()):
        if re.search(r"\b(?:don['’]t|do not|no need|not|without|avoid|never)\b", clause):
            continue
        if re.search(r'\b(?:where are you (?:currently )?(?:based|located)|'
                     r'(?:which|what) city (?:are you|do you live)|where do you live)\b', clause):
            requested.add('city')
        for field in CONTACT_FIELD.finditer(clause):
            lead = clause[max(0, field.start()-140):field.start()]
            tail = clause[field.end():]
            if re.search(r"\b(?:our|my|their|his|her|(?!what['’]s)\w+['’]s|(?:to|at|on|via)(?: the| your)?)\s*$", lead):
                continue
            if re.match(r'\s*(?:is\b|[:=\-]?\s*[+(]?\d)', tail):
                continue
            if CONTACT_REQUEST.search(lead) or re.match(r'\s*please\b', tail):
                requested.add(field.lastgroup)
    return requested


def is_gifted(terms):
    # Negating barter or gifting is common in enquiries for paid work.
    terms = re.sub(r"\b(?:no|not|isn['’]t|aren['’]t)\s+(?:an?\s+)?(?:barter|gifted|gifting|unpaid)\b",
                   ' ', terms, flags=re.I)
    return bool(re.search(r'\b(?:barter|gifted|gifting|complimentary|unpaid|product[ -]only|'
                          r'in\s+(?:exchange|return)\s+for(?!\s+' + FEE_AMOUNT + r'))\b', terms, re.I)
                and not re.search(r'\b(?:paid\s+campaign|paid\s+collaboration|offer\s+(?:[$₹€£]|INR|USD))',
                                  terms, re.I))


def signals(message):
    source = current_text(message)
    has = lambda pattern: bool(re.search(pattern, source, re.I))
    # Remove only exchanges for money. A separate offer of goods still counts.
    terms, exchange = PRICE_EXCHANGE.subn(' ', source)
    rates = bool(exchange or RATE_REQUEST.search(source) or has(r'\byour\s+' + RATE_TERMS) or
                 has(r'\b(?:share.{0,30}commercials|pricing|how\s+much\s+(?:do\s+you|would\s+you|for))\b'))
    media_kit = has(r'\bmedia\s+kit\b')
    usage = has(r'\b(?:ad\s+rights|usage\s+rights|paid\s+usage|whitelisting|licensing|boosting)\b')
    gifted = is_gifted(terms)
    event = has(r'\b(?:event|launch\s+party|invite\s+you\s+to\s+visit|host\s+you|venue|restaurant\s+visit)\b')
    visit = has(r'\b(?:store|shop|caf[eé]|restaurant|salon|studio)\s+visit\b|\bvisit\s+(?:our|the|a)\s+(?:store|shop|caf[eé]|restaurant|salon|studio)\b')
    affiliate = has(r'\b(?:affiliate|commission.only|commission.based)\b')
    formats = []
    if has(r'\bugc\b'):
        formats.append('ugc_video')
    else:
        if has(r'\breels?\b') and not has(r'\bfacebook\b'):
            formats.extend(dict.fromkeys(kind for kind, _ in reel_scopes(source)))
        if has(r'\b(?:story|stories)\b') and not has(r'\b(?:facebook|snapchat)\b'):
            formats.append('instagram_story')
        if has(r'\b(?:instagram|ig)\s+posts?\b'):
            formats.append('instagram_post')
        if has(r'\byoutube\s+videos?\b'):
            formats.append('youtube_video')
    # A location visit accompanying content is not a standalone appearance.
    if visit:
        event = not formats
    if event:
        formats.append('event')
    kind = ('usage' if usage else 'media_kit' if media_kit else 'rates' if rates else
            'affiliate' if affiliate else 'gifted' if gifted else 'event' if event else 'paid')
    return dict(kind=kind, rates=rates or media_kit, usage=usage, gifted=gifted,
                rate_options=rates and bool(exchange or has(r'\b(?:commercials|rate\s*card)\b')),
                event=event, visit=visit, affiliate=affiliate, formats=formats)


def rate_label(rate):
    quantity = rate['quantity']
    label = RATE_LABELS[rate['format']]
    if quantity != 1:
        label = {'Instagram Story': 'Instagram Stories', 'Day of usage rights': 'Days of usage rights'}.get(label, label + 's')
    return f'{quantity} {label}'


def price(rate, currency, *, currency_code=False):
    number = format(Decimal(rate['amount']), ',.2f')
    prefix = '₹' if currency == 'INR' and not currency_code else currency + ' '
    return prefix + (number[:-3] if number.endswith('.00') else number)


def quantities_for(kind, message):
    words = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5}
    units = {'instagram_story': r'(?:instagram\s+)?(?:story|stories)',
             'instagram_post': r'(?:instagram|ig)\s+posts?', 'youtube_video': r'youtube\s+videos?',
             'ugc_video': r'ugc\s+videos?', 'event': r'event\s+appearances?'}
    if kind in (*REEL_FORMATS, 'instagram_reel'):
        quantities = [number for scope, number in reel_scopes(message) if scope == kind and number]
    else:
        quantities = re.findall(r'\b(one|two|three|four|five|\d+)\s+' +
                                units.get(kind, r'(?!)') + r'\b', message, re.I)
    return {words[n.lower()] if n.lower() in words else int(n) for n in quantities if len(n) < 10}


def choose_rates(candidates, message):
    """Do not choose between multiple prices for the same content scope."""
    selected, ambiguous = [], False
    for kind in dict.fromkeys(r['format'] for r in candidates):
        options = [r for r in candidates if r['format'] == kind]
        if len(options) > 1:
            quantities = quantities_for(kind, message)
            if len(quantities) == 1:
                options = [r for r in options if r['quantity'] in quantities]
        if len(options) == 1:
            selected.append(options[0])
        else:
            ambiguous = True
    return selected[:2], ambiguous


def reel_options(rates, message):
    """Offer named alternatives for the same quantity, never a combined price."""
    quantities = quantities_for('instagram_reel', message)
    if not quantities and not re.search(r'\breels\b', message, re.I):
        quantities = {1}
    if len(quantities) != 1:
        return []
    return [r for r in rates if r['format'] in REEL_FORMATS and r['quantity'] in quantities]


def budget_check(message, kit):
    text = current_text(message)
    offer = read_offer(text, kit['currency'])
    if offer is None:
        return None
    text = re.sub(r'(?im)^[ \t]*(?:reference|example|sample)\s+(?:reel|video|post)\s*:.*$', '', text)
    match = signals(text)
    if match['gifted'] or match['affiliate'] or match['event']:
        return None
    if match['usage'] and re.search(r'\b(?:existing|previously posted|renewal|extension|rights only)\b', text, re.I):
        return None
    formats = match['formats']
    if 'ugc_video' in formats:
        # A mixed brief cannot be priced as an exact UGC only package.
        remainder = re.sub(r'\bugc\s+(?:videos?|reels?)\b', '', text, flags=re.I)
        formats += [f for f in signals(remainder)['formats'] if f != 'ugc_video']
    scopes = {}
    for kind in formats:
        counts = quantities_for(kind, text)
        if len(counts) == 1:
            scopes[kind] = next(iter(counts))
        elif counts or re.search(r'\b(?:videos|reels|posts|stories)\b', text, re.I):
            scopes[kind] = None
        else:
            scopes[kind] = 1
    if re.search(r'\b(?:each|per\s+(?:\w+\s+)?(?:reel|video|post|story))\b', text, re.I):
        if len(scopes) != 1:
            return None
        scopes = dict.fromkeys(scopes, 1)
    if not scopes and re.search(r'\b(?:videos?|shorts?|tiktoks?)\b', text, re.I):
        # A video on another platform is comparable, never an exact UGC match.
        scopes['video'] = None
    value, terms = offer
    return compare_budget(value, kit['rates'], scopes, terms=terms)


def budget_message(check, currency):
    rate = check['reference']
    reference = f"{price(rate, currency)} for {rate_label(rate)}"
    offer = price({'amount': check['offer']}, currency)
    if check['suggest_counter']:
        if check['exact']:
            return f'The brand offered {offer} and is open to negotiation. Your saved rate is {reference}.'
        return (f'The {offer} offer is negotiable. There’s no exact match, so the draft uses '
                f'{reference} only as a reference.')
    if check['exact']:
        return f'The fixed offer of {offer} is below your saved rate of {reference}.'
    return (f'No exact rate matches this request. The fixed offer of {offer} is below half '
            f'your lowest comparable rate ({reference}).')


def punctuate_opening(text):
    text = text.strip()
    return text + '.' if text and text[-1] not in '.!?' else text


def personalize(analysis, message, kit, *, reply_phone=None):
    if not kit.get('version') or not kit.get('use_for_replies') or not analysis.get('is_campaign_request'):
        return dict(analysis)
    match = signals(message)
    prefs = kit['preferences']
    allowed = prefs['collaborations']
    opening = prefs['opening_line'] or {
        'warm': 'Thanks for thinking of me for this collaboration.',
        'concise': 'Thanks for reaching out.',
        'professional': 'Thank you for considering me for this opportunity.'}[prefs['tone']]
    sentences, used, notes = [punctuate_opening(opening)], [], []
    requested = set()
    question = question_kind = ''
    excluded = ('affiliate' if match['affiliate'] and 'affiliate' not in allowed else
                'gifted' if match['gifted'] and 'gifted' not in allowed else
                'event' if match['event'] and 'event' not in allowed else
                'paid' if match['kind'] == 'paid' and 'paid' not in allowed else '')
    check = budget_check(message, kit) if not excluded and 'paid' in allowed else None
    if check and check['suggest_pass']:
        # Saved openings can express interest or invite negotiation, which conflicts with a pass.
        intent = 'pass_fixed_budget'
        sentences = ['Thanks for reaching out.',
                     'I’ll have to pass on this one as the fixed budget is below my usual rates.',
                     'I hope we can work together on a future campaign.']
        used.append('fixed budget')
        notes.append(budget_message(check, kit['currency']))
    elif check and check['suggest_counter'] and prefs['quote_rates'] != 'ask_first':
        intent, question_kind = 'counter_budget', 'counter'
        requested = requested_contacts(message)
        rate = check['reference']
        label = rate_label(rate)
        commercial = price(rate, kit['currency'])
        used.append('rate: ' + label)
        notes.append(budget_message(check, kit['currency']))
        if check['exact']:
            sentences.append(f'My starting rate for {label} is {commercial}, subject to the final scope.')
            question = 'Would you be able to meet that rate?'
        else:
            sentences.append(f'For reference, my starting rate for {label} is {commercial}.')
            question = 'Could you bring the budget for this brief closer to that amount?'
        if match['usage'] and prefs['usage'] == 'separate':
            sentences.append('Usage rights are quoted separately from content creation.')
            used.append('usage preference')
    elif excluded:
        if excluded in ('affiliate', 'gifted') and 'paid' in allowed:
            intent, question_kind = excluded + '_to_paid', 'budget'
            sentences.extend(["I’m currently prioritizing paid collaborations.",
                              'Is there a fixed campaign budget available?'])
        else:
            intent = 'decline_' + excluded
            label = {'affiliate': 'affiliate partnerships', 'gifted': 'gifted or barter collaborations',
                     'event': 'event appearances', 'paid': 'paid collaborations'}[excluded]
            sentences.append(f'I’m not taking on {label} at the moment.')
        notes.append('Uses your accepted collaboration types.')
    else:
        intent = 'discuss_' + match['kind']
        requested = requested_contacts(message)
        if match['kind'] == 'media_kit':
            intro = f"I’m {kit['name']}"
            if kit.get('headline'):
                intro += ', ' + kit['headline'].rstrip('.')
            elif kit.get('categories'):
                intro += ', and I create content about ' + kit['categories'].rstrip('.')
            sentences.append(intro + '.')
            used.append('creator introduction')
        elif match['event'] and kit.get('location') and not match['usage'] and 'city' not in requested:
            sentences.append(f"I’m based in {kit['location'].rstrip('.')}.")
            used.append('location')
        should_quote = 'paid' in allowed and (prefs['quote_rates'] == 'always' or (prefs['quote_rates'] == 'when_asked' and match['rates']))
        if check and check['suggest_counter']:
            notes.append('The offer is negotiable and below your rates. Your reply settings ask for scope before quoting.')
        elif match['rates'] and prefs['quote_rates'] == 'ask_first':
            notes.append('Your media kit is set to ask for scope before quoting, even when rates are requested. Choose When the brand asks under When to quote rates to include saved commercials.')
        candidates = [r for r in kit['rates'] if r['format'] in match['formats']]
        needs_reel_type = ('instagram_reel' in match['formats'] and
                          not any(kind in match['formats'] for kind in REEL_FORMATS) and
                          any(r['format'] in REEL_FORMATS for r in kit['rates']))
        offer_options = needs_reel_type and match['rate_options'] and match['formats'] == ['instagram_reel']
        brief = current_text(message)
        if offer_options:
            candidates = reel_options(kit['rates'], brief)
        elif needs_reel_type:
            candidates = [r for r in candidates if r['format'] != 'instagram_reel']
            notes.append('Confirm whether the Reel is collab or non collab before quoting its rate.')
        if not match['formats'] and match['rates']:
            candidates = [r for r in kit['rates'] if r['format'] not in ('custom', 'usage')]
        # A package price is never divided into a per-item price or multiplied
        # into an invented campaign total. Quote the saved scope verbatim.
        selected, ambiguous = (choose_rates(candidates, brief)
            if should_quote and not match['gifted'] and not match['affiliate'] else ([], False))
        if ambiguous:
            notes.append('More than one saved package could apply. Choose the appropriate scope before quoting that format.')
        if selected:
            phrases = [price(r, kit['currency']) + ' for ' + rate_label(r) for r in selected]
            scope_note = '.' if match['visit'] and not match['event'] else ', subject to the final scope.'
            separator = ' or ' if offer_options else ' and '
            sentences.append('My starting rates are ' + separator.join(phrases) + scope_note)
            used.extend('rate: ' + rate_label(r) for r in selected)
            notes.append('Starting prices use saved quantities. No campaign total or discount was calculated.')
            if any(r['notes'] for r in selected):
                notes.append('Review the inclusions in your rate card before confirming a quote.')
        elif should_quote and match['formats'] and not candidates:
            notes.append('No saved rate matches this format. The reply asks for scope instead of inventing a price.')
        if match['visit'] and not match['event']:
            notes.append('The saved content rate does not include an unsaved visit or travel fee. Check availability before confirming a date.')
        if match['usage']:
            if prefs['usage'] == 'separate':
                sentences.append('Usage rights are quoted separately from content creation.')
                used.append('usage preference')
            elif prefs['usage'] == 'included':
                notes.append('Your base rate includes agreed usage. Confirm the exact duration and platforms before committing.')
            duration_given = bool(re.search(r'\b\d+\s*(?:day|week|month|year)s?\b|\bperpetual\b', message, re.I))
            question = ('Which platforms would the content run on?' if duration_given
                        else 'Could you share the usage duration and platforms?')
            question_kind = 'usage_platforms' if duration_given else 'usage_scope'
        elif match['event']:
            question = 'Could you share the event date and venue?'
            question_kind = 'event'
        elif match['gifted']:
            question = 'Could you share the product and the content you have in mind?'
            question_kind = 'gifted'
        elif match['affiliate']:
            question = 'Could you share the commission structure and campaign expectations?'
            question_kind = 'affiliate'
        elif needs_reel_type:
            question = 'Would you like a collab Reel or a non collab Reel?'
            question_kind = 'reel_type'
        elif match['visit']:
            question = 'Which date and location do you have in mind so I can check availability for the visit?'
            question_kind = 'visit'
        elif selected:
            question = 'Could you share the campaign brief so I can confirm the scope?'
            question_kind = 'brief'
        elif not match['formats']:
            question = 'Which content formats are you considering for this campaign?'
            question_kind = 'formats'
        else:
            question = 'Could you share the campaign brief and intended usage?'
            question_kind = 'brief_usage'
        # Keep the first response compact, with one easy next question.
        if not requested and len(sentences) < 3 and prefs.get('lead_days') and not match['event'] and not match['usage'] and not match['visit']:
            sentences.append(f"I usually need {prefs['lead_days']} days of production notice.")
            used.append('production notice')
        sentences = sentences[:3]
    if requested:
        city = kit.get('location', '').strip().rstrip('.') if 'city' in requested else ''
        phone = ''
        if city:
            used.append('location')
        elif 'city' in requested:
            notes.append('Add your current city in Media kit to include it in this reply.')
        if 'phone' in requested:
            if prefs.get('use_billing_phone', DEFAULT_PREFERENCES['use_billing_phone']) is True and reply_phone:
                phone = reply_phone()
                if phone:
                    used.append('contact number')
                else:
                    notes.append('Add a phone number in Billing details to include it in this reply.')
            else:
                notes.append('You can include your phone number in Media kit under Private reply preferences.')
        if city and phone:
            sentences.append(f'I’m based in {city} and you can reach me at {phone}.')
        elif city:
            sentences.append(f'I’m based in {city}.')
        elif phone:
            sentences.append(f'You can reach me at {phone}.')
    if question:
        sentences.append(question)
    return {**analysis, 'draft_reply': ' '.join(sentences), 'media_kit_version': kit['version'],
            'drafting_revision': REPLY_REVISION,
            'personalization': {'enquiry_type': match['kind'], 'used': used, 'notes': notes,
                                'budget_check': check,
                                'requested_contacts': sorted(requested),
                                'reply_context': {'intent': intent, 'question': question_kind}},
            'requires_review': True, 'can_auto_send': False,
            'draft_style': 'saved_creator_media_kit'}
