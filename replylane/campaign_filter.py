"""Source based campaign detection and retail filtering, independent of drafting."""
import re


# A product collaboration, campaign slogan or sale exclusion is not a request
# for creator work. Require directed outreach, requested terms or a content brief.
# Missed or ambiguous wording stays in review; it never becomes an auto draft.
CONTENT = r'(?:reels?|stor(?:y|ies)|posts?|videos?|ugc|content)\b'
# An explicit fee tied to creator work can be the whole brief.
CREATOR_WORK = (r'(?:(?:an?|one|two|three|four|five|\d+)\s+)?'
                r'(?:(?:non[ -]?)?collab\s+)?(?:reels?|ugc videos?|youtube videos?|'
                r'(?:instagram|ig) (?:reels?|posts?|story|stories)|tiktok videos?)\b')
FEE_AMOUNT = r'(?:[$₹€£]|INR|USD|EUR|GBP|AED|CAD|AUD|Rs\.?)\s*\d[\d,.]*k?\b'
FEE_TERMS = r'(?:fixed|non[ -]?negotiable|negotiable|flexible)'
STATED_FEE = r'(?:budget|fee|offer|payout)\s*(?:(?:is|of|at)\s+|[:=-]\s*)?' + FEE_AMOUNT
CREATOR_FEE = (r'(?:' + FEE_TERMS + r'\s+' + STATED_FEE +
               r'|(?:' + STATED_FEE + r'|(?:offer|pay)\s+(?:you\s+)?' + FEE_AMOUNT +
               r')\s+\(?' + FEE_TERMS + r'\)?)')
# Use the same pricing language for short enquiries and for drafting. Only the
# object of this particular exchange determines whether it refers to a fee.
RATE_TERMS = (r'(?:(?:usual|standard|best|current|quoted|applicable)\s+)?'
              r'(?:commercials|rates?|rate\s*card|pricing|fees?|charges?)\b')
PRICE_EXCHANGE = re.compile(
    r'\bin\s+(?:exchange|return)\s+for\s+(?:(?:your|the|a)\s+)?' + RATE_TERMS, re.I)
RATE_REQUEST = re.compile(
    r'\b(?:(?:share|send|provide|quote|let\s+(?:me|us)\s+know|help\s+(?:me|us)\s+with)'
    r'\s+(?:(?:me|us)\s+)?(?:your\s+' + RATE_TERMS + r'|(?:the\s+)?(?:commercials|rate\s*card)\b)'
    r"|what(?:\s+(?:is|are|would\s+be)|[’']s)\s+your\s+" + RATE_TERMS +
    r'|(?:your\s+)?commercials\s+for\s+' + CREATOR_WORK +
    r'|(?:what|how\s+much)\s+(?:do|would)\s+you\s+charge\s+for\s+' + CREATOR_WORK + r')', re.I)
