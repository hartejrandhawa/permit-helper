"""Package checker: reading PDFs, recognising documents, and the report.

The PDFs are built in the tests (`make_pdf`) as real, minimal PDF files with a text
layer, so pypdf reads them exactly as it would a drawing exported from CAD.
"""

import io
import random
from pathlib import Path

import pytest
import yaml
from pypdf import PdfReader, PdfWriter
from pypdf.errors import DependencyError

from permit_helper import cli
from permit_helper.engine import ChecklistStatus, Job, Verdict, decide
from permit_helper.package import (
    MAX_PDF_BYTES,
    DocumentRules,
    PdfText,
    check_package,
    clean,
    file_name_text,
    find_kind,
    read_pdf,
)
from permit_helper.rules import RulesError


def make_pdf(*pages: str) -> bytes:
    """A minimal valid PDF, one page per argument, each line drawn as text."""

    def esc(line: str) -> str:
        return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    n = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {n} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, text in enumerate(pages):
        lines = " ".join(f"({esc(line)}) Tj T*" for line in text.split("\n"))
        stream = f"BT /F1 12 Tf 14 TL 72 720 Td {lines} ET"
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return out


def encrypted(data: bytes, user_password: str) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    writer.encrypt(user_password=user_password, owner_password="owner-secret")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.fixture(scope="session")
def docs(book):
    return DocumentRules.load(book)


# ---------------------------------------------------------------- reading PDFs


def test_reads_text_page_by_page():
    pdf = read_pdf("plans.pdf", make_pdf("SITE PLAN\nScale 1:200", "FLOOR PLAN"))
    assert pdf.problem is None and pdf.warnings == []
    assert pdf.pages == ["SITE PLAN Scale 1:200", "FLOOR PLAN"]


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (b"PK\x03\x04 a zip file", "not a PDF file"),
        (b"%PDF-1.4\nthis is not really a pdf", "could not be read"),
        (b"%PDF-" + b"0" * MAX_PDF_BYTES, "larger than 25 MB"),
    ],
)
def test_unreadable_files_are_reported_not_raised(data, problem):
    pdf = read_pdf("x.pdf", data)
    assert pdf.problem is not None and pdf.problem.startswith(problem)
    assert pdf.pages == []


def test_aes_encrypted_pdf_is_reported_not_raised(monkeypatch):
    """pypdf can't open AES files without the optional `cryptography` package, and says
    so with an exception that used to crash the whole report."""

    def needs_cryptography(*args, **kwargs):
        raise DependencyError("cryptography>=3.1 is required for AES algorithm")

    monkeypatch.setattr("permit_helper.package.PdfReader", needs_cryptography)
    assert read_pdf("plans.pdf", make_pdf("SITE PLAN")).problem.startswith("encrypted")


def test_damaged_pdfs_never_raise():
    """Random damage (fixed seed) surfaced errors of several unrelated types."""
    rng, good = random.Random(7), make_pdf("SITE PLAN", "NORTH ELEVATION")
    for _ in range(300):
        data = bytearray(good)
        for _ in range(rng.randint(1, 12)):
            data[rng.randrange(8, len(data))] = rng.randrange(256)
        read_pdf("damaged.pdf", bytes(data))


def test_password_protected_pdf_is_not_checked():
    pdf = read_pdf("forms.pdf", encrypted(make_pdf("Schedule 1"), "open-sesame"))
    assert pdf.problem == "password-protected"


def test_secured_but_openable_pdf_is_read_with_a_warning():
    pdf = read_pdf(
        "forms.pdf", encrypted(make_pdf("Schedule 1: Designer Information"), "")
    )
    assert pdf.problem is None
    assert pdf.pages == ["Schedule 1: Designer Information"]
    assert "not secured" in pdf.warnings[0]


def test_scanned_pdf_gets_a_warning():
    pdf = read_pdf("scan.pdf", blank_pdf())
    assert pdf.problem is None and not pdf.has_text
    assert "no text layer" in pdf.warnings[0]


