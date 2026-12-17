"""The job vocabulary shared by the rules files, the engine and (in M2) the LLM intake.

`JobFields` is deliberately flat with every field optional: the intake step fills in
only what the user actually said, and the engine asks for anything a rule needs but
is missing. Field names here must match the names used in rules/*.yaml; the rules
loader rejects any rule that references a field not listed for its job type.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class City(StrEnum):
    TORONTO = "toronto"
    MISSISSAUGA = "mississauga"
    BRAMPTON = "brampton"


class JobType(StrEnum):
    DECK = "deck"
    ACCESSORY_STRUCTURE = "accessory_structure"
    BASEMENT = "basement"
    INTERIOR_RENOVATION = "interior_renovation"
    DEMOLITION = "demolition"


class AccessoryKind(StrEnum):
    SHED = "shed"
    GAZEBO = "gazebo"
    DETACHED_GARAGE = "detached_garage"
    CABANA_OR_POOL_HOUSE = "cabana_or_pool_house"
    WORKSHOP = "workshop"
    OTHER = "other"


class ScopeItem(StrEnum):
    STRUCTURAL_CHANGE = "structural_change"
    NON_STRUCTURAL_PARTITION_CHANGE = "non_structural_partition_change"
    NEW_OR_ENLARGED_OPENING = "new_or_enlarged_opening"
    PLUMBING_ADD_OR_RELOCATE_FIXTURE = "plumbing_add_or_relocate_fixture"
    PLUMBING_REPLACE_FIXTURE_SAME_LOCATION = "plumbing_replace_fixture_same_location"
    HVAC_ALTER_SYSTEM_OR_DUCTS = "hvac_alter_system_or_ducts"
    FURNACE_OR_AC_LIKE_FOR_LIKE_REPLACEMENT = "furnace_or_ac_like_for_like_replacement"
    WINDOW_DOOR_SAME_SIZE_REPLACEMENT = "window_door_same_size_replacement"
    CABINETRY = "cabinetry"
    PAINTING_OR_DECORATING = "painting_or_decorating"
    FLOORING = "flooring"
    INSULATION = "insulation"


class DemolitionTarget(StrEnum):
    WHOLE_HOUSE = "whole_house"
    PART_OF_HOUSE = "part_of_house"
    ACCESSORY_BUILDING = "accessory_building"


class JobFields(BaseModel):
    """Facts about one job. `None` means "not stated" — never a default."""

    model_config = ConfigDict(extra="forbid")

    # deck
    height_above_grade_m: float | None = Field(None, ge=0)
    covered: bool | None = None
    part_of_required_exit: bool | None = None
    encloses_existing: bool | None = None
    # deck + accessory structure
    attached_to_building: bool | None = None
    # accessory structure (+ demolition for area/plumbing)
    accessory_kind: AccessoryKind | None = None
    area_m2: float | None = Field(None, ge=0)
    storeys: int | None = Field(None, ge=1)
    has_plumbing: bool | None = None
    storage_only: bool | None = None
    # basement
    creates_new_unit: bool | None = None
    structural_changes: bool | None = None
    new_exterior_opening: bool | None = None
    new_plumbing: bool | None = None
    hvac_changes: bool | None = None
    excavation_or_underpinning: bool | None = None
    # interior renovation
    scope_items: list[ScopeItem] | None = None
    # demolition
    demolition_target: DemolitionTarget | None = None
    replacement_building_planned: bool | None = None
    building_storeys: int | None = Field(None, ge=1)


JOB_FIELDS: dict[JobType, tuple[str, ...]] = {
    JobType.DECK: (
        "height_above_grade_m",
        "attached_to_building",
        "covered",
        "part_of_required_exit",
        "encloses_existing",
    ),
    JobType.ACCESSORY_STRUCTURE: (
        "accessory_kind",
        "area_m2",
        "storeys",
        "attached_to_building",
        "has_plumbing",
        "storage_only",
    ),
    JobType.BASEMENT: (
        "creates_new_unit",
        "structural_changes",
        "new_exterior_opening",
        "new_plumbing",
        "hvac_changes",
        "excavation_or_underpinning",
    ),
    JobType.INTERIOR_RENOVATION: ("scope_items",),
    JobType.DEMOLITION: (
        "demolition_target",
        "area_m2",
        "has_plumbing",
        "replacement_building_planned",
        "building_storeys",
    ),
}

NUMERIC_FIELDS = frozenset(
    {"height_above_grade_m", "area_m2", "storeys", "building_storeys"}
)
LIST_FIELDS = frozenset({"scope_items"})

# Plain-language follow-up questions, used when a rule needs a field the user didn't give.
FIELD_QUESTIONS: dict[str, str] = {
    "height_above_grade_m": "How high will the deck's walking surface be above the ground (in metres or feet)?",
    "attached_to_building": "Will it be attached or anchored to the house (or another structure)?",
    "covered": "Will the deck or porch have a roof?",
    "part_of_required_exit": "Will the deck form part of a required exit from the house?",
    "encloses_existing": "Does the job enclose an existing deck, porch or patio?",
    "accessory_kind": "What kind of structure is it (shed, gazebo, detached garage, cabana/pool house, workshop, other)?",
    "area_m2": "What is its area (in square metres or square feet)?",
    "storeys": "How many storeys will it have?",
    "has_plumbing": "Will it contain any plumbing?",
    "storage_only": "Will it be used only for storage?",
    "creates_new_unit": "Will the work create a separate dwelling unit (e.g. a basement apartment)?",
    "structural_changes": "Will any walls be added or removed, or structure altered?",
    "new_exterior_opening": "Will there be any new or enlarged windows, doors, or a new basement entrance?",
    "new_plumbing": "Will any new plumbing fixtures or drains be installed?",
    "hvac_changes": "Will heating or ventilation (ducts, furnace, etc.) be installed or modified?",
    "excavation_or_underpinning": "Will there be any excavation, new foundations or underpinning?",
    "scope_items": "What exactly will the renovation include (walls, windows/doors, plumbing, HVAC, cabinets, painting, flooring, insulation)?",
    "demolition_target": "What is being demolished: the whole house, part of the house, or an accessory building?",
    "replacement_building_planned": "Will a replacement building be built on the site?",
    "building_storeys": "How many storeys does the building being demolished have?",
}
