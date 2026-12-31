"""Offline, conservative invoice suggestions. Never issues or saves an invoice."""
import io
import html
import json
import os
import re
import subprocess
import threading
import warnings
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from .invoices import InvoiceError
from .invoice_prices import conversational_prices


MAX_IMAGE = 6 * 1024 * 1024
MAX_UPLOAD = MAX_IMAGE
MAX_TEXT = 12000
OCR_BINARY = Path(__file__).resolve().parents[1] / 'data/invoice-tools/vision-ocr'
EXTRACTION_LOCK = threading.Lock()
LABELS = {
    'client_name': r'bill(?:ed)? to|billing name|legal entity|company name|client name|entity name|invoice in (?:the )?name of',
    'client_address': r'billing address|registered address|company address|address',
    'client_gstin': r'client gstin|gstin|gst(?: number| no\.?)?',
    'campaign': r'campaign(?: name)?|project(?: name)?|brand(?: name)?',
    'description': r'description|deliverables?|particulars|services?',
    'quantity': r'quantity|qty',
    'unit_price': r'unit price|unit rate|rate per (?:reel|story|post|video)',
    'amount': r'(?:agreed|locked) (?:amount|fee|cost)|cost(?: locked| agreed)?|invoice amount|total amount|amount|fee|budget|total|rate',
    'terms': r'payment terms|payout terms|terms',
    'invoice_date': r'invoice date',
    'publication_date': r'publication date|posting date|posted on|live date|publish date',
    'due_date': r'due date|payment due(?: on)?|pay by',
}
ALL_LABELS = '|'.join('(?:%s)' % p for p in LABELS.values())
MONEY_LABELS = '(?:' + LABELS['unit_price'] + ')|(?:' + LABELS['amount'] + ')'
AMOUNT = r'(?:INR\s*|Rs\.?\s*|₹\s*)(\d[\d,]*(?:\.\d+)?\s*(?:k\b|thousand\b|lakhs?\b)?)'
FOREIGN = re.compile(r'\b(?:USD|EUR|GBP|AED|CAD|AUD|JPY|CNY|SGD|NZD|CHF|SAR|QAR|KWD|'
                     r'dollars?|euros?|pounds?|dirhams?|yen|yuan|riyals?|francs?)\b|[$€£¥]', re.I)


def clean_source(value):
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT:
        raise InvoiceError('Paste between 1 and 12,000 characters of billing details.')
    return ''.join(c for c in value if ord(c) >= 32 or c in '\n\t\r').strip()


