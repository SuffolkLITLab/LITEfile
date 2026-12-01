"""Optional feedback outside the filing workflow."""

import uuid
from datetime import timedelta

from django import forms
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from efile.feedback import PAGES, RATINGS
from efile.models import UserFeedback, UserProfile
from efile.utils.config_loader import config_loader

SIGNING_SALT = "efile.feedback"


class FeedbackForm(forms.Form):
    rating = forms.TypedChoiceField(
        label=_("How easy or difficult was it to use LITEfile?"),
        choices=RATINGS,
        coerce=int,
        widget=forms.RadioSelect,
    )
    page = forms.ChoiceField(
        label=_("What is your feedback about?"), choices=PAGES, widget=forms.Select(attrs={"class": "form-select"})
    )
    comment = forms.CharField(
        label=_("What worked well, or what could we improve? (optional)"),
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 5, "class": "form-control"}),
        help_text=_("Up to 2,000 characters. Do not include names, case numbers, or other private case details."),
    )
    token = forms.CharField(widget=forms.HiddenInput, max_length=1024)


@never_cache
@require_http_methods(["GET", "POST"])
def feedback(request, jurisdiction):
    if jurisdiction not in config_loader.get_available_jurisdictions():
        raise Http404
    if not request.user.is_authenticated:
        return redirect("efile_login", jurisdiction=jurisdiction)
    if request.user.tyler_jurisdiction != jurisdiction:
        raise PermissionDenied
    initial = {
        "page": request.GET.get("source") if request.GET.get("source") in dict(PAGES) else "general",
        "token": signing.dumps(
            {"user": request.user.pk, "jurisdiction": jurisdiction, "nonce": str(uuid.uuid4())}, salt=SIGNING_SALT
        ),
    }
    form = FeedbackForm(request.POST if request.method == "POST" else None, initial=initial)
    status = 200
    if request.method == "POST" and form.is_valid():
        retry_token = initial["token"]
        try:
            # Validate ownership before refreshing an expired receipt. Keep
            # its nonce so a delayed retry of saved feedback stays idempotent.
            receipt = signing.loads(form.cleaned_data["token"], salt=SIGNING_SALT)
            if receipt["user"] != request.user.pk or receipt["jurisdiction"] != jurisdiction:
                raise signing.BadSignature
            nonce = uuid.UUID(receipt["nonce"])
            retry_token = signing.dumps(receipt, salt=SIGNING_SALT)
            signing.loads(form.cleaned_data["token"], salt=SIGNING_SALT, max_age=86400)
        except (signing.BadSignature, KeyError, ValueError, TypeError):
            retry_data = request.POST.copy()
            retry_data["token"] = retry_token
            form = FeedbackForm(retry_data)
            form.add_error(
                None, _("We refreshed this feedback form. Your answers are still here. Review them and send again.")
            )
            status = 400
        else:
            with transaction.atomic():
                # Serialize duplicate/rate-limit checks and account deletion.
                UserProfile.objects.select_for_update().get(pk=request.user.pk)
                already_sent = UserFeedback.objects.filter(user=request.user, token=nonce).exists()
                recent = UserFeedback.objects.filter(
                    user=request.user, created_at__gte=timezone.now() - timedelta(hours=1)
                )
                if not already_sent and recent.count() >= 5:
                    form.add_error(
                        None, _("You have sent several feedback messages recently. Please try again in an hour.")
                    )
                    status = 429
                else:
                    UserFeedback.objects.get_or_create(
                        user=request.user,
                        token=nonce,
                        defaults={
                            "jurisdiction": jurisdiction,
                            "rating": form.cleaned_data["rating"],
                            "page": form.cleaned_data["page"],
                            "comment": form.cleaned_data["comment"],
                        },
                    )
                    return redirect(reverse("feedback", args=[jurisdiction]) + "?sent=1")
    return render(
        request,
        "efile/feedback.html",
        {
            "form": form,
            "submitted": request.method == "GET" and request.GET.get("sent") == "1",
            "is_logged_in": True,
        },
        status=status,
    )
