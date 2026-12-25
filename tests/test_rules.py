import gzip
import json
import os
import re

import botocore
import pytest

from countersign import facts
from countersign.fields import read_parameters
from countersign.rules import load_yaml, message_for_agent

from .conftest import TODAY, ids


@pytest.mark.parametrize("words,monthly", [
    ("Spend will be about $40k a month.", 40000),
    ("Expected AWS spend is $480k a year once live.", 40000),
    ("They budget USD 480,000 annually for this.", 40000),
    ("Monthly run rate should land near $40,000.", 40000),
    ("AWS cost: 40,000 USD/month.", 40000),
    ("An annual spend of $0.48M is expected.", 40000),
])
def test_same_amount_in_many_words(check, words, monthly):
    v = check(words, {"monthly_spend": monthly}, {"monthly_spend": "38000"})
    assert v.clean and v.changes[0].backing.status == "found"


def test_yearly_figure_in_monthly_field(check):
    v = check("Expected AWS spend is $480k a year.", {"monthly_spend": 480000}, {"monthly_spend": "40000"})
    assert "evidence.yearly_as_monthly" in ids(v, "block")
    assert "Use 40000." in message_for_agent(v.findings)


def test_total_value_in_monthly_field(check):
    assert "evidence.total_as_monthly" in ids(check("The deal is worth $300,000 in total.", {"monthly_spend": 300000}), "block")


def test_typo_in_amount(check):
    v = check("They will spend $4,000 a month.", {"monthly_spend": 40000})
    assert "evidence.amount_differs" in ids(v, "block") and "Use 4000." in message_for_agent(v.findings)


def test_wrong_currency(check):
    assert "evidence.currency" in ids(check("They will spend €12,000 a month.", {"monthly_spend": 12000}), "block")


def test_amount_nobody_mentioned_is_a_question(check):
    assert ids(check("Good call, they liked the demo.", {"monthly_spend": 9000}), "ask") == {"evidence.no_amount"}


@pytest.mark.parametrize("words,day", [
    ("They want to go live by 31 March 2027.", "2027-03-31"),
    ("Go-live is planned for March 31, 2027.", "2027-03-31"),
    ("Cutover at the end of March.", "2027-03-31"),
    ("In production by Q1 2027.", "2027-03-15"),
    ("Launch: 2027-03-31.", "2027-03-31"),
])
def test_go_live_dates(check, words, day):
    assert check(words, {"target_close_date": day}, {"target_close_date": "2027-03-01"}).clean


def test_signature_date_is_not_go_live(check):
    v = check("Contract signature on 15 January 2027. Go-live on 31 March 2027.", {"target_close_date": "2027-01-15"})
    assert "evidence.wrong_event" in ids(v, "block") and "Use 2027-03-31." in message_for_agent(v.findings)


def test_meeting_date_is_not_go_live(check):
    assert "evidence.wrong_event" in ids(check("Next call on 12 January 2027.", {"target_close_date": "2027-01-12"}), "block")


def test_past_date(check):
    assert "format.date_past" in ids(check("Go live 1 December 2026.", {"target_close_date": "2026-12-01"}), "block")


def test_plan_to_sign_is_not_signed(check):
    v = check("Once the SOW is signed we start. They approved the budget.", {"stage": "Committed"})
    assert "evidence.stage_ahead" in ids(v, "block")
    assert check("The SOW was signed yesterday.", {"stage": "Committed"}, {"stage": "Business Validation"}).clean


def test_value_not_on_awss_list(check):
    v = check("Negotiating.", {"stage": "Business Validaton"})
    assert "format.list" in ids(v, "block") and "Use Business Validation." in message_for_agent(v.findings)


@pytest.mark.parametrize("status,field,value,rule", [
    ("Submitted", "next_steps", "Call them", "lock.in_review"),
    ("In review", "next_steps", "Call them", "lock.in_review"),
    ("Approved", "title", "New title", "lock.approved"),
    ("Action Required", "stage", "Qualified", "lock.action_required"),
])
def test_locks_follow_the_developer_guide(check, status, field, value, rule):
    assert rule in ids(check("Call them. New title.", {field: value}, {"_review_status": status}), "block")


def test_lost_deal_needs_a_reason(check):
    assert "depends.lost_reason" in ids(check("They went with Google.", {"stage": "Closed Lost"}), "block")


def test_private_data_in_shared_text(check):
    for text in ("Mail dana@fennick.example.com", "Call +44 113 496 0000 on Monday", "Key AKIAIOSFODNN7EXAMPLE"):
        assert "policy.private_data" in ids(check(text, {"next_steps": text}), "block")


