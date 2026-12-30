from datetime import timedelta
from unittest.mock import ANY, Mock, patch

import pytest
import requests
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from requests import HTTPError, Timeout

from efile.models import FilingDraft, PaymentAccountRemoval, PaymentFeeCalculation
from efile.services.payment_accounts import remove_payment_account
from efile.services.payment_operations import PaymentAccountBusy, payment_reservation, process_payment_removals

URL = reverse("api:delete_payment_account", args=["old-card"])
ACCOUNT = {"paymentAccountID": "old-card", "paymentAccountTypeCode": "CC"}


def make_removal_due():
    # SQLite's Now() has millisecond precision. A Python timestamp from the
    # same millisecond can still be in the future when the worker polls.
    PaymentAccountRemoval.objects.update(next_attempt_at=timezone.now() - timedelta(seconds=1))


@pytest.fixture(autouse=True)
def active_accounts(monkeypatch):
    monkeypatch.setattr("efile.services.payment_accounts.payment_accounts", lambda *args, **kwargs: [ACCOUNT])


@pytest.fixture
def user(client, django_user_model):
    user = django_user_model.objects.create_user(username="remove-card", tyler_jurisdiction="illinois")
    client.force_login(user)
    session = client.session
    session["jurisdiction"] = "illinois"
    session["auth_tokens"] = {"TYLER-TOKEN-ILLINOIS": "token"}
    session.save()
    return user


def test_service_removes_authenticated_account(settings):
    settings.EFSP_URL = "https://efsp.example"
    with (
        patch("efile.services.payment_accounts.payment_accounts", return_value=[ACCOUNT]),
        patch("efile.services.payment_accounts.requests.delete", return_value=Mock()) as delete,
    ):
        remove_payment_account("illinois", "token", "old-card")
    assert delete.call_args.args[0] == "https://efsp.example/jurisdictions/illinois/payments/payment-accounts/old-card"
    assert delete.call_args.kwargs["headers"]["tyler-token-illinois"] == "token"


@pytest.mark.parametrize("accounts", [[], [{**ACCOUNT, "paymentAccountTypeCode": "WV"}]])
def test_service_rejects_unlisted_accounts_and_waivers(accounts):
    with (
        patch("efile.services.payment_accounts.payment_accounts", return_value=accounts),
        patch("efile.services.payment_accounts.requests.delete") as delete,
        pytest.raises(ValueError),
    ):
        remove_payment_account("illinois", "token", "old-card")
    delete.assert_not_called()


@pytest.mark.django_db
def test_removal_clears_only_matching_editable_drafts(client, user):
    drafts = [
        FilingDraft.objects.create(
            user=user,
            jurisdiction=jurisdiction,
            status=status,
            selected_payment_account_id=account_id,
            quoted_fee_total="12.00",
            quoted_fee_fingerprint="old-quote",
            selected_payment_account_type="CC",
        )
        for jurisdiction, status, account_id in [
            ("illinois", "draft", "old-card"),
            ("illinois", "error", "old-card"),
            ("illinois", "submitted", "old-card"),
            ("vermont", "draft", "old-card"),
            ("illinois", "draft", "another-card"),
        ]
    ]
    with patch("efile.services.payment_operations.remove_payment_account") as remove:
        response = client.delete(URL)
        remove.assert_not_called()
        process_payment_removals()
    assert response.status_code == 202
    remove.assert_called_once_with("illinois", "token", "old-card", missing_ok=True, before_delete=ANY)
    for index, draft in enumerate(drafts):
        draft.refresh_from_db()
        assert draft.quoted_fee_total == ("" if index < 2 else "12.00")
        if index < 2:
            assert draft.selected_payment_account_id == ""
            assert draft.quoted_fee_fingerprint == ""