def test_file_names_read_like_text():
    assert file_name_text("Site_Plan-v2.final.pdf") == "Site Plan v2 final"


# --------------------------------------------------------- documents.yaml rules


def test_real_document_rules_cover_every_checklist_item(book, docs):
    ids = {
        item.id
        for jurisdiction in (book.ontario, *book.cities.values())
        for job in jurisdiction.job_types.values()
        for item in job.checklist
    }
    assert set(docs.items) == ids


def test_every_kind_recognises_its_own_label(docs):
    """A cheap guard against regex typos: each kind's label must match its patterns."""
    for kind, spec in docs.kinds.items():
        assert any(p.search(spec.label) for p in docs.compiled(kind, True)), kind


@pytest.mark.parametrize(
    ("kind", "text", "matches"),
    [
        ("schedule_1", "Schedule 1 - Designer Information", True),
        ("schedule_1", "see schedule 10 of the by-law", False),
        ("sections", "SECTION A-A", True),
        ("sections", "per OBC section 9.8.2", False),
        ("survey", "Plan of Survey of Lot 12", True),
        ("survey", "the surveyor confirmed", False),
        ("elevations", "NORTH ELEVATION", True),
        ("basement_finish_declaration", "Schedule “A” – Basement Finish", True),
        ("elevations", "existing grade elevation 101.20", False),
        ("survey", "boundary taken from plan of survey by J. Doe OLS", False),
        ("driveway", "DRIVEWAY 3.0 m wide, asphalt", True),
        ("existing_floor_plan", "EXISTING BASEMENT FLOOR PLAN", True),
        ("existing_floor_plan", "PROPOSED BASEMENT FLOOR PLAN", False),
        ("proposed_floor_plan", "PROPOSED BASEMENT FLOOR PLAN", True),
    ],
)
def test_patterns(docs, kind, text, matches):
    assert any(p.search(clean(text)) for p in docs.compiled(kind)) is matches


# Wording copied from the cities' real forms (read 2026-12-22). Forms mention each
# other, and each of these once marked a document as present that wasn't in the package.
REAL_FORMS = {
    "Toronto application form": (
        "Page 1 of 2 Application for a Permit to Construct or Demolish This form is "
        "authorized under subsection 8(1.1) of the Building Code Act. G. Required "
        "Schedules i) Attach Schedule 1 for each individual who reviews and takes "
        "responsibility for design activities. H. Completeness and compliance with "
        "applicable law i) This application meets all the requirements",
        {"application_form"},
    ),
    "Toronto Schedule 1": (
        "Application Schedule 1: Designer Information A. Project Information House "
        "HVAC - House Building Structural. City of Toronto Act, S.O. 2006, Chapter "
        "11, Schedule A, s. 136 (b)",
        {"schedule_1"},
    ),
    "Mississauga Schedule 1": (
        "Application for a Permit to Construct or Demolish – Effective February 16, "
        "2026 Schedule 1: Designer Information Use one form for each individual",
        {"schedule_1"},
    ),
    "Toronto engineering form": (
        "Assumption of Responsibility for Engineering Content documents submitted "
        "with a building permit application for the design of a new house. If yes, "
        "then the Schedule 1 – Designer Information form does not need to be filled in",
        {"engineering_responsibility"},
    ),
    "Toronto tree form": (
        "When to Submit this Tree Declaration Form It must be submitted to Toronto "
        "Building with every building permit application to construct or demolish",
        {"tree_declaration"},
    ),
    "Mississauga site statistics": (
        "LOT AREA: LOT FRONTAGE: AVERAGE GRADE (SHOW CALC ON SITE PLAN): TOTAL "
        "PROPOSED LOT COVERAGE: HARD SURFACE AREAS (driveway, walkway, porch, etc)-",
        {"site_statistics"},
    ),
    "Mississauga applicable law form": (
        "Applicable Law Form 2993 Site Plan Approval Planning Act s.41 Completed "
        "Demolition Control Permit Declaration Contact: Supervisor, Demolition "
        "Control Permit Contact: Planner",
        {"applicable_law"},
    ),
    "Brampton applicable law checklist": (
        "DOCUMENTS ESTABLISHING COMPLIANCE WITH APPLICABLE LAW (Site Plan Control) "
        "Planning Act s.41 Site plan approved drawings (Financial Contribution)",
        {"applicable_law"},
    ),
    "Brampton deck package, page 1": (
        "Building Permit Requirements Deck • Schedule 1: Designer Information • "
        "Applicable Law Checklist • Site Plan and Legal Property Survey Foundation "
        "Framing guard (rail), stair",
        set(),
    ),
    "a drawing index": (
        "DRAWING LIST A1 SITE PLAN A2 FLOOR PLAN A3 ELEVATIONS A4 CROSS SECTIONS",
        set(),
    ),
}