def test_invented_number_in_text_is_flagged(check):
    v = check("212 looms stop twice a week.", {"next_steps": "Cut downtime by 35% on 212 looms."})
    assert ids(v, "ask") == {"evidence.text_facts"} and "35%" in v.asks[0].say


def test_policy_limits(check):
    v = check("$90,000 a month.", {"monthly_spend": 90000}, {"monthly_spend": "20000"})
    assert v.asks[0].rule == "policy.spend_change" and v.asks[0].approver == "finance lead"
    assert "policy.stage_skip" in ids(check("The PO was received.", {"stage": "Committed"}), "ask")
    v = check("Go live 31 March 2027.", {"target_close_date": "2027-03-31"}, {"target_close_date": "2027-03-01"}, pushes=2)
    assert ids(v, "ask") == {"policy.date_pushes"}


def test_unknown_parameter_is_never_dropped(check):
    _, known, unknown = read_parameters({"opportunityId": "O1", "stage": "Qualified", "nationalSecurity": "Yes"})
    assert known == {"stage": "Qualified"} and unknown == {"nationalSecurity": "Yes"}
    assert "map.unknown" in ids(check("Qualified.", {}, unmapped=unknown), "ask")


def test_selling_api_shape_is_understood():
    opp, known, unknown = read_parameters({"Identifier": "O9", "LifeCycle": {"Stage": "Qualified"}, "Project": {"ExpectedCustomerSpend": [
        {"Amount": "9", "CurrencyCode": "USD", "Frequency": "None", "TargetCompany": "Self"},
        {"Amount": "5000", "CurrencyCode": "USD", "Frequency": "Monthly", "TargetCompany": "AWS"}]}})
    assert opp == "O9" and known == {"stage": "Qualified", "monthly_spend": "5000", "currency": "USD"} and not unknown


def test_month_without_a_year_rolls_forward():
    assert facts.find_dates("Go live in February", TODAY)[0].first.year == 2027


def test_rule_pack_matches_the_installed_aws_sdk():
    """Fails when AWS changes a list, so the pack cannot go stale quietly."""
    path = os.path.join(os.path.dirname(botocore.__file__), "data/partnercentral-selling/2022-07-26/service-2.json.gz")
    shapes = json.load(gzip.open(path))["shapes"]
    pack = load_yaml("aws-co-sell")
    for ours, theirs in {"stage": "Stage", "closed_lost_reason": "ClosedLostReason", "delivery_models": "DeliveryModel",
                         "sales_activities": "SalesActivity", "competitor": "CompetitorName", "primary_needs": "PrimaryNeedFromAws", "industry": "Industry"}.items():
        assert pack["enums"][ours] == shapes[theirs]["enum"], ours
    for ours, theirs in {"title": "ProjectTitleString", "next_steps": "LifeCycleNextStepsString", "comments": "ProjectAdditionalCommentsString",
                         "business_problem": "ProjectCustomerBusinessProblemString", "website": "WebsiteUrl"}.items():
        low, high = map(int, re.search(r"\{(\d+),(\d+)\}", shapes[theirs]["pattern"]).groups())
        assert pack["lengths"][ours] == [low, high], ours


@pytest.mark.parametrize("words", ["AWS spend USD 9 500 per month", "AWS-Kosten 9.500 USD pro Monat", "AWS will cost $9,500/mo", "$9.5k monthly on AWS"])
def test_thousands_are_read_the_way_people_write_them(check, words):
    assert check(words, {"monthly_spend": 9500}, {"monthly_spend": "9000"}).clean


def test_two_amounts_become_a_question(check):
    v = check("Phase one is $5,000 a month and phase two is $9,000 a month.", {"monthly_spend": 9000}, {"monthly_spend": "8000"})
    assert ids(v, "ask") == {"evidence.which_amount"} and "5,000" in v.asks[0].say


def test_old_go_live_date_is_refused(check):
    v = check("Go-live was 15 February 2027 but has moved to 30 April 2027.", {"target_close_date": "2027-02-15"})
    assert "evidence.old_date" in ids(v, "block") and "Use 2027-04-30." in message_for_agent(v.findings)


def test_slash_dates_that_read_two_ways(check):
    assert ids(check("Go live 03/04/2027.", {"target_close_date": "2027-04-03"}), "ask") == {"evidence.date_two_ways"}


def test_pilot_going_live_is_not_a_launch(check):
    assert check("The pilot went live last week.", {"stage": "Launched"}, {"stage": "Committed"}).findings


def test_competitor_price_is_not_aws_spend(check):
    v = check("Their current hosting costs $22,000 a month. On AWS it should be $14,000 a month.", {"monthly_spend": 22000})
    assert "evidence.which_amount" in ids(v, "ask")
