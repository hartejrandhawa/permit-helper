"""Command-line access to permit-helper.

Describe a job in plain English (Claude extracts the facts, the engine decides):
    uv run permit-helper ask "Building a 10x12 ft storage shed in Brampton, no plumbing"

Run the web app (http://127.0.0.1:8000):
    uv run permit-helper serve

Check an application package (PDFs) against the job's checklist:
    uv run permit-helper package toronto deck height_above_grade_m=0.9 --pdf plans.pdf --pdf forms.pdf

Or give the facts yourself (no LLM involved):
    uv run permit-helper toronto deck height_above_grade_m=0.9 attached_to_building=false
    uv run permit-helper brampton interior_renovation scope_items=cabinetry,painting_or_decorating
"""

import argparse
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from permit_helper.engine import (
    ChecklistStatus,
    Citation,
    Decision,
    Job,
    Verdict,
    decide,
)
from permit_helper.fields import LIST_FIELDS, City, JobFields, JobType
from permit_helper.intake import (
    DEFAULT_MODEL,
    MODEL_ENV,
    Assessment,
    CredentialsError,
    IntakeError,
    assess,
    configured_model,
)
from permit_helper.package import (
    DocumentRules,
    PackageReport,
    check_package,
    read_pdf,
)
from permit_helper.rules import RuleBook, RulesError

VERDICT_TEXT = {
    Verdict.PERMIT_REQUIRED: "PERMIT REQUIRED",
    Verdict.PERMIT_NOT_REQUIRED: "NO PERMIT REQUIRED",
    Verdict.UNCLEAR: "UNCLEAR: confirm with the city",
    Verdict.NEEDS_MORE_INFO: "NEED MORE INFORMATION",
}


def parse_value(field: str, raw: str) -> Any:
    if field in LIST_FIELDS:
        return [part.strip() for part in raw.split(",") if part.strip()]
    if raw.lower() in ("true", "yes"):
        return True
    if raw.lower() in ("false", "no"):
        return False
    return raw  # pydantic converts numbers and enum values


def source_lines(citations: list[Citation]) -> list[str]:
    """Each distinct page once, without quotes (the JSON API and web page have those)."""
    return list(
        dict.fromkeys(
            f"    {c.publisher}, {c.title} (checked {c.last_checked}) {c.url}"
            for c in citations
        )
    )


def format_decision(d: Decision) -> str:
    lines = [f"{VERDICT_TEXT[d.verdict]}"]
    if d.rule_id:
        label = "waiting on" if d.verdict is Verdict.NEEDS_MORE_INFO else "decided by"
        lines.append(f"  {label}: {d.rule_id} ({d.rule_level} rule)")
    for label, text in (
        ("why unclear", d.unclear_reason),
        ("conflict", d.conflict_note),
        ("note", d.note),
    ):
        if text:
            lines.append(f"  {label}: {text}")
    for q in d.questions:
        lines.append(f"  ? {q.question}  [{q.field}]")
    if d.citations:
        lines.append("Sources:")
        for c in d.citations:
            lines.append(f'  - "{c.quote}"')
            lines.append(
                f"    {c.publisher}, {c.title} (checked {c.last_checked}) {c.url}"
            )
    if d.checklist:
        lines.append("Application checklist:")
        for e in d.checklist:
            mark = (
                "[required]"
                if e.status is ChecklistStatus.REQUIRED
                else "[may be required]"
            )
            extra = f" (depends on: {', '.join(e.depends_on)})" if e.depends_on else ""
            lines.append(f"  {mark} {e.item}{extra}")
        lines.append("Checklist sources:")
        lines += source_lines([c for e in d.checklist for c in e.citations])
    for n in d.city_notes:
        lines.append(f"Note: {n.text}")
        lines += source_lines(n.citations)
    lines.append(f"Disclaimer: {d.disclaimer}")
    return "\n".join(lines)


def format_assessment(a: Assessment) -> str:
    intake, lines = a.intake, []
    if intake.facts:
        lines.append("Understood from your description:")
        for f in intake.facts:
            value = ", ".join(f.value) if isinstance(f.value, list) else f.value
            stated = f" (you said {f.stated_as})" if f.stated_as else ""
            lines.append(f'  {f.field} = {value}{stated}   <- "{f.evidence}"')
    if intake.rejected:
        lines.append("Not used (the engine asks for these if they matter):")
        for r in intake.rejected:
            lines.append(f'  {r.field}: {r.reason}   <- "{r.evidence}"')
    for job in intake.other_jobs:
        lines.append(f"Also mentioned, check it separately: {job}")
    if a.decision is None:
        lines.append(f"CAN'T ASSESS: {intake.cannot_assess}")
        lines.append(
            "Not legal advice. Confirm permit requirements with your city's building "
            "department."
        )
    else:
        lines.append("")
        lines.append(format_decision(a.decision))
    return "\n".join(lines)


