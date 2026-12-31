"""Subsequent filing choices bound to a confirmed court case."""

import hashlib
import json
from urllib.parse import quote, urlsplit

import requests
from django.conf import settings

from efile.services.existing_cases import import_ready
from efile.utils.efsp_security import validated_code
from efile.utils.proxy_connection import get_headers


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


def _filing_type_options(draft, token):
    base = settings.EFSP_URL.rstrip("/")
    masked = {"CONFIDENTIAL", "SEALED", "**SECURED**"}
    if (
        settings.EXPERIMENT_CASE_FILING_TYPES
        and (
            base == "https://efile-test.suffolklitlab.org"
            or (settings.DEBUG and urlsplit(base).hostname in {"localhost", "127.0.0.1"})
        )
        and draft.jurisdiction == "illinois"
        and any(code.strip().upper() in masked for code in (draft.case_category_code, draft.case_type_code))
    ):
        if not token:
            raise ValueError("Sign in again to check filing codes.")
        court = quote(validated_code(draft.court_code), safe="")
        tracking = quote(validated_code(draft.previous_case_id), safe="")
        url = f"{base}/jurisdictions/illinois/filingreview/courts/{court}/cases/{tracking}/filing_types"
        # Never send credentials to a redirect or retry with masked codes.
        response = requests.get(
            url, headers={**get_headers(), "tyler-token-illinois": token}, timeout=30, allow_redirects=False
        )
        if response.status_code != 200:
            raise ValueError
        options = response.json()
        # Don't forward classification fields if the proxy starts returning full code rows.
        if not isinstance(options, list) or any(
            not isinstance(row, dict) or row.keys() - {"code", "name", "amountincontroversy"} for row in options
        ):
            raise ValueError
        return options

    response = requests.get(
        f"{base}/jurisdictions/{draft.jurisdiction}/codes/courts/{quote(draft.court_code, safe='')}/filing_types/",
        params={"initial": "false", "category_id": draft.case_category_code, "type_id": draft.case_type_code},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def permitted_filing_types(draft, *, token=None):
    if not import_ready(draft):
        raise ValueError("Find and confirm your court case before choosing a type of document (filing code).")
    snapshot = draft.existing_case_snapshot
    if any(snapshot.get(field) != getattr(draft, field) for field in ("case_category_code", "case_type_code")):
        raise ValueError("Your case details changed. Confirm the court case again.")
    if not draft.case_category_code or not draft.case_type_code:
        raise ValueError("The court did not return the case classification. Load the case again.")
    try:
        options = _filing_type_options(draft, token)
        if not isinstance(options, list) or any(
            not isinstance(option, dict) or not option.get("code") or not option.get("name") for option in options
        ):
            raise ValueError
    except (requests.RequestException, ValueError) as exc:
        raise ValueError("We could not check this case's filing codes. Try again.") from exc
    return [
        {**option, "value": str(option["code"]), "text": str(option["name"])}
        for option in sorted(options, key=lambda choice: (str(choice["name"]).strip().casefold(), str(choice["code"])))
    ]