CAMPAIGN_REQUEST = re.compile(
    r'\b(?:can|could|may|shall)\s+(?:we|I)\s+(?:please\s+)?(?:collaborate|partner|'
    r'work\s+with\s+you|work\s+on\s+(?:a|our)\s+(?:paid\s+)?campaign)\b'
    r'|\b(?:would\s+(?:really\s+)?(?:like|love)|[’\']d\s+love|want)\s+to\s+'
    r'(?:collaborate|partner|(?:explore|discuss|propose|offer)'
    r'(?:\s+(?:an?|the|our|exciting|paid|potential|gifted|barter|brand)){0,4}'
    r'\s+(?:collaboration|partnership|campaign))\b'
    r'|\breaching\s+out\s+(?:(?:to|you|for|an?|our|upcoming|potential|explore|discuss|exciting|brand|paid)\s+){0,8}'
    r'(?:collaboration|campaign)\b'
    r'|\b(?:collaborat(?:e|ion)|partner(?:ship)?)\s+with\s+you\b'
    r'|\b(?:share|send|know|discuss|provide|help\s+me\s+with)\b[^.!?\n]{0,50}'
    r'\b(?:your\s+(?:rates|commercials|media\s+kit|rate\s+card)|the\s+commercials)\b'
    r'|\b(?:deliverables?\s*[:=\-]|paid\s+campaign\s*:)\s*[^.!?]{0,80}\b' + CONTENT +
    r'|\b(?:in\s+exchange|in\s+return)\s+for\b[^.!?]{0,100}\b' + CONTENT +
    r'|\b(?:offer|pay)\s+(?:you\s+)?(?:[$₹€£]\s*\d[\d,.]*|(?:USD|INR)\s*\d[\d,.]*)'
    r'\s+for\b[^.!?]{0,50}\b' + CONTENT +
    r'|\b' + CREATOR_FEE + r'\s+for\s+' + CREATOR_WORK +
    r'|\b' + CREATOR_WORK + r'\s+for\s+(?:a\s+)?' + CREATOR_FEE +
    r'|\b(?:gift|send)\s+you\b[^.!?]{0,70}\bfor\b[^.!?]{0,50}\b' + CONTENT +
    r'|\b(?:invite|inviting)\s+(?:select\s+)?(?:creators|influencers)\b'
    r'|\b(?:invite|inviting)\s+you\b[^.!?]{0,90}\b(?:collab\w*|reel|content\s+creation)\b'
    r'|\blove\s+your\s+content\b[^.!?]{0,65}\b(?:great|perfect|good)\s+fit\b', re.I)

MISSING_EVIDENCE = 'No clear request for creator work was found. Review this message before treating it as a campaign.'

# These are direct invitations or concrete briefs. A bare mention of a
# collaboration, a product launch or a campaign in a newsletter isn't enough.
INVITATION = re.compile(
    r'\b(?:would you (?:like|love|be interested) (?:to|in)|looking to|an opportunity to|'
    r'love to have you)\s+collaborate\s+with\b'
    r'|\blooking for\b[^.!?\n]{0,55}\b(?:creators|influencers)\b'
    r'[^.!?\n]{0,40}\b(?:campaigns?|collaborations?|collabs?)\b'
    r'|\b(?:interested in|up for|explore|discuss|great fit for|reaching out for|regarding|'
    r'as part of|like to do|we have)\s+(?:(?:an?|this|exploring|exciting|possible|potential|'
    r'paid|barter|fun|brand)\s+){0,4}collab(?:oration)?s?\b'
    r'(?=\s+(?:with|opportunity|w\b|for|at|to|starting)|[.!?,]|$)'
    r'|\b(?:it will be|this (?:is|will be))\s+(?:a\s+)?\*{0,2}barter collab(?:oration)?\b'
    r'|\b(?:upcoming (?:ugc|creator|influencer) campaign[\s.:]*|(?:in terms of |our )?deliverables?\*{0,2}\s*[:=\-–•*])'
    r'[^.!?]{0,100}\b(?:reels?|stories|ugc|carousel|feed post)\b'
    r'|\b(?:we[’\']re requesting|we are requesting|we[’\']d love for you to|we want you to)'
    r'[^.!?]{0,65}\b(?:reels?|stories|ugc video|feed post)\b'
    r'|\b(?:share|know|send)\b[^.!?\n]{0,20}\byour\s+(?:commercial\s+for\s+' + CREATOR_WORK +
    r'|' + CREATOR_WORK + r'\s+(?:charges?|rates?|pricing|fees?))'
    r'|\b(?:for collabs? do you charge|lmk your commercials)\b'
    r'|\b(?:your content or create|in return,?\s+we[’\']d be looking at)\s+' + CREATOR_WORK +
    r'|\b(?:we[’\']re|we are) looking for\s+' + CREATOR_WORK +
    r'|\b(?:our|the) budget is\b[^.!?\n]{0,35}\bfor\s+' + CREATOR_WORK +
    r'|\b(?:would|will) you be interested in collaborating with\b'
    r'|\b(?:campaign that aligns with your content|campaign is (?:completely )?barter)\b'
    r'|\b(?:hosting an? (?:exclusive )?influencer meet|influencer meetup)\b[^.!?]{0,95}\b(?:join us|invite you)\b'
    r'|\b(?:love to have you|invite you|reaching out)\b.{0,220}?\b(?:influencer meet|bringing together [^.!?]{0,40}creators)\b'
    r'|\b(?:share some (?:exciting )?collabs|share the collaboration details)\b'
    r'|\b\d+ reels?\s+(?:\+?\s*\d+ stories (?:of|covering) (?:the|your) (?:visit|experience)|'
    r'/[^.!?]{0,50}feed post is required)\b', re.I | re.S)

