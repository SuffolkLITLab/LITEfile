"""Subsequent filing choices bound to a confirmed court case."""

import hashlib
import json
from urllib.parse import quote

import requests
from django.conf import settings

from efile.services.existing_cases import docket_key, field, import_ready, text, unwrap
from efile.utils.efsp_security import validated_code
from efile.utils.proxy_connection import get_headers

MASKED_CODES = {"CONFIDENTIAL", "SEALED", "**SECURED**"}


def case_fingerprint(draft):
    return hashlib.sha256(
        json.dumps(
            [
                draft.existing_case,
                draft.court_code,
                draft.previous_case_id,
                draft.case_category_code,
                draft.case_type_code,
                draft.existing_case_snapshot,
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()


def _search_case_codes(draft, token):
    # Illinois can mask both codes in case detail while returning them in docket search.
    # Use the confirmed court record, never the classification posted by the browser.
    number = draft.existing_case_snapshot.get("docket_number")
    if not token or not draft.previous_case_id or not number or number != draft.docket_number:
        raise ValueError
    court = quote(validated_code(draft.court_code), safe="")
    response = requests.get(
        f"{settings.EFSP_URL}/jurisdictions/illinois/cases/courts/{court}/cases",
        params={"docket_number": number},
        headers={**get_headers(), "tyler-token-illinois": token},
        timeout=30,
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise ValueError
    records = response.json()
    if not isinstance(records, list) or len(records) != 1:
        raise ValueError
    case = unwrap(records[0])
    if (
        not isinstance(case, dict)
        or text(case.get("caseTrackingID")) != draft.previous_case_id
        or docket_key(text(case.get("caseDocketID"))) != docket_key(number)
        or not isinstance(case.get("rest"), list)
    ):
        raise ValueError
    parts = [part for part in map(unwrap, case["rest"]) if isinstance(part, dict)]
    courts = {field(part["caseCourt"], "identificationID") for part in parts if "caseCourt" in part}
    types = {text(part["caseTypeText"]) for part in parts if "caseTypeText" in part}
    if courts != {draft.court_code} or len(types) != 1:
        raise ValueError
    codes = text(case.get("caseCategoryText")), types.pop()
    for code, confirmed in zip(codes, (draft.case_category_code, draft.case_type_code), strict=True):
        if not code.isdecimal() or (confirmed.upper() not in MASKED_CODES and confirmed != code):
            raise ValueError
    return codes


def permitted_filing_types(draft, *, token=None):
    if not import_ready(draft):
        raise ValueError("Find and confirm your court case before choosing a type of document (filing code).")
    snapshot = draft.existing_case_snapshot
    if any(snapshot.get(field) != getattr(draft, field) for field in ("case_category_code", "case_type_code")):
        raise ValueError("Your case details changed. Confirm the court case again.")
    if not draft.case_category_code or not draft.case_type_code:
        raise ValueError("The court did not return the case classification. Load the case again.")
    category, case_type = draft.case_category_code, draft.case_type_code
    masked = draft.jurisdiction == "illinois" and any(code.upper() in MASKED_CODES for code in (category, case_type))
    url = f"{settings.EFSP_URL}/jurisdictions/{draft.jurisdiction}/codes/courts/{quote(draft.court_code, safe='')}/filing_types/"
    try:
        if masked:
            category, case_type = _search_case_codes(draft, token)
        response = requests.get(
            url,
            params={
                "initial": "false",
                "category_id": category,
                "type_id": case_type,
            },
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
    if masked:
        # Multiple EFSP mappings can point to one filing code. Keep the case
        # classification out of the response and retain the court's amount rule.
        choices = {}
        for option in options:
            key = str(option["code"]), str(option["name"])
            choice = choices.setdefault(key, {"code": key[0], "name": key[1]})
            if str(option.get("amountincontroversy", "")).lower() == "required":
                choice["amountincontroversy"] = "Required"
        options = list(choices.values())
    return [
        {**option, "value": str(option["code"]), "text": str(option["name"])}
        for option in sorted(options, key=lambda choice: (str(choice["name"]).strip().casefold(), str(choice["code"])))
    ]