@pytest.mark.django_db
@pytest.mark.parametrize("error,failed", [(Timeout(), False), (HTTPError(), False), (ValueError(), True)])
def test_failed_removal_keeps_selection(client, user, error, failed):
    draft = FilingDraft.objects.create(user=user, jurisdiction="illinois", selected_payment_account_id="old-card")
    with patch("efile.services.payment_operations.remove_payment_account", side_effect=error):
        assert client.delete(URL).status_code == 202
        process_payment_removals()
        assert PaymentAccountRemoval.objects.get().failed is failed
    draft.refresh_from_db()
    assert draft.selected_payment_account_id == "old-card"


@pytest.mark.django_db
def test_removal_requires_matching_login(client, user):
    with patch("efile.services.payment_operations.remove_payment_account") as remove:
        assert client.delete(URL + "?jurisdiction=vermont").status_code == 401
        client.logout()
        assert client.delete(URL).status_code == 401
    remove.assert_not_called()


@pytest.mark.django_db
def test_removal_requires_csrf_and_delete(client, user):
    with patch("efile.services.payment_operations.remove_payment_account") as remove:
        assert client.get(URL).status_code == 405
        assert client.post(URL).status_code == 405
        protected = Client(enforce_csrf_checks=True)
        protected.cookies = client.cookies
        assert protected.delete(URL).status_code == 403
    remove.assert_not_called()


@pytest.mark.django_db
def test_last_of_two_quotes_drains_confirmed_removal(client, user):
    with patch("efile.services.payment_operations.remove_payment_account") as remove:
        with payment_reservation("illinois", "old-card"):
            with payment_reservation("illinois", "old-card"):
                assert client.delete(URL).status_code == 202
                assert client.delete(URL).status_code == 202
            process_payment_removals()
            with pytest.raises(PaymentAccountBusy), payment_reservation("illinois", "old-card"):
                pytest.fail("A queued deletion must take precedence over a new quote")
            with payment_reservation("illinois", "other-card"), payment_reservation("vermont", "old-card"):
                pass
            remove.assert_not_called()
        call_command("process_payment_removals", once=True)
        remove.assert_called_once_with("illinois", "token", "old-card", missing_ok=True, before_delete=ANY)
        assert not PaymentAccountRemoval.objects.exists()


@pytest.mark.django_db
def test_lost_quote_response_never_turns_into_automatic_delete_on_lease_expiry(client, user):
    with patch("efile.services.payment_operations.remove_payment_account") as remove:
        with pytest.raises(requests.Timeout), payment_reservation("illinois", "old-card") as operation:
            assert client.delete(URL).status_code == 202
            with patch("requests.post", side_effect=requests.Timeout()):
                operation.post("https://efsp.example/fees", timeout=10)
        process_payment_removals()
        remove.assert_not_called()
        PaymentFeeCalculation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        process_payment_removals()
        process_payment_removals()
        remove.assert_not_called()
        assert PaymentAccountRemoval.objects.get().failed
        assert not PaymentFeeCalculation.objects.exists()


@pytest.mark.django_db
def test_expired_session_restores_method_and_reports_failure(client, user):
    with patch("efile.services.payment_operations.remove_payment_account") as remove:
        with payment_reservation("illinois", "old-card"):
            assert client.delete(URL).status_code == 202
            PaymentAccountRemoval.objects.update(session_key="expired")
        process_payment_removals()
        remove.assert_not_called()
        status = client.get(reverse("api:payment_removal_status")).json()
        assert status == {"pending": False, "failed": True}
        with patch("efile.api.auth_views.requests.get", return_value=Mock(status_code=401)):
            accounts = client.get(reverse("api:payment_accounts")).json()
            assert accounts["removal_status"] == status
        assert client.delete(URL).status_code == 202
        process_payment_removals()
        remove.assert_called_once()


