"""FastAPI app: the web page plus a small JSON API over the same pipeline as the CLI.

    GET  /                the page (static/index.html, app.js, style.css)
    GET  /api/vocabulary  cities, job types and each field's input kind, for forms
    POST /api/assess      plain-English description -> Claude extraction -> decision
    POST /api/decide      structured facts and answers -> decision (no LLM)
    POST /api/package     job + PDF files -> package report

Claude is called once, by /api/assess. Follow-up questions are answered with typed
form controls and go through /api/decide, so every answer after the first
description reaches the engine without passing through the LLM again.

Run it with `uv run permit-helper serve` (http://127.0.0.1:8000).
"""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, ValidationError

from permit_helper.engine import (
    CITY_QUESTION,
    JOB_TYPE_QUESTION,
    Decision,
    Job,
    decide,
)
from permit_helper.fields import (
    FIELD_QUESTIONS,
    JOB_FIELDS,
    SCOPE_ITEM_LABELS,
    AccessoryKind,
    City,
    DemolitionTarget,
    JobFields,
    JobType,
    ScopeItem,
)
from permit_helper.intake import (
    MAX_DESCRIPTION_CHARS,
    CredentialsError,
    Intake,
    IntakeError,
    MessagesClient,
    assess,
    to_metric,
)
from permit_helper.package import (
    MAX_PDF_BYTES,
    DocumentRules,
    PackageReport,
    check_package,
    read_pdf,
)
from permit_helper.rules import RuleBook

STATIC_DIR = Path(__file__).parent / "static"
NO_CLAUDE = (
    "The server has no working Claude credentials, so it can't read descriptions. "
    "You can still pick the city and job type yourself."
)
MAX_FILES = 30

CITY_LABELS = {
    City.TORONTO: "Toronto",
    City.MISSISSAUGA: "Mississauga",
    City.BRAMPTON: "Brampton",
}
JOB_TYPE_LABELS = {
    JobType.DECK: "Deck or porch",
    JobType.ACCESSORY_STRUCTURE: "Shed, gazebo or other accessory structure",
    JobType.BASEMENT: "Basement finish or second unit",
    JobType.INTERIOR_RENOVATION: "Interior renovation",
    JobType.DEMOLITION: "Demolition",
}
UNITS: dict[str, list[str]] = {
    "height_above_grade_m": ["m", "cm", "ft", "in"],
    "area_m2": ["m2", "ft2"],
}
COUNT_FIELDS = {"storeys", "building_storeys"}
CHOICE_FIELDS = {
    "accessory_kind": AccessoryKind,
    "demolition_target": DemolitionTarget,
}
MULTI_FIELDS = {"scope_items": ScopeItem}

FieldKind = Literal["yes_no", "length", "area", "count", "choice", "multi"]

# --------------------------------------------------------------------------------
# Request and response bodies
# --------------------------------------------------------------------------------


class Option(BaseModel):
    value: str
    label: str


class FieldInfo(BaseModel):
    kind: FieldKind
    question: str
    options: list[Option] = []
    units: list[str] = []


class Vocabulary(BaseModel):
    cities: list[Option]
    job_types: list[Option]
    job_fields: dict[str, list[str]]
    fields: dict[str, FieldInfo]
    city_question: str
    job_type_question: str


class AssessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str


class AssessResponse(BaseModel):
    intake: Intake
    decision: Decision | None


class Answer(BaseModel):
    """One answer to a follow-up question. Lengths and areas carry their unit and
    are converted on the server, exactly as the LLM intake converts them."""

    model_config = ConfigDict(extra="forbid")

    field: str
    value: Any
    unit: str | None = None


class DecideRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city: City | None = None
    job_type: JobType | None = None
    fields: dict[str, Any] = {}  # already in engine units, e.g. from /api/assess
    answers: list[Answer] = []


class DecideResponse(BaseModel):
    job: Job
    decision: Decision


class PackageResponse(BaseModel):
    job: Job
    decision: Decision
    report: PackageReport
    missing_required: list[str]


# --------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------


def label(value: str) -> str:
    if value in SCOPE_ITEM_LABELS:
        return SCOPE_ITEM_LABELS[ScopeItem(value)]
    return value.replace("_", " ").capitalize()


def field_info(name: str) -> FieldInfo:
    question = FIELD_QUESTIONS[name]
    if name in UNITS:
        kind: FieldKind = "length" if name == "height_above_grade_m" else "area"
        return FieldInfo(kind=kind, question=question, units=UNITS[name])
    if name in COUNT_FIELDS:
        return FieldInfo(kind="count", question=question)
    if name in CHOICE_FIELDS or name in MULTI_FIELDS:
        enum = CHOICE_FIELDS.get(name) or MULTI_FIELDS[name]
        return FieldInfo(
            kind="choice" if name in CHOICE_FIELDS else "multi",
            question=question,
            options=[Option(value=e.value, label=label(e.value)) for e in enum],
        )
    return FieldInfo(kind="yes_no", question=question)