@pytest.mark.parametrize("name", REAL_FORMS)
def test_real_forms_are_only_recognised_as_themselves(docs, name):
    text, expected = REAL_FORMS[name]
    pdf = PdfText(name="upload.pdf", pages=[clean(text)])
    assert {kind for kind in docs.kinds if find_kind(kind, docs, [pdf])} == expected


def test_file_names_are_matched_more_loosely_than_text(docs):
    named = PdfText(name="Smith_schedule-1_signed.pdf", pages=["scan"])
    assert find_kind("schedule_1", docs, [named])
    mention = PdfText(name="upload.pdf", pages=["Attach Schedule 1 for each designer"])
    assert not find_kind("schedule_1", docs, [mention])


def write_documents(tmp_path: Path, items: dict, kinds: dict | None = None) -> Path:
    kinds = kinds or {"site_plan": {"label": "Site plan", "patterns": ["site plan"]}}
    (tmp_path / "documents.yaml").write_text(
        yaml.safe_dump({"kinds": kinds, "items": items})
    )
    return tmp_path


def all_ids(book) -> dict:
    return {
        item.id: "site_plan"
        for jurisdiction in (book.ontario, *book.cities.values())
        for job in jurisdiction.job_types.values()
        for item in job.checklist
    }


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (
            lambda items: items.pop("tor-deck-tree"),
            "checklist item tor-deck-tree is not mapped",
        ),
        (
            lambda items: items.update({"tor-deck-nope": "site_plan"}),
            "tor-deck-nope is not a checklist item",
        ),
        (
            lambda items: items.update({"tor-deck-tree": "trees"}),
            "tor-deck-tree: unknown kind trees",
        ),
        (
            lambda items: items.update({"tor-deck-tree": []}),
            "use `manual`, not an empty list",
        ),
        (
            lambda items: items.update({"tor-deck-tree": {"any_of": ["site_plan", "x"]}}),
            "tor-deck-tree: unknown kind x",
        ),
    ],
)
def test_loader_rejects_bad_mappings(book, tmp_path, change, problem):
    items = all_ids(book)
    change(items)
    with pytest.raises(RulesError) as exc:
        DocumentRules.load(book, write_documents(tmp_path, items))
    assert any(problem in p for p in exc.value.problems)


def test_loader_rejects_bad_regex(book, tmp_path):
    kinds = {"site_plan": {"label": "Site plan", "patterns": ["site (plan"]}}
    with pytest.raises(RulesError) as exc:
        DocumentRules.load(book, write_documents(tmp_path, all_ids(book), kinds))
    assert "bad pattern" in exc.value.problems[0]


# ------------------------------------------------------------ checking packages


def toronto_deck(book):
    return decide(
        book,
        Job(city="toronto", job_type="deck", fields={"height_above_grade_m": 1.2}),
    )


