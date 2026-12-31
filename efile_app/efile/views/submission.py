import json
import logging
import uuid

from django.conf import settings
from django.core.cache import caches
from django.db import DatabaseError, transaction
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from efile.api.suffolk_api_views import get_tyler_token
from efile.models import FilingDraft
from efile.services.case_filing_types import CaseCodesChanged, check_saved_filing_types, verified_case_codes
from efile.services.court_payments import payment_error, validate_filing_payment
from efile.services.current_drafts import clear_current_draft, get_current_draft, resolve_explicit_draft
from efile.services.disclaimers import validate_acceptance
from efile.services.docket_lookup import DocketLoginRequired
from efile.services.document_previews import require_document_previews
from efile.services.draft_urls import draft_url
from efile.services.drafts import SUBMISSION_OUTCOME_STATUSES
from efile.services.existing_cases import needs_case_lookup
from efile.services.fee_quotes import fee_fingerprint, fee_quote_is_usable
from efile.services.filing_availability import draft_unavailable_message
from efile.services.filing_plans import mark_attached_items_filed
from efile.services.payment_operations import PaymentAccountBusy, payment_reservation
from efile.services.submission_errors import PRE_SUBMIT_ERROR_CODES, SubmissionErrorCode
from efile.utils.efsp_security import require_efsp_login

from .confirmation import LAST_SUBMITTED_DRAFT_SESSION_KEY
from .session_api import forward_final_filing

logger = logging.getLogger(__name__)

# Only a clean DRAFT may be submitted. A draft is deliberately never auto-recovered
# out of SUBMITTING or ERROR: without an idempotency key on the external filing API,
# a retry after an ambiguous outcome could file a second time. Those states require
# manual review instead.
_CLAIMABLE_STATUSES = (FilingDraft.Status.DRAFT,)

# Shared by every machine, so any one can answer the status check. Longer than
# any submit request can run (court read timeout plus the checks before it); a
# marker left by a machine stopped mid-request only delays "not sent".
shared_cache = caches["shared"]
SUBMIT_REQUEST_MARKER_SECONDS = 600
SUBMIT_REQUEST_SLOTS = 4


@transaction.atomic
def _claim_for_submission(
    draft: FilingDraft, acceptance: dict, *, checked_fingerprint=None, checked_correction=None
) -> bool:
    """Atomically move a DRAFT into SUBMITTING, recording the accepted court requirements.

    Only one request can win this transition, so concurrent double-clicks cannot
    each forward to the external API. A draft already SUBMITTING or ERROR is not
    reclaimed here -- those are not safe to retry automatically.
    """
    locked = FilingDraft.objects.select_for_update().get(pk=draft.pk)
    if locked.status not in _CLAIMABLE_STATUSES:
        return False
    if checked_fingerprint is not None and fee_fingerprint(locked) != checked_fingerprint:
        raise ValueError("This filing changed while we checked your payment. Reload Review before submitting.")
    if checked_correction is not None:
        from efile.services.corrections import readiness_fingerprint

        if readiness_fingerprint(locked) != checked_correction:
            raise ValueError("This correction changed while we checked it. Reload Review before submitting.")
    if message := draft_unavailable_message(locked):
        raise ValueError(message)
    require_document_previews(locked)
    claimed = FilingDraft.objects.filter(pk=draft.pk, status__in=_CLAIMABLE_STATUSES).update(
        status=FilingDraft.Status.SUBMITTING,
        disclaimer_acceptance=acceptance,
        updated_at=timezone.now(),
        submission_operation=uuid.uuid4(),
    )
    if claimed:
        from efile.services.analytics import record_event

        draft.refresh_from_db(fields=["submission_operation"])
        record_event(draft, "submission_attempt", operation=draft.submission_operation)
        draft.status = FilingDraft.Status.SUBMITTING
        draft.disclaimer_acceptance = acceptance
    return bool(claimed)


def _release_claim(draft: FilingDraft) -> None:
    """Return a claimed draft to DRAFT when nothing was filed (pre-call or rejection)."""
    FilingDraft.objects.filter(pk=draft.pk, status=FilingDraft.Status.SUBMITTING).update(
        status=FilingDraft.Status.DRAFT,
        updated_at=timezone.now(),
    )
    draft.status = FilingDraft.Status.DRAFT


def _json_payload(response: JsonResponse) -> dict:
    try:
        return json.loads(response.content.decode(response.charset or "utf-8"))
    except (AttributeError, UnicodeDecodeError, ValueError):
        return {}


def _failed_before_external_call(payload: dict) -> bool:
    """True only when the submit view rejected the request before calling the API."""
    if "api_status_code" in payload:
        return False
    return payload.get("error_code") in PRE_SUBMIT_ERROR_CODES


def _confirmed_api_rejection(payload: dict) -> bool:
    """True when the filing was definitely not accepted.

    That is a 4xx from the filing API, or a rejection it made before sending
    anything to the court.
    """
    if payload.get("rejected_before_filing") is True:
        return True
    code = payload.get("api_status_code")
    # A timeout is ambiguous, and a conflict can mean the filing already exists.
    return isinstance(code, int) and 400 <= code < 500 and code not in (408, 409)