def read_screenshot(raw):
    if not raw or len(raw) > MAX_IMAGE:
        raise InvoiceError('Choose a PNG, JPG or WebP screenshot smaller than 6 MB.')
    if os.environ.get('INVOICE_OCR_URL'):
        return _server_document(raw, 'image')
    if not OCR_BINARY.is_file():
        raise InvoiceError('Screenshot reading is unavailable on this server. Paste the billing text instead.', 503)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as original:
                if original.format not in ('PNG', 'JPEG', 'WEBP') or original.width * original.height > 20_000_000:
                    raise InvoiceError('Use a PNG, JPG or WebP screenshot up to 20 megapixels.')
                original.load()
                image = ImageOps.exif_transpose(original).convert('RGB')
                image.thumbnail((2800, 4000))
                buffer = io.BytesIO()
                image.save(buffer, format='PNG')
    except (UnidentifiedImageError, OSError, Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise InvoiceError('This image could not be read. Choose a clear PNG, JPG or WebP screenshot.') from None
    try:
        response = subprocess.run(
            ['/usr/bin/sandbox-exec', '-p', '(version 1) (allow default) (deny network*)', str(OCR_BINARY)],
            input=buffer.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=25, env={'PATH': '/usr/bin:/bin', 'LANG': 'en_US.UTF-8'}, check=True)
        if len(response.stdout) > 100000:
            raise ValueError()
        rows = json.loads(response.stdout)
        if not isinstance(rows, list) or any(not isinstance(row.get('text'), str) for row in rows):
            raise ValueError()
        text = '\n'.join(row['text'] for row in rows)
        if not text.strip():
            raise InvoiceError('No readable text was found. Try a clearer screenshot or paste the message.')
        if len(text) > MAX_TEXT:
            raise InvoiceError('This screenshot has too much text. Crop it to the billing details.')
        return text, any(row.get('confidence', 0) < .8 for row in rows)
    except InvoiceError:
        raise
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
        raise InvoiceError('Screenshot reading could not finish. Try a smaller image or paste the message.', 503) from None


def read_pdf(raw):
    if not raw or len(raw) > MAX_UPLOAD:
        raise InvoiceError('Choose a PDF up to 6 MB and 10 pages.')
    if not raw.lstrip().startswith(b'%PDF-'):
        raise InvoiceError('This file is not a readable PDF. Choose a PDF or paste the billing text.')
    if os.environ.get('INVOICE_OCR_URL'):
        return _server_document(raw, 'pdf')
    if not OCR_BINARY.is_file():
        raise InvoiceError('PDF reading is unavailable on this server. Paste the billing text instead.', 503)
    try:
        response = subprocess.run(
            ['/usr/bin/sandbox-exec', '-p', '(version 1) (allow default) (deny network*)', str(OCR_BINARY), '--pdf'],
            input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=50, env={'PATH': '/usr/bin:/bin', 'LANG': 'en_US.UTF-8'}, check=True)
        if len(response.stdout) > 100000:
            raise ValueError()
        rows = json.loads(response.stdout)
        if not isinstance(rows, list) or any(not isinstance(row.get('text'), str) for row in rows):
            raise ValueError()
        text = '\n\n'.join(row['text'] for row in rows).strip()
        if not text:
            raise InvoiceError('No readable text was found in this PDF. Try a clearer copy or paste the billing text.')
        if len(text) > MAX_TEXT:
            raise InvoiceError('This PDF has too much text. Upload only the pages with billing details.')
        return text, any(row.get('confidence', 0) < .8 for row in rows)
    except InvoiceError:
        raise
    except subprocess.CalledProcessError as error:
        messages = {
            3: 'This PDF has too much text. Upload only the pages with billing details.',
            5: 'This PDF could not be read. Try exporting it again or paste the billing text.',
            6: 'This PDF is password protected. Upload an unlocked copy or paste the billing text.',
            7: 'This PDF has more than 10 pages. Upload only the pages with billing details.',
        }
        if error.returncode in messages:
            raise InvoiceError(messages[error.returncode]) from None
        raise InvoiceError('PDF reading could not finish. Try a smaller PDF or paste the billing text.', 503) from None
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
        raise InvoiceError('PDF reading could not finish. Try a smaller PDF or paste the billing text.', 503) from None


def _server_document(raw, kind):
    from .private_service import request_service
    try:
        result = request_service(os.environ['INVOICE_OCR_URL'], '/' + kind, raw, timeout=55)
        errors = {
            'pages': 'This PDF has more than 10 pages. Upload only the pages with billing details.',
            'encrypted': 'This PDF is password protected. Upload an unlocked copy or paste the billing text.',
            'long': 'This document has too much text. Upload only the billing details.',
            'empty': 'No readable text was found. Try a clearer copy or paste the billing text.',
            'invalid': 'This document could not be read. Try exporting it again or paste the billing text.',
        }
        if result.get('error') in errors:
            raise InvoiceError(errors[result['error']])
        text, uncertain = result.get('text'), result.get('uncertain')
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT or type(uncertain) is not bool:
            raise ValueError()
        return text, uncertain
    except InvoiceError:
        raise
    except Exception:
        raise InvoiceError('Document reading could not finish. Try a smaller file or paste the billing text.', 503) from None


def amount(value):
    value = re.sub(r'(?i)\b(?:INR|Rs\.?)\s*|₹|/-', '', value).strip()
    if not re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3})(?:\.\d{1,2})?\s*(?:k|thousand|lakhs?)?', value, re.I):
        return None
    value = value.replace(',', '')
    match = re.fullmatch(r'(\d+(?:\.\d{1,2})?)\s*(k|thousand|lakhs?)?', value, re.I)
    if not match:
        return None
    try:
        number = Decimal(match[1]) * {'k': 1000, 'thousand': 1000, 'lakh': 100000, 'lakhs': 100000}.get((match[2] or '').lower(), 1)
        if 0 < number <= 100_000_000:
            return format(number, 'f')
    except InvalidOperation:
        pass
    return None


def explicit_date(value):
    value = value.strip().rstrip('.')
    value = re.sub(r'(\d)(?:st|nd|rd|th)\b', r'\1', value, flags=re.I)
    for fmt in ('%Y-%m-%d', '%d %B %Y', '%d %b %Y', '%B %d, %Y', '%b %d, %Y', '%B %d %Y', '%b %d %Y'):
        try:
            parsed = datetime.strptime(value, fmt).date()
            return parsed.isoformat() if 2000 <= parsed.year <= 2100 else None
        except ValueError:
            pass
    match = re.fullmatch(r'(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})', value)
    if match and 2000 <= int(match[3]) <= 2100 and (int(match[1]) > 12 or match[1] == match[2]):
        try:
            return datetime(int(match[3]), int(match[2]), int(match[1])).date().isoformat()
        except ValueError:
            pass
    return None


def email_blocks(source):
    """Keep reply bodies separate. Header dates are never invoice dates."""
    text = html.unescape(source).replace('\r\n', '\n').replace('\r', '\n').replace('\\<', '<').replace('\\>', '>')
    text = re.sub(r'\\[ \t]*\r?\n', '\n', text)
    text = re.sub(r'(?m)^[ \t]*(?:>[ \t]*)+', '', text)
    boundary = re.compile(
        r'(?im)^On [^\n]*(?:\n(?!\s*\n)[^\n]*){0,3}?wrote:\s*$'
        r'|^\s*[-_]{2,}\s*(?:Original Message|Forwarded message)\s*[-_]*\s*$'
        r'|^From:\s*[^\n]+\n(?=(?:Sent|Date|To):)')
    bodies = boundary.split(text)
    return [re.sub(r'(?im)^(?:From|Sent|Date|To|Cc|Subject):[^\n]*\n?', '', b).strip()
            for b in bodies if b.strip()]


