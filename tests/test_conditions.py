"""Three-valued condition logic: True, False, or None (field not given)."""

import pytest

from permit_helper.engine import evaluate_condition, evaluate_when, evaluate_when_any
from permit_helper.fields import JobFields


@pytest.mark.parametrize(
    ("op", "expected", "actual", "result"),
    [
        ("gt", 0.6, 0.61, True),
        ("gt", 0.6, 0.6, False),
        ("gte", 0.6, 0.6, True),
        ("lt", 0.6, 0.59, True),
        ("lte", 0.6, 0.6, True),
        ("lte", 0.6, 0.61, False),
        ("eq", 15, 15.0, True),
        ("eq", 15, 15.0000000001, True),  # float noise from unit conversion
        ("eq", 15, 14.9, False),
    ],
)
def test_numeric_operators(op, expected, actual, result):
    fields = JobFields(height_above_grade_m=actual)
    assert evaluate_condition(fields, "height_above_grade_m", op, expected) is result


def test_missing_field_is_unknown_not_false():
    assert evaluate_condition(JobFields(), "height_above_grade_m", "gt", 0.6) is None


def test_bool_and_enum_eq():
    fields = JobFields(attached_to_building=False, accessory_kind="shed")
    assert evaluate_condition(fields, "attached_to_building", "eq", False) is True
    assert evaluate_condition(fields, "accessory_kind", "eq", "shed") is True
    assert (
        evaluate_condition(fields, "accessory_kind", "in", ["gazebo", "workshop"])
        is False
    )


def test_list_operators():
    fields = JobFields(scope_items=["cabinetry", "flooring"])
    assert (
        evaluate_condition(fields, "scope_items", "contains_any", ["flooring"]) is True
    )
    assert (
        evaluate_condition(fields, "scope_items", "contains_any", ["insulation"])
        is False
    )
    assert (
        evaluate_condition(
            fields, "scope_items", "subset_of", ["cabinetry", "flooring", "insulation"]
        )
        is True
    )
    assert (
        evaluate_condition(fields, "scope_items", "subset_of", ["cabinetry"]) is False
    )


def test_empty_list_is_unknown():
    fields = JobFields(scope_items=[])
    assert (
        evaluate_condition(fields, "scope_items", "contains_any", ["cabinetry"]) is None
    )


def test_when_false_beats_unknown():
    # height is known and fails, so the missing `attached` doesn't matter
    fields = JobFields(height_above_grade_m=0.3)
    when = {"height_above_grade_m": {"gt": 0.6}, "attached_to_building": {"eq": True}}
    assert evaluate_when(fields, when) == (False, [])


def test_when_unknown_lists_missing_fields():
    fields = JobFields(height_above_grade_m=0.9)
    when = {
        "height_above_grade_m": {"gt": 0.6},
        "attached_to_building": {"eq": True},
        "covered": {"eq": False},
    }
    assert evaluate_when(fields, when) == (None, ["attached_to_building", "covered"])


def test_when_multiple_operators_on_one_field():
    when = {"height_above_grade_m": {"gte": 0.6, "lte": 0.61}}
    assert evaluate_when(JobFields(height_above_grade_m=0.605), when) == (True, [])
    assert evaluate_when(JobFields(height_above_grade_m=0.62), when) == (False, [])


def test_empty_when_always_matches():
    assert evaluate_when(JobFields(), {}) == (True, [])


def test_when_any():
    branches = [{"building_storeys": {"gt": 3}}, {"area_m2": {"gt": 600}}]
    assert evaluate_when_any(JobFields(building_storeys=4), branches) == (True, [])
    assert evaluate_when_any(JobFields(building_storeys=2, area_m2=200), branches) == (
        False,
        [],
    )
    assert evaluate_when_any(JobFields(building_storeys=2), branches) == (
        None,
        ["area_m2"],
    )
