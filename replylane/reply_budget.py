"""Compare explicit fixed and negotiable fees with this workspace's saved rates."""
import re
from decimal import Decimal

from .invoice_extract import amount


VIDEO = {'video', 'instagram_reel', 'instagram_collab_reel', 'instagram_non_collab_reel',
         'ugc_video', 'youtube_video'}
SOCIAL = {'instagram_story', 'instagram_post'}
SYMBOLS = {'₹': 'INR', 'RS': 'INR', 'RS.': 'INR', 'RUPEES': 'INR', 'RUPEE': 'INR',
           '£': 'GBP', '€': 'EUR', '$': 'USD', 'US$': 'USD', 'A$': 'AUD', 'C$': 'CAD'}
CODE = r'(?:INR|USD|GBP|EUR|AED|CAD|AUD|rs\.?|rupees?)'
VALUE = r'\d(?:[\d,]{0,15}\d)?(?:\.\d{1,2})?(?:[ \t]*(?:k|thousand|lakhs?)\b)?'
MONEY = re.compile(
    rf'(?<![\w.,])(?:(?P<prefix>{CODE}|(?:US|A|C)?\$|[₹£€])[ \t]*(?P<value>{VALUE})'
    rf'|(?P<suffix_value>{VALUE})[ \t]*(?P<suffix>{CODE}))(?!\w|[.,]\d)', re.I)
FIXED = r'(?:fixed|firm|non[\s-]?negotiable|final)'
FEE = r'(?:budget|fee|payout|payment|offer|rate|price|compensation|remuneration)'
BEFORE = re.compile(
    rf'\b(?:{FIXED}(?:\s+(?:total\s+)?{FEE})?|(?:maximum|max|capped)\s+{FEE}|'
    rf'{FEE}\s+(?:is\s+)?(?:capped|limited)|hard cap)'
    r'(?:\s+(?:is|of|at|only)){0,3}\s*[:=–—-]?\s*$', re.I)
AFTER = re.compile(
    rf'^\s*(?:/-)?\s*[,(:.–—-]?\s*(?:and\s+)?(?:(?:this|the|our|it)\s+)?(?:{FEE}\s+)?(?:is\s+)?'
    rf'(?:{FIXED}|max(?:imum)?)\b(?!\s+(?:date|deadline|schedule|duration|timeline))', re.I)
SEPARATE_LIMIT = re.compile(
    rf'\b{FEE}\s+is\s+{FIXED}\b|\(\s*{FIXED}(?:\s+{FEE})?\s*\)', re.I)
FLEX = (r'(?:negotiable|flexible|open (?:to|for) (?:negotiations?|negotiating|discussion|counteroffers?)|'
        r'(?:can|could) be (?:increased|revised|negotiated|adjusted)|'
        r'(?:some )?room (?:to negotiate|for negotiation)|(?:some )?flexibility)')
FLEX_BEFORE = re.compile(
    rf'\b(?:{FLEX}\s+{FEE}|{FEE}\s+(?:is\s+)?{FLEX})\s*(?:(?:is|of|at)\s+|[:=-]\s*)?$', re.I)
FLEX_AFTER = re.compile(
    rf'^\s*(?:/-)?(?:\s+for\s+[^.!?,;\n]{{1,55}}(?=[,(]))?\s*[,(:.–—-]?\s*'
    rf"(?:(?:but|and)\s+)?(?:(?:(?:it|this|there)(?:\s+is|['’]s)|we(?:\s+are|['’]re|\s+have))\s+)?"
    rf'(?:(?:slightly|somewhat)\s+)?{FLEX}\b'
    rf'(?!\s+(?:(?:on|with|about|for)\s+)?(?:the\s+)?(?:dates?|deadlines?|timelines?|timings?|schedules?|deliverables?|terms|usage|rights|payment|delivery|location))', re.I)
FLEX_STATEMENT = re.compile(
    rf'\b(?:(?<!your ){FEE}\s+(?:is\s+)?{FLEX}|open to (?:negotiations?|counteroffers?|discussing (?:the )?(?:rates|budget|fee))|'
    rf'(?:some\s+)?room (?:to negotiate|for negotiation)|'
    rf'(?:we\s+)?(?:can|could|willing to)\s+(?:stretch|increase|adjust|revise)\s+(?:(?:our|the|this)\s+)?{FEE}|'
    rf'(?:room|flexibility|flexible)\s+(?:in|on|with)\s+(?:(?:our|the|this)\s+)?{FEE})\b', re.I)