@require_http_methods(["POST"])
@require_efsp_login(session_jurisdiction=True)
def submit_final_filing(request):
    """Submit through the session path, guarding against duplicate external filings."""

    jurisdiction = request.session.get("jurisdiction")
    draft = get_current_draft(request, jurisdiction=jurisdiction, resume_latest=False)

    if draft is None:
        return JsonResponse(
            {"success": False, "error": "Open your filing and review it before submitting."}, status=400
        )

    # Checks before the claim (payment account, a correction's original filings)
    # call the court and can take a while. Until this request ends, the status
    # check must not call the draft "not sent", or a filer whose connection
    # dropped would be told to try again while this request can still file.
    marker = _mark_submit_request(draft.pk)
    try:
        return _submit_draft(request, draft)
    finally:
        _clear_submit_request(marker)


def _submit_request_keys(draft_id) -> list[str]:
    return [f"submit-request:{draft_id}:{slot}" for slot in range(SUBMIT_REQUEST_SLOTS)]


def _mark_submit_request(draft_id) -> tuple[str, str] | None:
    """Record this request as running, in a slot no overlapping request shares.

    Each request has its own slot, so one that ends (say, a second tab's
    submit that fails a check) cannot clear the mark of one still running.
    ``add`` inserts only if the slot is free, which the database makes atomic.
    """
    token = uuid.uuid4().hex
    for key in _submit_request_keys(draft_id):
        if shared_cache.add(key, token, SUBMIT_REQUEST_MARKER_SECONDS):
            return key, token
    # Every slot is held by overlapping requests, which keep the draft "pending".
    return None


def _clear_submit_request(marker) -> None:
    if marker is None:
        return
    key, token = marker
    try:
        if shared_cache.get(key) == token:
            shared_cache.delete(key)
    except DatabaseError:
        # Never let cleanup replace the response. A mark left behind only keeps
        # the status check at "pending" until it expires, the cautious answer.
        logger.warning("Could not clear the submit marker for %s", key)


def _submit_request_running(draft_id) -> bool:
    try:
        return bool(shared_cache.get_many(_submit_request_keys(draft_id)))
    except DatabaseError:
        # Unsure means a request may be running: never say "not sent" then.
        return True


def _submit_draft(request, draft):
    try:
        submission_data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        submission_data = None
    if not isinstance(submission_data, dict):
        return JsonResponse(
            {"success": False, "error": "We could not read your submission. Reload the review page and try again."},
            status=400,
        )

    if message := draft_unavailable_message(draft):
        return JsonResponse(
            {"success": False, "error_code": SubmissionErrorCode.FILING_UNAVAILABLE, "error": message}, status=403
        )

    token = get_tyler_token(request, draft.jurisdiction)
    try:
        require_document_previews(draft)
        if needs_case_lookup(draft):
            verified_case_codes(draft, token, recheck=True)
        checked_fingerprint = fee_fingerprint(draft)
        if not draft.correction_of_id:
            check_saved_filing_types(draft, token)
    except CaseCodesChanged as error:
        url = reverse("case_confirmation", args=[draft.jurisdiction])
        return JsonResponse(
            {
                "success": False,
                "error": str(error),
                "error_actions": [{"label": "Confirm your court case", "url": draft_url(url, draft.pk)}],
            },
            status=412,
        )
    except DocketLoginRequired as error:
        return JsonResponse({"success": False, "error": str(error)}, status=401)
    except ValueError as error:
        return JsonResponse({"success": False, "error": str(error)}, status=412)

    checked_correction = None
    if draft.correction_of_id:
        from efile.services.corrections import (
            correction_readiness,
            readiness_fingerprint,
            source_eligibility,
            submission_url,
        )

        checked_correction = readiness_fingerprint(draft)

        try:
            issues = correction_readiness(draft, token=token)
        except DocketLoginRequired as error:
            return JsonResponse({"success": False, "error": str(error)}, status=401)
        if issues:
            return JsonResponse(
                {
                    "success": False,
                    "error": "Complete the correction requirements before submitting.",
                    "issues": issues,
                    "error_code": "correction_not_ready",
                    "error_actions": [{**issue, "label": "Review this section"} for issue in issues],
                },
                status=412,
            )
        eligibility = source_eligibility(request, draft.correction_of)
        if not eligibility["eligible"]:
            return JsonResponse(
                {
                    "success": False,
                    "error": eligibility["reason"],
                    "error_actions": [
                        {"label": "Check the original filing status", "url": submission_url(draft.correction_of)}
                    ],
                },
                status=409,
            )

    # The filer agreed to a total on Review. If anything that prices the filing
    # changed since, that total is not the one they would be charged, so the
    # page has to show the new one before anything reaches the court.
    if not fee_quote_is_usable(draft):
        return JsonResponse(
            {
                "success": False,
                "error_code": SubmissionErrorCode.FEE_QUOTE_STALE,
                "error": "The court's fees for this filing changed or could not be confirmed. "
                "Check the new total on this page before you submit.",
            },
            status=412,
        )

    try:
        acceptance = validate_acceptance(draft, submission_data)
    except ValueError as error:
        return JsonResponse({"success": False, "error": str(error)}, status=400)

    # Validation alone cannot prevent a second tab from confirming removal
    # between the account lookup and the court's response.
    try:
        with payment_reservation(
            draft.jurisdiction,
            draft.selected_payment_account_id,
            timeout=settings.EFILE_SUBMISSION_READ_TIMEOUT_SECONDS,
        ) as reservation:
            return _submit_with_payment(
                request, draft, submission_data, acceptance, checked_correction, reservation, checked_fingerprint
            )
    except PaymentAccountBusy as error:
        return JsonResponse(payment_error(draft, error), status=412)


