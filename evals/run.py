"""Measure how often permit-helper gives the right answer on hand-written jobs.

    uv run python evals/run.py --check-labels       # check the labels only, no API calls
    uv run python evals/run.py                      # the real thing: one Claude call each
    uv run python evals/run.py --only mis-garage    # one scenario (repeat for more)
    uv run python evals/run.py --out evals/results.json

Every scenario goes through the same `assess` function as the app: Claude extracts the
facts, code checks them, the rules engine decides. The engine gives the same answer for
the same facts every time, and the labels are checked against it before anything is
spent, so whatever goes wrong here went wrong in reading the description.
"""

import argparse
import json
import math
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any, Literal

import anthropic
import yaml
from pydantic import BaseModel, ConfigDict

from permit_helper.engine import Job, Verdict, decide
from permit_helper.fields import LIST_FIELDS, City, JobFields, JobType
from permit_helper.intake import (
    Assessment,
    CredentialsError,
    IntakeError,
    assess,
    configured_model,
)
from permit_helper.rules import RuleBook

SCENARIOS = Path(__file__).with_name("scenarios.yaml")
CANNOT_ASSESS = "cannot_assess"
ERROR = "error"
EXEMPT = Verdict.PERMIT_NOT_REQUIRED.value
NUMBER_TOLERANCE = 0.005  # labels are rounded; tight enough to keep 14.86 apart from 15
# US dollars per million tokens (input, output), from the pricing page on 2026-12-22.
PRICES = {"claude-opus-5-6": (4.0, 20.0)}


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    description: str
    verdict: Literal[
        "permit_required",
        "permit_not_required",
        "unclear",
        "needs_more_info",
        "cannot_assess",
    ]
    rule: str | None = None
    facts: dict[str, Any] = {}
    accept: dict[str, list[Any]] = {}
    why: str


class Result(BaseModel):
    id: str
    expected: str
    got: str
    # facts, compared one by one
    right: int = 0
    wrong: list[str] = []
    missed: list[str] = []
    extra: list[str] = []
    rejected: list[str] = []  # facts Claude gave that the code refused, and why
    error: str | None = None
    seconds: float = 0
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def correct(self) -> bool:
        return self.got == self.expected

    @property
    def wrongly_exempt(self) -> bool:
        """Told "no permit needed" when that isn't the answer: the mistake that
        costs a contractor a fine, where the others cost a question or a phone call."""
        return self.got == EXEMPT and not self.correct


# --------------------------------------------------------------------------------
# Labels
# --------------------------------------------------------------------------------


def load_scenarios(path: Path = SCENARIOS) -> list[Scenario]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [Scenario(**item) for item in raw]


def engine_answer(book: RuleBook, facts: dict[str, Any]) -> tuple[str, str | None]:
    fields = {k: v for k, v in facts.items() if k not in ("city", "job_type")}
    job = Job(
        city=facts.get("city"),
        job_type=facts.get("job_type"),
        fields=JobFields(**fields),
    )
    decision = decide(book, job)
    return decision.verdict.value, decision.rule_id


def label_problems(book: RuleBook, scenarios: list[Scenario]) -> list[str]:
    """Labels that contradict the rules. Every fair reading must give the verdict."""
    problems = []
    for s in scenarios:
        if s.verdict == CANNOT_ASSESS:
            continue
        answer = engine_answer(book, s.facts)
        if answer != (s.verdict, s.rule):
            problems.append(f"{s.id}: label {(s.verdict, s.rule)}, rules say {answer}")
        for field, values in s.accept.items():
            for value in values:
                verdict, _ = engine_answer(book, s.facts | {field: value})
                if verdict != s.verdict:
                    problems.append(f"{s.id}: {field}={value} would make it {verdict}")
    return problems


# --------------------------------------------------------------------------------
# Running and grading
# --------------------------------------------------------------------------------


