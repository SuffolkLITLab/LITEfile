"""Coordinate fee quotes, submissions and confirmed removals for shared Tyler accounts."""

import logging
from contextlib import contextmanager
from datetime import timedelta
from threading import Event, Thread

import requests
from django.conf import settings
from django.contrib.auth import get_user
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import DatabaseError, connections, transaction
from django.db.models import Exists, OuterRef
from django.db.models.functions import Now
from django.http import HttpRequest, HttpResponse

from efile.models import FilingDraft, PaymentAccountRemoval, PaymentFeeCalculation
from efile.services.document_preparation_queue import release_connection
from efile.services.payment_accounts import removable_payment_account, remove_payment_account
from efile.utils.jurisdiction_stuff import session_jurisdiction_token

logger = logging.getLogger(__name__)
REMOVING = "This payment method is being removed. Choose another payment method."
REMOVAL_FAILED = "Sign in again before removing this payment method."


class PaymentAccountBusy(Exception):
    pass


def pending_removals(jurisdiction):
    return PaymentAccountRemoval.objects.filter(jurisdiction=jurisdiction, failed=False)


def removal_status(user, jurisdiction):
    states = set(
        PaymentAccountRemoval.objects.filter(user=user, jurisdiction=jurisdiction).values_list("failed", flat=True)
    )
    return {"pending": False in states, "failed": True in states}


class PaymentReservation:
    def __init__(self, quote, lifetime):
        self.id = quote.pk
        self.lease = PaymentFeeCalculation.objects.filter(pk=quote.pk)
        self.lifetime = lifetime
        self.uncertain = False
        self.stopped = Event()

    def renew(self):
        if not self.lease.filter(expires_at__gt=Now()).update(expires_at=Now() + self.lifetime):
            raise PaymentAccountBusy("This payment check expired. Choose the payment method again.")

    def heartbeat(self):
        # A read timeout measures inactivity, not total time. Slow, live calls
        # keep their reservation without tying up a pool connection between ticks.
        while not self.stopped.wait(60):
            try:
                self.renew()
            except PaymentAccountBusy:
                return
            except DatabaseError:
                logger.exception("Could not renew payment reservation")
            finally:
                connections.close_all()

    def post(self, url, *, timeout, **kwargs):
        self.renew()
        release_connection()
        # The proxy can lose contact with Tyler after sending the request.
        # Only a definitive response permits removal, even on worker shutdown.
        self.uncertain = True
        try:
            response = requests.post(url, timeout=timeout, **kwargs)
        except requests.ConnectTimeout:
            # The request never reached the proxy. Read timeouts are ambiguous.
            self.uncertain = False
            raise
        self.uncertain = response.status_code >= 500 or response.status_code == 408
        return response


@contextmanager
def payment_reservation(jurisdiction, account_id, *, timeout=None):
    # Publish before checking the other table. Removal likewise commits before
    # checking for quotes, so the two cannot both pass admission.
    lifetime = timedelta(seconds=(timeout or settings.EFSP_FEE_READ_TIMEOUT_SECONDS) + 120)
    with transaction.atomic(durable=True):
        quote = PaymentFeeCalculation.objects.create(
            jurisdiction=jurisdiction, account_id=account_id, expires_at=Now() + lifetime
        )
    operation = PaymentReservation(quote, lifetime)
    try:
        if pending_removals(jurisdiction).filter(account_id=account_id).exists():
            raise PaymentAccountBusy(REMOVING)
        Thread(target=operation.heartbeat, daemon=True).start()
        yield operation
    finally:
        operation.stopped.set()
        try:
            if operation.uncertain:
                operation.lease.update(expires_at=Now() + lifetime)
            else:
                operation.lease.delete()
        except DatabaseError:
            logger.exception("Could not finalize payment account work")


def request_removal(request, jurisdiction, account_id, token):
    # Validate ownership before publishing a reservation that affects the firm.
    if len(account_id) > 255:
        raise ValueError("Invalid payment method.")
    if pending_removals(jurisdiction).filter(user=request.user, account_id=account_id).exists():
        return
    removable_payment_account(jurisdiction, token, account_id)
    with transaction.atomic(durable=True):
        removal, _ = PaymentAccountRemoval.objects.select_for_update().get_or_create(
            jurisdiction=jurisdiction,
            account_id=account_id,
            defaults={"user": request.user, "session_key": request.session.session_key},
        )
        if not removal.failed and removal.user_id != request.user.pk:
            raise PaymentAccountBusy(
                "This payment method is already scheduled for removal. Refresh your payment methods."
            )
        if removal.failed:
            removal.delete()
            PaymentAccountRemoval.objects.create(
                jurisdiction=jurisdiction,
                account_id=account_id,
                user=request.user,
                session_key=request.session.session_key,
            )


