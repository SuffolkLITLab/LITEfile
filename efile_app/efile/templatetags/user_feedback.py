"""Optional feedback after the filing's main actions."""

from django import template

from efile.views.feedback import new_feedback_form

register = template.Library()


@register.inclusion_tag("efile/components/inline_feedback.html", takes_context=True)
def inline_feedback(context, source):
    request = context["request"]
    jurisdiction = context.get("jurisdiction")
    if not request.user.is_authenticated or request.user.tyler_jurisdiction != jurisdiction:
        return {}
    return {
        "form": new_feedback_form(request.user, jurisdiction, source),
        "jurisdiction": jurisdiction,
        "source": source,
        "csrf_token": context["csrf_token"],
    }
