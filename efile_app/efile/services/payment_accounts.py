"""Authenticated payment accounts, including user-requested managed waivers."""

from urllib.parse import quote

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction

from efile.models import PaymentAccountRemoval
from efile.utils.efsp_security import validated_code, validated_jurisdiction

MANAGED_WAIVER_NAME = "LITEfile managed waiver account"


def account_headers(jurisdiction, token):
    return {
        "X-API-Key": getattr(settings, "SUFFOLK_EFILE_API_KEY", "") or "",
        f"tyler-token-{jurisdiction}": token,
    }


def is_active(account):
    # Tyler sends Active as a JAXB element ({"value": true, ...}), not a bare boolean.
    active = account.get("active", True)
    if isinstance(active, dict):
        active = active.get("value", True)
    return active not in (False, "false")


def available_payment_accounts(accounts, jurisdiction):
    if not accounts:
        return []
    pending = set(
        PaymentAccountRemoval.objects.filter(jurisdiction=jurisdiction, failed=False).values_list(
            "account_id", flat=True
        )
    )
    return [account for account in accounts if str(account["paymentAccountID"]) not in pending]


def payment_accounts(jurisdiction, token, *, include_pending=False):
    jurisdiction = validated_jurisdiction(jurisdiction)
    response = requests.get(
        f"{settings.EFSP_URL}/jurisdictions/{jurisdiction}/payments/payment-accounts/",
        headers=account_headers(jurisdiction, token),
        timeout=10,
        allow_redirects=False,
    )
    response.raise_for_status()
    if response.status_code in range(300, 400):
        raise ValueError("Could not verify the payment account list.")
    accounts = response.json()
    if not isinstance(accounts, list):
        raise ValueError("Invalid payment account list")
    active = [
        account
        for account in accounts
        if isinstance(account, dict) and account.get("paymentAccountID") and is_active(account)
    ]
    return active if include_pending else available_payment_accounts(active, jurisdiction)


def ensure_waiver_account(user, jurisdiction, token, preferred_id=""):
    jurisdiction = validated_jurisdiction(jurisdiction)
    # Serialize requests by this user, including requests from other drafts/tabs.
    # Always re-read Tyler before creating; failed reads must never mean no account.
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        waivers = [a for a in payment_accounts(jurisdiction, token) if a.get("paymentAccountTypeCode") == "WV"]
        if waivers:
            return next((a for a in waivers if str(a["paymentAccountID"]) == preferred_id), waivers[0])
        response = requests.post(
            f"{settings.EFSP_URL}/jurisdictions/{jurisdiction}/payments/payment-accounts",
            data=MANAGED_WAIVER_NAME,
            headers={**account_headers(jurisdiction, token), "Content-Type": "text/plain"},
            timeout=20,
            allow_redirects=False,
        )
        response.raise_for_status()
        try:
            account_id = response.json()
        except ValueError:
            account_id = response.text
        if not isinstance(account_id, str) or not account_id.strip():
            raise ValueError("Missing waiver account ID")
        return {
            "paymentAccountID": account_id.strip(),
            "accountName": MANAGED_WAIVER_NAME,
            "paymentAccountTypeCode": "WV",
        }


def removable_payment_account(jurisdiction, token, account_id, *, missing_ok=False):
    """Resolve an active, non-waiver account using this filer’s credentials."""
    jurisdiction = validated_jurisdiction(jurisdiction)
    account_id = validated_code(account_id)
    account = next(
        (
            a
            for a in payment_accounts(jurisdiction, token, include_pending=True)
            if str(a["paymentAccountID"]) == account_id
        ),
        None,
    )
    if account is None and missing_ok:
        return None
    if account is None or account.get("paymentAccountTypeCode") == "WV":
        raise ValueError("Choose a payment account from your account list.")
    return account


def remove_payment_account(jurisdiction, token, account_id, *, missing_ok=False, before_delete=None):
    if removable_payment_account(jurisdiction, token, account_id, missing_ok=missing_ok) is None:
        return
    if before_delete is not None:
        before_delete()
    response = requests.delete(
        f"{settings.EFSP_URL}/jurisdictions/{jurisdiction}/payments/payment-accounts/{quote(account_id, safe='')}",
        headers=account_headers(jurisdiction, token),
        timeout=20,
        allow_redirects=False,
    )
    if missing_ok and response.status_code == 404:
        # A proxy route can also return 404. Only the account list can
        # confirm that the method disappeared after our first lookup.
        if removable_payment_account(jurisdiction, token, account_id, missing_ok=True) is not None:
            raise ValueError("The payment method is still on the account.")
        return
    response.raise_for_status()
    if response.status_code in range(300, 400):
        raise ValueError("Could not confirm payment account removal.")
