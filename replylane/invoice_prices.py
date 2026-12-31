"""Read monetary meaning around numbers in ordinary billing conversations.

Amounts must occur in a price statement. Counts, dates, identifiers and payment
instalments are not fees. Every returned price retains its original source.
"""
import re
from decimal import Decimal


SMALL = dict(zip('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split(), range(20)))
TENS = dict(zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(), range(20, 100, 10)))
SCALES = {'thousand': 1000, 'grand': 1000, 'lakh': 100000, 'lakhs': 100000, 'lac': 100000,
          'lacs': 100000, 'million': 1000000, 'crore': 10000000, 'crores': 10000000}
WORD = r'(?:' + '|'.join([*SMALL, *TENS, 'hundred', *SCALES]) + r')\b'
WORDS = WORD + r'(?:[ \t-]+(?:and[ \t]+)?' + WORD + r')*'
DIGITS = r'\d(?:[\d,]*\d)?(?:\.\d+)?(?:[ \t]*(?:k|thousand|grand|lakhs?|lacs?|million|crores?)\b)?(?:/-)?'
NUMBER = re.compile(r'(?<![\w./])(?P<currency>INR\s*|Rs\.?\s*|₹\s*)?'
                    r'(?P<number>' + DIGITS + '|' + WORDS + r')'
                    r'(?P<rupees>[ \t]*(?:rupees?|INR)\b)?(?!\w|\.\d|/(?!\s*months?\b))', re.I)
COUNT = r'(?:\d{1,3}|' + '|'.join([*SMALL, *TENS]) + r'|a|an)'
FORMAT = r'(?:(?:instagram|youtube|ig|non[ -]collab|collab|dedicated|integrated|ugc)\s+)*(?:content creation|(?:video )?production|(?:video )?editing|consulting|photography|(?:ad|advertising|usage) rights?(?:\s+renewal)?|reels?|stories|story|posts?|videos?|shoots?|appearances?)\b'
SCOPE_PART = r'(?:(?:' + COUNT + r')\s*(?:x\s*)?)?' + FORMAT
SCOPE = re.compile(r'\b' + SCOPE_PART + r'(?:\s*(?:and|\+)\s*' + SCOPE_PART + r')*'
                   r'(?:\s+(?:with|including)\s+(?:ad|advertising|usage)\s+rights?'
                   r'(?:\s+for\s+\d+\s+(?:days?|months?))?)?', re.I)
MONEY_CONTEXT = re.compile(
    r'\b(?:pay|paying|payment|paid|charge|charging|charges|fee|cost|budget|rate|commercials|'
    r'offer|offering|quote|quoted|total|package|settle|settled|agree|agreed|'
    r'lock|locked|final|finalize|finalise|finalized|finalised|fixed|deal|payout|confirm|confirmed|remuneration)\b|'
    r"\b(?:let['’]s do|make that|go ahead (?:at|with)|proceed (?:at|with)|"
    r'(?:invoice|bill)\s+(?:for|of)|comes to|works out to|all in|can do|could do|'
    r"(?:we|i)['’]ll do|make it|okay with|fine with|close (?:this |it |the deal )?(?:at|for))\b", re.I)
NOT_MONEY_AFTER = re.compile(
    r'^\s*(?:%|percent\b|(?:k\s+)?(?:followers?|views?|likes?|subscribers?|impressions?|'
    r'people|days?|weeks?|months?|years?|hours?|minutes?|seconds?|reels?|stories|story|'
    r'posts?|videos?|deliverables?|frames?|revisions?)\b|(?:st|nd|rd|th)\b|'
    r'(?:am|pm)\b|[:/])', re.I)
METRIC_BEFORE = re.compile(r'\b(?:followers?|views?|likes?|subscribers?|impressions?|reach|'
                           r'account|phone|mobile|call|whatsapp|invoice\s+(?:number|no)|order\s+(?:number|no)|gstin|pin\s*code)'
                           r'\s*(?:(?:count|number|no\.?|is|are|was|has|of|at)\s*|[:=#-]\s*)*$', re.I)
MONTH = r'(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)'
MONTHLY = re.compile(r'^\s*(?:/\s*|per\s+|a\s+|each\s+)months?\b', re.I)
PARTIAL = r'(?:advance|deposit|balance|instalment|installment|reimbursement|travel|gst|tds|tax|discount|deduction)'
PAST = re.compile(r'\b(?:originally|previously|earlier|initially|used to|had quoted|instead of|not)\b[^,;.!?]*$', re.I)


def number_value(raw, numeric_amount):
    raw = raw.lower().strip()
    if raw[0].isdigit():
        match = re.fullmatch(r'(.+?)\s*(grand|lacs?|million|crores?)', raw)
        if match:
            base = numeric_amount(match[1])
            value = Decimal(base) * SCALES[match[2]] if base else 0
            return format(value, 'f') if 0 < value <= 100_000_000 else None
        return numeric_amount(raw)
    tokens = raw.replace('-', ' ').split()
    if not tokens or tokens[0] == 'and' or tokens[-1] == 'and':
        return None

    def under_hundred(part):
        if len(part) == 1:
            return SMALL.get(part[0], TENS.get(part[0]))
        if len(part) == 2 and part[0] in TENS and part[1] in SMALL and 0 < SMALL[part[1]] < 10:
            return TENS[part[0]] + SMALL[part[1]]
        return None

    def group(part):
        if 'hundred' in part:
            if len(part) < 2 or part[1] != 'hundred' or part[0] not in SMALL or not 0 < SMALL[part[0]] < 10:
                return None
            tail = part[2:]
            if tail[:1] == ['and']:
                tail = tail[1:]
            rest = under_hundred(tail) if tail else 0
            return SMALL[part[0]] * 100 + rest if rest is not None else None
        return under_hundred(part)

    total, chunk, last_scale = 0, [], 100_000_001
    for token in tokens:
        if token in SCALES:
            value = group(chunk)
            if value is None or not value or SCALES[token] >= last_scale:
                return None
            total += value * SCALES[token]
            last_scale, chunk = SCALES[token], []
        elif token == 'and' and not chunk and total:
            continue
        else:
            chunk.append(token)
    value = group(chunk) if chunk else 0
    if value is None or (last_scale != 100_000_001 and value >= last_scale):
        return None
    total += value
    return str(total) if 0 < total <= 100_000_000 else None


def scope_for(sentence, token):
    scopes = list(SCOPE.finditer(sentence))
    before = [s for s in scopes if s.end() <= token.start()]
    after = [s for s in scopes if s.start() >= token.end()]
    left = before[-1] if before else None
    right = after[0] if after else None
    # A scope immediately following "for/per/a" belongs to this amount.
    if right and re.fullmatch(r'\s*(?:for|per|each|a|an)\s*(?:the\s+)?', sentence[token.end():right.start()], re.I):
        scope = right
    else:
        scope = left or right
    if not scope:
        return '', 1, False
    text = scope[0]
    bundled = bool(re.search(r'\band\b|\+', text, re.I))
    tail = sentence[token.end():]
    unit = bool(re.match(r'\s*(?:each\b|per\b|a\s+' + FORMAT + ')', tail, re.I)
                or re.search(r'\bper\s+' + FORMAT + r'\s*(?:is|at|:)?\s*$', sentence[:token.start()], re.I))
    quantity = 1
    count = re.match(r'(' + COUNT + r')\s', text, re.I)
    if unit and not bundled and count:
        quantity = int(count[1]) if count[1].isdigit() else SMALL.get(count[1].lower(), TENS.get(count[1].lower(), 1))
        text = text[count.end():]
    elif unit and not bundled:
        # "5k per reel for two reels" gives the rate first, then its quantity.
        found_kind = re.search(r'reel|stor|post|video|shoot|appearance', text, re.I)
        kind = found_kind[0].lower() if found_kind else re.escape(text.lower())
        counts = set()
        for other in scopes:
            if re.search(kind, other[0], re.I):
                match = re.match(r'(' + COUNT + r')\s', other[0], re.I)
                if match:
                    counts.add(int(match[1]) if match[1].isdigit() else SMALL.get(match[1].lower(), TENS.get(match[1].lower(), 1)))
        quantity = next(iter(counts)) if len(counts) == 1 else 0 if counts else 1
    if unit and re.search(COUNT + r'\s*(?:or|to|[-–—])\s*' + COUNT + r'\s+' + FORMAT, sentence, re.I):
        quantity = 0
    return text, quantity, unit and not bundled


def monthly_scope(sentence, token, numeric_amount):
    """A monthly rate needs a stated, whole month count, never a guessed period."""
    description, _, _ = scope_for(sentence, token)
    durations = list(re.finditer(r'(?<![\w.])(' + DIGITS + '|' + WORDS + r'|an?)\s+months?\b', sentence, re.I))
    counts = set()
    for duration in durations:
        raw = duration[1].lower()
        value = '1' if raw in ('a', 'an') else number_value(raw, numeric_amount)
        prefix = sentence[:duration.start()]
        uncertain = re.search(r'\b(?:about|around|roughly|approximately|up to|at least|over|under)\s*$|[-−]\s*$|'
                              r'\b' + COUNT + r'\s+(?:or|to|and)\s*$', prefix, re.I)
        if not value or uncertain or Decimal(value) != int(Decimal(value)) or not 1 <= Decimal(value) <= 999:
            return description, 0, True
        counts.add(int(Decimal(value)))
    if len(counts) != 1 or not description:
        return description, 0, True
    day = r'\d{1,2}\s*' + MONTH + r'(?:[ \t]+\d{4})?'
    period = re.search(r'\b(' + day + r')[ \t]*(?:[-–—]|to|until|through)[ \t]*(' + day + r')\b', sentence, re.I)
    description += ' (per month)'
    if period:
        description += ', ' + period[1] + ' to ' + period[2]
    return description, next(iter(counts)), True


def conversational_prices(source, numeric_amount, money_labels):
    candidates, quotes, handled, warnings = [], [], set(), []
    blocked = False
    for line in source.splitlines():
        # Labelled fields already have exact validation in the invoice parser.
        if re.match(r'^\s*(?:' + money_labels + r')\s*(?::|=|\s[-–—])', line, re.I):
            continue
        if re.search(r'\b(?:INR|Rs)\b|₹', line, re.I):
            handled.add(line)
        sentences = re.split(r'(?<=[!?;])\s+|(?<!\d)(?<!Rs)(?<!rs)\.(?=\s|$)', line)
        for sentence in sentences:
            tokens = list(NUMBER.finditer(sentence))
            for index, token in enumerate(tokens):
                before = sentence[:token.start()]
                after = sentence[token.end():]
                nearby_before = before[-90:]
                scoped = bool(SCOPE.search(sentence))
                explicit = bool(token['currency'] or token['rupees'] or token['number'].endswith('/-'))
                monthly = bool(MONTHLY.match(after))
                context = bool(MONEY_CONTEXT.search(nearby_before) or
                               (monthly and scoped) or
                               re.match(r'\s*(?:is\s+)?(?:final|locked|agreed|confirmed|fine|okay|ok|all in|in total|in cash|total|works?\b|sounds good|be okay|for\b|per\b|each\b)', after, re.I) or
                               (scoped and re.search(r'\b(?:for|at)\s*(?:just\s*)?$|@\s*$|' + FORMAT + r'\s*$', before, re.I)))
                if not explicit and not context:
                    continue
                handled.add(line)
                if ((NOT_MONEY_AFTER.search(after) and not monthly) or re.match(r'^\s*' + FORMAT, after, re.I) or METRIC_BEFORE.search(nearby_before) or
                    re.search(MONTH + r'\s*$', before, re.I) or re.match(r'\s*' + MONTH + r'\b', after, re.I) or
                    re.search(r'\d[/:.-]\s*$', before) or re.match(r'\s*[-/:]\d', after)):
                    continue
                left = sentence[tokens[index - 1].end():token.start()] if index else before
                right = sentence[token.end():tokens[index + 1].start()] if index + 1 < len(tokens) else after
                if re.match(r'\s*(?:point\b|and\s+(?:a\s+)?half\b|bucks\b)', after, re.I):
                    blocked = True
                    continue
                approximate = re.search(r'\b(?:about|around|roughly|approximately|up to|starting (?:at|from)|at least|more than|less than|under|over|between)\s*$', left, re.I)
                if approximate or (index and re.fullmatch(r'\s*(?:to|or|[-–—])\s*', left, re.I)):
                    blocked = True
                    continue
                if index and re.fullmatch(r'\s*and\s*', left, re.I) and re.search(r'\bbetween\s*$', sentence[:tokens[index - 1].start()], re.I):
                    blocked = True
                    continue
                partial = (re.search(r'\b' + PARTIAL + r'\s*(?:payment\s*)?(?:is|of|at|:|=|will be|would be)?\s*$', left, re.I) or
                           re.match(r'\s*(?:(?:as|in|towards|for)\s+(?:an?\s+|the\s+)?)?' + PARTIAL + r'\b', right, re.I))
                instalment = (re.search(r'\b(?:advance|deposit|balance|now)\b', before, re.I) and
                              re.match(r'\s*(?:after|on|upon|once)\s+(?:posting|publication|delivery|approval)\b', after, re.I))
                if re.match(r'\s*now\b.*\band\b', after, re.I) and index + 1 < len(tokens):
                    instalment = True
                if partial or instalment:
                    warnings.append('Advance, balance, tax and other adjustments are not used as the campaign fee.')
                    continue
                if PAST.search(left) and re.search(r'\b(?:but|instead|now|final|agreed|settled|locked)\b', sentence[token.end():], re.I):
                    continue
                if re.search(r"\b(?:not|cannot|can['’]t|unconfirmed|unavailable|rejected)\b[^,;.!?]*$", left, re.I):
                    blocked = True
                    continue
                value = number_value(token['number'], numeric_amount)
                if value is None or re.search(r'[-−]\s*$', before):
                    blocked = True
                    continue
                description, quantity, unit = monthly_scope(sentence, token, numeric_amount) if monthly else scope_for(sentence, token)
                if not 1 <= quantity <= 999:
                    if monthly:
                        warnings.append('A monthly rate needs a clear service and number of months. Confirm the renewal period before using the fee.')
                    blocked = True
                    continue
                candidates.append({'description': description, 'quantity': quantity, 'unit_price': value,
                                   'unit': unit, 'quote': line,
                                   'total': bool(re.search(r'\b(?:total|altogether)\b', left, re.I) or
                                                 re.match(r'\s*(?:in\s+)?total\b', right, re.I))})
                quotes.append(line)
    # Repeated representations of the same quote add no second price.
    distinct = {}
    for item in candidates:
        key = (item['description'].casefold(), item['quantity'], Decimal(item['unit_price']), item['unit'], item['total'])
        distinct.setdefault(key, item)
    candidates = list(distinct.values())
    totals = [item for item in candidates if item['total']]
    components = [item for item in candidates if not item['total']]
    if totals and components:
        # Check a supplied total, but never invent or add a total as another item.
        expected = sum(Decimal(item['unit_price']) * item['quantity'] for item in components)
        if all(Decimal(item['unit_price']) == expected for item in totals):
            candidates = components
        else:
            blocked = True
    if len(candidates) > 1:
        descriptions = [item['description'].casefold() for item in candidates]
        independent = (all(descriptions) and len(set(descriptions)) == len(descriptions) and
                       not any(re.search(r'\b(?:or|either|between)\b', item['quote'], re.I) for item in candidates))
        if not independent:
            # Repeating the same fee in a sentence is fine; alternatives are not.
            if len({Decimal(item['unit_price']) for item in candidates}) == 1 and all(not item['unit'] for item in candidates):
                candidates = candidates[:1]
            else:
                blocked = True
    if blocked:
        warnings.append('The message contains an unclear or conflicting price. Confirm the agreed fee manually.')
    return {'items': [] if blocked else candidates, 'blocked': blocked, 'handled_lines': handled,
            'quotes': list(dict.fromkeys(quotes)), 'warnings': list(dict.fromkeys(warnings))}
