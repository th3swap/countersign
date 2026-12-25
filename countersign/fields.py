"""One vocabulary for opportunity fields.

The Partner Central agent proposes writes with its own parameter names, and the
Selling API nests the same data under its own paths. Rules should not care, so
both are mapped to the canonical names below. Anything that cannot be mapped is
kept and shown to a person; it is never dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    path: str
    kind: str  # enum, enums, date, money, code, text, literal


FIELDS: dict[str, Field] = {
    f.name: f
    for f in [
        Field("stage", "Stage", "LifeCycle.Stage", "enum"),
        Field("target_close_date", "Target close date", "LifeCycle.TargetCloseDate", "date"),
        Field("next_steps", "Next steps", "LifeCycle.NextSteps", "text"),
        Field("closed_lost_reason", "Closed-lost reason", "LifeCycle.ClosedLostReason", "enum"),
        Field("monthly_spend", "Expected AWS spend per month", "Project.ExpectedCustomerSpend.Amount", "money"),
        Field("currency", "Currency", "Project.ExpectedCustomerSpend.CurrencyCode", "code"),
        Field("title", "Project title", "Project.Title", "text"),
        Field("business_problem", "Customer business problem", "Project.CustomerBusinessProblem", "text"),
        Field("use_case", "Use case", "Project.CustomerUseCase", "literal"),
        Field("delivery_models", "Delivery models", "Project.DeliveryModels", "enums"),
        Field("sales_activities", "Sales activities", "Project.SalesActivities", "enums"),
        Field("competitor", "Competitor", "Project.CompetitorName", "enum"),
        Field("comments", "Additional comments", "Project.AdditionalComments", "text"),
        Field("company", "Customer company", "Customer.Account.CompanyName", "literal"),
        Field("website", "Customer website", "Customer.Account.WebsiteUrl", "literal"),
        Field("industry", "Industry", "Customer.Account.Industry", "enum"),
        Field("country", "Country", "Customer.Account.Address.CountryCode", "code"),
        Field("state", "State or region", "Customer.Account.Address.StateOrRegion", "literal"),
        Field("city", "City", "Customer.Account.Address.City", "literal"),
        Field("postal_code", "Postal code", "Customer.Account.Address.PostalCode", "literal"),
        Field("street", "Street address", "Customer.Account.Address.StreetAddress", "literal"),
        Field("partner_ref", "Your CRM reference", "PartnerOpportunityIdentifier", "literal"),
        Field("primary_needs", "Help wanted from AWS", "PrimaryNeedsFromAws", "enums"),
    ]
}

_ALIASES: dict[str, list[str]] = {
    "stage": ["stage", "opportunityStage", "lifecycleStage", "newStage"],
    "target_close_date": ["targetCloseDate", "closeDate", "expectedCloseDate", "targetDate"],
    "next_steps": ["nextSteps", "nextStep"],
    "closed_lost_reason": ["closedLostReason", "lostReason"],
    "monthly_spend": [
        "monthlySpend", "expectedRevenue", "expectedMonthlySpend", "expectedMonthlyAwsRevenue",
        "expectedCustomerSpend", "expectedCustomerSpendAmount", "estimatedMonthlySpend", "amount",
        "monthlyRecurringRevenue", "awsMrr", "mrr",
    ],
    "currency": ["currency", "currencyCode", "expectedCustomerSpendCurrencyCode"],
    "title": ["title", "projectTitle", "opportunityTitle", "projectName"],
    "business_problem": ["customerBusinessProblem", "businessProblem", "projectDescription", "description"],
    "use_case": ["customerUseCase", "useCase"],
    "delivery_models": ["deliveryModels", "deliveryModel"],
    "sales_activities": ["salesActivities", "salesActivity"],
    "competitor": ["competitorName", "competitor"],
    "comments": ["additionalComments", "comments"],
    "company": ["companyName", "customerName", "customerCompanyName", "accountName", "company"],
    "website": ["websiteUrl", "website", "customerWebsite", "customerWebsiteUrl"],
    "industry": ["industry", "customerIndustry"],
    "country": ["countryCode", "country"],
    "state": ["stateOrRegion", "state"],
    "city": ["city"],
    "postal_code": ["postalCode", "zipCode"],
    "street": ["streetAddress", "street"],
    "partner_ref": ["partnerOpportunityIdentifier", "crmId", "partnerReference"],
    "primary_needs": ["primaryNeedsFromAws", "primaryNeeds"],
}
_ID_KEYS = {"opportunityid", "opportunityidentifier", "identifier", "id"}
# Transport details that say nothing about the opportunity itself.
_IGNORED_KEYS = {"catalog", "lastmodifieddate", "frequency", "targetcompany", "clienttoken"}


def _norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


_LOOKUP = {_norm(a): name for name, aliases in _ALIASES.items() for a in [name, *aliases]}


def canonical(key: str) -> str | None:
    return _LOOKUP.get(_norm(key))


def _aws_spend(entries: list[Any]) -> dict[str, Any]:
    """Pick the AWS entry from ExpectedCustomerSpend; 'Self' is the partner's own deal value."""
    rows = [e for e in entries if isinstance(e, dict)]
    for row in rows:
        if str(row.get("TargetCompany", row.get("targetCompany", ""))).upper() == "AWS":
            return row
    return rows[0] if rows else {}