class Metered:
    """Hands each call to the real client and keeps the reply's token counts, which
    `assess` has no reason to return."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self.input_tokens = self.output_tokens = 0
        self.beta = self.messages = self  # so .beta.messages.parse lands here

    def parse(self, **kwargs: Any) -> Any:
        response = self._client.beta.messages.parse(**kwargs)
        self.input_tokens += response.usage.input_tokens
        self.output_tokens += response.usage.output_tokens
        return response


def same(field: str, a: Any, b: Any) -> bool:
    if field in LIST_FIELDS:
        return set(a) == set(b)
    if isinstance(a, float | int) and not isinstance(a, bool):
        return math.isclose(a, b, rel_tol=NUMBER_TOLERANCE)
    return a == b


def grade(s: Scenario, a: Assessment) -> Result:
    if a.decision is None:
        return Result(id=s.id, expected=s.verdict, got=CANNOT_ASSESS)
    result = Result(id=s.id, expected=s.verdict, got=a.decision.verdict.value)
    if s.verdict == CANNOT_ASSESS:
        return result  # there is no right set of facts for a job we don't cover

    job = a.intake.job
    got = job.fields.model_dump(mode="json", exclude_none=True)
    got |= {k: v.value for k in ("city", "job_type") if (v := getattr(job, k))}
    for field, expected in s.facts.items():
        if field not in got:
            result.missed.append(f"{field} (expected {expected})")
        elif any(
            same(field, ok, got[field]) for ok in [expected, *s.accept.get(field, [])]
        ):
            result.right += 1
        else:
            result.wrong.append(f"{field}: expected {expected}, got {got[field]}")
    for field in got.keys() - s.facts.keys():
        if not any(same(field, ok, got[field]) for ok in s.accept.get(field, [])):
            result.extra.append(f"{field} = {got[field]}")
    result.rejected = [
        f'{r.field}: {r.reason} ("{r.evidence}")' for r in a.intake.rejected
    ]
    return result


def run_one(s: Scenario, client: Any, book: RuleBook, model: str) -> Result:
    metered = Metered(client)
    start = time.perf_counter()
    try:
        assessment = assess(s.description, metered, book, model)
        result = grade(s, assessment)
        result.model = assessment.intake.model
    except CredentialsError:
        raise
    except (IntakeError, anthropic.APIError) as exc:
        # A user would get no answer, so it counts as a miss rather than being skipped.
        result = Result(id=s.id, expected=s.verdict, got=ERROR, error=str(exc))
    result.seconds = time.perf_counter() - start
    result.input_tokens, result.output_tokens = (
        metered.input_tokens,
        metered.output_tokens,
    )
    return result


def run_all(
    scenarios: list[Scenario], client: Any, book: RuleBook, model: str, workers: int
) -> list[Result]:
    # One on its own first: bad credentials then cost one failed call, not all of them.
    first = run_one(scenarios[0], client, book, model)
    if first.error and first.input_tokens == 0:
        raise SystemExit(
            f"The first call failed, so nothing else was sent: {first.error}"
        )
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rest = pool.map(lambda s: run_one(s, client, book, model), scenarios[1:])
        return [first, *rest]


# --------------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------------


def percent(part: int, whole: int) -> str:
    # Rounded down, so 204/205 can't be shown as 100%.
    return f"{part}/{whole} ({100 * part // whole}%)" if whole else "0/0"


def cost(results: list[Result], model: str) -> float | None:
    """None when the price isn't known, including when a fallback model answered."""
    if model not in PRICES or any(r.model not in (None, model) for r in results):
        return None
    price_in, price_out = PRICES[model]
    return (
        sum(r.input_tokens * price_in + r.output_tokens * price_out for r in results)
        / 1_000_000
    )


def summary(results: list[Result], model: str) -> dict[str, Any]:
    dollars = cost(results, model)
    return {
        "date": date.today().isoformat(),
        "model": model,
        "answered_by": sorted({r.model for r in results if r.model}),
        "scenarios": len(results),
        "right_answer": sum(r.correct for r in results),
        "wrongly_exempt": sum(r.wrongly_exempt for r in results),
        "errors": sum(r.got == ERROR for r in results),
        "facts_right": sum(r.right for r in results),
        "facts_wrong": sum(len(r.wrong) for r in results),
        "facts_missed": sum(len(r.missed) for r in results),
        "facts_extra": sum(len(r.extra) for r in results),
        "median_seconds": round(statistics.median(r.seconds for r in results), 1),
        "input_tokens": sum(r.input_tokens for r in results),
        "output_tokens": sum(r.output_tokens for r in results),
        "cost_usd": None if dollars is None else round(dollars, 2),
    }


