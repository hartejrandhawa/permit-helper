"""Deterministic permit decisions.

The engine is the only thing that decides whether a permit is needed. It never
guesses: every condition evaluates to True, False or *unknown* (the field wasn't
given), and an unknown that could change the answer turns into a question.

Order of evaluation (see rules/README.md):
  1. City rules, top to bottom; the first rule whose conditions all hold decides.
     A rule is skipped as soon as one of its known conditions is False. If all its
     known conditions hold but a field is missing, we stop and ask for it.
  2. If no city rule matched, the Ontario baseline rules, the same way.
  3. If nothing matched, the answer is `unclear`.
"""

import math
from datetime import date
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from permit_helper.fields import FIELD_QUESTIONS, LIST_FIELDS, City, JobFields, JobType
from permit_helper.rules import (
    ChecklistItem,
    JobRules,
    Rule,
    RuleBook,
    SourceRef,
    When,
)

NO_RULE_REASON = (
    "None of the official sources we use covers this combination of details. "
    "Confirm with the city's building department."
)
CITY_QUESTION = "Which city is the job in: Toronto, Mississauga or Brampton?"
JOB_TYPE_QUESTION = (
    "What kind of job is it: a deck or porch, a shed or other accessory structure, "
    "a basement finish or second unit, an interior renovation, or a demolition?"
)


class Verdict(StrEnum):
    PERMIT_REQUIRED = "permit_required"
    PERMIT_NOT_REQUIRED = "permit_not_required"
    UNCLEAR = "unclear"
    NEEDS_MORE_INFO = "needs_more_info"


class ChecklistStatus(StrEnum):
    REQUIRED = "required"
    MAY_BE_REQUIRED = "may_be_required"


class Job(BaseModel):
    """A job as the engine sees it. `None` means the user hasn't said."""

    city: City | None = None
    job_type: JobType | None = None
    fields: JobFields = Field(default_factory=JobFields)


class Citation(BaseModel):
    source_id: str
    title: str
    publisher: str
    url: str
    page_date: str | None
    last_checked: date
    quote: str


class Question(BaseModel):
    field: str
    question: str


class ChecklistEntry(BaseModel):
    id: str
    item: str
    status: ChecklistStatus
    depends_on: list[str] = []  # fields that would settle a "may be required" item
    note: str | None = None
    citations: list[Citation]


class CityNote(BaseModel):
    text: str
    citations: list[Citation]


class Decision(BaseModel):
    verdict: Verdict
    city: City | None
    job_type: JobType | None
    rule_id: str | None = None  # the rule that decided (or that needs more info)
    rule_level: Literal["city", "ontario"] | None = None
    citations: list[Citation] = []
    note: str | None = None
    conflict_note: str | None = None
    unclear_reason: str | None = None
    questions: list[Question] = []
    checklist: list[ChecklistEntry] = []
    city_notes: list[CityNote] = []
    disclaimer: str


# --------------------------------------------------------------------- conditions

Truth = bool | None  # None = unknown (field not given)


def evaluate_condition(fields: JobFields, field: str, op: str, expected: Any) -> Truth:
    actual = getattr(fields, field)
    if actual is None or (field in LIST_FIELDS and not actual):
        return None
    match op:
        case "eq":
            if isinstance(actual, float | int) and not isinstance(actual, bool):
                return math.isclose(actual, expected, abs_tol=1e-9)
            return actual == expected
        case "gt":
            return actual > expected
        case "gte":
            return actual >= expected
        case "lt":
            return actual < expected
        case "lte":
            return actual <= expected
        case "in":
            return actual in expected
        case "contains_any":
            return bool(set(actual) & set(expected))
        case "subset_of":
            return set(actual) <= set(expected)
    raise ValueError(f"unknown operator {op!r}")  # the loader rejects these first


def evaluate_when(fields: JobFields, when: When) -> tuple[Truth, list[str]]:
    """All conditions must hold. Returns (truth, missing_fields).

    False wins over unknown: if any known condition fails, the rule can't apply,
    so there's no point asking for the missing fields.
    """
    missing: list[str] = []
    for field, ops in when.items():
        for op, expected in ops.items():
            result = evaluate_condition(fields, field, op, expected)
            if result is False:
                return False, []
            if result is None and field not in missing:
                missing.append(field)
    return (None, missing) if missing else (True, [])


def evaluate_when_any(
    fields: JobFields, branches: list[When]
) -> tuple[Truth, list[str]]:
    missing: list[str] = []
    for branch in branches:
        result, branch_missing = evaluate_when(fields, branch)
        if result is True:
            return True, []
        missing += [f for f in branch_missing if f not in missing]
    return (None, missing) if missing else (False, [])