def read_parameters(params: dict[str, Any]) -> tuple[str | None, dict[str, Any], dict[str, Any]]:
    """Split tool parameters into (opportunity id, canonical fields, unmapped leftovers)."""
    opp: str | None = None
    known: dict[str, Any] = {}
    unknown: dict[str, Any] = {}

    def walk(node: dict[str, Any], trail: str) -> None:
        nonlocal opp
        for key, value in node.items():
            here = f"{trail}{key}"
            low = _norm(key)
            if low in _ID_KEYS and isinstance(value, str) and not trail:
                opp = value
            elif low in _IGNORED_KEYS:
                continue
            elif low == "expectedcustomerspend" and isinstance(value, list):
                walk(_aws_spend(value), here + ".")
            elif isinstance(value, dict):
                walk(value, here + ".")
            elif (name := canonical(key)) and name not in known:
                known[name] = value
            else:
                unknown[here] = value

    walk(params, "")
    return opp, known, unknown


def flatten_opportunity(opp: dict[str, Any]) -> dict[str, Any]:
    """Turn a GetOpportunity response into canonical fields plus the review state."""
    life = opp.get("LifeCycle") or {}
    project = opp.get("Project") or {}
    account = (opp.get("Customer") or {}).get("Account") or {}
    address = account.get("Address") or {}
    spend = _aws_spend(project.get("ExpectedCustomerSpend") or [])
    record = {
        "stage": life.get("Stage"),
        "target_close_date": life.get("TargetCloseDate"),
        "next_steps": life.get("NextSteps"),
        "closed_lost_reason": life.get("ClosedLostReason"),
        "monthly_spend": spend.get("Amount"),
        "currency": spend.get("CurrencyCode"),
        "title": project.get("Title"),
        "business_problem": project.get("CustomerBusinessProblem"),
        "use_case": project.get("CustomerUseCase"),
        "delivery_models": project.get("DeliveryModels"),
        "sales_activities": project.get("SalesActivities"),
        "competitor": project.get("CompetitorName"),
        "comments": project.get("AdditionalComments"),
        "company": account.get("CompanyName"),
        "website": account.get("WebsiteUrl"),
        "industry": account.get("Industry"),
        "country": address.get("CountryCode"),
        "state": address.get("StateOrRegion"),
        "city": address.get("City"),
        "postal_code": address.get("PostalCode"),
        "street": address.get("StreetAddress"),
        "partner_ref": opp.get("PartnerOpportunityIdentifier"),
        "primary_needs": opp.get("PrimaryNeedsFromAws"),
    }
    record["_id"] = opp.get("Id")
    record["_review_status"] = life.get("ReviewStatus")
    record["_review_comments"] = life.get("ReviewComments")
    record["_last_modified"] = str(opp.get("LastModifiedDate") or "")
    return record


def same_value(name: str, a: Any, b: Any) -> bool:
    """Compare as the field means it: 40000, '40000' and '40,000.00' are one amount."""
    if a in (None, "", []) and b in (None, "", []):
        return True
    if a in (None, "", []) or b in (None, "", []):
        return False
    kind = FIELDS[name].kind
    if kind == "money":
        x, y = as_amount(a), as_amount(b)
        return x is not None and y is not None and abs(x - y) < 0.005
    if kind == "enums":
        la = a if isinstance(a, list) else [a]
        lb = b if isinstance(b, list) else [b]
        return {str(i).strip().lower() for i in la} == {str(i).strip().lower() for i in lb}
    if kind in ("enum", "code", "date"):
        return str(a).strip().lower() == str(b).strip().lower()
    return " ".join(str(a).split()) == " ".join(str(b).split())


def as_amount(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = re.sub(r"[,\s]", "", str(value))
    text = re.sub(r"^(?:usd|eur|inr|gbp|[$€₹£])|(?:usd|eur|inr|gbp)$", "", text, flags=re.I)
    try:
        return float(text)
    except ValueError:
        return None


def show(name: str, value: Any) -> str:
    if value in (None, "", []):
        return "(empty)"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    if name in FIELDS and FIELDS[name].kind == "money":
        amount = as_amount(value)
        if amount is not None:
            return f"{amount:,.0f}" if amount == int(amount) else f"{amount:,.2f}"
    return str(value)
