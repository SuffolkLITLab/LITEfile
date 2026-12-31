"""Subsequent filing choices bound to a confirmed court case."""

import hashlib
import json
from urllib.parse import quote

import requests
from django.conf import settings

from efile.models import FilingDraft
from efile.services.docket_lookup import DocketLoginRequired, lookup_docket_records
from efile.services.existing_cases import field, import_ready, needs_case_lookup, numeric_case_code, text, unwrap
from efile.utils.efsp_security import validated_code, validated_jurisdiction
from efile.utils.proxy_connection import get_headers


class CaseCodesChanged(ValueError):
    """Tyler now classifies the same case differently."""


def case_fingerprint(draft):
    return hashlib.sha256(
        json.dumps(
            [
                draft.existing_case,
                draft.jurisdiction,
                draft.court_code,
                draft.docket_number,
                draft.previous_case_id,
                draft.case_category_code,
                draft.case_type_code,
                # Filling in an older snapshot's private IDs does not change the case.
                {k: v for k, v in draft.existing_case_snapshot.items() if k != "verified_codes"},
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()


def _record_codes(record, court, tracking_ids):
    case = unwrap(record)
    if not isinstance(case, dict):
        raise ValueError
    tracking_id = text(case.get("caseTrackingID"))
    # A verified lineage may use a different local ID in case detail.
    if not tracking_id or tracking_id not in tracking_ids:
        raise ValueError
    rest = case.get("rest")
    if rest is None:
        rest = []
    if not isinstance(rest, list):
        raise ValueError
    parts = [case] + [part for part in map(unwrap, rest) if isinstance(part, dict)]
    # A field may be empty on the case and populated in its augmentation.
    courts = {field(part.get("caseCourt"), "identificationID") for part in parts} - {""}
    types = {text(part.get("caseTypeText")) for part in parts} - {""}
    categories = {text(part.get("caseCategoryText")) for part in parts} - {""}
    if courts != {court} or len(types) != 1 or len(categories) != 1:
        raise ValueError
    return categories.pop(), types.pop()


def search_codes(records, court, *tracking_ids):
    codes = {_record_codes(record, court, tracking_ids) for record in records}
    if len(codes) != 1:
        raise ValueError
    pair = codes.pop()
    if not all(map(numeric_case_code, pair)):
        raise ValueError
    return pair


def _search_case_codes(draft, token):
    # Case detail may mask either code. Reuse the original search rules, then
    # verify the confirmed identity and require matching rows to agree.
    state = validated_jurisdiction(draft.jurisdiction)
    court = quote(validated_code(draft.court_code), safe="")
    if not draft.previous_case_id or not draft.docket_number:
        raise ValueError
    records, _ = lookup_docket_records(
        f"{settings.EFSP_URL}/jurisdictions/{state}/cases/courts/{court}/cases",
        {**get_headers(), f"tyler-token-{state}": token},
        draft.docket_number,
        state,
    )
    return search_codes(
        records, draft.court_code, draft.previous_case_id, draft.existing_case_snapshot.get("court_local_case_id")
    )


def verified_case_codes(draft, token, *, recheck=False):
    """Use IDs from the authenticated search. Check them again before filing."""
    if draft.existing_case != "existing" or not import_ready(draft):
        raise ValueError("Find and confirm your court case before choosing a type of document (filing code).")
    snapshot = draft.existing_case_snapshot
    if snapshot.get("jurisdiction", draft.jurisdiction) != draft.jurisdiction or any(
        snapshot.get(key) != getattr(draft, key) for key in ("docket_number", "case_category_code", "case_type_code")
    ):
        raise ValueError("Your case details changed. Confirm the court case again.")
    category, case_type = draft.case_category_code, draft.case_type_code
    if not needs_case_lookup(draft):
        return category, case_type
    if not token:
        raise DocketLoginRequired()
    saved = snapshot.get("verified_codes")
    try:
        if saved is not None and (not isinstance(saved, list) or len(saved) != 2):
            raise ValueError
        codes = tuple(saved) if saved else _search_case_codes(draft, token)
        if not all(map(numeric_case_code, codes)):
            raise ValueError
        for code, confirmed in zip(codes, (category, case_type), strict=True):
            if numeric_case_code(confirmed) and confirmed != code:
                raise ValueError
        changed = saved and recheck and _search_case_codes(draft, token) != codes
    except DocketLoginRequired:
        raise
    except (requests.RequestException, ValueError) as exc:
        raise ValueError("We could not check this case's filing codes. Try again.") from exc

    if changed or not saved:
        # A response from a slow lookup must never modify another tab's case.
        unchanged = FilingDraft.objects.filter(
            pk=draft.pk,
            user_id=draft.user_id,
            existing_case=draft.existing_case,
            status=FilingDraft.Status.DRAFT,
            jurisdiction=draft.jurisdiction,
            previous_case_id=draft.previous_case_id,
            court_code=draft.court_code,
            docket_number=draft.docket_number,
            case_category_code=category,
            case_type_code=case_type,
        )
        if changed:
            # Force a new preview even if the old one is less than 15 minutes
            # old. Keep the case and roster so the filer can confirm them.
            stale = {**snapshot, "status": "stale", "confirmed": False}
            stale.pop("verified_codes")
            unchanged.filter(existing_case_snapshot=snapshot).update(
                existing_case_snapshot=stale, quoted_fee_total="", quoted_fee_breakdown=[], quoted_fee_fingerprint=""
            )
            raise CaseCodesChanged("The court changed your case information. Confirm the case again before filing.")
        updated = {**snapshot, "verified_codes": list(codes)}
        if not unchanged.filter(existing_case_snapshot=snapshot).update(existing_case_snapshot=updated):
            if not unchanged.filter(existing_case_snapshot=updated).exists():
                raise ValueError("Your case details changed. Confirm the court case again.")
        draft.existing_case_snapshot = updated
    return codes


def _case_options(draft, category, case_type):
    try:
        court = quote(draft.court_code, safe="")
        response = requests.get(
            f"{settings.EFSP_URL}/jurisdictions/{draft.jurisdiction}/codes/courts/{court}/filing_types/",
            params={"initial": "false", "category_id": category, "type_id": case_type},
            timeout=30,
        )
        response.raise_for_status()
        options = response.json()
        if not isinstance(options, list) or any(
            not isinstance(option, dict) or not option.get("code") or not option.get("name") for option in options
        ):
            raise ValueError
    except (requests.RequestException, ValueError) as exc:
        raise ValueError("We could not check this case's filing codes. Try again.") from exc
    if not needs_case_lookup(draft):
        return options

    # A filer selects a code, even if multiple mappings or labels refer to it.
    choices = {}
    for option in options:
        if str(option.get("iscourtuseonly", "")).lower() == "true":
            continue
        choice = choices.setdefault(str(option["code"]), dict(option))
        if str(option.get("amountincontroversy", "")).strip().lower() == "required":
            choice["amountincontroversy"] = "Required"
    return list(choices.values())


def draft_filing_options(draft, *, token, public_lookup):
    """Keep fee metadata on the server. Never query the public list with a masked ID."""
    category, case_type = draft.case_category_code, draft.case_type_code
    if draft.existing_case == "existing":
        category, case_type = verified_case_codes(draft, token)
        if needs_case_lookup(draft):
            return _case_options(draft, category, case_type)
    return public_lookup(
        draft.jurisdiction,
        f"{draft.court_code}/filing_types/",
        initial="false" if draft.existing_case == "existing" else "true",
        category_id=category,
        type_id=case_type,
    )


def _public_choice(item):
    choice = {"code": str(item["code"]), "name": str(item["name"])}
    if item.get("amountincontroversy") == "Required":
        choice["amountincontroversy"] = "Required"
    return choice


def permitted_filing_types(draft, *, token=None):
    options = _case_options(draft, *verified_case_codes(draft, token))
    if needs_case_lookup(draft):
        # A code row can include the underlying case type and category.
        options = [_public_choice(item) for item in options]
    return [
        {**option, "value": str(option["code"]), "text": str(option["name"])}
        for option in sorted(options, key=lambda choice: (str(choice["name"]).strip().casefold(), str(choice["code"])))
    ]


def check_saved_filing_types(draft, token):
    """Recheck older drafts and share the verified codes with correction checks."""
    if not needs_case_lookup(draft):
        return draft.case_category_code, draft.case_type_code
    codes = verified_case_codes(draft, token)
    choices = {str(item["code"]): item for item in _case_options(draft, *codes)}
    for doc in draft.documents.all():
        choice = choices.get(doc.filing_type_code)
        if not choice or (choice.get("amountincontroversy") == "Required") != doc.filing_requires_amount_in_controversy:
            raise ValueError(
                "The court's choices changed. Check the filing code for each document in Organize documents."
            )
    return codes