QUOTED_HISTORY = re.compile(r'^[ \t]*(?:>|On [^\n]{1,350} wrote:\s*$|[- ]+Original Message[- ]+$)', re.I | re.M)
NEGATED = re.compile(r"\b(?:not|never|don[’']t|do not|isn[’']t|aren[’']t|no longer)"
                     r"(?:\s+(?:currently|a|an|any|formal|paid|interested in|looking to|want to)){0,4}\s*$", re.I)
BRAND_LINE = re.compile(r'^[ \t*•-]*brand[ \t*]*:[ \t*]*(@?[\w][\w .&’\'-]{0,78})[ \t*]*$', re.I | re.M)

# Directed Roman Hindi requests and concrete creator briefs. A bare campaign
# keyword, product collaboration or price is still insufficient evidence.
HINGLISH_QUANTITY = r'(?:ek|do|teen|one|two|three|\d+)'
HINGLISH_CONTENT = HINGLISH_QUANTITY + r'\s+(?:reels?|stories|story|ugc\s+videos?)'
HINGLISH_REQUEST = re.compile(
    r'\baap(?:ke|ki)?\s+(?:saath|sath)\s+(?:(?:ek|paid|barter|gifted|brand)\s+){0,3}'
    r'(?:collab(?:oration)?|campaign)\s+karna\s+(?:hai|chahte\s+hain|chahati\s+hoon|chahte\s+hai)\b'
    r'|\b(?:paid|barter|gifted|brand)\s+campaign\s+ke\s+liye\s+'
    r'(?:(?:aapse|humein|hamein)\s+)?' + HINGLISH_CONTENT +
    r'(?:\s+aur\s+' + HINGLISH_CONTENT + r')?\s+(?:chahiye|chahie)\b'
    r'|\b' + HINGLISH_CONTENT + r'\s+ke\s+liye\s+(?:apne|apni|aapke|aapki)\s+'
    r'(?:rates|commercials|rate\s+card)\s+(?:bhej|bhejiye|bata|batayein|share)\b', re.I)
HINGLISH_NEGATIVE = re.compile(
    r'\b(?:nahi|nahin|nhi|mat|cancel(?:led)?|radd|ignore|disregard|galti|example|'
    r'misaal|misal|matlab|translation|hypothetical|not\s+an\s+(?:offer|invitation))\b', re.I)
INLINE_QUOTE = re.compile(r'"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’|(?<!\w)\x27[^\x27\n]*\x27(?!\w)')


def hinglish_evidence(source, body):
    # Preserve positions while excluding examples and quoted previous offers.
    unquoted = INLINE_QUOTE.sub(lambda match: ' ' * len(match.group()), source)
    for match in HINGLISH_REQUEST.finditer(unquoted):
        start = max(unquoted.rfind('.', 0, match.start()), unquoted.rfind('!', 0, match.start()),
                    unquoted.rfind('\n', 0, match.start())) + 1
        ends = [i for mark in ('.', '!', '\n') if (i := unquoted.find(mark, match.end())) >= 0]
        end = min(ends) if ends else len(unquoted)
        clause = unquoted[max(start, match.start() - 100):min(end, match.end() + 100)]
        if not HINGLISH_NEGATIVE.search(clause) and match.group() in body:
            return match.group()
    return None


def visible_text(text):
    # Replace links with spaces so unrelated words cannot join into evidence.
    return re.sub(r'https?://[^\s<>]+', ' ', text)


