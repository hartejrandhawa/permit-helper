"""The real rules in rules/*.yaml: each scenario pins the verdict AND the rule that decided it.

Pinning the rule id catches the most likely regression in a first-match engine:
a reordered or edited rule that still gives the right verdict for the wrong reason.
"""

import itertools

import pytest

from permit_helper.engine import ChecklistStatus, Job, Verdict, decide
from permit_helper.fields import City

REQ, NOT, UNC = Verdict.PERMIT_REQUIRED, Verdict.PERMIT_NOT_REQUIRED, Verdict.UNCLEAR


def deck(h, attached=False, covered=False, exit=False, encloses=False):
    return dict(
        height_above_grade_m=h,
        attached_to_building=attached,
        covered=covered,
        part_of_required_exit=exit,
        encloses_existing=encloses,
    )


def acc(kind, area, storeys=1, attached=False, plumbing=False, storage=True):
    return dict(
        accessory_kind=kind,
        area_m2=area,
        storeys=storeys,
        attached_to_building=attached,
        has_plumbing=plumbing,
        storage_only=storage,
    )


def bsmt(**overrides):
    base = dict(
        creates_new_unit=False,
        structural_changes=False,
        new_exterior_opening=False,
        new_plumbing=False,
        hvac_changes=False,
        excavation_or_underpinning=False,
    )
    return base | overrides


def scope(*items):
    return dict(scope_items=list(items))


def demo(target, area=None, plumbing=None, replacement=None, storeys=None):
    return dict(
        demolition_target=target,
        area_m2=area,
        has_plumbing=plumbing,
        replacement_building_planned=replacement,
        building_storeys=storeys,
    )


