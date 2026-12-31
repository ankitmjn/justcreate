import pytest

from test_invoices import profile_data, save_profile, create, issue, pdf_text


def test_optional_payment_fields_start_empty_and_do_not_block_issuing(client):
    blank = client.get('/api/invoices/profile').json
    assert blank['bank_branch'] == blank['upi_id'] == ''
    profile = save_profile(client)
    assert profile['bank_branch'] == profile['upi_id'] == ''
    assert profile['missing'] == []
    row = issue(client, create(client))
    rendered = pdf_text(client.get('/api/invoices/' + row['id'] + '/pdf'))
    assert 'Branch' not in rendered and 'UPI ID' not in rendered


def test_profile_fields_persist_and_appear_in_draft_and_issued_pdf(client, sandbox):
    saved = save_profile(client, bank_branch='  Garden Road Branch  ', upi_id='  creator.test@bank  ')
    assert saved['bank_branch'] == 'Garden Road Branch'
    assert saved['upi_id'] == 'creator.test@bank'
    from replylane.web import create_app
    restarted = create_app(sandbox.extensions['settings'], start_worker=False).test_client()
    assert restarted.get('/api/invoices/profile').json['upi_id'] == 'creator.test@bank'
    row = create(client)
    for response in [client.get('/api/invoices/' + row['id'] + '/pdf')]:
        rendered = pdf_text(response)
        assert 'Branch\nGarden Road Branch' in rendered
        assert 'UPI ID\ncreator.test@bank' in rendered
    issued = issue(client, row)
    assert issued['data']['creator']['bank_branch'] == 'Garden Road Branch'
    assert issued['data']['creator']['upi_id'] == 'creator.test@bank'
    rendered = pdf_text(client.get('/api/invoices/' + row['id'] + '/pdf'))
    assert 'Branch\nGarden Road Branch' in rendered
    assert 'UPI ID\ncreator.test@bank' in rendered
    with sandbox.extensions['store'].connect() as db:
        payload = db.execute('SELECT payload FROM invoice_profile').fetchone()['payload']
    assert b'creator.test@bank' not in payload and b'Garden Road Branch' not in payload


def test_updates_affect_drafts_but_keep_issued_snapshot(client):
    save_profile(client, bank_branch='Old Branch', upi_id='old@bank')
    issued = issue(client, create(client))
    original_pdf = client.get('/api/invoices/' + issued['id'] + '/pdf').data
    draft = create(client)
    changed = client.put('/api/invoices/profile', json=profile_data(version=1, series=None, bank_branch='New Branch', upi_id='new@bank'))
    assert changed.status_code == 200
    assert client.get('/api/invoices/' + issued['id'] + '/pdf').data == original_pdf
    detail = client.get('/api/invoices/' + issued['id']).json
    assert detail['data']['creator']['upi_id'] == 'old@bank'
    rendered = pdf_text(client.get('/api/invoices/' + draft['id'] + '/pdf'))
    assert 'Branch\nNew Branch' in rendered and 'UPI ID\nnew@bank' in rendered
    assert 'old@bank' not in rendered


def test_fields_can_be_cleared_and_omitted_from_pdf(client):
    save_profile(client, bank_branch='Garden Road Branch', upi_id='creator@bank')
    result = client.put('/api/invoices/profile', json=profile_data(version=1, bank_branch='', upi_id=''))
    assert result.status_code == 200
    row = create(client)
    rendered = pdf_text(client.get('/api/invoices/' + row['id'] + '/pdf'))
    assert 'Branch' not in rendered and 'UPI ID' not in rendered


def test_older_clients_do_not_clear_optional_payment_details(client):
    save_profile(client, bank_branch='Garden Road Branch', upi_id='creator@bank')
    result = client.put('/api/invoices/profile', json=profile_data(version=1, display_name='Updated Creator'))
    assert result.status_code == 200
    assert result.json['bank_branch'] == 'Garden Road Branch'
    assert result.json['upi_id'] == 'creator@bank'


def test_existing_stored_profiles_without_new_fields_remain_readable(client, sandbox):
    save_profile(client)
    service = sandbox.extensions['invoices']
    with sandbox.extensions['store'].connect() as db:
        row = db.execute('SELECT payload FROM invoice_profile').fetchone()
        profile = service.unpack(row['payload'])
        profile.pop('bank_branch'); profile.pop('upi_id')
        db.execute('UPDATE invoice_profile SET payload=?', (service.pack(profile),))
    result = client.get('/api/invoices/profile').json
    assert result['bank_branch'] == result['upi_id'] == ''
    assert result['missing'] == []
    assert result['version'] == 1


@pytest.mark.parametrize('upi', ['name', 'name@@bank', 'name with spaces@bank', 'upi://pay?pa=name@bank', 'name@', '@bank', 'name\n@bank', 'x'*201])
def test_invalid_upi_is_rejected_without_saving(client, upi):
    before = client.get('/api/invoices/profile').json
    response = client.put('/api/invoices/profile', json=profile_data(upi_id=upi))
    assert response.status_code == 400
    assert client.get('/api/invoices/profile').json == before


@pytest.mark.parametrize('branch', ['x'*201, 'First line\nSecond line'])
def test_branch_length_and_single_line_validation(client, branch):
    response = client.put('/api/invoices/profile', json=profile_data(bank_branch=branch))
    assert response.status_code == 400