def _submit_with_payment(
    request, draft, submission_data, acceptance, checked_correction, reservation, checked_fingerprint
):
    try:
        validate_filing_payment(
            draft.jurisdiction,
            draft.court_code,
            get_tyler_token(request, draft.jurisdiction),
            draft.selected_payment_account_id,
        )
    except ValueError as error:
        return JsonResponse(payment_error(draft, error), status=412)
    if isinstance(submission_data.get("efile_data"), dict):
        submission_data["efile_data"]["tyler_payment_id"] = draft.selected_payment_account_id

    reservation.renew()
    # Claim the draft before forwarding so a concurrent request can't file twice.
    try:
        claimed = _claim_for_submission(
            draft, acceptance, checked_fingerprint=checked_fingerprint, checked_correction=checked_correction
        )
    except ValueError as error:
        return JsonResponse({"success": False, "error": str(error)}, status=412)
    if not claimed:
        return JsonResponse(
            {
                "success": False,
                "error_code": "submission_claimed",
                "error": "This filing can't be submitted again automatically.",
            },
            status=409,
        )

    reservation.uncertain = True
    response = forward_final_filing(request, submission_data)
    payload = _json_payload(response)

    if response.status_code < 400 and payload.get("success") is True:
        with transaction.atomic():
            draft.mark_submitted(payload.get("api_response") or {})
            mark_attached_items_filed(draft)
        request.session[LAST_SUBMITTED_DRAFT_SESSION_KEY] = draft.pk
        request.session.modified = True
        clear_current_draft(request)
    elif _failed_before_external_call(payload) or _confirmed_api_rejection(payload):
        from efile.services.analytics import record_event

        record_event(draft, "submission_error", operation=draft.submission_operation)
        # Nothing was filed (rejected before the call, or the API refused it),
        # so it is safe to return the draft to DRAFT for a corrected retry.
        _release_claim(draft)
    else:
        # Ambiguous: a network error or an error after requests.post may mean the
        # filing went through. Leave it ERROR for manual review -- ERROR is not
        # claimable, so a click cannot silently re-file.
        draft.mark_error({"status_code": response.status_code, "response": payload})

    reservation.uncertain = draft.status == FilingDraft.Status.ERROR
    if draft.masked_case_fields and "api_response" in payload:
        # The court receipt can echo the unmasked category name. Keep it
        # with the submission, not in the browser's success or error JSON.
        payload.pop("api_response")
        if not payload.get("success"):
            payload["error"] = (
                "The court rejected this filing. Check your filing choices and try again."
                if _confirmed_api_rejection(payload)
                else "The court could not confirm this filing. Check its status before trying again."
            )
        return JsonResponse(payload, status=response.status_code)
    return response


@require_http_methods(["GET"])
def submission_status(request):
    """Report whether a submit reached the court, from this app's own records.

    Review asks after any failed submit request. The answer can be lost between
    the server and the browser (a proxy error, or a machine stopped mid-request)
    after the filing was already sent, so the browser's error alone never means
    "nothing was filed". Only a draft returned to DRAFT is safe to submit again.
    This reads the database only; it never contacts the court.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Sign in again to check this filing."}, status=401)
    draft = resolve_explicit_draft(request, statuses=SUBMISSION_OUTCOME_STATUSES)
    if draft is None:
        return JsonResponse({"success": False, "error": "Open the filing you submitted to check it."}, status=400)

    if draft.status == FilingDraft.Status.SUBMITTED:
        # A GET changes nothing: the confirmation page reads the draft from the URL.
        confirmation = reverse("filing_confirmation", kwargs={"jurisdiction": draft.jurisdiction})
        return JsonResponse(
            {"success": True, "outcome": "submitted", "redirect_url": draft_url(confirmation, draft.pk)}
        )
    if draft.status == FilingDraft.Status.DRAFT:
        if _submit_request_running(draft.pk):
            # A submit request is still running its checks and may yet claim it.
            return JsonResponse({"success": True, "outcome": "pending"})
        # The submit view releases its claim only when nothing reached the court.
        return JsonResponse({"success": True, "outcome": "not_sent"})
    if draft.status == FilingDraft.Status.SUBMITTING:
        # Still claimed: the request may be finishing, or it was cut off.
        return JsonResponse({"success": True, "outcome": "pending"})
    return JsonResponse({"success": True, "outcome": "unknown"})