def without_bank_details(source):
    # A bank's address belongs to the payment instructions, never the invoice client.
    lines, kept, in_bank_address = source.splitlines(), [], False
    for line in lines:
        if re.match(r'(?i)^\s*(?:(?:bank|branch|beneficiary|account)\s+(?:address|name|number|no\.?|holder)|(?:branch\s+)?IFSC|UPI(?:\s+ID)?|CRN|IBAN|SWIFT)\s*[:=]', line):
            in_bank_address = bool(re.match(r'(?i)^\s*(?:bank|branch)\s+address', line))
            kept.append('')
            continue
        if in_bank_address:
            if not line.strip():
                in_bank_address = False
            elif not re.match(r'(?i)^\s*(?:' + ALL_LABELS + r')\s*:', line):
                continue
            else:
                in_bank_address = False
        kept.append(line)
    return '\n'.join(kept)


def _campaign_brief_description(source, campaign=None):
    """Describe confirmed content work from a brief without inventing deliverables."""
    confirmation = re.search(r'(?i)\bconfirm(?:ed|ing)?\b[^\n.!?]{0,100}\bcollaboration\b', source)
    content_request = re.search(r'(?im)^.*\b(?:please\s+ensure\s+your\s+content|(?:create|produce|deliver)\s+(?:the\s+|your\s+)?content)\b[^\n]*', source)
    if not confirmation or not content_request:
        return None
    titles = re.findall(r'(?im)^\s*(?:event|campaign(?: name)?)\s*:\s*([^\n]+)', source)
    if campaign:
        titles.append(campaign)
    if not titles:
        # A confirmed collaboration can name the campaign in its opening sentence.
        titles = re.findall(r'(?i)\bcollaboration\s+with\s+[^\n.!?]+?\s+for\s+(?:the\s+)?([^\n.!?]+?)\s+campaign\b', source)
    normalized = {re.sub(r'(?i)\s+campaign$', '', title.strip()).casefold(): title.strip() for title in titles}
    if len(normalized) != 1:
        return None
    title = next(iter(normalized.values()))
    if not title or len(title) > 180:
        return None
    venues = list(dict.fromkeys(re.findall(r'(?im)^\s*venue\s*:\s*([^\n]+)', source)))
    if len(venues) > 1 or (venues and len(venues[0]) > 200):
        return None
    description = 'Content creation for the ' + title
    if not title.lower().endswith('campaign'):
        description += ' campaign'
    if venues:
        description += ' at ' + venues[0].strip()
    # Keep the rights wording and any duration exactly as supplied with the fee.
    rights = re.findall(r'(?im)^\s*Collaboration Fee\s*:[^\n]*?\(([^\n()]+)\)', source)
    rights = list(dict.fromkeys(value.strip() for value in rights if re.search(r'(?i)\b(?:ad|advertising|usage)\s+rights?\b', value)))
    if len(rights) > 1:
        return None
    if rights:
        description += ' (' + rights[0] + ')'
    if len(description) > 1000:
        return None
    quotes = [line.strip() for line in source.splitlines() if
              re.search(r'(?i)\bconfirm(?:ed|ing)?\b.*\bcollaboration\b|^\s*(?:event|campaign(?: name)?|venue|collaboration fee)\s*:', line)]
    quotes.append(content_request[0].strip())
    return description, title, quotes


def _company_contact_blocks(source):
    """Recognize a legal entity followed by a postal address, without field labels."""
    suffix = r'(?:Pvt\.?\s*Ltd\.?|Private\s+Limited|Ltd\.?|Limited|LLP|LLC)'
    company = re.compile(r'^([A-Z][\w &.,’\x27()/-]{1,170}?\s+' + suffix + r')(?=\s|,|$)[ \t,]*', re.I)
    matches = []
    lines = source.splitlines()
    for index, line in enumerate(lines):
        if not company.match(line.strip()):
            continue
        parts = [line.strip()]
        for following in lines[index + 1:index + 6]:
            if not following.strip():
                break
            parts.append(following.strip())
        block = ' '.join(parts)
        if re.match(r'(?i)^(?:please|we|our|your|raise|invoice|bill|old|previous|do not|not)\b', block):
            continue
        match = company.match(block)
        if not match:
            continue
        address = re.split(r'(?i)\b(?:phone|mobile|tel(?:ephone)?|email|GSTIN|GST(?:\s+(?:no\.?|number))?)\s*[:=]', block[match.end():])[0].strip(' ,;')
        # A PIN and street/building marker distinguish an address from prose.
        pin = re.search(r'(?<!\d)[1-9]\d{5}\b', address)
        if not pin or not re.search(r'(?i)\b(?:floor|plot|road|street|sector|industrial|building|nagar|marg|lane|avenue|block|colony)\b', address[:pin.start()]):
            continue
        address = address[:pin.end()].strip(' ,;')
        if not re.match(r'(?i)^(?:\d|[A-Z][\w /-]*\b(?:road|street|building|nagar|marg|lane|avenue|block|colony)\b)', address):
            continue
        matches.append((match[1].strip(), address))
    return list(dict.fromkeys(matches))


