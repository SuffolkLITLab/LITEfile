from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from efile.api.suffolk_api_views import get_tyler_token
from efile.services.case_filing_types import permitted_filing_types
from efile.services.current_drafts import get_current_draft
from efile.services.docket_lookup import DocketLoginRequired
from efile.services.filing_type_proposals import resolve_proposal


@never_cache
@require_http_methods(["GET"])
def case_filing_types(request, jurisdiction):
    token = get_tyler_token(request, jurisdiction)
    if not request.user.is_authenticated or not token:
        return JsonResponse({"success": False, "error": "Sign in again to continue."}, status=401)
    draft = get_current_draft(request, jurisdiction=jurisdiction, resume_latest=False)
    if draft is None:
        return JsonResponse({"success": False, "error": "Choose a filing draft."}, status=404)
    try:
        choices = permitted_filing_types(draft, token=token)
    except DocketLoginRequired as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=401)
    except ValueError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=409)
    return JsonResponse({"success": True, "data": choices, "suggestion": resolve_proposal(draft, choices)})
