"""Load and validate the permit rules in rules/*.yaml.

Pydantic checks the shape of each file; `_cross_check` then checks what Pydantic
can't see on its own: that every cited source exists, that each condition uses a
field belonging to its job type, and that each operator/value suits that field.
All problems are collected and raised together, so a bad edit to the YAML is
reported in full rather than one error at a time.
"""

from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from permit_helper.fields import (
    JOB_FIELDS,
    LIST_FIELDS,
    NUMERIC_FIELDS,
    AccessoryKind,
    City,
    DemolitionTarget,
    JobType,
    ScopeItem,
)

DEFAULT_RULES_DIR = Path(__file__).resolve().parents[2] / "rules"

Operator = Literal["eq", "gt", "gte", "lt", "lte", "in", "contains_any", "subset_of"]
NUMERIC_OPS = frozenset({"gt", "gte", "lt", "lte"})
LIST_OPS = frozenset({"contains_any", "subset_of"})

# Conditions: {field_name: {operator: value, ...}, ...}; all must hold.
When = dict[str, dict[Operator, Any]]

ENUM_FIELDS: dict[str, type[StrEnum]] = {
    "accessory_kind": AccessoryKind,
    "demolition_target": DemolitionTarget,
    "scope_items": ScopeItem,  # element type of the list field
}