FULL_DECK_PACKAGE = [
    (
        "application.pdf",
        make_pdf(
            "Application for a Permit to Construct or Demolish",
            "Schedule 1: Designer Information",
        ),
    ),
    (
        "drawings.pdf",
        make_pdf(
            "SITE PLAN\nLot 12, setbacks shown",
            "FOOTING DETAIL\nJOIST AND BEAM LAYOUT",
            "STAIR DETAIL\nGUARD DETAIL 1070 mm",
        ),
    ),
    ("tree-declaration.pdf", blank_pdf()),  # scanned: only its name is checked
    ("Assumption of Responsibility.pdf", make_pdf("Engineering content: none")),
]


def run(docs, decision, package):
    files = [read_pdf(name, data) for name, data in package]
    return check_package(decision, files, docs)


def test_complete_package_finds_every_item(book, docs):
    report = run(docs, toronto_deck(book), FULL_DECK_PACKAGE)
    results = {i.id: i.result for i in report.items}
    assert set(results.values()) == {"found"}
    assert report.missing_required == []


def test_evidence_points_to_file_and_page(book, docs):
    report = run(docs, toronto_deck(book), FULL_DECK_PACKAGE)
    items = {i.id: i for i in report.items}
    (guards,) = items["tor-deck-guards"].found
    assert (guards.evidence[0].file, guards.evidence[0].page) == ("drawings.pdf", 3)
    assert "GUARD DETAIL" in guards.evidence[0].text
    (tree,) = items["tor-deck-tree"].found
    assert (tree.evidence[0].file, tree.evidence[0].page) == (
        "tree-declaration.pdf",
        None,
    )


def test_missing_items_are_reported(book, docs):
    package = [FULL_DECK_PACKAGE[0], ("drawings.pdf", make_pdf("SITE PLAN"))]
    report = run(docs, toronto_deck(book), package)
    missing = {i.id for i in report.missing_required}
    assert missing == {"tor-deck-footings", "tor-deck-framing", "tor-deck-guards"}
    # Stairs are only needed "where the deck has stairs": not found, but not counted.
    stairs = next(i for i in report.items if i.id == "tor-deck-stairs")
    assert (stairs.status, stairs.result) == (
        ChecklistStatus.MAY_BE_REQUIRED,
        "not_found",
    )


def test_item_needing_two_documents_can_be_partly_found(book, docs):
    decision = decide(
        book,
        Job(city="brampton", job_type="deck", fields={"height_above_grade_m": 1.0}),
    )
    report = run(docs, decision, [("site.pdf", make_pdf("SITE PLAN"))])
    item = next(i for i in report.items if i.id == "bra-deck-survey-site-plan")
    assert item.result == "partly_found"
    assert item.missing == ["Property survey"]
    assert item in report.missing_required


@pytest.mark.parametrize(
    ("text", "result", "missing"),
    [
        ("SITE PLAN", "found", []),
        ("SURVEYOR'S REAL PROPERTY REPORT", "found", []),  # "Survey or site plan"
        ("GUARD DETAIL", "not_found", ["Site plan or Property survey"]),
    ],
)
def test_either_document_satisfies_an_any_of_item(book, docs, text, result, missing):
    report = run(docs, toronto_deck(book), [("upload.pdf", make_pdf(text))])
    item = next(i for i in report.items if i.id == "tor-deck-site-plan")
    assert (item.result, item.missing) == (result, missing)


def test_list_pages_are_skipped_and_say_so(book, docs):
    package = [("set.pdf", make_pdf("DRAWING LIST\nA1 SITE PLAN\nA2 FRAMING", "x"))]
    report = run(docs, toronto_deck(book), package)
    assert not any(i.result == "found" for i in report.items)
    assert "page 1 only lists documents" in report.files[0].warnings[-1]


