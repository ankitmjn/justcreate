"""Describe confirmed campaign work from source context without assuming a content format."""
import pytest

from replylane.invoice_extract import extract_text
from test_invoice_gst_certificate import CERTIFICATE

BRIEF = '''We’re pleased to confirm your collaboration with Harbour Mall for the Summer Stories Campaign. Please find the details below:

Event Details
Event: Summer Stories
Venue: Harbour Mall, Mumbai
Shoot Dates: Choose a date between 27 August and 20 September 2026
Timings: Between 10:00 AM and 7:00 PM
Assigned Brands: The assigned brands will be shared separately.
Collaboration Fee: INR 10,000 (with ad right)
Please ensure your content focuses on the assigned brands while also capturing the overall ambience and shopping experience as part of the Summer Stories Campaign.'''
DESCRIPTION = 'Content creation for the Summer Stories campaign at Harbour Mall, Mumbai (with ad right)'


def test_confirmed_campaign_brief_proposes_description_and_campaign():
    result = extract_text(BRIEF)
    assert result['fields']['items'] == [{'description': DESCRIPTION, 'quantity': 1, 'unit_price': '10000'}]
    assert result['fields']['campaign'] == 'Summer Stories'
    assert not {'invoice_date', 'publication_date', 'due_date'} & result['fields'].keys()
    assert 'Event: Summer Stories' in result['evidence']['items']
    assert 'Venue: Harbour Mall, Mumbai' in result['evidence']['items']
    assert 'Please ensure your content' in result['evidence']['items']
    assert result['requires_review'] is True


def test_full_brief_and_gst_certificate_propose_both_service_and_billing_identity(client):
    before = client.get('/api/invoices').json
    result = client.post('/api/invoices/extract', json={'message': BRIEF + '\n\n' + CERTIFICATE})
    assert result.status_code == 200
    assert result.json['fields']['items'][0]['description'] == DESCRIPTION
    assert result.json['fields']['client_name'] == 'ASTER COMMUNICATION LLP'
    assert result.json['fields']['client_gstin'] == '07ABCDE1234F1Z5'
    assert client.get('/api/invoices').json == before


@pytest.mark.parametrize('line', ['Description: Event coverage and editing', 'Deliverables: One Reel and two Stories'])
def test_explicit_description_takes_priority(line):
    result = extract_text(BRIEF + '\n' + line)
    assert result['fields']['items'][0]['description'] == line.split(': ', 1)[1]


def test_explicit_reel_count_takes_priority():
    result = extract_text(BRIEF + '\nWe need one Instagram Reel.')
    assert result['fields']['items'][0]['description'] == 'one Instagram Reel'


@pytest.mark.parametrize('rights', ['with ad rights for 30 days', 'without ad rights', 'including usage rights for six months'])
def test_rights_scope_is_preserved_verbatim(rights):
    result = extract_text(BRIEF.replace('with ad right', rights))
    assert result['fields']['items'][0]['description'].endswith('(' + rights + ')')


def test_no_rights_or_venue_are_invented_when_not_supplied():
    result = extract_text(BRIEF.replace(' (with ad right)', '').replace('Venue: Harbour Mall, Mumbai\n', ''))
    assert result['fields']['items'][0]['description'] == 'Content creation for the Summer Stories campaign'


def test_campaign_can_come_from_confirmation_sentence():
    result = extract_text(BRIEF.replace('Event: Summer Stories\n', ''))
    assert result['fields']['campaign'] == 'Summer Stories'
    assert result['fields']['items'][0]['description'] == DESCRIPTION


def test_campaign_suffix_is_not_duplicated():
    result = extract_text(BRIEF.replace('Event: Summer Stories', 'Campaign: Summer Stories Campaign'))
    assert 'Campaign campaign' not in result['fields']['items'][0]['description']


@pytest.mark.parametrize('source', [
    'Collaboration Fee: INR 10000 (with ad right)',
    'Event: Summer Stories\nVenue: Harbour Mall\nFee: INR 10000',
    BRIEF.replace('confirm your collaboration', 'invite you to an event'),
    BRIEF.replace('Please ensure your content', 'We hope everyone'),
    BRIEF.replace('Event: Summer Stories', 'Event: Summer Stories\nEvent: Winter Stories'),
    BRIEF.replace('Venue: Harbour Mall, Mumbai', 'Venue: Harbour Mall, Mumbai\nVenue: Other Mall, Delhi'),
    BRIEF + '\nCollaboration Fee: INR 15000',
    BRIEF + '\nDescription: First scope\nDescription: Second scope',
    BRIEF + '\nCampaign: First Campaign\nCampaign: Second Campaign',
])
def test_incomplete_or_conflicting_context_does_not_generate_a_description(source):
    result = extract_text(source)
    assert not result['fields'].get('items') or result['fields']['items'][0]['description'] == ''


def test_later_fee_uses_earlier_brief_description_and_retains_evidence():
    result = extract_text('Collaboration Fee: INR 12000\n\nOn Tuesday, Agency wrote:\n' + BRIEF)
    assert result['fields']['items'] == [{'description': DESCRIPTION, 'quantity': 1, 'unit_price': '12000'}]
    assert 'Latest message: Collaboration Fee: INR 12000' in result['evidence']['items']
    assert 'Earlier email 1: Event: Summer Stories' in result['evidence']['items']


def test_windows_line_endings_and_saved_source_are_supported():
    result = extract_text(BRIEF.replace('\n', '\r\n'))
    assert result['fields']['items'][0]['description'] == DESCRIPTION
    assert extract_text(result['source_text'])['fields'] == result['fields']