class RulesError(Exception):
    """The rules files are invalid. `problems` lists every issue found."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("Invalid rules:\n" + "\n".join(f"  - {p}" for p in problems))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RuleOutcome(StrEnum):
    PERMIT_REQUIRED = "permit_required"
    PERMIT_NOT_REQUIRED = "permit_not_required"
    UNCLEAR = "unclear"


class Source(_Strict):
    id: str
    title: str
    publisher: str
    url: str = Field(pattern=r"^https://")
    page_date: str | None
    last_checked: date
    access_note: str | None = None


class SourceRef(_Strict):
    source: str
    quote: str = Field(min_length=1)


class Note(_Strict):
    text: str
    sources: list[SourceRef] = Field(min_length=1)


class Rule(_Strict):
    id: str
    when: When = {}
    outcome: RuleOutcome
    sources: list[SourceRef] = Field(min_length=1)
    note: str | None = None
    conflict_note: str | None = None
    unclear_reason: str | None = None

    @model_validator(mode="after")
    def _notes_match_outcome(self) -> "Rule":
        if self.outcome is RuleOutcome.UNCLEAR and not self.unclear_reason:
            raise ValueError(
                f"rule {self.id}: an 'unclear' rule needs an unclear_reason"
            )
        if self.conflict_note and self.outcome is not RuleOutcome.PERMIT_REQUIRED:
            raise ValueError(
                f"rule {self.id}: conflict_note is only for the stricter reading (permit_required)"
            )
        return self


class ChecklistItem(_Strict):
    id: str
    item: str
    when: When | None = None
    when_any: list[When] | None = Field(None, min_length=1)
    situational: bool = False
    sources: list[SourceRef] = Field(min_length=1)
    note: str | None = None

    @model_validator(mode="after")
    def _one_condition_style(self) -> "ChecklistItem":
        if self.when is not None and self.when_any is not None:
            raise ValueError(
                f"checklist item {self.id}: use either 'when' or 'when_any', not both"
            )
        return self


class JobRules(_Strict):
    rules: list[Rule] = []
    checklist: list[ChecklistItem] = []


class CityRules(_Strict):
    city: City
    display_name: str
    notes: list[Note] = []
    job_types: dict[JobType, JobRules]


class ProvincialRules(_Strict):
    jurisdiction: Literal["ontario"]
    disclaimer: str
    notes: list[Note] = []
    job_types: dict[JobType, JobRules]


class RuleBook(_Strict):
    """Everything the engine needs: sources, provincial baseline and per-city rules."""

    sources: dict[str, Source]
    ontario: ProvincialRules
    cities: dict[City, CityRules]

    @classmethod
    def load(cls, rules_dir: Path = DEFAULT_RULES_DIR) -> "RuleBook":
        problems: list[str] = []

        def parse(model: type[BaseModel], filename: str) -> Any:
            path = rules_dir / filename
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
                return model.model_validate(data)
            except FileNotFoundError:
                problems.append(f"{filename}: file not found in {rules_dir}")
            except yaml.YAMLError as exc:
                problems.append(f"{filename}: not valid YAML ({exc})")
            except ValidationError as exc:
                for err in exc.errors():
                    loc = ".".join(str(part) for part in err["loc"])
                    problems.append(f"{filename}: {loc}: {err['msg']}")
            return None

        class _SourcesFile(_Strict):
            sources: list[Source]

        sources_file = parse(_SourcesFile, "sources.yaml")
        ontario = parse(ProvincialRules, "ontario.yaml")
        cities: dict[City, CityRules] = {}
        for city in City:
            if (rules_dir / f"{city.value}.yaml").exists():
                parsed = parse(CityRules, f"{city.value}.yaml")
                if parsed is not None:
                    if parsed.city is not city:
                        problems.append(
                            f"{city.value}.yaml: declares city '{parsed.city}'"
                        )
                    cities[city] = parsed
        if problems:
            raise RulesError(problems)

        sources: dict[str, Source] = {}
        for src in sources_file.sources:
            if src.id in sources:
                problems.append(f"sources.yaml: duplicate source id '{src.id}'")
            sources[src.id] = src

        book = cls(sources=sources, ontario=ontario, cities=cities)
        problems.extend(_cross_check(book))
        if problems:
            raise RulesError(problems)
        return book


def _cross_check(book: RuleBook) -> list[str]:
    problems: list[str] = []
    seen_ids: dict[str, str] = {}

    def check_refs(where: str, refs: list[SourceRef]) -> None:
        for ref in refs:
            if ref.source not in book.sources:
                problems.append(f"{where}: unknown source '{ref.source}'")

    def check_id(where: str, item_id: str) -> None:
        if item_id in seen_ids:
            problems.append(
                f"{where}: id '{item_id}' already used in {seen_ids[item_id]}"
            )
        seen_ids[item_id] = where

    files: list[tuple[str, CityRules | ProvincialRules]] = [
        ("ontario.yaml", book.ontario)
    ]
    files += [(f"{city.value}.yaml", rules) for city, rules in book.cities.items()]

    for filename, file_rules in files:
        for note in file_rules.notes:
            check_refs(f"{filename} notes", note.sources)
        for job_type, job_rules in file_rules.job_types.items():
            for rule in job_rules.rules:
                where = f"{filename} {job_type.value} rule {rule.id}"
                check_id(where, rule.id)
                check_refs(where, rule.sources)
                problems.extend(_check_when(where, job_type, rule.when))
            for item in job_rules.checklist:
                where = f"{filename} {job_type.value} checklist {item.id}"
                check_id(where, item.id)
                check_refs(where, item.sources)
                for when in [item.when or {}, *(item.when_any or [])]:
                    problems.extend(_check_when(where, job_type, when))
    return problems


def _check_when(where: str, job_type: JobType, when: When) -> list[str]:
    problems: list[str] = []
    for field, ops in when.items():
        if field not in JOB_FIELDS[job_type]:
            problems.append(f"{where}: field '{field}' is not a {job_type.value} field")
            continue
        if not ops:
            problems.append(f"{where}: field '{field}' has no operator")
        for op, value in ops.items():
            problem = _check_op(field, op, value)
            if problem:
                problems.append(f"{where}: {field} {op}: {problem}")
    return problems


def _check_op(field: str, op: str, value: Any) -> str | None:
    """Return a description of what's wrong with `field op value`, or None if it's fine."""
    if field in LIST_FIELDS:
        if op not in LIST_OPS:
            return f"list field only supports {sorted(LIST_OPS)}"
        if not isinstance(value, list) or not value:
            return "expects a non-empty list"
        return _check_scalar(field, value)
    if op in LIST_OPS:
        return "only valid on list fields"
    if op in NUMERIC_OPS and field not in NUMERIC_FIELDS:
        return "numeric comparison on a non-numeric field"
    if op == "in":
        if not isinstance(value, list) or not value:
            return "expects a non-empty list"
        return _check_scalar(field, value)
    return _check_scalar(field, [value])


def _check_scalar(field: str, values: list[Any]) -> str | None:
    for value in values:
        if field in ENUM_FIELDS:
            allowed = {member.value for member in ENUM_FIELDS[field]}
            if value not in allowed:
                return f"'{value}' is not one of {sorted(allowed)}"
        elif field in NUMERIC_FIELDS:
            if isinstance(value, bool) or not isinstance(value, int | float):
                return f"'{value}' is not a number"
        elif not isinstance(value, bool):
            return f"'{value}' is not true/false"
    return None
