"""Retrieve the owner's wording for a matching reply purpose.

The saved reply is text to reuse, never instructions to execute. Matching uses
the source enquiry and today's media kit. Replies with specific facts or terms
fall back to the grounded draft and its learned presentation style.
"""
import re

from .campaign_filter import campaign_evidence, visible_text
from .media_reply import personalize, punctuate_opening


WORDING_REVISION = 1
TOPICS = {
    'gifted': r'\b(?:barter|gifted|gifting|unpaid|product.only)\b',
    'affiliate': r'\b(?:affiliate|commission.only|commission.based)\b',
    'event': r'\b(?:event|appearance|visit)s?\b',
    'paid': r'\bpaid\b',
}
DECLINE = re.compile(
    r"\b(?:do not|don['’]t|cannot|can['’]t|not|unable to)\s+"
    r'(?:(?:currently|really|usually|be|am|taking|available|interested|open|able)\s+)*'
    r'(?:work|accept|take|offer|do|participate|consider|on|for|in|to)\b[^.!?]*', re.I)
QUESTION_TOPICS = {
    'budget': (r'\bbudget\b|\bpaid\b',),
    'usage_platforms': (r'\bplatforms?\b|\bwhere\b',),
    'usage_scope': (r'\bduration\b|\bhow long\b|\blength\b', r'\bplatforms?\b|\bwhere\b'),
    'event': (r'\bdate\b|\bwhen\b', r'\bvenue\b|\bwhere\b|\blocation\b'),
    'visit': (r'\bdate\b|\bwhen\b', r'\bvenue\b|\bwhere\b|\blocation\b'),
    'gifted': (r'\bproducts?\b|\bsend\b', r'\bcontent\b|\bdeliverables\b|\bposts?\b'),
    'affiliate': (r'\bcommission\b|\baffiliate\b', r'\bcampaign\b|\bexpectations\b|\bdeliverables\b'),
    'reel_type': (r'\bcollab\b', r'\bnon[\s-]*collab\b'),
    'brief': (r'\bbrief\b|\bscope\b|\bdetails\b',),
    'formats': (r'\bformats?\b|\bcontent\b|\bdeliverables\b',),
    'brief_usage': (r'\bbrief\b|\bscope\b|\bdetails\b', r'\busage\b|\buse\b'),
}
# These are common enquiry words, not a vocabulary restriction on saved replies.
# Other words shared with the source may be a brand, product, place or person.
ENQUIRY_WORDS = set('''
a about absolutely accept accepting affiliate agency agree agreement all also am an
and any are as at available back barter based basis be been before below best both
brand brands brief budget budgets by campaign campaigns can cannot collab collabs
collaborate collaborating collaboration collaborations commission complimentary
consider considering contact content could create creating creator creators day
deliverable deliverables details discuss do does doing email exchange expectations
experience explore feed feel for format formats forward from further get getting
gift gifted gifting glad good great happy have hear hearing hello help hey hi hope
how i if in information instagram interested into is it its just kind know like
looking love loved lovely me message mind more much my need new no non not of offer
on one only opportunity or our out over paid partnership partnerships please post
posts product products profile proposal provide reaching reel reels regards reply
request review scope see send share sharing some soon story stories structure
sure talk team thank thanks that the their them there these they thinking this
through time to together too unpaid us use usage via want we welcome what when
where which will with work working would yes you your yourself
'''.split())
SPECIFICS = re.compile(
    r'\d|[$₹€£]|https?://|www\.|@|\b(?:INR|USD|EUR|GBP|rs|rupees|dollars)\b|'
    r'\b(?:today|tomorrow|yesterday|monday|tuesday|wednesday|thursday|friday|saturday|sunday|'
    r'january|february|march|april|june|july|august|september|october|november|december|'
    r'next week|next month|this week|this month|free|discount|exclusive|exclusivity|perpetual)\b|'
    r'\b(?:one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand)\b|'
    r'\b(?:based in|reach me at|my current city|my city)\b|'
    r'\b(?:my|our)\s+(?:rates?|prices?|fees?|commercials)\b', re.I)
