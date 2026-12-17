"""Engine semantics, tested on small synthetic rule sets so they don't depend on real data."""

import pytest

from conftest import ref, write_rules
from permit_helper.engine import NO_RULE_REASON, ChecklistStatus, Job, Verdict, decide
from permit_helper.rules import RuleBook

CITY_DECK = {
    "rules": [
        {
            "id": "high",
            "when": {"height_above_grade_m": {"gt": 1}},
            "outcome": "permit_required",
            "sources": ref("high"),
        },
        {
            "id": "attached",
            "when": {"attached_to_building": {"eq": True}},
            "outcome": "unclear",
            "unclear_reason": "city is silent",
            "sources": ref("attached"),
        },
        {
            "id": "low",
            "when": {"height_above_grade_m": {"lte": 1}, "covered": {"eq": False}},
            "outcome": "permit_not_required",
            "note": "zoning still applies",
            "sources": ref("low"),
        },
    ],
    "checklist": [
        {"id": "c-always", "item": "Application form", "sources": ref()},
        {
            "id": "c-attached",
            "item": "Ledger detail",
            "when": {"attached_to_building": {"eq": True}},
            "sources": ref(),
        },
        {
            "id": "c-any",
            "item": "Guard details",
            "when_any": [
                {"covered": {"eq": True}},
                {"height_above_grade_m": {"gt": 1}},
            ],
            "sources": ref(),
        },
        {
            "id": "c-never",
            "item": "Roof plan",
            "when": {"covered": {"eq": True}},
            "sources": ref(),
        },
        {
            "id": "c-trees",
            "item": "Tree declaration",
            "situational": True,
            "note": "if trees",
            "sources": ref(),
        },
    ],
}
ONTARIO_DECK = {
    "rules": [
        {
            "id": "ont-covered",
            "when": {"covered": {"eq": True}},
            "outcome": "permit_required",
            "sources": ref("ont"),
        },
    ],
    "checklist": [{"id": "ont-item", "item": "Provincial form", "sources": ref()}],
}


@pytest.fixture
def mini(tmp_path) -> RuleBook:
    return RuleBook.load(
        write_rules(tmp_path, {"deck": CITY_DECK}, {"deck": ONTARIO_DECK})
    )


def deck(mini, **fields):
    return decide(mini, Job(city="toronto", job_type="deck", fields=fields))


def test_first_matching_rule_wins(mini):
    d = deck(mini, height_above_grade_m=2, attached_to_building=True, covered=False)
    assert (d.verdict, d.rule_id, d.rule_level) == (
        Verdict.PERMIT_REQUIRED,
        "high",
        "city",
    )


def test_rule_with_a_false_condition_is_skipped_even_if_fields_missing(mini):
    # `high` fails on height, so `attached` must be asked about, not `high`
    d = deck(mini, height_above_grade_m=0.5, attached_to_building=False, covered=False)
    assert (d.verdict, d.rule_id) == (Verdict.PERMIT_NOT_REQUIRED, "low")
    assert d.note == "zoning still applies"


def test_missing_field_stops_and_asks_instead_of_guessing(mini):
    # `attached` (an unclear rule) would match, but `high` comes first and needs height
    d = deck(mini, attached_to_building=True)
    assert (d.verdict, d.rule_id) == (Verdict.NEEDS_MORE_INFO, "high")
    assert [q.field for q in d.questions] == ["height_above_grade_m", "covered"]
    assert d.checklist == []


def test_questions_include_fields_later_rules_may_need(mini):
    d = deck(mini, height_above_grade_m=0.5)
    assert d.rule_id == "attached"
    assert [q.field for q in d.questions] == ["attached_to_building", "covered"]


def test_unclear_rule_carries_its_reason(mini):
    d = deck(mini, height_above_grade_m=0.5, attached_to_building=True)
    assert (d.verdict, d.unclear_reason) == (Verdict.UNCLEAR, "city is silent")


def test_falls_back_to_ontario_when_city_has_no_match(mini):
    d = deck(mini, height_above_grade_m=0.5, attached_to_building=False, covered=True)
    assert (d.verdict, d.rule_id, d.rule_level) == (
        Verdict.PERMIT_REQUIRED,
        "ont-covered",
        "ontario",
    )


def test_no_rule_at_all_is_unclear(mini):
    d = decide(
        mini,
        Job(
            city="toronto",
            job_type="demolition",
            fields={"demolition_target": "whole_house"},
        ),
    )
    assert (d.verdict, d.rule_id, d.unclear_reason) == (
        Verdict.UNCLEAR,
        None,
        NO_RULE_REASON,
    )


def test_checklist_statuses(mini):
    d = deck(mini, height_above_grade_m=2)
    by_id = {e.id: e for e in d.checklist}
    assert by_id["c-always"].status is ChecklistStatus.REQUIRED
    assert by_id["c-attached"].status is ChecklistStatus.MAY_BE_REQUIRED
    assert by_id["c-attached"].depends_on == ["attached_to_building"]
    assert by_id["c-any"].status is ChecklistStatus.REQUIRED  # height branch holds
    assert by_id["c-trees"].status is ChecklistStatus.MAY_BE_REQUIRED
    assert (
        by_id["ont-item"].status is ChecklistStatus.REQUIRED
    )  # provincial items merged in
    assert (
        "c-never" not in by_id
        or by_id["c-never"].status is ChecklistStatus.MAY_BE_REQUIRED
    )


def test_checklist_drops_items_whose_condition_is_false(mini):
    d = deck(mini, height_above_grade_m=2, attached_to_building=False, covered=False)
    assert {e.id for e in d.checklist} == {"c-always", "c-any", "c-trees", "ont-item"}


def test_no_checklist_when_no_permit_needed(mini):
    d = deck(mini, height_above_grade_m=0.5, attached_to_building=False, covered=False)
    assert d.checklist == []


def test_every_answer_has_citations_and_disclaimer(mini):
    d = deck(mini, height_above_grade_m=2)
    c = d.citations[0]
    assert (c.quote, c.url, str(c.last_checked)) == (
        "high",
        "https://example.test/page",
        "2026-12-16",
    )
    assert d.disclaimer == "Not legal advice."
    assert d.city_notes[0].text == "Zoning applies."


def test_missing_city_and_job_type_are_asked_for(mini):
    d = decide(mini, Job())
    assert d.verdict is Verdict.NEEDS_MORE_INFO
    assert [q.field for q in d.questions] == ["city", "job_type"]


def test_city_without_rules_is_an_error(mini):
    with pytest.raises(ValueError, match="no rules loaded for brampton"):
        decide(mini, Job(city="brampton", job_type="deck"))