SCENARIOS = [
    # ------------------------------------------------------------------ decks
    ("toronto", "deck", deck(0.9), REQ, "tor-deck-height"),
    ("toronto", "deck", deck(0.6), NOT, "tor-deck-low-exempt"),  # "not more than 60 cm"
    ("toronto", "deck", deck(0.3, attached=True), REQ, "tor-deck-attached-low"),
    ("toronto", "deck", deck(0.3, covered=True), UNC, "tor-deck-covered-low"),
    ("toronto", "deck", deck(0.3, exit=True), UNC, "tor-deck-required-exit"),
    ("toronto", "deck", deck(0.3, encloses=True), REQ, "tor-deck-enclose"),
    ("mississauga", "deck", deck(0.62), REQ, "mis-deck-height"),
    ("mississauga", "deck", deck(0.605), REQ, "mis-deck-height-gap"),
    ("mississauga", "deck", deck(0.6), REQ, "mis-deck-height-gap"),
    ("mississauga", "deck", deck(0.59), NOT, "mis-deck-low"),
    ("mississauga", "deck", deck(0.3, covered=True), REQ, "mis-deck-covered"),
    (
        "mississauga",
        "deck",
        deck(0.3, attached=True),
        NOT,
        "mis-deck-low",
    ),  # city states height only
    ("mississauga", "deck", deck(0.3, encloses=True), UNC, "mis-deck-enclose"),
    ("brampton", "deck", deck(0.6), REQ, "bra-deck-height"),
    ("brampton", "deck", deck(0.3, attached=True), REQ, "bra-deck-attached"),
    ("brampton", "deck", deck(0.59), NOT, "bra-deck-low-detached"),
    ("brampton", "deck", deck(0.3, encloses=True), UNC, "bra-deck-enclose"),
    # --------------------------------------------------- accessory structures
    ("toronto", "accessory_structure", acc("shed", 14.9), NOT, "tor-acc-shed-exempt"),
    ("toronto", "accessory_structure", acc("shed", 15), REQ, "tor-acc-shed-exactly-15"),
    ("toronto", "accessory_structure", acc("shed", 16), REQ, "tor-acc-shed-over-15"),
    (
        "toronto",
        "accessory_structure",
        acc("shed", 8, plumbing=True),
        REQ,
        "tor-acc-plumbing",
    ),
    (
        "toronto",
        "accessory_structure",
        acc("shed", 8, attached=True),
        REQ,
        "tor-acc-attached",
    ),
    (
        "toronto",
        "accessory_structure",
        acc("shed", 12, storeys=2),
        REQ,
        "tor-acc-shed-not-exempt",
    ),
    ("toronto", "accessory_structure", acc("gazebo", 12), REQ, "tor-acc-over-10"),
    ("toronto", "accessory_structure", acc("gazebo", 9), NOT, "ont-acc-10-or-less"),
    (
        "mississauga",
        "accessory_structure",
        acc("shed", 15),
        REQ,
        "mis-acc-shed-exactly-15",
    ),
    ("mississauga", "accessory_structure", acc("shed", 14), NOT, "mis-acc-shed-exempt"),
    (
        "mississauga",
        "accessory_structure",
        acc("gazebo", 10),
        NOT,
        "mis-acc-gazebo-small",
    ),
    (
        "mississauga",
        "accessory_structure",
        acc("gazebo", 10.5),
        REQ,
        "mis-acc-gazebo-over-10",
    ),
    (
        "mississauga",
        "accessory_structure",
        acc("detached_garage", 8),
        REQ,
        "mis-acc-garage",
    ),
    (
        "mississauga",
        "accessory_structure",
        acc("workshop", 9),
        NOT,
        "ont-acc-10-or-less",
    ),
    (
        "mississauga",
        "accessory_structure",
        acc("workshop", 8, attached=True),
        UNC,
        None,
    ),  # no source
    ("brampton", "accessory_structure", acc("shed", 14), NOT, "bra-acc-shed-small"),
    ("brampton", "accessory_structure", acc("shed", 15), REQ, "bra-acc-shed-15-plus"),
    (
        "brampton",
        "accessory_structure",
        acc("shed", 9, plumbing=True),
        REQ,
        "bra-acc-plumbing",
    ),
    (
        "brampton",
        "accessory_structure",
        acc("shed", 12, storage=False),
        REQ,
        "bra-acc-shed-not-storage",
    ),
    (
        "brampton",
        "accessory_structure",
        acc("cabana_or_pool_house", 10),
        REQ,
        "bra-acc-other-10-plus",
    ),
    ("brampton", "accessory_structure", acc("gazebo", 9.9), NOT, "ont-acc-10-or-less"),
    # ---------------------------------------------------------------- basements
    ("toronto", "basement", bsmt(), NOT, "tor-bsmt-exempt"),
    ("toronto", "basement", bsmt(new_plumbing=True), REQ, "tor-bsmt-plumbing"),
    ("toronto", "basement", bsmt(hvac_changes=True), REQ, "tor-bsmt-hvac"),
    ("toronto", "basement", bsmt(creates_new_unit=True), REQ, "tor-bsmt-new-unit"),
    ("mississauga", "basement", bsmt(), REQ, "mis-bsmt-finish"),
    ("mississauga", "basement", bsmt(creates_new_unit=True), REQ, "mis-bsmt-new-unit"),
    ("brampton", "basement", bsmt(), REQ, "bra-bsmt-finish"),
    ("brampton", "basement", bsmt(creates_new_unit=True), REQ, "bra-bsmt-new-unit"),
    # ------------------------------------------------------ interior renovation
    (
        "toronto",
        "interior_renovation",
        scope("cabinetry", "insulation"),
        NOT,
        "tor-int-exempt",
    ),
    (
        "toronto",
        "interior_renovation",
        scope("painting_or_decorating"),
        UNC,
        "tor-int-silent",
    ),
    (
        "toronto",
        "interior_renovation",
        scope("non_structural_partition_change", "cabinetry"),
        REQ,
        "tor-int-walls",
    ),
    (
        "toronto",
        "interior_renovation",
        scope("flooring", "plumbing_add_or_relocate_fixture"),
        REQ,
        "tor-int-plumbing-hvac",
    ),
    (
        "toronto",
        "interior_renovation",
        scope("window_door_same_size_replacement") | {"single_unit_house": True},
        NOT,
        "tor-int-exempt",
    ),
    (
        "toronto",
        "interior_renovation",
        scope("window_door_same_size_replacement") | {"single_unit_house": False},
        REQ,
        "tor-int-window-multi-unit",
    ),
    (
        "toronto",
        "interior_renovation",
        scope("cabinetry", "other_work"),
        UNC,
        "tor-int-other-work",
    ),
    (
        "mississauga",
        "interior_renovation",
        scope("painting_or_decorating", "other_work"),
        UNC,
        "mis-int-other-work",
    ),
    (
        "brampton",
        "interior_renovation",
        scope("cabinetry", "other_work"),
        UNC,
        "bra-int-other-work",
    ),
    (
        "mississauga",
        "interior_renovation",
        scope("painting_or_decorating", "cabinetry"),
        NOT,
        "mis-int-exempt",
    ),
    (
        "mississauga",
        "interior_renovation",
        scope("furnace_or_ac_like_for_like_replacement"),
        UNC,
        "mis-int-furnace",
    ),
    (
        "mississauga",
        "interior_renovation",
        scope("non_structural_partition_change"),
        REQ,
        "mis-int-walls",
    ),
    (
        "brampton",
        "interior_renovation",
        scope("non_structural_partition_change"),
        UNC,
        "bra-int-silent",
    ),
    (
        "brampton",
        "interior_renovation",
        scope("new_or_enlarged_opening"),
        REQ,
        "bra-int-openings",
    ),
    (
        "brampton",
        "interior_renovation",
        scope("furnace_or_ac_like_for_like_replacement", "painting_or_decorating"),
        NOT,
        "bra-int-exempt",
    ),
    # --------------------------------------------------------------- demolition
    ("toronto", "demolition", demo("whole_house"), REQ, "tor-demo-house"),
    (
        "toronto",
        "demolition",
        demo("accessory_building", area=12),
        REQ,
        "tor-demo-accessory",
    ),
    (
        "toronto",
        "demolition",
        demo("accessory_building", area=8, plumbing=False),
        NOT,
        "ont-demo-accessory-small",
    ),
    ("mississauga", "demolition", demo("part_of_house"), REQ, "mis-demo-house"),
    (
        "mississauga",
        "demolition",
        demo("accessory_building", area=20),
        REQ,
        "ont-demo-accessory-building",
    ),
    ("brampton", "demolition", demo("whole_house"), REQ, "bra-demo-house"),
    ("brampton", "demolition", demo("part_of_house"), REQ, "ont-demo-house"),
    (
        "brampton",
        "demolition",
        demo("accessory_building", area=8, plumbing=True),
        REQ,
        "ont-demo-accessory-plumbing",
    ),
]


