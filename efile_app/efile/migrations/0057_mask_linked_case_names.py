"""Hide search labels copied to plans before LITEfile respected the court's mask."""

from django.db import migrations
from django.db.models import Case, Exists, F, OuterRef, Q, Value, When


def mask_old_plans(apps, schema_editor):
    plans = apps.get_model("efile", "FilingPlan").objects.using(schema_editor.connection.alias)
    drafts = apps.get_model("efile", "FilingDraft").objects.filter(
        user_id=OuterRef("user_id"),
        jurisdiction=OuterRef("jurisdiction"),
        court_code=OuterRef("court_code"),
        previous_case_id=OuterRef("case_tracking_id"),
        existing_case="existing",
    )
    masks = ["CONFIDENTIAL", "SEALED", "**SECURED**"]
    for field in ("case_type", "case_category"):
        name = f"{field}_name"
        hidden = drafts.filter(
            Q(**{f"{field}_code__in": masks}) | Q(**{f"existing_case_snapshot__{field}_code__in": masks})
        )
        # Keep the title the filer wrote. Only replace a copy of the hidden label.
        plans.exclude(case_tracking_id="").exclude(**{name: ""}).filter(Exists(hidden)).update(
            title=Case(When(title=F(name), then=Value("CONFIDENTIAL")), default=F("title")),
            **{name: "CONFIDENTIAL"},
        )


class Migration(migrations.Migration):
    dependencies = [("efile", "0056_payment_account_removals")]
    operations = [migrations.RunPython(mask_old_plans, migrations.RunPython.noop)]