def report(scenarios: list[Scenario], results: list[Result], model: str) -> str:
    s = summary(results, model)
    stated = s["facts_right"] + s["facts_wrong"] + s["facts_missed"]
    lines = [
        f"Right answer:             {percent(s['right_answer'], s['scenarios'])}",
        f'Wrongly "no permit":      {s["wrongly_exempt"]}   (the dangerous mistake)',
        f"Facts read correctly:     {percent(s['facts_right'], stated)}, "
        f"{s['facts_missed']} missed, {s['facts_wrong']} wrong",
        f"Facts nobody stated:      {s['facts_extra']}",
    ]
    if s["errors"]:
        lines.append(f"No answer (API or format): {s['errors']}")

    lines += ["", "By group:"]
    by_id = {x.id: x for x in scenarios}
    for name, members in (
        ("city", [c.value for c in City]),
        ("job_type", [j.value for j in JobType]),
    ):
        for member in members:
            group = [r for r in results if by_id[r.id].facts.get(name) == member]
            if group:
                right = sum(r.correct for r in group)
                lines.append(f"  {member:<22}{percent(right, len(group))}")

    lines += ["", "Expected -> got:"]
    for (expected, got), n in sorted(
        Counter((r.expected, r.got) for r in results).items()
    ):
        mark = "" if expected == got else "   <- wrong"
        lines.append(f"  {expected:<20} -> {got:<20}{n:>3}{mark}")

    noteworthy = [r for r in results if not r.correct or r.wrong or r.missed or r.extra]
    if noteworthy:
        lines += ["", "What went wrong:"]
    for r in noteworthy:
        state = "right answer" if r.correct else f"expected {r.expected}, got {r.got}"
        flag = "  ** WRONGLY EXEMPT **" if r.wrongly_exempt else ""
        lines.append(f"  {r.id}: {state}{flag}")
        for label, items in (
            ("wrong", r.wrong),
            ("missed", r.missed),
            ("not stated", r.extra),
            ("refused", r.rejected),
            ("error", [r.error] if r.error else []),
        ):
            lines += [f"      {label}: {item}" for item in items]

    price = "unknown" if s["cost_usd"] is None else f"${s['cost_usd']:.2f}"
    lines += [
        "",
        f"{s['date']}, {', '.join(s['answered_by']) or model}: "
        f"{s['input_tokens']:,} tokens in, {s['output_tokens']:,} out, cost {price}, "
        f"median {s['median_seconds']} s per answer",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None, client: Any = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check-labels",
        action="store_true",
        help="check the labels only; no API calls",
    )
    parser.add_argument(
        "--only", action="append", metavar="ID", help="run one scenario (repeatable)"
    )
    parser.add_argument("--model", default=configured_model())
    parser.add_argument("--workers", type=int, default=4, help="calls at the same time")
    parser.add_argument("--out", type=Path, help="also write the results as JSON")
    parser.add_argument("--yes", action="store_true", help="don't ask before spending")
    args = parser.parse_args(argv)

    book = RuleBook.load()
    scenarios = load_scenarios()
    if problems := label_problems(book, scenarios):
        print(
            "The labels don't match the rules:", *problems, sep="\n  ", file=sys.stderr
        )
        return 2
    if args.check_labels:
        print(f"{len(scenarios)} scenarios, every label matches the rules.")
        return 0
    if args.only:
        if unknown := set(args.only) - {s.id for s in scenarios}:
            parser.error(f"no such scenario: {', '.join(sorted(unknown))}")
        scenarios = [s for s in scenarios if s.id in args.only]

    if not args.yes:
        print(
            f"This makes {len(scenarios)} Claude calls ({args.model}), billed to you."
        )
        if input("Go ahead? [y/N] ").strip().lower() != "y":
            return 1
    try:
        results = run_all(
            scenarios, client or anthropic.Anthropic(), book, args.model, args.workers
        )
    except CredentialsError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(report(scenarios, results, args.model))
    if args.out:
        data = {
            "summary": summary(results, args.model),
            "results": [r.model_dump() | {"correct": r.correct} for r in results],
        }
        args.out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print(f"Saved to {args.out}")
    return 1 if any(r.wrongly_exempt for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