def vocabulary() -> Vocabulary:
    return Vocabulary(
        cities=[Option(value=c.value, label=CITY_LABELS[c]) for c in City],
        job_types=[Option(value=j.value, label=JOB_TYPE_LABELS[j]) for j in JobType],
        job_fields={j.value: list(names) for j, names in JOB_FIELDS.items()},
        fields={name: field_info(name) for name in JobFields.model_fields},
        city_question=CITY_QUESTION,
        job_type_question=JOB_TYPE_QUESTION,
    )


def invalid(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def validation_message(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, e['loc'])) or 'value'}: {e['msg']}" for e in exc.errors()
    )


def build_job(request: DecideRequest) -> Job:
    """Merge the known facts with the user's answers into a validated Job."""
    city, job_type = request.city, request.job_type
    fields = dict(request.fields)
    for answer in request.answers:
        name = answer.field
        try:
            if name == "city":
                city = City(answer.value)
            elif name == "job_type":
                job_type = JobType(answer.value)
            elif name not in JobFields.model_fields:
                raise invalid(f"unknown field {name!r}")
            elif name in UNITS:
                if answer.unit not in UNITS[name]:
                    raise invalid(
                        f"{name}: unit must be one of {', '.join(UNITS[name])}"
                    )
                fields[name] = to_metric(float(answer.value), answer.unit)
            elif answer.unit is not None:
                raise invalid(f"{name}: takes no unit")
            else:
                fields[name] = answer.value
        except (TypeError, ValueError) as exc:
            raise invalid(f"{name}: {answer.value!r} is not a valid answer") from exc
    try:
        return Job(city=city, job_type=job_type, fields=JobFields(**fields))
    except ValidationError as exc:
        raise invalid(validation_message(exc)) from None


# --------------------------------------------------------------------------------
# The app
# --------------------------------------------------------------------------------

PAGE_HEADERS = {
    # The page loads only its own files and never inline script, so a value that
    # slipped through as markup (a PDF's text, a quote) still couldn't run.
    "Content-Security-Policy": (
        "default-src 'self'; object-src 'none'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    # Revalidate on every load (cheap with ETags), so an updated app.js is never
    # paired with a stale cached copy.
    "Cache-Control": "no-cache",
}


def create_app(
    book: RuleBook | None = None,
    docs: DocumentRules | None = None,
    client_factory: Callable[[], MessagesClient] | None = None,
) -> FastAPI:
    """Build the app. Tests pass their own rules and a fake Claude client."""
    book = book or RuleBook.load()
    docs = docs or DocumentRules.load(book)
    clients: list[MessagesClient] = []

    def claude() -> MessagesClient:
        # Created on first use, so the rest of the app works without credentials.
        if not clients:
            if client_factory is None:
                import anthropic

                clients.append(anthropic.Anthropic())
            else:
                clients.append(client_factory())
        return clients[0]

    app = FastAPI(
        title="permit-helper",
        description="Building-permit answers for GTA residential jobs, from official sources.",
    )

    @app.middleware("http")
    async def page_headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/static/"):
            response.headers.update(PAGE_HEADERS)
        else:
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/api/vocabulary")
    def get_vocabulary() -> Vocabulary:
        return vocabulary()

    @app.post("/api/assess")
    def post_assess(request: AssessRequest) -> AssessResponse:
        if len(request.description) > MAX_DESCRIPTION_CHARS:
            raise invalid(
                f"The description is longer than {MAX_DESCRIPTION_CHARS} characters."
            )
        import anthropic

        try:
            result = assess(request.description, claude(), book)
        except CredentialsError:
            raise HTTPException(503, NO_CLAUDE) from None
        except IntakeError as exc:
            raise invalid(str(exc)) from None
        except anthropic.AuthenticationError:
            raise HTTPException(503, NO_CLAUDE) from None
        except anthropic.RateLimitError:
            raise HTTPException(
                429, "Rate limited by the Claude API. Try again shortly."
            ) from None
        except (anthropic.APIStatusError, anthropic.APIConnectionError):
            raise HTTPException(502, "The Claude API could not be reached.") from None
        except anthropic.AnthropicError:
            raise HTTPException(503, NO_CLAUDE) from None
        return AssessResponse(intake=result.intake, decision=result.decision)

    @app.post("/api/decide")
    def post_decide(request: DecideRequest) -> DecideResponse:
        job = build_job(request)
        return DecideResponse(job=job, decision=decide(book, job))

    @app.post("/api/package")
    def post_package(
        job: Annotated[str, Form(description="A DecideRequest, as JSON")],
        files: Annotated[list[UploadFile], File(description="The package's PDFs")],
    ) -> PackageResponse:
        try:
            request = DecideRequest.model_validate_json(job)
        except ValidationError as exc:
            raise invalid(validation_message(exc)) from None
        if len(files) > MAX_FILES:
            raise HTTPException(413, f"Upload at most {MAX_FILES} files.")
        built = build_job(request)
        pdfs = [
            # Read one byte past the limit so read_pdf can report "too large".
            read_pdf(
                Path(f.filename or "upload.pdf").name, f.file.read(MAX_PDF_BYTES + 1)
            )
            for f in files
        ]
        decision = decide(book, built)
        report = check_package(decision, pdfs, docs)
        return PackageResponse(
            job=built,
            decision=decision,
            report=report,
            missing_required=[item.id for item in report.missing_required],
        )

    return app
