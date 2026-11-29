"""
Actual pages / paths for logging in and out.

Depend on the api.auth_views that implement the actual functionality.
"""

import logging

from django.contrib import messages
from django.contrib.auth import authenticate, login
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext

from efile.models import PendingActivation
from efile.utils.config_loader import config_loader
from efile.utils.proxy_connection import tyler_password_reset

from ..forms import EFileLoginForm, EFilePasswordResetForm

logger = logging.getLogger(__name__)


def _sign_in_failure_message(request, email, jurisdiction):
    """Say why a sign-in failed, as far as anyone can tell.

    The court's system refuses every failed sign-in the same way, so an
    unactivated account is only recognizable because this app registered it.
    """
    if getattr(request, "efsp_unavailable", False):
        return gettext("We could not reach the court's e-filing system. Try again in a few minutes.")
    if PendingActivation.exists_for(email, jurisdiction):
        return gettext(
            "Your account is not activated yet. Open the email sent to %(email)s when you registered, "
            "and select the activation link in it. Then return to this LITEfile page to sign in. If you cannot find the email, "
            "check your spam or junk folder."
        ) % {"email": email}
    return gettext(
        "That email and password did not match an account. Check them and try again, or reset your "
        "password. If you just registered, activate your account from the activation email first."
    )


def efile_login(request, jurisdiction):
    if jurisdiction not in config_loader.get_available_jurisdictions():
        return redirect("efile_choose_jurisdiction")

    destination = request.POST.get("next") or request.GET.get("next", "")
    if not (
        destination.startswith("/")
        and url_has_allowed_host_and_scheme(
            destination, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
    ):
        destination = ""
    login_form = EFileLoginForm()
    if request.method == "POST":
        if "login_submit" in request.POST:
            login_form = EFileLoginForm(request.POST)
            if login_form.is_valid():
                email = login_form.cleaned_data["email"]
                password = login_form.cleaned_data["password"]
                try:
                    user = authenticate(request, username=email, password=password, jurisdiction=jurisdiction)

                    if user is not None:  # response.status_code == 200:
                        auth_tokens = request.session.get("auth_tokens", {})
                        handoff_continue = request.session.get("handoff_continue")
                        request.session.flush()
                        login(request, user)
                        request.session["auth_tokens"] = auth_tokens
                        request.session["user_email"] = user.email
                        request.session["jurisdiction"] = jurisdiction
                        PendingActivation.forget(email, jurisdiction)
                        messages.success(request, "Successfully logged in!")
                        # A pending claim is one-time session state; a ?next page can be revisited.
                        if handoff_continue and handoff_continue.startswith("/handoff/claim/"):
                            return redirect(handoff_continue)
                        if destination:
                            return redirect(destination)
                        return redirect(f"/jurisdiction/{jurisdiction}/options/")
                    else:
                        messages.error(request, _sign_in_failure_message(request, email, jurisdiction))
                except Exception as e:
                    logger.exception("Login request failed")
                    messages.error(request, f"Login failed: {str(e)}")
    config = config_loader.load_jurisdiction_config(jurisdiction)
    context = {"login_form": login_form, "config": config, "next": destination}
    return render(request, "efile/login.html", context)


def efile_password_reset(request, jurisdiction):
    if jurisdiction not in config_loader.get_available_jurisdictions():
        # TODO(brycew): better prediction of spell correction? (closest juris?)
        return redirect("password_reset", jurisdiction="illinois")

    if request.method == "POST" and "reset_submit" in request.POST:
        reset_form = EFilePasswordResetForm(request.POST)
        if reset_form.is_valid():
            logger.info("Actually acting on the POST")
            email = reset_form.cleaned_data["email"]
            result = tyler_password_reset(email, jurisdiction)
            logger.info("Password reset result: %s", result)
            if result.ok:
                messages.success(request, gettext("Password reset link sent to email!"))
                return redirect(f"/jurisdiction/{jurisdiction}/login")
            else:
                messages.error(request, f"Password reset failed: {result.text}")
        else:
            messages.error(request, gettext("Please correct the errors below."))
    else:
        reset_form = EFilePasswordResetForm()

    logger.info("Sending the main page")
    context = {"reset_form": reset_form}
    return render(request, "efile/password_reset.html", context)


def efile_logout(request, jurisdiction):
    """
    Custom logout view
    """
    from efile.authentication import SuffolkEFileBackend

    SuffolkEFileBackend.logout(request)

    messages.success(request, "You have been successfully logged out.")
    return redirect("efile_login", jurisdiction=jurisdiction)
