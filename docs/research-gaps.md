# Research gaps and judgement calls

Research: December 16–17, 2026. City pages and PDFs re-checked December 22, 2026: every
quote was compared with the live page by script. Everything in `rules/` comes from official city
pages and Ontario's Building Code Act / Building Code. This file lists what could
**not** be confirmed, and every place where the rules apply a reading rather than a
direct statement, so a reviewer can check them.

## 1. Judgement calls in the rules (please review)

Project policy: when sources conflict, or a value falls between two stated
thresholds, apply the **stricter reading** (`permit_required` + `conflict_note`).
When no source covers a case, answer `unclear`.

| Rule id | Case | What we did |
|---|---|---|
| `tor-deck-attached-low` | Toronto, attached deck ≤ 60 cm | Required. Decks are listed as additions, and "some **detached** decks" may be exempt, but the low-platform exemption doesn't mention attachment. |
| `tor-acc-shed-exactly-15` | Toronto shed of exactly 15 m² | Required. Toronto says "15 m² or more"; the OBC exemption it quotes says "not more than 15 m²". |
| `tor-acc-shed-not-exempt` | Toronto shed < 15 m² that is 2 storeys or not storage-only, > 10 m² | Required. Toronto's short note says sheds under 15 m² need no permit, but the exemption's conditions aren't met. |
| `mis-deck-height-gap` | Mississauga deck 600–610 mm | Required. Permit for "greater than 0.61 m", exempt for "less than 600 mm". |
| `mis-deck-covered` | Mississauga covered low deck | Required. Matches both "porch that's covered" (permit) and "deck less than 600 mm" (exempt). |
| `mis-acc-shed-exactly-15` | Mississauga shed of exactly 15 m² | Required. City is silent at exactly 15 ("greater than" / "less than"). **Note:** the OBC exemption explicitly covers sheds "not more than 15 m²", so the provincial text points the other way. Worth a second look. |
| `mis-acc-shed-not-exempt` | Mississauga shed failing the exemption, > 10 m² | Required, using the 10 m² threshold for other structures. |
| `bra-acc-plumbing` | Brampton shed with plumbing | Required. Brampton's shed rule is area-only; plumbing work needs a permit and the OBC exemption excludes plumbing. |
| `bra-acc-shed-not-storage` | Brampton shed not storage-only / > 1 storey, ≥ 10 m² | Required, using the 10 m² threshold for other accessory buildings. |
| `bra-acc-attached` | Brampton attached accessory structure | Required, as an "addition". |
| `bra-int-openings` | Brampton new/enlarged window or door | Required. Only same-size replacements are exempt; new openings alter lintels (structural members). |
| `mis-int-walls` | Mississauga partition changes | Required. Based on the "Interior alterations" listing and the city's Interior-Alterations PDF ("altered materially or otherwise"). |

**Statutory-definition reading** (`ont-acc-10-or-less`, `ont-demo-accessory-small`):
a detached structure of 10 m² or less without plumbing is not a "building" under the
Building Code Act s.1(1), and is not a designated structure (Div A 1.3.3.5.), so the
s.8 permit requirement does not apply. Used only when a city's own pages are silent
about that size. Without it these cases would be `unclear`.

## 2. Things we could not confirm

### Ontario
- **The Compendium pages may lag the regulation.** O. Reg. 163/24 was last amended by
  O. Reg. 325/26 and now adopts the Ontario Amendments document dated **October 1,
  2026**. The Compendium pages we quoted show "Updated: September 14, 2026" (Div C
  Part 1, the Act) and "October 20, 2026" (Div A Part 1). Re-check the shed exemption
  (Div C 1.3.1.1.(6)) and the demolition rule (Div C 1.2.2.3.(1)) against the Oct 1,
  2026 Ontario Amendments document when it can be read.
- ontario.ca returns HTTP 403 to automated fetches; these pages were read in a browser.

### Toronto
- **Work outside the listed kinds** (wood stoves, fireplaces, chimneys, backwater
  valves, solar and more): Toronto requires permits for many of these, but v1 has no
  rules for them, so any such work makes the answer `unclear`. The same applies in
  Mississauga and Brampton.
- **Demolition without a replacement building**: no published checklist. The city
  says to contact the district office. The same applies to accessory-building
  demolition.
- **Painting, decorating, flooring**: not mentioned on the permit pages → `unclear`.
- **Detached covered deck ≤ 60 cm**, and **a low deck forming part of a required
  exit**: exemption doesn't apply, but no rule says a permit is required → `unclear`.
- The Secondary Suites guide refers to a Plumbing Data Sheet "(below)" that is not in
  its forms table.
- The accessory guide lists the Overhead Electrical Conductors declaration without
  saying whether it applies to accessory structures.
- The Residential Mechanical (HVAC) Guide was not reviewed; the checklist points to it.

### Mississauga
- **No page dates.** None of the Mississauga pages shows a "last updated" date.
- **Decks**: only height is addressed. There are no rules on attached decks or deck
  area, and enclosing a deck is not addressed (`unclear`).
- **Demolition**: no explicit trigger beyond "Most renovation, construction or
  demolition projects require a building permit". The Demolition Control Permit
  Declaration PDF was not read.
- **Furnace/AC replacement**: only "higher efficiency than existing" is listed as needing
  a permit; equal-efficiency or AC-only replacement is `unclear`.
- **Flooring, insulation**: not mentioned → `unclear`.
- **Attached accessory structure ≤ 10 m²**: no source → `unclear`.
- "Single Dwelling Unit Information Letter" is listed for finished basements without
  saying when it applies.
- The Interior-Alterations PDF (2020) still cites the old O. Reg. 332/12.

### Brampton
- **House demolition**: the package's cover list asks for a survey; the Supporting
  Documentation form inside it also asks for a location plan and a site plan. All three
  are on the checklist.
- **Non-structural partition walls, same-location fixture replacement, flooring,
  insulation**: not addressed → `unclear`.
- The "Minor Interior Alterations" package is listed on the homeowners page with no
  link. The interior checklist uses the Addition/Interior Alteration package.
- The third-unit and garden-suite registration pages were not read. v1 covers a
  second unit.
- The Two-Unit Dwelling guide (Feb 2026) still refers readers to the "2012 Ontario
  Building Code".
- HTML pages show no revision dates; the PDF packages do (Feb–Apr 2026).

## 3. Out of scope for v1
- **Zoning**: setbacks, lot coverage, height, Mature Neighbourhood rules. Every answer
  notes that zoning still applies.
- **Other approvals**: conservation authority, heritage, Committee of Adjustment.
- **Fees**: recorded only in notes where the source states them. Not used in decisions.
- **Electrical**: handled by the Electrical Safety Authority, not the building permit.
