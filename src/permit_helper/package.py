"""Package checker: which checklist items an uploaded set of PDFs appears to contain.

Deterministic, like the engine. The checklist comes from the engine's decision;
rules/documents.yaml says how to recognise each item; this module reads each PDF's
text with pypdf and looks for those patterns in the text and the file names.

It is a presence check, not a plan review: finding "site plan" says a site plan is
probably in the package, not that it is complete or correct. That is why every
"found" comes with its evidence (file, page, the matching words) for a person to
confirm, and why a scanned PDF with no text is reported rather than guessed about.
"""

import io
import re
import unicodedata
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from permit_helper.engine import ChecklistEntry, ChecklistStatus, Decision, Verdict
from permit_helper.rules import DEFAULT_RULES_DIR, RuleBook, RulesError

MAX_PDF_BYTES = 25 * 1024 * 1024
MAX_PAGES = 300
MIN_TEXT_CHARS = 20  # below this, treat the PDF as having no text layer
MAX_EVIDENCE = 3  # per document kind, to keep reports readable
SNIPPET_CONTEXT = 40

# --------------------------------------------------------------------------------
# rules/documents.yaml
# --------------------------------------------------------------------------------


class DocumentKind(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(min_length=1)
    patterns: list[str] = Field(min_length=1)


class DocumentRules(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kinds: dict[str, DocumentKind]
    # checklist item id -> kinds that must all be found; [] means check manually
    items: dict[str, list[str] | Literal["manual"]]

    def kinds_for(self, item_id: str) -> list[str]:
        mapped = self.items[item_id]
        return [] if mapped == "manual" else mapped

    def compiled(self, kind: str) -> list[re.Pattern[str]]:
        return [re.compile(p, re.IGNORECASE) for p in self.kinds[kind].patterns]

    @classmethod
    def load(
        cls, book: RuleBook, rules_dir: Path = DEFAULT_RULES_DIR
    ) -> "DocumentRules":
        """Load documents.yaml and check it against the loaded checklists, reporting
        every problem at once (as RuleBook.load does)."""
        path = rules_dir / "documents.yaml"
        try:
            raw = yaml.safe_load(path.read_text())
        except FileNotFoundError:
            raise RulesError([f"{path.name}: file not found"]) from None
        except yaml.YAMLError as exc:
            raise RulesError([f"{path.name}: invalid YAML: {exc}"]) from None
        if isinstance(raw, dict) and isinstance(raw.get("items"), dict):
            # Accept `item: kind` as shorthand for `item: [kind]`.
            raw["items"] = {
                k: [v] if isinstance(v, str) and v != "manual" else v
                for k, v in raw["items"].items()
            }
        try:
            rules = cls.model_validate(raw)
        except ValidationError as exc:
            raise RulesError(
                [
                    f"{path.name}: {'.'.join(map(str, e['loc']))}: {e['msg']}"
                    for e in exc.errors()
                ]
            ) from None

        problems: list[str] = []
        for kind, spec in rules.kinds.items():
            for pattern in spec.patterns:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    problems.append(
                        f"{path.name}: kind {kind}: bad pattern {pattern!r}: {exc}"
                    )
        checklist_ids = {
            item.id
            for jurisdiction in (book.ontario, *book.cities.values())
            for job in jurisdiction.job_types.values()
            for item in job.checklist
        }
        for item_id in sorted(checklist_ids - rules.items.keys()):
            problems.append(f"{path.name}: checklist item {item_id} is not mapped")
        for item_id in sorted(rules.items.keys() - checklist_ids):
            problems.append(f"{path.name}: {item_id} is not a checklist item")
        for item_id, kinds in rules.items.items():
            if kinds == "manual":
                continue
            if not kinds:
                problems.append(
                    f"{path.name}: {item_id}: use `manual`, not an empty list"
                )
            for kind in kinds:
                if kind not in rules.kinds:
                    problems.append(f"{path.name}: {item_id}: unknown kind {kind}")
        if problems:
            raise RulesError(problems)
        return rules


# --------------------------------------------------------------------------------
# Reading PDFs
# --------------------------------------------------------------------------------


class PdfText(BaseModel):
    name: str
    pages: list[str] = []
    problem: str | None = None  # set when the file couldn't be read at all
    warnings: list[str] = []

    @property
    def has_text(self) -> bool:
        return sum(len(p.strip()) for p in self.pages) >= MIN_TEXT_CHARS


def clean(text: str) -> str:
    """Normalise extracted text: unify quotes and collapse whitespace, keep case."""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[‘’′`]", "'", text)
    text = re.sub(r"[“”″]", '"', text)
    return re.sub(r"\s+", " ", text).strip()


def read_pdf(name: str, data: bytes) -> PdfText:
    """Extract the text of each page. Never raises for a bad file: the problem is
    recorded so the report can say which files weren't checked and why."""
    if len(data) > MAX_PDF_BYTES:
        return PdfText(
            name=name, problem=f"larger than {MAX_PDF_BYTES // (1024 * 1024)} MB"
        )
    if not data.startswith(b"%PDF-"):
        return PdfText(name=name, problem="not a PDF file")
    warnings: list[str] = []
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            if not reader.decrypt(""):
                return PdfText(name=name, problem="password-protected")
            warnings.append(
                "has security settings; cities ask for PDFs that are not secured"
            )
        if len(reader.pages) > MAX_PAGES:
            return PdfText(name=name, problem=f"more than {MAX_PAGES} pages")
        pages = [clean(page.extract_text() or "") for page in reader.pages]
    except (PdfReadError, ValueError, KeyError, TypeError, NotImplementedError) as exc:
        return PdfText(name=name, problem=f"could not be read ({type(exc).__name__})")
    pdf = PdfText(name=name, pages=pages, warnings=warnings)
    if not pdf.has_text:
        pdf.warnings.append(
            "no text layer (scanned or image-only?): only its file name was checked"
        )
    return pdf


# --------------------------------------------------------------------------------
# Checking a package
# --------------------------------------------------------------------------------


class Evidence(BaseModel):
    file: str
    page: int | None  # None: matched the file name
    text: str


class KindResult(BaseModel):
    kind: str
    label: str
    evidence: list[Evidence]


ItemResult = Literal["found", "partly_found", "not_found", "check_manually"]


class PackageItem(BaseModel):
    id: str
    item: str
    status: ChecklistStatus  # from the checklist: required / may be required
    result: ItemResult
    found: list[KindResult] = []
    missing: list[str] = []  # labels of document kinds not found


class FileSummary(BaseModel):
    name: str
    pages: int
    problem: str | None
    warnings: list[str]


class PackageReport(BaseModel):
    verdict: Verdict
    message: str | None = None  # why there is nothing to check, if so
    items: list[PackageItem] = []
    files: list[FileSummary] = []

    @property
    def missing_required(self) -> list[PackageItem]:
        return [
            i
            for i in self.items
            if i.status is ChecklistStatus.REQUIRED
            and i.result in ("not_found", "partly_found")
        ]


def file_name_text(name: str) -> str:
    """'Site_Plan-v2.pdf' -> 'Site Plan v2', so file names match like text."""
    return re.sub(r"[_\-.\s]+", " ", Path(name).stem).strip()


def snippet(text: str, match: re.Match[str]) -> str:
    start = max(0, match.start() - SNIPPET_CONTEXT)
    end = min(len(text), match.end() + SNIPPET_CONTEXT)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text) else ""
    return f"{prefix}{text[start:end].strip()}{suffix}"


def find_kind(kind: str, docs: DocumentRules, files: list[PdfText]) -> list[Evidence]:
    patterns = docs.compiled(kind)
    evidence: list[Evidence] = []

    def search(text: str, file: str, page: int | None) -> None:
        for pattern in patterns:
            if match := pattern.search(text):
                evidence.append(
                    Evidence(file=file, page=page, text=snippet(text, match))
                )
                return

    for pdf in files:
        if pdf.problem:
            continue
        search(file_name_text(pdf.name), pdf.name, None)
        for number, text in enumerate(pdf.pages, start=1):
            search(text, pdf.name, number)
    return evidence[:MAX_EVIDENCE]


def check_item(
    entry: ChecklistEntry, docs: DocumentRules, files: list[PdfText]
) -> PackageItem:
    kinds = docs.kinds_for(entry.id)
    base = dict(id=entry.id, item=entry.item, status=entry.status)
    if not kinds:
        return PackageItem(**base, result="check_manually")
    found, missing = [], []
    for kind in kinds:
        label = docs.kinds[kind].label
        if evidence := find_kind(kind, docs, files):
            found.append(KindResult(kind=kind, label=label, evidence=evidence))
        else:
            missing.append(label)
    result: ItemResult = (
        "found" if not missing else "partly_found" if found else "not_found"
    )
    return PackageItem(**base, result=result, found=found, missing=missing)


NO_CHECKLIST = {
    Verdict.PERMIT_NOT_REQUIRED: "No permit is needed for this job, so there is no application package to check.",
    Verdict.NEEDS_MORE_INFO: "The checklist depends on details that are still missing. Answer the open questions first.",
}


def check_package(
    decision: Decision, files: list[PdfText], docs: DocumentRules
) -> PackageReport:
    summaries = [
        FileSummary(
            name=f.name, pages=len(f.pages), problem=f.problem, warnings=f.warnings
        )
        for f in files
    ]
    if decision.verdict in NO_CHECKLIST:
        return PackageReport(
            verdict=decision.verdict,
            message=NO_CHECKLIST[decision.verdict],
            files=summaries,
        )
    items = [check_item(entry, docs, files) for entry in decision.checklist]
    return PackageReport(verdict=decision.verdict, items=items, files=summaries)