@pytest.mark.parametrize(
    ("city", "job_type", "fields", "verdict", "rule_id"),
    SCENARIOS,
    ids=[f"{s[0]}-{s[1]}-{s[4] or 'no-rule'}-{i}" for i, s in enumerate(SCENARIOS)],
)
def test_scenario(book, city, job_type, fields, verdict, rule_id):
    d = decide(book, Job(city=city, job_type=job_type, fields=fields))
    assert (d.verdict, d.rule_id) == (verdict, rule_id)
    if rule_id:
        assert d.citations, "every rule-based answer must cite its sources"
        assert all(c.url.startswith("https://") and c.last_checked for c in d.citations)
    assert "not legal advice" in d.disclaimer.lower()


def test_stricter_reading_shows_conflict_note(book):
    d = decide(book, Job(city="mississauga", job_type="deck", fields=deck(0.605)))
    assert "stricter reading" in d.conflict_note.lower()


def test_low_deck_asks_all_open_questions_at_once(book):
    d = decide(
        book, Job(city="toronto", job_type="deck", fields={"height_above_grade_m": 0.4})
    )
    assert d.verdict is Verdict.NEEDS_MORE_INFO
    assert {q.field for q in d.questions} == {
        "encloses_existing",
        "attached_to_building",
        "covered",
        "part_of_required_exit",
    }


def test_tall_deck_needs_nothing_else(book):
    # the first rule settles it, so no other details are asked for
    d = decide(
        book, Job(city="toronto", job_type="deck", fields={"height_above_grade_m": 1.2})
    )
    assert (d.verdict, d.questions) == (REQ, [])


def test_toronto_windows_ask_about_the_building(book):
    job = Job(
        city="toronto",
        job_type="interior_renovation",
        fields=scope("window_door_same_size_replacement"),
    )
    assert [q.field for q in decide(book, job).questions] == ["single_unit_house"]


# ------------------------------------------------- properties of the whole rule set

YES_NO_UNKNOWN = (True, False, None)
GRID = {
    "deck": {
        "height_above_grade_m": (0, 0.3, 0.6, 0.605, 0.61, 0.7, 3, None),
        "attached_to_building": YES_NO_UNKNOWN,
        "covered": YES_NO_UNKNOWN,
        "part_of_required_exit": YES_NO_UNKNOWN,
        "encloses_existing": YES_NO_UNKNOWN,
    },
    "accessory_structure": {
        "accessory_kind": ("shed", "gazebo", "detached_garage", "workshop", None),
        "area_m2": (5, 10, 12, 15, 20, None),
        "storeys": (1, 2, None),
        "attached_to_building": YES_NO_UNKNOWN,
        "has_plumbing": YES_NO_UNKNOWN,
        "storage_only": YES_NO_UNKNOWN,
    },
    "demolition": {
        "demolition_target": ("whole_house", "part_of_house", "accessory_building", None),
        "area_m2": (5, 10, 12, 20, None),
        "has_plumbing": YES_NO_UNKNOWN,
    },
}


