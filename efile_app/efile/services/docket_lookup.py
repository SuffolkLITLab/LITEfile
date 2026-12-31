"""Match a docket to a single case, both at search and when checking filing types."""

import re
from concurrent.futures import ThreadPoolExecutor
from functools import partial

import requests

from efile.services.existing_cases import text


def docket_spellings(number, state):
    """Keep the original first and only vary recognized docket fields."""
    original = number.strip()
    compact = re.sub(r"[\s-]+", "", original).upper()
    candidates = [original]
    match = re.fullmatch(r"0*((?:19|20)[0-9]{2})[\s-]*0*([A-Z]{1,4})[\s-]*([0-9]{1,8})", original.upper())
    if not match:
        match = re.fullmatch(r"([0-9]{2})[\s-]*([A-Z]{1,4})[\s-]*([0-9]{1,8})", original.upper())
    if state == "illinois" and match:
        year, division, serial = match.groups()
        digits = serial.lstrip("0") or "0"
        candidates.append(compact)
        # A short year does not identify a century. Search both and let distinct
        # tracking IDs trigger the ambiguity check rather than guessing a pivot.
        years = [year, f"19{year}", f"20{year}"] if len(year) == 2 else [year]
        for candidate_year in years:
            for suffix in dict.fromkeys([serial, digits, digits.zfill(6)]):
                candidates.extend([f"{candidate_year}{division}{suffix}", f"{candidate_year}-{division}-{suffix}"])
    return list(dict.fromkeys(candidates))


class DocketLookupError(ValueError):
    pass


class DocketLoginRequired(DocketLookupError):
    def __init__(self):
        super().__init__("Sign in again to check your court case.")


def fetch_docket_records(url, headers, spelling, *, timeout):
    response = requests.get(
        url, params={"docket_number": spelling}, headers=headers, timeout=timeout, allow_redirects=False
    )
    if response.status_code == 404:
        return []
    if response.status_code == 401:
        raise DocketLoginRequired()
    response.raise_for_status()
    # CasesService also returns usable matches with 203 when the court's
    # case management system is unavailable. Validate those rows as usual.
    if response.status_code not in (200, 203):
        raise DocketLookupError("The court did not return a search result. Please try again.")
    records = response.json()
    if not isinstance(records, list) or any(
        not isinstance(record, dict) or not isinstance(record.get("value", record), dict) for record in records
    ):
        raise DocketLookupError("The court returned an incomplete search result. Please try again.")
    return records


def displayed_docket_key(number):
    """Compare the court's returned spelling without changing letters or digits."""
    return re.sub(r"[\s-]+", "", number).upper()


def unique_docket(records, spellings, *, exact=False):
    matches = []
    tracking_ids = set()
    for record in records:
        case = record.get("value", record)
        docket = text(case.get("caseDocketID")).strip()
        if displayed_docket_key(docket) not in spellings and not (exact and not docket and len(records) == 1):
            continue
        tracking_id = text(case.get("caseTrackingID"))
        if not tracking_id:
            raise DocketLookupError("The court returned an incomplete case record. Check the court and case number.")
        tracking_ids.add(tracking_id)
        matches.append(record)
    if len(tracking_ids) > 1 or (exact and len(records) > 1 and not matches):
        raise DocketLookupError(
            "The court returned several possible cases. Check the court and enter the full number from your case record."
        )
    # Keep repeated rows for the same case so callers can detect conflicting codes.
    return matches


def lookup_docket_records(url, headers, number, state):
    original, *alternates = docket_spellings(number, state)
    spellings = {displayed_docket_key(value) for value in [original, *alternates]}
    original_key = displayed_docket_key(original)
    initial_spellings = {original_key}
    if state == "illinois" and re.fullmatch(r"[0-9]{2}[\s-]*[A-Z]{1,4}[\s-]*[0-9]{1,8}", original.upper()):
        initial_spellings.update({f"19{original_key}", f"20{original_key}"})
    records = fetch_docket_records(url, headers, original, timeout=30)
    # The court may expand the year in its response to the original query.
    # Accept that response immediately, without making redundant searches.
    exact = unique_docket(records, initial_spellings, exact=True)
    if exact or not alternates:
        changed = bool(exact) and displayed_docket_key(
            text(exact[0].get("value", exact[0]).get("caseDocketID")) or original
        ) != displayed_docket_key(original)
        return exact, changed
    # Every response matters: two different tracking IDs make a result ambiguous.
    with ThreadPoolExecutor(max_workers=min(8, len(alternates))) as pool:
        fetch_alternate = partial(fetch_docket_records, url, headers, timeout=15)
        for batch in pool.map(fetch_alternate, alternates):
            records.extend(batch)
    matches = unique_docket(records, spellings)
    return matches, bool(matches)