# ----------------------------------------------------------------------- decisions


def decide(book: RuleBook, job: Job) -> Decision:
    disclaimer = book.ontario.disclaimer
    if job.city is None or job.job_type is None:
        questions = []
        if job.city is None:
            questions.append(Question(field="city", question=CITY_QUESTION))
        if job.job_type is None:
            questions.append(Question(field="job_type", question=JOB_TYPE_QUESTION))
        return Decision(
            verdict=Verdict.NEEDS_MORE_INFO,
            city=job.city,
            job_type=job.job_type,
            questions=questions,
            disclaimer=disclaimer,
        )

    city, job_type = job.city, job.job_type
    if city not in book.cities:
        raise ValueError(f"no rules loaded for {city.value}")
    city_rules = book.cities[city]
    base = {
        "city": city,
        "job_type": job_type,
        "city_notes": [
            CityNote(text=n.text, citations=_cite(book, n.sources))
            for n in city_rules.notes
        ],
        "disclaimer": disclaimer,
    }

    levels: list[tuple[Literal["city", "ontario"], list[Rule]]] = [
        ("city", _job_rules(city_rules.job_types, job_type).rules),
        ("ontario", _job_rules(book.ontario.job_types, job_type).rules),
    ]
    ordered = [(level, rule) for level, rules in levels for rule in rules]
    for position, (level, rule) in enumerate(ordered):
        matched, missing = evaluate_when(job.fields, rule.when)
        if matched is False:
            continue
        if matched is None:
            # Also ask for anything a later, still-possible rule would need, so the
            # user can answer everything in one go. This only affects which
            # questions are asked; the decision is still made strictly in order.
            for _, later in ordered[position + 1 :]:
                later_match, later_missing = evaluate_when(job.fields, later.when)
                if later_match is None:
                    missing += [f for f in later_missing if f not in missing]
            return Decision(
                verdict=Verdict.NEEDS_MORE_INFO,
                rule_id=rule.id,
                rule_level=level,
                citations=_cite(book, rule.sources),
                questions=[
                    Question(field=f, question=FIELD_QUESTIONS[f]) for f in missing
                ],
                **base,
            )
        verdict = Verdict(rule.outcome.value)
        return Decision(
            verdict=verdict,
            rule_id=rule.id,
            rule_level=level,
            citations=_cite(book, rule.sources),
            note=rule.note,
            conflict_note=rule.conflict_note,
            unclear_reason=rule.unclear_reason,
            checklist=_checklist(book, city, job_type, job.fields, verdict),
            **base,
        )

    return Decision(
        verdict=Verdict.UNCLEAR,
        unclear_reason=NO_RULE_REASON,
        checklist=_checklist(book, city, job_type, job.fields, Verdict.UNCLEAR),
        **base,
    )


def _job_rules(job_types: dict[JobType, JobRules], job_type: JobType) -> JobRules:
    return job_types.get(job_type) or JobRules()


def _checklist(
    book: RuleBook, city: City, job_type: JobType, fields: JobFields, verdict: Verdict
) -> list[ChecklistEntry]:
    """Documents for the application. Only shown when a permit is (or may be) needed."""
    if verdict not in (Verdict.PERMIT_REQUIRED, Verdict.UNCLEAR):
        return []
    items: list[ChecklistItem] = [
        *_job_rules(book.cities[city].job_types, job_type).checklist,
        *_job_rules(book.ontario.job_types, job_type).checklist,
    ]
    entries: list[ChecklistEntry] = []
    for item in items:
        if item.when_any is not None:
            applies, missing = evaluate_when_any(fields, item.when_any)
        else:
            applies, missing = evaluate_when(fields, item.when or {})
        if applies is False:
            continue
        status = ChecklistStatus.REQUIRED
        if applies is None or item.situational:
            status = ChecklistStatus.MAY_BE_REQUIRED
        entries.append(
            ChecklistEntry(
                id=item.id,
                item=item.item,
                status=status,
                depends_on=missing,
                note=item.note,
                citations=_cite(book, item.sources),
            )
        )
    return entries


def _cite(book: RuleBook, refs: list[SourceRef]) -> list[Citation]:
    citations = []
    for ref in refs:
        src = book.sources[ref.source]
        citations.append(
            Citation(
                source_id=src.id,
                title=src.title,
                publisher=src.publisher,
                url=src.url,
                page_date=src.page_date,
                last_checked=src.last_checked,
                quote=ref.quote,
            )
        )
    return citations