@pytest.mark.django_db
def test_already_deleted_at_tyler_reconciles_after_lost_response(client, user, monkeypatch):
    accounts = [ACCOUNT]
    monkeypatch.setattr("efile.services.payment_accounts.payment_accounts", lambda *args, **kwargs: accounts)
    with patch("efile.services.payment_accounts.requests.delete") as delete:
        delete.side_effect = requests.Timeout()
        assert client.delete(URL).status_code == 202
        process_payment_removals()
        accounts.clear()
        make_removal_due()
        process_payment_removals()
        delete.assert_called_once()
        assert not PaymentAccountRemoval.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_two_workers_claim_one_delete(client, user):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.db import connections

    entered, finish = Event(), Event()

    def delete(*args, **kwargs):
        entered.set()
        assert finish.wait(10)

    def work():
        try:
            process_payment_removals()
        finally:
            connections.close_all()

    assert client.delete(URL).status_code == 202
    with patch("efile.services.payment_operations.remove_payment_account", side_effect=delete) as remove:
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(work)
            try:
                assert entered.wait(10)
                process_payment_removals()
                remove.assert_called_once()
            finally:
                finish.set()
            first.result(timeout=10)
        assert not PaymentAccountRemoval.objects.exists()


@pytest.mark.django_db
def test_unowned_method_cannot_be_queued(client, user):
    with patch("efile.services.payment_accounts.payment_accounts", return_value=[]):
        assert client.delete(URL).status_code == 400
    assert not PaymentAccountRemoval.objects.exists()


@pytest.mark.django_db
def test_expired_quote_cannot_start_upstream_call():
    with payment_reservation("illinois", "old-card") as operation:
        PaymentFeeCalculation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        with pytest.raises(PaymentAccountBusy):
            operation.post("https://efsp.example/fees", timeout=10)


@pytest.mark.django_db
def test_final_retry_only_reconciles_with_tyler(client, user):
    assert client.delete(URL).status_code == 202
    PaymentAccountRemoval.objects.update(attempts=6, delete_attempts=6)
    with patch("efile.services.payment_operations.remove_payment_account") as remove:
        process_payment_removals()
        remove.assert_not_called()
    assert PaymentAccountRemoval.objects.get().failed


