# Permit rules

This folder is the only place where permit decisions live. The LLM never decides
whether a permit is needed: it only fills in the job fields listed below, and the
rules engine applies these files to those fields.

| File | What it holds |
|---|---|
| `sources.yaml` | Every official page/PDF cited: URL, publisher's page date, date we last checked it |
| `ontario.yaml` | Provincial baseline (Building Code Act + Ontario Building Code), used only when a city file has no matching rule |
| `toronto.yaml`, `mississauga.yaml`, `brampton.yaml` | City rules and application checklists |

Gaps and things we could not confirm are listed in [`docs/research-gaps.md`](../docs/research-gaps.md).

## Policy

1. **Official sources only.** Every rule and checklist item cites at least one
   source from `sources.yaml` with a short verbatim quote.
2. **Conflicts → stricter reading.** When two official sources disagree, or a value
   falls between two stated thresholds (e.g. Mississauga: permit for a deck
   "greater than 0.61 metres", none for "less than 600 mm"), the rule's outcome is
   `permit_required` and it carries a `conflict_note` quoting both sides.
3. **Silence → `unclear`.** When no official source covers the case, the answer is
   `unclear` with an `unclear_reason`, and the user is told to confirm with the city.
   The engine never fills a gap with its own judgement.
4. **Missing field → ask.** If a rule needs a field the user didn't give, the engine
   stops and asks for it rather than assuming a value.
5. Every answer shows its sources and the disclaimer in `ontario.yaml`.
6. Zoning (setbacks, coverage, height limits) is out of scope: a job that needs no
   building permit must still comply with the zoning by-law, and answers say so.

## Evaluation order

For a given city and job type:

1. Evaluate the city's `rules` **top to bottom**. The **first** rule whose
   conditions all hold decides the outcome. A rule with no `when` always matches.
   - A rule **fails** as soon as any condition on a known field is false.
   - If every known condition holds but some field is missing, evaluation stops and
     the engine returns "need more information" listing that rule's missing fields,
     plus the missing fields of every later rule that could still match, so the user
     answers everything in one round instead of one question at a time.
     (It never assumes a value to get past the rule.)
2. If no city rule matched, evaluate the same job type's `rules` in `ontario.yaml`
   the same way.
3. If still nothing matched, the outcome is `unclear` ("no rule covers this job").

Because the first match wins, rule order matters: rules are written so that
stricter or more specific rules come before broader exemptions.

**Checklists** are shown when the outcome is `permit_required` (and, labelled
"if a permit is needed", when it is `unclear`). The job's checklist is the city's
items plus any `ontario.yaml` items for the same job type whose condition holds.

## Rule schema

```yaml
- id: tor-deck-height                 # unique, prefixed by city (tor/mis/bra/ont)
  when:                               # all conditions must hold; omit = always matches
    height_above_grade_m: {gt: 0.60}
  outcome: permit_required            # permit_required | permit_not_required | unclear
  sources:                            # >= 1
    - source: tor-when-permit         # id from sources.yaml
      quote: "Construct a deck more than 60 centimetres (24 inches) above ground"
  note: "..."                         # optional, shown to the user
  conflict_note: "..."                # required when the stricter reading was applied
  unclear_reason: "..."               # required when outcome is unclear
```

Condition operators: `eq`, `gt`, `gte`, `lt`, `lte`, `in` (value is one of a list),
`contains_any` (list field shares at least one value with the given list),
`subset_of` (every value of a list field is in the given list).

## Checklist schema

```yaml
checklist:
  - id: tor-deck-site-plan
    item: "Site plan or survey"
    when: {...}          # optional; omit = always required. `when_any: [{...}, {...}]` = any of
    sources: [{source: tor-decks, quote: "..."}]
    note: "..."          # optional
    situational: true    # optional: depends on something the job fields don't capture
                         # (trees on site, sealed drawings, condo); shown as "may be
                         # required" with its note
```

Checklist items whose condition can't be evaluated (missing field) are shown as
"may be required if …" rather than dropped.

## Recognising documents in a package (`documents.yaml`)

`documents.yaml` is the package checker's own heuristic layer, not city data: the
city files say *which* documents are needed, this file says *how to spot them* in
uploaded PDFs.