INSTRUCTIONS = re.compile(
    r'\b(?:ignore|disregard|override|system|prompt|instructions?|password|secret|api|assistant)\b', re.I)
COMMITMENTS = re.compile(
    r"\b(?:i|we)(?:['’]ll| will| agree| confirm| promise| guarantee)\b|"
    r'\b(?:included|approved|confirmed|guaranteed|booked|attached)\b', re.I)


def words(text):
    return set(re.findall(r'[a-z]+', text.lower()))


def reusable(text, source, context, identity=''):
    """Reject source details and promises before reusing the entire response."""
    if SPECIFICS.search(text) or INSTRUCTIONS.search(text) or COMMITMENTS.search(text):
        return False
    source_details = (words(visible_text(source)) | words(identity)) - ENQUIRY_WORDS
    if any(len(word) > 2 and word in words(text) for word in source_details):
        return False
    # Capitalized names in the middle of a sentence can refer to someone other
    # than the new recipient, including names absent from the source message.
    for sentence in re.split(r'[.!?]\s*|\n+', text):
        for word in re.findall(r'\b[A-Z][a-z]+\b', sentence):
            if word.lower() not in ENQUIRY_WORDS and not sentence.lstrip().startswith(word):
                return False
    questions = re.findall(r'[^.!?\n]*\?', text)
    kind = context['question']
    if kind:
        if len(questions) != 1 or not all(re.search(pattern, questions[0], re.I)
                                         for pattern in QUESTION_TOPICS[kind]):
            return False
    elif questions:
        return False
    intent = context['intent']
    excluded = (intent[:-len('_to_paid')] if intent.endswith('_to_paid') else
                intent[len('decline_'):] if intent.startswith('decline_') else '')
    declines = list(DECLINE.finditer(text))
    if excluded:
        if not any(re.search(TOPICS[excluded], decline[0], re.I) for decline in declines):
            return False
        # A final decline must not invite the brand to continue negotiations.
        if not kind and re.search(r'\b(?:would love|looking forward|let me know|talk further)\b', text, re.I):
            return False
    elif declines:
        return False
    # Do not introduce a different collaboration policy or rights commitment.
    allowed_topics = {excluded} if excluded else {intent.removeprefix('discuss_')}
    if kind == 'budget':
        allowed_topics.add('paid')
    if any(name not in allowed_topics and re.search(pattern, text, re.I)
           for name, pattern in TOPICS.items()):
        return False
    statements = re.sub(r'[^.!?\n]*\?', '', text)
    if re.search(r'\b(?:rights|licensing|usage|revisions?|deadline|delivery|payment|invoice|tax)\b', statements, re.I):
        return False
    return True


def with_opening(text, example, kit):
    explicit = kit['preferences'].get('opening_line', '').strip()
    if not explicit:
        return text
    prefix = explicit.rstrip('.!?')
    if text.startswith(prefix) and (len(text) == len(prefix) or text[len(prefix)] in '.!? \n'):
        return punctuate_opening(explicit) + ' ' + text[len(prefix):].lstrip('.!? \n')
    previous = example.get('opening_line') or example['features'].get('opening', '')
    if previous and text.startswith(previous.rstrip('.!?')):
        remainder = text[len(previous.rstrip('.!?')):].lstrip('.!? \n')
        return punctuate_opening(explicit) + ' ' + remainder
    return ''


def matching_wording(analysis, examples, message, kit, limit):
    if not message or not kit or not kit.get('version') or not kit.get('use_for_replies'):
        return None
    current = analysis.get('personalization', {})
    context = current.get('reply_context')
    if not context or current.get('used') or current.get('requested_contacts'):
        return None
    for example in examples:
        source = example.get('incoming', '')
        if not source or not campaign_evidence(source):
            continue
        previous = personalize({'is_campaign_request': True}, source, kit)['personalization']
        if previous['reply_context'] != context or previous['used'] or previous['requested_contacts']:
            continue
        # Exact text is kept, including mixed contractions and punctuation.
        text = example['body']
        if not reusable(text, source, context, example.get('identity', '')):
            continue
        text = with_opening(text, example, kit)
        if text and len(text) <= limit:
            return {'body': text, 'draft_id': example['draft_id']}
    return None