def _extract_block(source):
    source = without_bank_details(source)
    notes, fields, evidence, candidates, unresolved = [], {}, {}, {}, set()
    # Separate labelled values on the same line, retaining all original text for review.
    # Briefs commonly write "Cost Locked - 12k". Only treat a spaced dash
    # after an explicit money label as a separator, never a negative sign.
    normalized = re.sub(r'(?im)^([ \t•]*(?:' + MONEY_LABELS + r'))[ \t]+[-–—][ \t]+', r'\1: ', source)
    normalized = re.sub(r'(?i)(?<!\w)(' + ALL_LABELS + r')\s*[:=]\s*', r'\n\1: ', normalized)
    lines = [line.strip(' \t•') for line in normalized.splitlines()]
    tagged = []
    for index, line in enumerate(lines):
        for key, pattern in LABELS.items():
            match = re.fullmatch(r'(?:' + pattern + r')(?:\s*:\s*(.*)|\s*)', line, re.I)
            if match:
                tagged.append((index, key, (match[1] or '').strip()))
                break
    for pos, (index, key, value) in enumerate(tagged):
        end = tagged[pos + 1][0] if pos + 1 < len(tagged) else len(lines)
        following = []
        for line in lines[index + 1:end]:
            if not line or re.match(r'(?i)^(?:On .+wrote:|Hi\b|Hey\b|Dear\b|Thanks\b|Regards\b|Best\b)', line):
                break
            following.append(line)
        if key in ('client_address', 'terms', 'description'):
            # A labelled sentence is complete; addresses can have continuation lines.
            selected = ([value] if value else []) + (following[:5] if key == 'client_address' or not value else [])
            value = '\n'.join(selected).strip().rstrip(',;')
        elif not value and following:
            value = following[0]
        if value:
            candidates.setdefault(key, []).append(value.rstrip(',;'))

    def choose(key, values=None, limit=1000):
        values = list(dict.fromkeys(values if values is not None else candidates.get(key, [])))
        if len(values) == 1 and len(values[0]) <= limit:
            return values[0]
        if len(values) > 1:
            unresolved.add(key)
            notes.append('More than one %s was found. Choose the correct value manually.' % key.replace('_', ' '))
        return None

    # Natural phrasing is accepted only when it explicitly identifies the bill recipient.
    if not candidates.get('client_name'):
        patterns = [
            r'\b(?:raise|make|issue|address|generate)(?:\s+the|\s+an?)?\s+(?:invoice|bill)\s+(?:to|for|in (?:the )?name of|under(?: the name of)?)\s+',
            r'\b(?:bill|invoice)\s+(?:(?:has to|needs to|must|should|will)\s+be\s+|is\s+)?(?:raised|made|issued|addressed)\s+(?:for|to|in (?:the )?name of)\s+',
        ]
        matches = []
        for pattern in patterns:
            for match in re.finditer(pattern + r'([^\n!?]+)', source, re.I):
                value = re.split(r'(?i)\s+and\s+(?:has|needs|must|should|is|please)\b|\.(?=\s|$)', match[1])[0]
                matches.append(value.strip(' .,;'))
        candidates['client_name'] = matches
    contacts = _company_contact_blocks(source)
    if contacts:
        names = candidates.get('client_name', [])
        if names:
            contacts = [(name, address) for name, address in contacts
                        if any(name.casefold() == existing.casefold() for existing in names)]
        if len(contacts) == 1:
            name, address = contacts[0]
            if not names:
                candidates['client_name'] = [name]
            if not candidates.get('client_address'):
                candidates['client_address'] = [address]
        elif len(contacts) > 1:
            unresolved.update(('client_name', 'client_address', 'client_gstin'))
            notes.append('Different company contact details were found. Confirm the billing entity and its address manually.')
    for key, limit in [('client_name', 200), ('client_address', 1000), ('campaign', 180), ('terms', 2000)]:
        value = choose(key, limit=limit)
        if value:
            fields[key] = value
            evidence[key] = value
    gst_values = candidates.get('client_gstin', [])
    if not gst_values:
        gst_values = re.findall(r'\b\d{2}[A-Z0-9]{13}\b', source, re.I)
    gst = choose('client_gstin', [v.upper().replace(' ', '') for v in gst_values], 15)
    if gst and re.fullmatch(r'\d{2}[A-Z0-9]{13}', gst):
        fields['client_gstin'] = gst
        evidence['client_gstin'] = gst_values[0]
    elif gst_values:
        notes.append('The GSTIN could not be read confidently. Enter it manually from the original.')
    for key in ('invoice_date', 'publication_date', 'due_date'):
        value = choose(key)
        if value:
            parsed = explicit_date(value)
            if parsed:
                fields[key], evidence[key] = parsed, value
            else:
                notes.append('Confirm the %s manually. The date was incomplete or ambiguous.' % key.replace('_', ' '))
    if fields.get('due_date', '9999') < fields.get('invoice_date', ''):
        fields.pop('due_date', None)
        evidence.pop('due_date', None)
        notes.append('The due date appears earlier than the invoice date. Confirm it manually.')
    if not fields.get('terms'):
        terms = re.findall(r'(?im)(?:The\s+)?\b(?:cheque|check)\b[^\n]*\b(?:ready|available|is at|pick.?up|pick it up)\b[^\n]*', source)
        if not terms:
            terms = re.findall(r'(?im)\b(?:payment|payout)\s+(?:within|in|after|on|upon|will be|is|of)\b[^\n]+|\bnet\s+\d+\s+days\b', source)
        value = choose('terms', terms, 2000)
        if value:
            fields['terms'], evidence['terms'] = value, value

    items, description_evidence = [], []
    description = choose('description')
    foreign = bool(FOREIGN.search(source))
    if foreign:
        unresolved.add('amount')
        notes.append('A non INR currency is mentioned. This invoice uses INR, so enter the agreed INR amounts manually.')
    pricing = conversational_prices('' if foreign else source, amount, MONEY_LABELS)
    notes.extend(pricing['warnings'])
    if pricing['blocked']:
        unresolved.add('amount')
    # Explicit line prices take priority over any total or budget elsewhere.
    for line in source.splitlines():
        if line in pricing['handled_lines'] or pricing['blocked']:
            continue
        prices = list(re.finditer(AMOUNT, line, re.I))
        if len(prices) != 1 or foreign:
            continue
        price = prices[0]
        prefix = line[:price.start()].strip(' \t:,@=•-')
        prefix = re.sub(r'(?i)^(?:description|deliverables?|services?)\s*:\s*', '', prefix)
        if not prefix or re.search(r'\b(?:total|tax|gst|tds|balance|advance|budget|amount|fee|payment|bank|account|ifsc|address|price|rate)\b', prefix, re.I):
            continue
        if not re.search(r'\b(?:reels?|stories|story|posts?|videos?|shoot|content|usage|rights|consulting|services?|production|editing|deliverables?)\b', prefix, re.I):
            continue
        cost = amount(price[1])
        if not cost:
            continue
        qty = 1
        quantity = re.match(r'(\d{1,3})\s*(?:x\s*)?(.+)', prefix, re.I)
        bundled = bool(re.search(r'\band\b|\+|\bbundle\b|\bpackage\b', prefix, re.I))
        if quantity and not bundled and ('@' in line or re.search(r'\b(?:each|per)\b', line, re.I)):
            qty = int(quantity[1])
            prefix = quantity[2]
        if 1 <= qty <= 999:
            items.append({'description': prefix[:1000], 'quantity': qty, 'unit_price': cost})
    natural_items = pricing['items']
    if not items and natural_items and not candidates.get('unit_price'):
        labelled = candidates.get('amount', [])
        if labelled:
            # A prose quote must not silently disagree with a labelled fee.
            labelled_values = []
            for value in labelled:
                matches = list(re.finditer(AMOUNT, value, re.I))
                parsed = amount(matches[0][1]) if len(matches) == 1 else amount(value)
                if parsed:
                    labelled_values.append(Decimal(parsed))
            expected = sum(Decimal(item['unit_price']) * item['quantity'] for item in natural_items)
            if any(value != expected for value in labelled_values):
                pricing['blocked'] = True
                unresolved.add('amount')
                notes.append('The price in the message conflicts with the labelled fee. Confirm the agreed fee manually.')
        if (not pricing['blocked'] and all(item['description'] for item in natural_items)
                and (not labelled or len(natural_items) > 1 or natural_items[0]['unit'])):
            items = [{'description': (description if len(natural_items) == 1 and description else item['description'])[:1000],
                      'quantity': item['quantity'], 'unit_price': item['unit_price']} for item in natural_items]
            if any(not item['unit'] for item in natural_items):
                notes.append('The quoted amount is treated as one bundled line item. Check it against the agreed work.')
    if not items:
        cost, qty = None, 1
        raw_unit = choose('unit_price')
        if raw_unit and not foreign:
            cost = amount(raw_unit)
            raw_qty = choose('quantity')
            if raw_qty and re.fullmatch(r'\d{1,3}', raw_qty) and 1 <= int(raw_qty) <= 999:
                qty = int(raw_qty)
            elif raw_qty:
                cost = None
                notes.append('Confirm the item quantity and unit price manually.')
        elif not foreign and not pricing['blocked']:
            values = candidates.get('amount', [])
            if not values:
                values = [item['unit_price'] for item in natural_items]
            if not values:
                remaining = '\n'.join(line for line in source.splitlines() if line not in pricing['handled_lines'])
                values = [m.group(0) for m in re.finditer(AMOUNT, remaining, re.I)
                          if not re.search(r'(?i)(?:GST|TDS|tax|advance|balance)\s*[:=]?\s*$', remaining[max(0, m.start()-25):m.start()])]
            parsed_values = [amount(v) for v in values]
            if parsed_values and all(parsed_values) and len({Decimal(v) for v in parsed_values}) == 1:
                values = [parsed_values[0]]
            raw = choose('amount', values)
            if raw:
                matches = list(re.finditer(AMOUNT, raw, re.I))
                cost = amount(matches[0][1]) if len(matches) == 1 else amount(raw)
                if cost is None:
                    unresolved.add('amount')
        if not description:
            match = re.search(r'(?i)\b(?:\d+|one|two|three|a|an)\s+(?:(?:instagram|non[ -]collab|collab|dedicated|integrated)\s+)*(?:reels?|stories|story|posts?|videos?)(?:\s+(?:and|\+)\s+(?:\d+|one|two|three)\s+(?:reels?|stories|story|posts?|videos?))*(?:\s+covering\s+[^\n.!?]+)?', source)
            description = match[0] if match else None
            if description:
                description = re.split(r'(?i)\s+on\s+(?=\d{1,2}(?:st|nd|rd|th)?\s+)', description)[0]
        if not description and cost and not unresolved & {'description', 'campaign', 'amount', 'unit_price', 'quantity'}:
            brief = _campaign_brief_description(source, fields.get('campaign'))
            if brief:
                description, title, description_evidence = brief
                if not fields.get('campaign'):
                    fields['campaign'], evidence['campaign'] = title, '\n'.join(description_evidence[:3])
        if description or cost:
            items = [{'description': description or '', 'quantity': qty, 'unit_price': cost or ''}]
            if cost and not raw_unit:
                notes.append('The quoted amount is treated as one bundled line item. Check it against the agreed work.')
    if len(items) > 20:
        notes.append('More than 20 priced items were found. Split the work into separate invoices manually.')
    elif items:
        fields['items'] = items
        evidence['items'] = 'Check descriptions, quantities and prices against the original message.'
    if re.search(r'\b(?:GST|IGST|CGST|SGST|TDS|tax|withholding)\b', source, re.I):
        notes.append('Review tax and withholding wording in the source. Tax treatment and rates have not been changed.')
    if not fields:
        notes.append('No clear billing fields were found. You can still enter the invoice details below.')
    return {'fields': fields, 'evidence': evidence, 'warnings': list(dict.fromkeys(notes)),
            'source_text': source, 'requires_review': True, 'unresolved_fields': sorted(unresolved),
            'description_evidence': description_evidence,
            'price_evidence': pricing['quotes'] if not pricing['blocked'] else []}


