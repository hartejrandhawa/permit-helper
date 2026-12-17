"""The loader must reject bad rules files, and report every problem at once."""

import pytest
import yaml

from conftest import SOURCE, ref, write_rules
from permit_helper.fields import FIELD_QUESTIONS, JOB_FIELDS, City, JobFields, JobType
from permit_helper.rules import RuleBook, RulesError


def deck_rule(**overrides):
    rule = {
        "id": "r1",
        "when": {"height_above_grade_m": {"gt": 0.6}},
        "outcome": "permit_required",
        "sources": ref(),
    }
    rule.update(overrides)
    return rule


def load_with_deck_rules(tmp_path, *rules):
    return RuleBook.load(write_rules(tmp_path, {"deck": {"rules": list(rules)}}))


def problems_for(tmp_path, *rules) -> str:
    with pytest.raises(RulesError) as exc:
        load_with_deck_rules(tmp_path, *rules)
    return "\n".join(exc.value.problems)


def test_minimal_valid_rules_load(tmp_path):
    book = load_with_deck_rules(tmp_path, deck_rule())
    assert book.cities[City.TORONTO].job_types[JobType.DECK].rules[0].id == "r1"


@pytest.mark.parametrize(
    ("rule", "expected_problem"),
    [
        (
            deck_rule(sources=[{"source": "nope", "quote": "q"}]),
            "unknown source 'nope'",
        ),
        (
            deck_rule(when={"area_m2": {"gt": 10}}),
            "field 'area_m2' is not a deck field",
        ),
        (
            deck_rule(when={"covered": {"gt": 1}}),
            "numeric comparison on a non-numeric field",
        ),
        (deck_rule(when={"covered": {"eq": "yes"}}), "is not true/false"),
        (deck_rule(when={"height_above_grade_m": {"eq": "high"}}), "is not a number"),
        (deck_rule(when={"height_above_grade_m": {"bigger": 1}}), "Input should be"),
        (deck_rule(outcome="unclear"), "needs an unclear_reason"),
        (
            deck_rule(outcome="permit_not_required", conflict_note="x"),
            "conflict_note is only for",
        ),
        (deck_rule(outcom="permit_required"), "Extra inputs are not permitted"),
        (deck_rule(sources=[]), "at least 1 item"),
        (deck_rule(sources=[{"source": "src-a", "quote": ""}]), "at least 1 character"),
    ],
)
def test_bad_rule_is_rejected(tmp_path, rule, expected_problem):
    assert expected_problem in problems_for(tmp_path, rule)


def test_enum_and_list_values_are_checked(tmp_path):
    rules_dir = write_rules(
        tmp_path,
        {
            "accessory_structure": {
                "rules": [
                    deck_rule(id="a1", when={"accessory_kind": {"eq": "treehouse"}})
                ]
            },
            "interior_renovation": {
                "rules": [
                    deck_rule(
                        id="i1", when={"scope_items": {"contains_any": ["roofing"]}}
                    ),
                    deck_rule(id="i2", when={"scope_items": {"eq": "cabinetry"}}),
                ]
            },
        },
    )
    with pytest.raises(RulesError) as exc:
        RuleBook.load(rules_dir)
    text = "\n".join(exc.value.problems)
    assert "'treehouse' is not one of" in text
    assert "'roofing' is not one of" in text
    assert "list field only supports" in text


def test_duplicate_ids_are_rejected(tmp_path):
    assert "id 'r1' already used" in problems_for(tmp_path, deck_rule(), deck_rule())


def test_all_problems_are_reported_together(tmp_path):
    problems = problems_for(
        tmp_path,
        deck_rule(id="a", sources=[{"source": "nope", "quote": "q"}]),
        deck_rule(id="b", when={"area_m2": {"gt": 1}}),
    )
    assert "unknown source 'nope'" in problems
    assert "field 'area_m2' is not a deck field" in problems


def test_city_file_must_match_its_name(tmp_path):
    rules_dir = write_rules(tmp_path, {})
    data = yaml.safe_load((rules_dir / "toronto.yaml").read_text())
    data["city"] = "brampton"
    (rules_dir / "toronto.yaml").write_text(yaml.safe_dump(data))
    with pytest.raises(RulesError, match="declares city 'brampton'"):
        RuleBook.load(rules_dir)


def test_missing_ontario_file_is_reported(tmp_path):
    rules_dir = write_rules(tmp_path, {})
    (rules_dir / "ontario.yaml").unlink()
    with pytest.raises(RulesError, match="ontario.yaml: file not found"):
        RuleBook.load(rules_dir)


def test_source_needs_https_url(tmp_path):
    with pytest.raises(RulesError, match="url"):
        RuleBook.load(
            write_rules(tmp_path, {}, sources=[{**SOURCE, "url": "http://x.test"}])
        )


# ------------------------------------------------------------------ the real rules


def test_real_rules_cover_every_city_and_job_type(book):
    assert set(book.cities) == set(City)
    for city, city_rules in book.cities.items():
        for job_type in JobType:
            job = city_rules.job_types.get(job_type)
            assert job and job.rules, f"{city} has no rules for {job_type}"
            assert job.checklist, f"{city} has no checklist for {job_type}"


def test_every_source_in_registry_is_cited(book):
    cited = set()
    files = [book.ontario, *book.cities.values()]
    for f in files:
        for note in f.notes:
            cited |= {r.source for r in note.sources}
        for job in f.job_types.values():
            for item in [*job.rules, *job.checklist]:
                cited |= {r.source for r in item.sources}
    assert set(book.sources) - cited == set()


def test_field_vocabulary_is_consistent():
    model_fields = set(JobFields.model_fields)
    for fields in JOB_FIELDS.values():
        assert set(fields) <= model_fields
    assert set(FIELD_QUESTIONS) == model_fields
