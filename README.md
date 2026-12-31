# permit-helper

Describe a residential job in plain English and find out whether it needs a building
permit in Toronto, Mississauga or Brampton, which documents the application needs, and
what's missing from the PDFs you plan to submit.

Contractors have to piece this together from city pages that word their limits
differently. Here, each permit decision quotes the official page behind it.

![Describing a Toronto deck, then checking an application package](docs/demo.gif)

*Claude reads the description, the rules decide, then three sample PDFs are checked against the list.*

> Not legal advice. Confirm with the city's building department before starting work.

## How it works

**Claude reads; rules decide.** The language model never says whether a permit is needed.

```mermaid
flowchart LR
    A[Plain-English<br>description] --> B[Claude<br>extracts facts + quotes]
    B --> C[Evidence check<br>code, no AI]
    C --> D[Rules engine<br>YAML rules]
    D --> E[Answer + sources<br>+ checklist]
    D -. missing fact .-> F[Asks a question]
    F --> D
    G[Application PDFs] --> H[Package check<br>code, no AI]
    E --> H --> I[Found / not found]
```

| Decision | Why |
|---|---|
| Rules live in [YAML](rules/README.md), each with a source URL, a quote and a date checked | Anyone can check a rule against the city's page without reading code |
| Claude must quote the user's words for every fact | Code then checks that the quote, the number and the unit are really there, so an invented height can't reach the rules |
| Code converts the units | 24 inches is 0.6096 m, which is over Toronto's 0.60 m limit. Rounding would change the answer |
| Missing or contradictory facts become questions | A guess could tell someone they don't need a permit when they do |
| When sources conflict, the stricter one wins. When they're silent, the answer is "unclear" | The tool never fills a gap in the rules with its own judgement |

## Setup

Needs [uv](https://docs.astral.sh/uv/). It installs the right Python (3.12) for you.

```bash
git clone https://github.com/hartejrandhawa/permit-helper.git
cd permit-helper
uv sync
```

Reading plain-English descriptions needs Claude: run `ant auth login`, or set
`ANTHROPIC_API_KEY`. Everything else works without it.

## Usage

**Web app**, at http://127.0.0.1:8000:

```bash
uv run permit-helper serve
```

**Describe a job** (uses Claude):

```bash
uv run permit-helper ask "Low deck in Mississauga, 24 inches off the ground"
```

**Give the facts yourself** (no AI):

```console
$ uv run permit-helper toronto deck height_above_grade_m=1.2
PERMIT REQUIRED
  decided by: tor-deck-height (city rule)
Sources:
  - "Construct a deck more than 60 centimetres (24 inches) above ground"
    City of Toronto, When Do I Need a Building Permit? (checked 2026-12-22) https://…
Application checklist:
  [required] Application for a Permit to Construct or Demolish
  [required] Schedule 1: Designer Information
  …
```

**Check an application package** (no AI):

```bash
uv run permit-helper package toronto deck height_above_grade_m=1.2 --pdf plans.pdf --pdf forms.pdf
```

## Accuracy

[`evals/scenarios.yaml`](evals/scenarios.yaml) holds 47 hand-written jobs with the
answer each should get: every city and job type, plus slang, missing units,
contradictions, out-of-scope jobs and a prompt injection.

```bash
uv run python evals/run.py --check-labels   # free: do the labels agree with the rules?
uv run python evals/run.py                  # one Claude call per job, billed to you
```

The script reports right answers, facts read correctly, facts nobody stated, and
wrong "no permit needed" answers. That last one is counted separately because it's the
mistake that could get someone fined.

First run, 2026-12-26, Claude Opus 5.6 ([full results](evals/results.json)):

| Measure | Result |
|---|---|
| Right answer | 46 of 47 |
| Wrong "no permit needed" | 0 |
| Facts read correctly | 204 of 205 |
| Facts nobody stated | 0 |
| Cost and speed | $1.01 for the run, median 2.2 s per answer |

**The miss:** a basement underpinning job that says "no walls moving". Claude didn't
record whether the structure changes, so the tool asked instead of answering "permit
required".

**What this doesn't show:** it's one run, and the scenarios were written for this project,
not collected from contractors. Real descriptions will be messier.

## Tests

```bash
uv run pytest
```

No network or API key needed. They also run on every pull request.

## Project structure

```
rules/                Permit rules, checklists and sources, one file per city
src/permit_helper/    engine.py decides, intake.py reads descriptions,
                      package.py checks PDFs, web.py and static/ are the app
evals/                Scenarios and the accuracy script
tests/                pytest suite
docs/                 Research gaps and the demo
```

## Configuration

| Variable | Needed? | What it does |
|---|---|---|
| `ANTHROPIC_API_KEY` | Only for descriptions, and not if you use `ant auth login` | Claude credentials |
| `PERMIT_HELPER_MODEL` | No | Which Claude model reads descriptions |

See [`.env.example`](.env.example).

## Limits

- Residential only: decks, sheds and other accessory structures, basements and second
  units, interior renovations, demolition.
- Building permits only. Zoning (setbacks, lot coverage) still applies, and answers say so.
- Rules were checked against the city pages on 2026-12-22 and the Ontario pages on
  2026-12-17. They don't update themselves.
- The package check looks for documents by their titles in the PDF text and file name.
  It can't read scans, and it doesn't judge whether a drawing is correct.
- If Claude leaves out part of a job entirely, the code can't tell. The page shows what
  was understood so you can check it.
- What couldn't be confirmed is listed in [`docs/research-gaps.md`](docs/research-gaps.md).

## License

[MIT](LICENSE)