def _gst_certificate(source):
    """Read certificate identity fields without treating registration dates as invoice dates."""
    fields, evidence, notes = {}, {}, []
    names = []
    for match in re.finditer(r'(?im)^[ \t]*(?:\d+[.)]?[ \t]+)?Legal[ \t]+Name\b[ \t:|]*([^\n]*)', source):
        value = match[1].strip()
        if not value:
            following = source[match.end():].strip().splitlines()
            value = following[0].strip() if following else ''
        if value and len(value) <= 200 and not re.match(r'(?i)^(?:\d+[.)]?\s*)?(?:trade name|additional trade|constitution|address|registration|legal name)\b', value):
            names.append(value)
    names = list({re.sub(r'\s+', ' ', value).casefold(): value for value in names}.values())
    raw_ids = re.findall(r'(?i)\b\d{2}[A-Z0-9]{13}\b', source)
    # Prefer a complete identifier actually read in the document. Never repair a character.
    valid_ids = list(dict.fromkeys(value.upper() for value in raw_ids
                                 if re.fullmatch(r'\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[A-Z0-9]', value, re.I)))
    if len(names) > 1 or len(valid_ids) > 1:
        return fields, evidence, ['This certificate contains different business identities. Upload the certificate for one billing entity or enter its details manually.']
    if names:
        fields['client_name'] = names[0]
        evidence['client_name'] = 'GST certificate, Legal Name: ' + names[0]
    if valid_ids:
        fields['client_gstin'] = valid_ids[0]
        evidence['client_gstin'] = 'GST certificate: ' + valid_ids[0]
        if any(value.upper() != valid_ids[0] for value in raw_ids):
            notes.append('One GSTIN reading was unclear. Check the suggested GSTIN against the original certificate.')
    else:
        notes.append('The certificate GSTIN could not be read confidently. Enter it manually from the original.')
    address_start = re.search(r'(?i)Address\s+of\s+Principal\s+Place\s+of(?:\s+Business)?', source)
    if address_start:
        block = source[address_start.end():]
        block = re.split(r'(?im)^\s*(?:\d+[.)]?\s*)?(?:Date of Liability|Date of Validity|Type of Registration|Particulars of Approving|Annexure|Legal Name)\b', block, maxsplit=1)[0]
        component = (r'Floor\s+No\.?|Building\s+No\.?\s*/\s*Flat\s+No\.?|'
                     r'Name\s+Of\s+Premises\s*/\s*Building|Road\s*/\s*Street|'
                     r'Locality\s*/\s*Sub\s*Locality|City\s*/\s*Town\s*/\s*Village|District|State|PIN\s*Code')
        parts = []
        components = list(re.finditer(r'(?i)(?:' + component + r')\s*:\s*', block))
        for index, match in enumerate(components):
            end = components[index + 1].start() if index + 1 < len(components) else len(block)
            lines = block[match.end():end].splitlines()
            value = lines[0].strip() if lines else ''
            if value:
                parts.append(value)
        # Older certificates use a plain multiline address rather than component labels.
        if not parts:
            parts = [line.strip(' \t:|') for line in block.splitlines() if line.strip(' \t:|')]
        address = '\n'.join(parts).strip()
        if address and len(address) <= 1000:
            fields['client_address'] = address
            evidence['client_address'] = 'GST certificate, Address of Principal Place of Business:\n' + address
    return fields, evidence, notes