def test_manual_items_are_flagged_not_failed(book, docs):
    decision = decide(
        book,
        Job(
            city="toronto",
            job_type="demolition",
            fields={
                "demolition_target": "whole_house",
                "replacement_building_planned": False,
            },
        ),
    )
    report = run(docs, decision, [])
    item = next(i for i in report.items if i.id == "tor-demo-no-published-list")
    assert item.result == "check_manually"
    assert item not in report.missing_required


def test_may_be_required_items_are_never_counted_as_missing(book, docs):
    decision = decide(
        book,
        Job(
            city="toronto",
            job_type="demolition",
            fields={
                "demolition_target": "whole_house",
                "replacement_building_planned": True,
                "building_storeys": 2,
            },
        ),
    )
    report = run(docs, decision, [])
    item = next(i for i in report.items if i.id == "ont-demo-structural-description")
    assert (item.status, item.result) == (ChecklistStatus.MAY_BE_REQUIRED, "not_found")
    assert item not in report.missing_required


def test_unreadable_files_are_skipped_and_listed(book, docs):
    package = [
        ("site plan.pdf", encrypted(make_pdf("SITE PLAN"), "pw")),
        ("notes.docx", b"PK\x03\x04"),
    ]
    report = run(docs, toronto_deck(book), package)
    assert [f.problem for f in report.files] == ["password-protected", "not a PDF file"]
    site = next(i for i in report.items if i.id == "tor-deck-site-plan")
    assert site.result == "not_found"  # the encrypted file's name isn't trusted either


@pytest.mark.parametrize(
    ("fields", "verdict"),
    [
        (
            {
                "height_above_grade_m": 0.3,
                "attached_to_building": False,
                "covered": False,
                "part_of_required_exit": False,
                "encloses_existing": False,
            },
            Verdict.PERMIT_NOT_REQUIRED,
        ),
        ({}, Verdict.NEEDS_MORE_INFO),
    ],
)
def test_no_checklist_means_nothing_to_check(book, docs, fields, verdict):
    decision = decide(book, Job(city="toronto", job_type="deck", fields=fields))
    report = run(docs, decision, FULL_DECK_PACKAGE)
    assert report.verdict is verdict and report.items == [] and report.message


def test_evidence_is_capped(book, docs):
    pages = ["SITE PLAN"] * 6
    files = [read_pdf("site-plan.pdf", make_pdf(*pages))]
    report = check_package(toronto_deck(book), files, docs)
    site = next(i for i in report.items if i.id == "tor-deck-site-plan")
    assert len(site.found[0].evidence) == 3


def test_pdf_text_model_defaults():
    assert not PdfText(name="x.pdf").has_text


# ------------------------------------------------------------------------- CLI


def test_cli_package(tmp_path, capsys):
    paths = []
    for name, data in FULL_DECK_PACKAGE[:2]:
        path = tmp_path / name
        path.write_bytes(data)
        paths += ["--pdf", str(path)]
    code = cli.main(["package", "toronto", "deck", "height_above_grade_m=1.2", *paths])
    out = capsys.readouterr().out
    assert code == 0
    assert "[found] Guard construction details (required)" in out
    assert 'drawings.pdf, page 3: "STAIR DETAIL GUARD DETAIL 1070 mm"' in out
    assert "[NOT FOUND] Tree Declaration Form (may be required)" in out
    assert "Every required item that can be checked from the PDFs was found." in out


def test_cli_package_needs_more_info_shows_questions(tmp_path, capsys):
    path = tmp_path / "a.pdf"
    path.write_bytes(make_pdf("SITE PLAN"))
    assert cli.main(["package", "toronto", "deck", "--pdf", str(path)]) == 0
    out = capsys.readouterr().out
    assert "NEED MORE INFORMATION" in out and "Answer the open questions first" in out


def test_cli_package_missing_file(tmp_path, capsys):
    code = cli.main(["package", "toronto", "deck", "--pdf", str(tmp_path / "nope.pdf")])
    assert code == 2
    assert "Couldn't open" in capsys.readouterr().err
