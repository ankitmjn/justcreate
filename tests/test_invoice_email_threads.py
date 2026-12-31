"""Invoice facts in email history must retain their role and recency."""
import pytest

from replylane.invoice_extract import extract_text


THREAD = '''Hey Creator,

Just a simple PDF will do stating your name, purpose of the charges and what the charges are (11000/-). The bill has to be raised for Banyan Hospitality LLP and has to be signed by you.

The cheque with the corrected name is at the restaurant. You can pick it up anytime.

Thanks and regards,
Raghav

On 28 Oct 2026, at 15:57, Creator <creator@example.com> wrote:

I caught the Flu. I'll try and schedule the shoot as soon as I feel better, 31st is what I'm aiming for.
Please find my account details below:
Account number :- 0000000000
CRN :- 000000000
Branch IFSC :- TEST0000000
UPI ID :- creator@example
Branch name :- EXAMPLE BRANCH
Branch address :- C-12/15,EXAMPLE
GHAZIABAD
Ghaziabad 201012

On Wed, Oct 28, 2026 at 3:53 PM Raghav <operations@example.com> wrote:
Hi Creator,
I heard you've taken ill and the shoot is postponed. Please share your bank details ASAP.
I will have the cheque issued and ready in time for whenever the shoot is.
Thanks,
Raghav

On 24 Oct 2026, at 19:05, Creator <creator@example.com> wrote:
Thank you! Sounds like a plan.

On Sat, Oct 24, 2026 at 7:04 PM Agency <agency@example.com> wrote:
Let's lock in 28th October Wednesday.
Please note that the cheque dates shall be extended with the change in shoot dates.
Thanks!
Team Agency

On Sat, 24 Oct 2026, 18:48 Creator <creator@example.com> wrote:
Can we reschedule our collaboration from October 26th to October 28th instead?
I would be happy to do the Girls' Night/Date Night slot at 7 PM.

On Wed, Oct 14, 2026 at 5:48 PM Amna <brand@example.com> wrote:
Hi Creator,
Greetings from The Garden Project,
We hope this message finds you well.
As per our discussion, it is a non collab reel covering the restaurant on 26th October.
It has to be a girls' night aesthetic or a date night reel.
We operate an Insider's club offering exclusive offers for regular guests.
The payment of 11k will be done with a cheque dated 30th October.
Kindly make sure you post the reel by then.
Thanks & Regards,
Amna
The Garden Project
C-27, DDA Commercial Complex, Defence Colony, New Delhi'''


@pytest.mark.parametrize('source', [THREAD, THREAD.replace('\n', '\r\n'), THREAD.replace('\n','\\\n') + '&#x20;', '\n'.join('> '+line for line in THREAD.splitlines())])
def test_reply_thread_distinguishes_latest_bill_from_bank_and_earlier_brief(source):
    result = extract_text(source)
    fields = result['fields']
    assert fields['client_name'] == 'Banyan Hospitality LLP'
    assert fields['items'] == [{'description': 'a non collab reel covering the restaurant', 'quantity': 1, 'unit_price': '11000'}]
    assert fields['campaign'] == 'The Garden Project'
    assert fields['client_address'] == 'C-27, DDA Commercial Complex, Defence Colony, New Delhi'
    assert result['review_fields'] == ['client_address']
    assert 'Confirm' in result['field_notes']['client_address']
    assert fields['terms'] == 'The cheque with the corrected name is at the restaurant. You can pick it up anytime.'
    assert not set(fields) & {'due_date', 'publication_date', 'invoice_date', 'paid', 'creator', 'account_number', 'tax_mode'}
    assert 'Latest message' in result['evidence']['items']
    assert 'Earlier email' in result['evidence']['items']
    assert 'signed invoice' in ' '.join(result['warnings'])
    assert 'tax and withholding' not in ' '.join(result['warnings'])
    assert 'EXAMPLE' not in str(fields)


def test_bank_address_never_becomes_client_address_even_without_thread_headers():
    result = extract_text('Bill to: Example Ltd\nBranch address: 12 Bank Road\nDelhi 100001\n\nDescription: One Reel\nFee: INR 5000')
    assert 'client_address' not in result['fields']
    assert result['fields']['items'][0]['unit_price'] == '5000'


def test_email_headers_and_signoffs_do_not_extend_addresses():
    result = extract_text('Bill to: Example Ltd\nBilling address: 2 Client Street\nDelhi 110001\n\nThanks,\nOperations\n\nOn 12 Nov 2026, Earlier <old@example.com> wrote:\nAddress: 1 Old Road\nMumbai 400001')
    assert result['fields']['client_address'] == '2 Client Street\nDelhi 110001'


def test_latest_corrected_price_and_entity_replace_older_values():
    result = extract_text('Please issue the invoice to New Entity Ltd.\nThe charges are (12000/-).\nOn Wed, 11 Nov 2026, Brand <brand@example.com> wrote:\nBill to: Old Entity Ltd\nDescription: One Instagram Reel\nAmount: INR 11000\nPayment terms: Net 30 days')
    assert result['fields']['client_name'] == 'New Entity Ltd'
    assert result['fields']['items'][0]['unit_price'] == '12000'
    assert result['fields']['items'][0]['description'] == 'One Instagram Reel'


def test_conflicting_latest_price_does_not_fall_back_to_old_price():
    result = extract_text('Fee: INR 12000\nFee: INR 13000\nOn Wed, 11 Nov 2026, Brand <brand@example.com> wrote:\nDescription: One Reel\nAmount: INR 11000')
    assert not result['fields'].get('items', [{}])[0].get('unit_price')


def test_exclusive_offers_are_not_tax_terms():
    result = extract_text('One Reel, fee is 5000. Cover the exclusive offers for diners.')
    assert not any('tax' in warning for warning in result['warnings'])


def test_matching_money_in_different_notations_is_not_a_conflict():
    result = extract_text('Description: One Reel\nAmount: INR 11000\nAmount: 11k')
    assert result['fields']['items'][0]['unit_price'] == '11000'


def test_changed_cheque_date_does_not_revive_old_terms():
    result = extract_text("The cheque dates shall be extended with the change in shoot dates.\nOn Wed, 11 Nov 2026, Brand <brand@example.com> wrote:\nPayment terms: Cheque dated 30th October\nDue date: 30 October 2026")
    assert 'terms' not in result['fields'] and 'due_date' not in result['fields']
    assert any('payment date was changed' in w for w in result['warnings'])
