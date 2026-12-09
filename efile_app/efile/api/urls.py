"""
URL patterns for the API module
"""

from django.urls import path

from .auth_views import (
    external_profile,
    payment_account_types,
    payment_accounts,
    tyler_token,
    user_login,
    user_logout,
    user_profile,
)
from .case_type_config import get_case_type_config
from .config_views import get_filer_roles, get_form_config
from .court_selector_views import get_court_selector
from .dropdown_views import (
    get_case_categories,
    get_case_types,
    get_courts,
    get_document_types,
    get_filing_types,
    get_name_suffixes,
    get_optional_services,
    get_party_types,
)
from .filing_availability import get_filing_availability
from .filing_code_search import filing_code_search
from .filing_views import get_filings, payment_fees
from .payment_views import delete_payment_account, payment_removal_status, waiver_account
from .suffolk_api_views import get_party_types_from_suffolk_api, lookup_case

app_name = "api"

urlpatterns = [
    path("filing-code-search/", filing_code_search, name="filing_code_search"),
    path("get-party-types/", get_party_types_from_suffolk_api, name="get_party_types"),
    # Dropdown API endpoints
    path("dropdowns/case-categories/", get_case_categories, name="case_categories"),
    path("dropdowns/case-types/", get_case_types, name="case_types"),
    path("dropdowns/filing-types/", get_filing_types, name="filing_types"),
    path("dropdowns/courts/", get_courts, name="courts"),
    path("dropdowns/court-selector/", get_court_selector, name="court_selector"),
    path("dropdowns/document-types/", get_document_types, name="document_types"),
    path("dropdowns/optional-services/", get_optional_services, name="optional_services"),
    path("dropdowns/party-types/", get_party_types, name="party_types"),
    path("dropdowns/name-suffixes/", get_name_suffixes, name="name_suffixes"),
    path("filing-availability/", get_filing_availability, name="filing_availability"),
    # Form configuration endpoints
    path("form-config/", get_form_config, name="form_config"),
    path("case-type-config/", get_case_type_config, name="case_type_config"),
    path("filer-roles/", get_filer_roles, name="filer_roles"),
    # Suffolk API endpoints
    path("suffolk/lookup-case/", lookup_case, name="lookup_case"),
    # Authentication API endpoints
    path("auth/login/", user_login, name="login"),
    path("auth/logout/", user_logout, name="logout"),
    path("auth/profile/", user_profile, name="profile"),
    path("auth/external-profile/", external_profile, name="external_profile"),
    path("auth/tyler-token/", tyler_token, name="tyler_token"),
    # Payment API endpoints
    path("payment-accounts/", payment_accounts, name="payment_accounts"),
    path("payment-removal-status/", payment_removal_status, name="payment_removal_status"),
    path("payment-accounts/<str:account_id>/", delete_payment_account, name="delete_payment_account"),
    path("waiver-account/", waiver_account, name="waiver_account"),
    path("payment-account-types/", payment_account_types, name="payment_account_types"),
    path("payment-fees/", payment_fees, name="payment_fees"),
    # Filing API endpoints
    path("filings/", get_filings, name="get_filings"),
]