FIRM_TERMS = re.compile(
    r"\b(?:non[\s‑-]?negotiable|(?:not|isn['’]t|aren['’]t) (?:negotiable|flexible|open to (?:negotiations?|counteroffers?))|"
    r"no (?:negotiations?|flexibility|room (?:to negotiate|for negotiation)))\b", re.I)
UNCERTAIN = re.compile(
    r"\b(?:not\s+(?:yet\s+)?(?:fixed|firm|final)|isn['’]t\s+fixed|"
    r"starting (?:at|from)|approximately|tentative|indicative|ballpark|estimated)\b", re.I)
CONFLICTING = re.compile(
    r'\b(?:flexible|flexibility|negotiable|negotiat(?:e|ion|ions)|open to (?:discuss|discussion|revising)|'
    r'can (?:increase|stretch|adjust))\b', re.I)
NOT_CREATOR_FEE = re.compile(
    r'\b(?:advance|deposit|instal+ment|reimbursement|voucher|gift card|product value|'
    r'media spend|ad spend|(?:advertising|ad|travel|boosting) (?:fixed )?(?:budget|allowance)|'
    r'(?:usage(?: rights)?|licensing|editing) (?:fixed )?(?:fee|budget)|'
    r'(?:for|towards) (?:the )?(?:usage rights|licensing|travel|ads|expenses)|'
    r'per (?:view|click|sale|month|day|hour)|'
    r'previously|originally|last time)\b', re.I)


def read_offer(text, currency):
    """Return a single comparable fee and its terms, never infer flexibility from silence."""
    text = FIRM_TERMS.sub('firm', text)
    if UNCERTAIN.search(text):
        return None
    prices = list(MONEY.finditer(text))
    if len(prices) != 1:
        return None
    token = prices[0]
    unit = (token['prefix'] or token['suffix']).upper()
    if SYMBOLS.get(unit, unit) != currency:
        return None
    left, right = text[:token.start()], text[token.end():]
    fixed = BEFORE.search(left) or AFTER.search(right) or SEPARATE_LIMIT.search(right[:100])
    flexible = (FLEX_BEFORE.search(left) or FLEX_AFTER.search(right)
                or FLEX_STATEMENT.search(left[-100:]) or FLEX_STATEMENT.search(right[:130]))
    if fixed:
        if flexible or CONFLICTING.search(text):
            return None
    elif not flexible:
        return None
    # Do not treat a range endpoint, partial payment, or product value as the fee.
    if (NOT_CREATOR_FEE.search(left[-80:] + ' ' + right[:65])
            or re.search(r'(?:\dk?\s*(?:to|or|[-–—])|\b(?:not|from|between|around|about))\s*$', left, re.I)
            or re.match(r'\s*(?:%|\+|(?:to|or|[-–—])\s*\d|(?:per|each)\b\s*\d|[km]\b|million\b)', right, re.I)):
        return None
    value = amount(token['value'] or token['suffix_value'])
    return (Decimal(value), 'fixed' if fixed else 'negotiable') if value else None


def fixed_amount(text, currency):
    offer = read_offer(text, currency)
    return offer[0] if offer and offer[1] == 'fixed' else None


def compare_budget(offer, rates, scopes, *, terms='fixed'):
    """A saved package is only an exact match for its own quantity and format.

    For other scopes, use single items from the same family as a conservative
    reference. Never divide a package, add prices, or infer a quote.
    """
    if offer is None or not scopes:
        return None
    exact = []
    if len(scopes) == 1:
        kind, quantity = next(iter(scopes.items()))
        exact = [r for r in rates if r['format'] == kind and r['quantity'] == quantity]
    if exact:
        # Different prices for one scope may cover different terms.
        if terms == 'negotiable' and len({Decimal(r['amount']) for r in exact}) > 1:
            return None
        choices = exact
    else:
        comparable = set()
        for family in (VIDEO, SOCIAL):
            if family.intersection(scopes):
                comparable.update(family)
        choices = [r for r in rates if r['format'] in comparable and r['quantity'] == 1]
    if not choices:
        return None
    reference = min(choices, key=lambda r: Decimal(r['amount']))
    threshold = Decimal(reference['amount']) if exact else Decimal(reference['amount']) / 2
    low = offer < threshold
    return {'offer': format(offer, 'f'), 'exact': bool(exact), 'terms': terms,
            'suggest_pass': low and terms == 'fixed',
            'suggest_counter': low and terms == 'negotiable',
            'reference': {key: reference[key] for key in ('format', 'quantity', 'amount')}}