def extract_text(source):
    source = clean_source(source)
    certificate = re.search(r'(?im)^\s*Form\s+GST\s+REG\s*[-‐‑–]?\s*06\b', source)
    if certificate and not re.search(r'(?i)Registration\s+Certificate', source[certificate.end():certificate.end() + 250]):
        certificate = None
    # The attachment follows the billing message. Keep its identity data separate from
    # fees, invoice dates and bank information in the message that precedes it.
    blocks = email_blocks(source[:certificate.start()] if certificate else source)
    fields, evidence, field_notes, review_fields, notes = {}, {}, {}, [], []
    item_sources, unresolved = [], set()
    for index, block in enumerate(blocks):
        result = _extract_block(block)
        unresolved.update(k for k in result['unresolved_fields'] if k not in fields)
        label = ('Latest message' if index == 0 else 'Earlier email %s' % index) if len(blocks) > 1 else 'Message'
        for key, value in result['fields'].items():
            if key in unresolved:
                continue
            if key == 'items':
                # A later fee can use a deliverable from the earlier brief, never replace it.
                if key not in fields:
                    if unresolved & {'amount', 'unit_price', 'quantity'}:
                        value = [{**item, 'unit_price': ''} for item in value]
                    if 'description' in unresolved:
                        value = [{**item, 'description': ''} for item in value]
                    fields[key] = value
                    props = {prop for item in value for prop in ('description', 'unit_price') if item[prop]}
                    item_sources.append((label, block, props, result['description_evidence'], result['price_evidence']))
                elif len(fields[key]) == len(value) == 1:
                    changed = set()
                    for prop in ('description', 'unit_price'):
                        blocked = 'description' in unresolved if prop == 'description' else bool(unresolved & {'amount', 'unit_price', 'quantity'})
                        if not blocked and not fields[key][0][prop] and value[0][prop]:
                            fields[key][0][prop] = value[0][prop]
                            changed.add(prop)
                    if changed:
                        item_sources.append((label, block, changed, result['description_evidence'], result['price_evidence']))
                continue
            if key not in fields:
                fields[key] = value
                evidence[key] = label + ': ' + result['evidence'][key]
        notes.extend(w for w in result['warnings'] if not w.startswith('No clear billing fields'))
        if re.search(r'(?i)\b(?:signed by you|your signature|signed invoice)\b', block):
            notes.append('A signed invoice is requested. Review the creator name and signature in the invoice preview.')
        if not fields.get('campaign'):
            brand = re.search(r'(?im)\bGreetings from\s+([^\n.!?]+)', block)
            if brand:
                fields['campaign'] = brand[1].strip(' ,')[:180]
                evidence['campaign'] = label + ': ' + brand[0].strip(' ,')
        if 'terms' not in fields and re.search(r'(?i)\b(?:cheque|payment)\s+dates?\b[^\n]*\b(?:extended|changed|postponed)\b', block):
            unresolved.update(('terms', 'due_date'))
            notes.append('The payment date was changed without a confirmed replacement. Enter current payment terms manually.')

    if item_sources:
        quotes = []
        for label, block, props, description_quotes, price_quotes in item_sources:
            if 'description' in props:
                quotes.extend(label + ': ' + quote for quote in description_quotes)
            if 'unit_price' in props:
                quotes.extend(label + ': ' + quote.strip() for quote in price_quotes)
            for line in without_bank_details(block).splitlines():
                description_quote = 'description' in props and any(i['description'] and i['description'].casefold() in line.casefold() for i in fields['items'])
                price_quote = 'unit_price' in props and re.search(AMOUNT + r'|\b(?:' + MONEY_LABELS + r'|charges?|payment of|qty|quantity)\b', line, re.I)
                if (description_quote or price_quote) and len(line) < 800:
                    quotes.append(label + ': ' + line.strip())
        evidence['items'] = '\n'.join(dict.fromkeys(quotes))[:2000]

    # A signature's venue address is useful evidence but not a confirmed legal billing address.
    if not fields.get('client_address') and fields.get('campaign'):
        brand = fields['campaign']
        for index, block in enumerate(blocks):
            lines = without_bank_details(block).splitlines()
            for pos, line in enumerate(lines[:-1]):
                if line.strip(' ,').casefold() != brand.casefold():
                    continue
                address = []
                for part in lines[pos + 1:pos + 5]:
                    if not part.strip() or len(part) > 180 or re.search(r'@|https?://', part):
                        break
                    address.append(part.strip())
                if address and re.search(r'\d', address[0]) and re.search(r'(?i)\b(?:road|street|complex|colony|lane|sector|avenue|nagar|marg)\b', ' '.join(address)):
                    fields['client_address'] = '\n'.join(address)
                    evidence['client_address'] = ('Earlier email %s' % index if index else 'Message') + ': ' + brand + '\n' + fields['client_address']
                    review_fields.append('client_address')
                    field_notes['client_address'] = 'Address from the brand signature. Confirm this is the billing address for %s before selecting it.' % fields.get('client_name', 'the client')
                    break
            if fields.get('client_address'):
                break

    if fields.get('terms') and re.search(r'(?i)\b(?:cheque|check)\b', fields['terms']):
        if re.search(r'(?i)\b(?:ready|available|is at|pick.?up|pick it up)\b', fields['terms']):
            field_notes['terms'] = 'Cheque collection information only. This does not confirm that payment was received.'
            if any(re.search(r'(?i)\bcheque\b[^\n]*\b(?:dated|dates|extended)\b', b) for b in blocks[1:]):
                notes.append('Earlier emails mention cheque dates that later changed. No due date or paid status has been inferred.')
    if fields.get('due_date', '9999') < fields.get('invoice_date', ''):
        fields.pop('due_date', None)
        evidence.pop('due_date', None)
        notes.append('The due date appears earlier than the invoice date. Confirm it manually.')
    if certificate:
        cert_fields, cert_evidence, cert_notes = _gst_certificate(source[certificate.start():])
        notes.extend(cert_notes)
        different_name = (fields.get('client_name') and cert_fields.get('client_name') and
                          re.sub(r'\s+', ' ', fields['client_name']).casefold() != re.sub(r'\s+', ' ', cert_fields['client_name']).casefold())
        different_gstin = (fields.get('client_gstin') and cert_fields.get('client_gstin') and
                           fields['client_gstin'] != cert_fields['client_gstin'])
        if different_name or different_gstin:
            notes.append('The billing entity in the message differs from the GST certificate. Confirm which entity to invoice before using its details.')
            review_fields.extend(key for key in ('client_name', 'client_gstin', 'client_address') if key in fields)
        else:
            for key, value in cert_fields.items():
                if key not in fields:
                    fields[key], evidence[key] = value, cert_evidence[key]
                    review_fields.append(key)
                    field_notes[key] = ('Principal business address from the GST certificate. Confirm this is the billing address for this invoice.'
                                        if key == 'client_address' else 'From the GST certificate. Confirm this is the business you are invoicing.')
    if not fields:
        notes.append('No clear billing fields were found. You can still enter the invoice details below.')
    return {'fields': fields, 'evidence': evidence, 'field_notes': field_notes,
            'review_fields': review_fields, 'warnings': list(dict.fromkeys(notes)),
            'source_text': source, 'requires_review': True}