@pytest.fixture(scope="module")
def verdicts(book):
    """Every combination in GRID, decided once."""
    results = {}
    for city, (job_type, axes) in itertools.product(City, GRID.items()):
        for values in itertools.product(*axes.values()):
            fields = dict(zip(axes, values, strict=True))
            job = Job(city=city, job_type=job_type, fields=fields)
            results[(city, job_type, values)] = decide(book, job).verdict
    return results


def test_an_early_answer_never_changes_once_the_rest_is_known(verdicts):
    """"Never guess": if we answer while a fact is unknown, every value of that fact
    must lead to the same answer."""
    for (city, job_type, values), verdict in verdicts.items():
        if verdict is Verdict.NEEDS_MORE_INFO:
            continue
        for i, axis in enumerate(GRID[job_type].values()):
            if values[i] is None:
                for value in axis:
                    filled = (*values[:i], value, *values[i + 1 :])
                    assert verdicts[(city, job_type, filled)] is verdict, (city, filled)


def test_bigger_or_higher_never_becomes_exempt(verdicts):
    """Making the job bigger must never turn "permit required" into "not required"."""
    for (city, job_type, values), verdict in verdicts.items():
        if verdict is not Verdict.PERMIT_REQUIRED:
            continue
        for i, (name, axis) in enumerate(GRID[job_type].items()):
            if name in ("height_above_grade_m", "area_m2") and values[i] is not None:
                for value in (v for v in axis if v is not None and v > values[i]):
                    bigger = (*values[:i], value, *values[i + 1 :])
                    assert verdicts[(city, job_type, bigger)] is not NOT, (city, bigger)


def checklist_ids(book, city, job_type, fields):
    d = decide(book, Job(city=city, job_type=job_type, fields=fields))
    return {e.id: e.status for e in d.checklist}


def test_brampton_second_unit_checklist(book):
    items = checklist_ids(book, "brampton", "basement", bsmt(creates_new_unit=True))
    assert items["bra-bsmt-water-pipe"] is ChecklistStatus.REQUIRED
    assert items["bra-bsmt-fire-sections"] is ChecklistStatus.REQUIRED
    assert "bra-bsmt-schedule-a" not in items


def test_brampton_house_demolition_needs_the_plans_its_form_asks_for(book):
    items = checklist_ids(book, "brampton", "demolition", demo("whole_house"))
    assert items["bra-demo-location-plan"] is ChecklistStatus.REQUIRED
    assert items["bra-demo-site-plan"] is ChecklistStatus.REQUIRED


def test_brampton_basement_finish_checklist(book):
    items = checklist_ids(book, "brampton", "basement", bsmt())
    assert items["bra-bsmt-schedule-a"] is ChecklistStatus.REQUIRED
    assert "bra-bsmt-water-pipe" not in items


def test_toronto_demolition_without_replacement_has_no_published_list(book):
    items = checklist_ids(
        book, "toronto", "demolition", demo("whole_house", replacement=False)
    )
    assert items["tor-demo-no-published-list"] is ChecklistStatus.REQUIRED
    assert "tor-demo-survey" not in items


def test_engineer_item_depends_on_size(book):
    small = checklist_ids(
        book,
        "toronto",
        "demolition",
        demo("whole_house", replacement=True, storeys=2, area=200),
    )
    assert "ont-demo-engineer" not in small
    unknown = decide(
        book,
        Job(
            city="toronto",
            job_type="demolition",
            fields=demo("whole_house", replacement=True, storeys=2),
        ),
    )
    engineer = next(e for e in unknown.checklist if e.id == "ont-demo-engineer")
    assert (engineer.status, engineer.depends_on) == (
        ChecklistStatus.MAY_BE_REQUIRED,
        ["area_m2"],
    )


def test_no_checklist_when_no_permit_is_needed(book):
    assert checklist_ids(book, "brampton", "deck", deck(0.3)) == {}