def ask_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="permit-helper ask",
        description="Describe a residential job in plain English.",
    )
    parser.add_argument("description", help="the job, in your own words")
    parser.add_argument(
        "--model",
        default=configured_model(),
        help=f"Claude model for extraction (default ${MODEL_ENV}, else {DEFAULT_MODEL})",
    )
    args = parser.parse_args(argv)

    import anthropic  # imported here so the rules-only CLI needs no API setup

    try:
        book = RuleBook.load()
        result = assess(args.description, anthropic.Anthropic(), book, args.model)
    except RulesError as exc:
        print(exc, file=sys.stderr)
        return 2
    except CredentialsError as exc:
        print(exc, file=sys.stderr)
        return 1
    except IntakeError as exc:
        print(f"Couldn't read the description: {exc}", file=sys.stderr)
        return 1
    except anthropic.AuthenticationError:
        print(
            "No working Claude credentials. Run `ant auth login`, "
            "or set ANTHROPIC_API_KEY.",
            file=sys.stderr,
        )
        return 1
    except anthropic.RateLimitError:
        print("Rate limited by the Claude API. Try again shortly.", file=sys.stderr)
        return 1
    except anthropic.APIStatusError as exc:
        print(f"Claude API error ({exc.status_code}): {exc.message}", file=sys.stderr)
        return 1
    except anthropic.APIConnectionError:
        print("Couldn't reach the Claude API. Check your connection.", file=sys.stderr)
        return 1
    except anthropic.AnthropicError as exc:  # e.g. no credentials found at all
        print(
            f"Claude API error: {exc}\n"
            "If you haven't set up credentials: run `ant auth login`, "
            "or set ANTHROPIC_API_KEY.",
            file=sys.stderr,
        )
        return 1
    print(format_assessment(result))
    return 0


RESULT_TEXT = {
    "found": "found",
    "partly_found": "PARTLY FOUND",
    "not_found": "NOT FOUND",
    "check_manually": "check yourself",
}


def format_package_report(report: PackageReport) -> str:
    lines = ["Files:"]
    for f in report.files:
        state = f"NOT CHECKED: {f.problem}" if f.problem else f"{f.pages} page(s)"
        lines.append(f"  {f.name}: {state}")
        lines.extend(f"    warning: {w}" for w in f.warnings)
    if report.message:
        lines.append(report.message)
        return "\n".join(lines)
    lines.append("Checklist:")
    for item in report.items:
        need = "required" if item.status is ChecklistStatus.REQUIRED else "may be required"
        lines.append(f"  [{RESULT_TEXT[item.result]}] {item.item} ({need})")
        for kind in item.found:
            for ev in kind.evidence:
                where = "file name" if ev.page is None else f"page {ev.page}"
                lines.append(f'      {kind.label}: {ev.file}, {where}: "{ev.text}"')
        if item.missing and item.found:
            lines.append(f"      not found: {', '.join(item.missing)}")
    missing = report.missing_required
    lines.append(
        f"{len(missing)} required item(s) not found."
        if missing
        else "Every required item that can be checked from the PDFs was found."
    )
    lines.append(
        "This checks that documents appear to be present, not that they are "
        "complete or correct. Confirm with the city before submitting."
    )
    return "\n".join(lines)


def parse_facts(parser: argparse.ArgumentParser, raw_facts: list[str]) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    for fact in raw_facts:
        field, sep, raw = fact.partition("=")
        if not sep:
            parser.error(f"expected field=value, got {fact!r}")
        facts[field] = parse_value(field, raw)
    return facts


def job_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("city", choices=[c.value for c in City])
    parser.add_argument("job_type", choices=[j.value for j in JobType])
    parser.add_argument(
        "facts", nargs="*", metavar="field=value", help="job facts, e.g. area_m2=12"
    )


def package_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="permit-helper package",
        description="Check an application package (PDFs) against the job's checklist.",
    )
    job_arguments(parser)
    parser.add_argument(
        "--pdf", action="append", required=True, type=Path, metavar="FILE",
        help="a PDF in the package (repeat for each file)",
    )
    args = parser.parse_args(argv)
    facts = parse_facts(parser, args.facts)
    try:
        book = RuleBook.load()
        docs = DocumentRules.load(book)
        job = Job(city=args.city, job_type=args.job_type, fields=JobFields(**facts))
    except (RulesError, ValidationError) as exc:
        print(exc, file=sys.stderr)
        return 2
    files = []
    for path in args.pdf:
        try:
            files.append(read_pdf(path.name, path.read_bytes()))
        except OSError as exc:
            print(f"Couldn't open {path}: {exc.strerror}", file=sys.stderr)
            return 2
    decision = decide(book, job)
    if decision.verdict is Verdict.NEEDS_MORE_INFO:
        print(format_decision(decision))
        print()
    print(format_package_report(check_package(decision, files, docs)))
    return 0


def serve_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="permit-helper serve", description="Run the web app."
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="interface to listen on (default 127.0.0.1: this computer only)",
    )
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    import uvicorn

    uvicorn.run(
        "permit_helper.web:create_app", factory=True, host=args.host, port=args.port
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["ask"]:
        return ask_main(argv[1:])
    if argv[:1] == ["serve"]:
        return serve_main(argv[1:])
    if argv[:1] == ["package"]:
        return package_main(argv[1:])

    parser = argparse.ArgumentParser(
        prog="permit-helper",
        description="Check whether a residential job needs a building permit.",
    )
    job_arguments(parser)
    args = parser.parse_args(argv)
    facts = parse_facts(parser, args.facts)

    try:
        book = RuleBook.load()
        job = Job(city=args.city, job_type=args.job_type, fields=JobFields(**facts))
    except (RulesError, ValidationError) as exc:
        print(exc, file=sys.stderr)
        return 2
    print(format_decision(decide(book, job)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