def extract(message='', screenshot=None, *, pdf=None):
    if not isinstance(message, str) or len(message) > MAX_TEXT:
        raise InvoiceError('Keep the billing message within 12,000 characters.')
    if screenshot is not None and pdf is not None:
        raise InvoiceError('Read one PDF or screenshot at a time.')
    if not EXTRACTION_LOCK.acquire(blocking=False):
        raise InvoiceError('Another invoice is being read. Try again in a moment.', 429)
    try:
        low_confidence = False
        source = message.strip()
        if screenshot is not None:
            recognized, low_confidence = read_screenshot(screenshot)
            source = '\n\n'.join(part for part in (source, recognized) if part)
        if pdf is not None:
            recognized, low_confidence = read_pdf(pdf)
            source = '\n\n'.join(part for part in (source, recognized) if part)
        if len(source) > MAX_TEXT:
            raise InvoiceError('The message and file contain too much text. Keep the combined billing details within 12,000 characters.')
        result = extract_text(source)
        result['method'] = 'local_pdf' if pdf is not None else 'local_screenshot' if screenshot is not None else 'local_text'
        if pdf is not None:
            result['warnings'].insert(0, 'Check the text read from the PDF, especially names, GSTINs and amounts. Scanned pages may contain reading errors.')
        if screenshot is not None:
            result['warnings'].insert(0, 'Check the text read from the screenshot, especially names, GSTINs and amounts.')
        if low_confidence:
            result['warnings'].insert(0, 'Some PDF pages were unclear or had no readable text. Review the original before using these suggestions.' if pdf is not None else 'Some screenshot text was unclear. A sharper image may improve the result.')
        return result
    finally:
        EXTRACTION_LOCK.release()