@pytest.mark.django_db
@pytest.mark.parametrize("outcome", [504, KeyboardInterrupt()])
def test_uncertain_proxy_outcome_keeps_the_account_guard(client, user, outcome):
    def send(*args, **kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        return Mock(status_code=outcome)

    with patch("requests.post", side_effect=send):
        try:
            with payment_reservation("illinois", "old-card") as operation:
                assert client.delete(URL).status_code == 202
                operation.post("https://efsp.example/fees", timeout=10)
        except KeyboardInterrupt:
            pass
    with patch("efile.services.payment_operations.remove_payment_account") as remove:
        process_payment_removals()
        remove.assert_not_called()
    assert PaymentFeeCalculation.objects.exists()


@pytest.mark.django_db
def test_slow_account_lookup_cannot_delete_after_another_worker_finished(client, user, monkeypatch):
    assert client.delete(URL).status_code == 202

    def slow_lookup(*args, **kwargs):
        # Simulate a stalled account-list request outliving the claim. Another
        # worker recovers the job before the first receives its stale list.
        if PaymentAccountRemoval.objects.get().attempts == 1:
            make_removal_due()
            process_payment_removals()
        return [ACCOUNT]

    monkeypatch.setattr("efile.services.payment_accounts.payment_accounts", slow_lookup)
    with patch("efile.services.payment_accounts.requests.delete", return_value=Mock(status_code=204)) as delete:
        process_payment_removals()
        delete.assert_called_once()
    assert not PaymentAccountRemoval.objects.exists()


@pytest.mark.django_db
def test_redirect_does_not_confirm_deletion(client, user):
    assert client.delete(URL).status_code == 202
    response = requests.Response()
    response.status_code = 302
    with patch("efile.services.payment_accounts.requests.delete", return_value=response):
        process_payment_removals()
    assert PaymentAccountRemoval.objects.get().failed


@pytest.mark.django_db
def test_retry_after_temporary_failure_rechecks_original_method_with_index_paused(client, user, settings, monkeypatch):
    settings.FILING_CODE_SEARCH_ENABLED = False
    settings.EFSP_URL = "https://efsp.invalid"
    other = dict(ACCOUNT, paymentAccountID="other-card")
    accounts = [ACCOUNT, other]
    monkeypatch.setattr("efile.services.payment_accounts.payment_accounts", lambda *args, **kwargs: accounts)
    assert client.delete(URL).status_code == 202
    with patch(
        "efile.services.payment_accounts.requests.delete", side_effect=[Timeout(), Mock(status_code=204)]
    ) as delete:
        call_command("process_payment_removals", once=True)
        assert client.delete(URL).status_code == 202
        call_command("process_payment_removals", once=True)
        delete.assert_called_once()
        accounts.reverse()
        make_removal_due()
        call_command("process_payment_removals", once=True)
        call_command("process_payment_removals", once=True)
        assert [call.args[0] for call in delete.call_args_list] == [
            "https://efsp.invalid/jurisdictions/illinois/payments/payment-accounts/old-card"
        ] * 2
    assert not PaymentAccountRemoval.objects.exists()


@pytest.mark.django_db
def test_worker_never_substitutes_another_method_or_deletes_a_waiver(client, user, monkeypatch):
    assert client.delete(URL).status_code == 202
    accounts = [dict(ACCOUNT, paymentAccountID="other-card"), dict(ACCOUNT, paymentAccountTypeCode="WV")]
    monkeypatch.setattr("efile.services.payment_accounts.payment_accounts", lambda *args, **kwargs: accounts)
    with patch("efile.services.payment_accounts.requests.delete") as delete:
        process_payment_removals()
        delete.assert_not_called()
    assert PaymentAccountRemoval.objects.get().failed


def test_worker_keeps_polling_after_a_failed_cycle(settings):
    from efile.management.commands import process_payment_removals as worker

    settings.FILING_CODE_SEARCH_ENABLED = False
    stopped = Mock()
    stopped.is_set.side_effect = [False, False, True]
    with (
        patch.object(
            worker, "process_payment_removals", side_effect=[RuntimeError("temporary failure"), None]
        ) as drain,
        patch.object(worker.connections, "close_all") as close,
    ):
        worker.run_worker(stopped)
    assert drain.call_count == close.call_count == stopped.wait.call_count == 2


@pytest.mark.django_db
@pytest.mark.parametrize("still_listed", [True, False])
def test_delete_404_requires_fresh_account_list(client, user, still_listed):
    assert client.delete(URL).status_code == 202
    draft = FilingDraft.objects.create(user=user, jurisdiction="illinois", selected_payment_account_id="old-card")
    with (
        patch(
            "efile.services.payment_accounts.payment_accounts",
            side_effect=[[ACCOUNT], [ACCOUNT] if still_listed else []],
        ),
        patch("requests.delete", return_value=Mock(status_code=404)),
    ):
        process_payment_removals()
    draft.refresh_from_db()
    assert draft.selected_payment_account_id == ("old-card" if still_listed else "")
    assert PaymentAccountRemoval.objects.filter(failed=True).exists() is still_listed


@pytest.mark.django_db
def test_account_lookup_failures_do_not_exhaust_delete_budget(client, user):
    assert client.delete(URL).status_code == 202
    with (
        patch("efile.services.payment_accounts.payment_accounts", side_effect=[Timeout()] * 6 + [[ACCOUNT]]),
        patch("requests.delete", return_value=Mock(status_code=204)) as delete,
    ):
        for _ in range(7):
            make_removal_due()
            process_payment_removals()
        delete.assert_called_once()
    assert not PaymentAccountRemoval.objects.exists()


@pytest.mark.django_db
def test_connect_timeout_does_not_hold_unsent_quote(client, user):
    with pytest.raises(requests.ConnectTimeout), payment_reservation("illinois", "old-card") as operation:
        assert client.delete(URL).status_code == 202
        with patch("requests.post", side_effect=requests.ConnectTimeout()):
            operation.post("https://efsp.example/fees", timeout=10)
    with patch("efile.services.payment_operations.remove_payment_account") as remove:
        process_payment_removals()
        remove.assert_called_once()
