import sqlite3

import pytest

from replylane.beta_accounts import Accounts
from scripts.beta_signup_alerts import check


def test_registration_receipts_are_per_creator_and_channel(tmp_path):
    accounts = Accounts(tmp_path / 'workspace' / 'beta', b'test-only-signing-key')
    invite = accounts.invite('personal@example.org', 'Personal')
    accounts.signup_link('public')
    assert check(tmp_path) == []
    uid = accounts.signup('', 'creator@example.org', 'Sam\nCreator', '@sam_creator',
                          'testing account password', True)
    [creator] = check(tmp_path)
    assert creator['name'] == 'Sam Creator'
    assert creator['instagram'] == '@sam_creator'
    assert 'contact_for_handle' not in creator
    assert creator['pending'] == ['codex', 'email']
    assert check(tmp_path, only='email') == [dict(creator, pending=['email'])]
    assert uid not in str(creator)
    check(tmp_path, 'codex', creator['event'])
    check(tmp_path, 'codex', creator['event'])
    assert check(tmp_path)[0]['pending'] == ['email']
    accounts.accept(invite, 'personal@example.org', 'Personal', 'testing the invite flow', True)
    a, b = check(tmp_path)
    assert a['event'] == creator['event']
    assert b['contact_for_handle'] == 'personal@example.org' and b['instagram'] is None
    assert b['pending'] == ['codex', 'email']
    check(tmp_path, 'email', a['event'])
    check(tmp_path, 'email', b['event'])
    assert check(tmp_path, only='email') == []
    assert check(tmp_path)[0]['pending'] == ['codex']
    check(tmp_path, 'codex', b['event'])
    accounts.start_session(uid)
    reset = accounts.invite('creator@example.org', 'Sam', user_id=uid)
    accounts.accept(reset, 'creator@example.org', 'Sam', 'a replacement password', False)
    assert check(tmp_path) == []
    with pytest.raises(ValueError):
        check(tmp_path, 'email', 'not_an_event')
    assert (tmp_path / 'signup-alerts' / 'receipts.sqlite3').stat().st_mode & 0o777 == 0o600


def test_missing_registry_cannot_be_mistaken_for_no_signups(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        check(tmp_path)
    assert not (tmp_path / 'signup-alerts').exists()