def finish_removal(removal):
    """Claim once for all workers. A crash or uncertain DELETE is reconciled by reading Tyler again."""
    match = {"jurisdiction": removal.jurisdiction, "account_id": removal.account_id}
    if PaymentFeeCalculation.objects.filter(**match).exists():
        return False

    jobs = PaymentAccountRemoval.objects.filter(pk=removal.pk, failed=False, attempts=removal.attempts)
    # A dead worker becomes retryable after the claim expires.
    # Fence all writes by attempt so a late result cannot change a newer job.
    attempt = removal.attempts + 1
    if not jobs.filter(next_attempt_at__lte=Now()).update(
        attempts=attempt, next_attempt_at=Now() + timedelta(minutes=5)
    ):
        return False
    claimed = PaymentAccountRemoval.objects.filter(pk=removal.pk, attempts=attempt)

    def renew_claim():
        # A slow account lookup can outlive the claim. Check ownership again
        # immediately before DELETE and leave time for the response.
        if not claimed.filter(failed=False, next_attempt_at__gt=Now()).update(
            next_attempt_at=Now() + timedelta(minutes=5), delete_attempts=removal.delete_attempts + 1
        ):
            raise PaymentAccountBusy("Removal claim expired.")
        release_connection()

    try:
        # Reuse the requester's original session, including Django's expiry
        # and authentication-hash checks. Never store a second Tyler token.
        request = HttpRequest()
        request.COOKIES[settings.SESSION_COOKIE_NAME] = removal.session_key
        SessionMiddleware(lambda _: HttpResponse()).process_request(request)
        user = get_user(request)
        token = session_jurisdiction_token(request.session, removal.jurisdiction)
        if user.pk != removal.user_id or not token or user.tyler_jurisdiction != removal.jurisdiction:
            raise ValueError(REMOVAL_FAILED)
        release_connection()
        # A previous DELETE may have succeeded before its response was lost.
        if removal.delete_attempts < 6:
            remove_payment_account(
                removal.jurisdiction, token, removal.account_id, missing_ok=True, before_delete=renew_claim
            )
        elif removable_payment_account(removal.jurisdiction, token, removal.account_id, missing_ok=True):
            # One last read after the cooldown. Do not send further DELETEs, or
            # offer this method again until Tyler confirms that it still exists.
            raise ValueError("The payment method is still on the account.")
    except PaymentAccountBusy:
        return False
    except (ValueError, requests.RequestException) as error:
        if isinstance(error, requests.RequestException):
            status = error.response.status_code if error.response is not None else None
            if status is None or status >= 500 or status in (408, 429):
                delay = min(300, 15 * 2 ** min(attempt - 1, 5))
                claimed.update(next_attempt_at=Now() + timedelta(seconds=delay))
                return False
        claimed.update(failed=True, session_key="")
        return False
    with transaction.atomic():
        if claimed.select_for_update().exists():
            FilingDraft.objects.filter(
                jurisdiction=removal.jurisdiction,
                selected_payment_account_id=removal.account_id,
                status__in=[FilingDraft.Status.DRAFT, FilingDraft.Status.ERROR],
            ).update(
                selected_payment_account_id="",
                selected_payment_account_name="",
                selected_payment_account_type="",
                quoted_fee_total="",
                quoted_fee_breakdown=[],
                quoted_fee_fingerprint="",
            )
            claimed.delete()
            return True
    return False


def process_payment_removals():
    """Recover pending work even if the requesting browser or web worker has gone."""
    # An expired reservation has no confirmed upstream outcome. Never send a queued
    # DELETE just because the heartbeat stopped or the court response was lost.
    with transaction.atomic():
        expired = list(PaymentFeeCalculation.objects.select_for_update().filter(expires_at__lte=Now())[:100])
        for quote in expired:
            pending_removals(quote.jurisdiction).filter(account_id=quote.account_id).update(failed=True, session_key="")
            quote.delete()
    PaymentAccountRemoval.objects.filter(failed=True, next_attempt_at__lt=Now() - timedelta(days=1)).delete()
    active_quotes = PaymentFeeCalculation.objects.filter(
        jurisdiction=OuterRef("jurisdiction"), account_id=OuterRef("account_id")
    )
    pending = PaymentAccountRemoval.objects.filter(failed=False, next_attempt_at__lte=Now()).exclude(
        Exists(active_quotes)
    )
    for removal in pending.order_by("next_attempt_at")[:8]:
        finish_removal(removal)
