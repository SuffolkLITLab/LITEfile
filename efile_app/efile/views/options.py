from django.middleware.csrf import get_token
from django.shortcuts import render
from django.urls import reverse

from efile.api.suffolk_api_views import get_tyler_token
from efile.services.document_finder import has_document_finder
from efile.services.drafts import active_drafts_for
from efile.services.filing_plans import plans_for


def efile_options(request, jurisdiction):
    """Show filing actions and counts for the signed-in filer in this jurisdiction."""
    get_token(request)

    is_logged_in = request.user.is_authenticated and bool(get_tyler_token(request, jurisdiction))
    plans = plans_for(request.user, jurisdiction) if is_logged_in else []
    draft_count = active_drafts_for(request.user, jurisdiction=jurisdiction).count() if is_logged_in else 0

    context = {
        "is_logged_in": is_logged_in,
        "draft_count": draft_count,
        "drafts_url": reverse("my_drafts", kwargs={"jurisdiction": jurisdiction}),
        # The three most recently worked on matters. The rest are one click
        # further on, rather than turning this page into a list of everything.
        "plans": plans[:3],
        "plan_count": len(plans),
        "has_document_finder": has_document_finder(jurisdiction),
    }

    return render(request, "efile/options.html", context)