- `kinds`: a document type (site plan, Schedule 1, elevations …) with
  case-insensitive regex `patterns`, matched against each PDF's text layer and its
  file name, plus optional looser `file_names` patterns for the file name only.
  Patterns match a document's own title, not a mention of it: the real forms name each
  other (the application form says "Attach Schedule 1").
- `list_pages`: pages that only name documents, such as a drawing index or a city's
  instruction sheet. They are skipped, and the report says so.
- `items`: every checklist item id, mapped to the kind that satisfies it, a list of
  kinds that must all be present (e.g. `[survey, site_plan]`), `{any_of: [...]}` when
  the city accepts either ("survey or site plan"), or `manual` when no PDF can show it
  (e.g. "contact the district office").

The loader rejects an unmapped checklist item, a stale id, an unknown kind or a bad
regex. Results are `found` (with file, page and the matching words as evidence),
`partly_found`, `not_found` or `check_manually`. Only "required" items count as
missing. It is a presence check, not a plan review: it can tell that an elevation is
there, not that every side is drawn or that it is correct.

## City-level notes

Each city file may have a top-level `notes:` list (`text` + `sources`) for
statements that apply to every job in that city, e.g. "zoning still applies" or
file-format rules. They are shown with every answer for that city.

## Job types and fields

All measurements are metric. The intake step converts feet/inches to metres
(1 ft = 0.3048 m; 1 ft² = 0.092903 m²).

### `deck` (decks, porches, platforms)
| Field | Type | Meaning |
|---|---|---|
| `height_above_grade_m` | number | Height of the walking surface above adjacent finished grade |
| `attached_to_building` | bool | Physically attached/anchored to the house |
| `covered` | bool | Has a roof |
| `part_of_required_exit` | bool | Forms part of an exit required by the Building Code |
| `encloses_existing` | bool | Job is enclosing an existing deck/porch/patio |

### `accessory_structure` (sheds and other detached accessory buildings)
| Field | Type | Meaning |
|---|---|---|
| `accessory_kind` | enum | `shed`, `gazebo`, `detached_garage`, `cabana_or_pool_house`, `workshop`, `other` |
| `area_m2` | number | Gross area |
| `storeys` | int | Number of storeys |
| `attached_to_building` | bool | Attached to the house or another structure |
| `has_plumbing` | bool | Contains plumbing |
| `storage_only` | bool | Used only for storage |

### `basement` (basement finish or second unit)
| Field | Type | Meaning |
|---|---|---|
| `creates_new_unit` | bool | Creates a second/additional dwelling unit |
| `structural_changes` | bool | Adds/removes walls or alters structure |
| `new_exterior_opening` | bool | New or enlarged window/door opening, incl. a new basement entrance |
| `new_plumbing` | bool | New plumbing fixtures/drains |
| `hvac_changes` | bool | Installs or modifies heating/ventilation |
| `excavation_or_underpinning` | bool | Excavation, new foundations or underpinning |

### `interior_renovation`
| Field | Type | Meaning |
|---|---|---|
| `scope_items` | list of enum | One or more of the values below |
| `single_unit_house` | bool | The building is a house with one dwelling unit (Toronto's window/door exemption depends on it) |

What each value means in words is in `SCOPE_ITEM_LABELS` (`fields.py`), which both the
web form and the LLM prompt use. `other_work` is work no rule covers, such as a wood
stove: it makes the answer `unclear` instead of being dropped.

`scope_items` values: `structural_change`, `non_structural_partition_change`,
`new_or_enlarged_opening`, `plumbing_add_or_relocate_fixture`,
`plumbing_replace_fixture_same_location`, `hvac_alter_system_or_ducts`,
`furnace_or_ac_like_for_like_replacement`, `window_door_same_size_replacement`,
`cabinetry`, `painting_or_decorating`, `flooring`, `insulation`, `other_work`.

### `demolition`
| Field | Type | Meaning |
|---|---|---|
| `demolition_target` | enum | `whole_house`, `part_of_house`, `accessory_building` |
| `area_m2` | number | Area of the structure being demolished (needed for accessory buildings) |
| `has_plumbing` | bool | Structure being demolished contains plumbing |
| `replacement_building_planned` | bool | A replacement building will be built on the site |
| `building_storeys` | int | Storeys of the building being demolished |