def campaign_evidence(body):
    source = visible_text(QUOTED_HISTORY.split(body, maxsplit=1)[0])
    for pattern in (CAMPAIGN_REQUEST, PRICE_EXCHANGE, RATE_REQUEST, INVITATION):
        for match in pattern.finditer(source):
            if not NEGATED.search(source[max(0, match.start()-65):match.start()]) and match.group() in body:
                return match.group()
    return hinglish_evidence(source, body)


def source_campaign(body):
    """Keep the board decision and its exact evidence even if no draft can be verified."""
    evidence = campaign_evidence(body)
    if not evidence:
        return None
    brand = BRAND_LINE.search(QUOTED_HISTORY.split(body, maxsplit=1)[0])
    return {'provider': 'campaign_detection', 'is_campaign_request': True,
            'campaign_evidence': evidence, 'brand': brand.group(1).strip() if brand else None,
            'draft_reply': None, 'requires_review': True, 'can_auto_send': False}


RETAIL_OFFER = re.compile(
    r'\b(?:cyber\s+monday|black\s+friday|sale\s+ends|flash\s+sale|'
    r'free\s+shipping|promo\s+code|discount\s+code|best\s+offers|'
    r'new\s+arrivals|best\s+sellers?|new\s+in|holiday\s+shop|start\s+(?:your\s+)?cart)\b|'
    r'\b\d{1,2}\s*%\s*off\b|[$₹€£]\s*\d+(?:\.\d{2})?\s+(?:off|bras?|p[aj]s?|slippers?)\b', re.I)
SHOPPING = re.compile(r'\b(?:shop(?:\s+now)?|checkout|add\s+to\s+(?:cart|bag)|buy\s+now|shop\s+the\s+collection)\b', re.I)
BULK = re.compile(r'\b(?:unsubscribe|email\s+preferences|manage\s+(?:your\s+)?preferences)\b', re.I)
TRANSACTIONAL = re.compile(
    r'\b(?:confirm\s+(?:that\s+)?you\s+want\s+to\s+receive\s+email\s+marketing|'
    r'you\s+left\s+items\s+at\s+checkout|(?:verification|one[ -]time|sign[ -]in)\s+code)\b', re.I)


def retail_promotion(subject, body, metadata=None):
    # Tracking URLs can contain unrelated keywords. Only visible text is evidence.
    text = visible_text(subject + '\n' + body)
    if campaign_evidence(body):
        return None
    transaction = TRANSACTIONAL.search(text)
    offer = RETAIL_OFFER.search(text)
    metadata = metadata or {}
    bulk = (BULK.search(text) or metadata.get('list_unsubscribe')
            or metadata.get('precedence', '').lower() in ('bulk', 'list')
            or 'CATEGORY_PROMOTIONS' in metadata.get('gmail_labels', []))
    if not transaction and not (offer and (bulk or SHOPPING.search(text))):
        return None
    return {'is_campaign_request': False, 'provider': 'retail_filter',
            'reason_quote': (transaction or offer).group(), 'draft_reply': None,
            'requires_review': True, 'can_auto_send': False}


def move_non_campaigns(db, deal_id=None):
    """Move only untouched conversations whose every message was ruled out."""
    return db.execute("""UPDATE deals SET stage='not_campaign',version=version+1
        WHERE stage='inbox' AND user_edited=0 AND channel!='manual' AND dismissed_at=0
        AND NOT EXISTS (SELECT 1 FROM drafts WHERE deal_id=deals.id AND suppressed=0)
        AND NOT EXISTS (SELECT 1 FROM outbox WHERE deal_id=deals.id)
        AND EXISTS (SELECT 1 FROM messages WHERE deal_id=deals.id)
        AND NOT EXISTS (SELECT 1 FROM messages WHERE deal_id=deals.id
            AND (analysis_status!='ready'
                 OR json_extract(analysis,'$.is_campaign_request') IS NOT 0))
        """ + (' AND id=?' if deal_id else ''), (deal_id,) if deal_id else ()).rowcount
