"""The FastAPI app, through FastAPI's TestClient: no server, no network, no API key.

Claude is replaced by the same FakeClient the intake tests use, and PDFs are built
with the package tests' make_pdf.
"""

import json
import re

import anthropic
import pytest
from fastapi.testclient import TestClient
from test_intake import FakeClient, ex, m
from test_package import encrypted, make_pdf

from permit_helper.fields import JobFields
from permit_helper.package import DocumentRules
from permit_helper.web import PAGE_HEADERS, create_app


@pytest.fixture(scope="session")
def docs(book):
    return DocumentRules.load(book)


def make_client(book, docs, fake=None) -> TestClient:
    factory = (lambda: fake) if fake is not None else None
    return TestClient(create_app(book, docs, client_factory=factory))


@pytest.fixture
def api(book, docs):
    return make_client(book, docs)


DECK_24_IN = ex(
    city="mississauga",
    city_evidence="Mississauga",
    job_type="deck",
    job_type_evidence="Building a deck",
    measurements=[m("deck_height", 24, "in", "24 inches off the ground")],
)
DECK_24_IN_TEXT = "Building a deck in Mississauga about 24 inches off the ground"

# ------------------------------------------------------------------ page


def test_page_and_static_files_are_served_with_strict_headers(api):
    page = api.get("/")
    assert page.status_code == 200 and "<title>permit-helper</title>" in page.text
    for name, value in PAGE_HEADERS.items():
        assert page.headers[name] == value
    for asset in ("/static/app.js", "/static/style.css"):
        response = api.get(asset)
        assert response.status_code == 200
        assert (
            response.headers["Content-Security-Policy"]
            == PAGE_HEADERS["Content-Security-Policy"]
        )


def test_page_never_uses_inline_script_or_innerhtml(api):
    assert "<script>" not in api.get("/").text  # only the external, CSP-allowed file
    script = api.get("/static/app.js").text
    # Writing HTML strings is how markup sneaks in; the page only builds nodes.
    html_writers = r"\.(inner|outer)HTML\s*=|insertAdjacentHTML|document\.write"
    assert re.search(html_writers, script) is None
    # node.append(array) inserts the text "[object …]"; DOM appends go through add().
    direct = [
        line.strip()
        for line in script.splitlines()
        if ".append(" in line and not line.strip().startswith(("node.append(", "form.append(", "for (const file"))
        and not line.strip().startswith("//")
    ]
    assert direct == []


def test_vocabulary_describes_every_field(api):
    vocab = api.get("/api/vocabulary").json()
    assert set(vocab["fields"]) == set(JobFields.model_fields)
    assert vocab["fields"]["height_above_grade_m"] == {
        "kind": "length",
        "question": vocab["fields"]["height_above_grade_m"]["question"],
        "options": [],
        "units": ["m", "cm", "ft", "in"],
    }
    assert vocab["fields"]["covered"]["kind"] == "yes_no"
    assert vocab["fields"]["scope_items"]["kind"] == "multi"
    assert [c["value"] for c in vocab["cities"]] == [
        "toronto",
        "mississauga",
        "brampton",
    ]


# ------------------------------------------------------------------ /api/assess


def test_assess_runs_intake_then_engine(book, docs):
    fake = FakeClient(DECK_24_IN)
    response = make_client(book, docs, fake).post(
        "/api/assess", json={"description": DECK_24_IN_TEXT}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["intake"]["job"]["fields"]["height_above_grade_m"] == 0.6096
    assert body["decision"]["rule_id"] == "mis-deck-height-gap"
    assert len(fake.calls) == 1


def test_assess_out_of_scope_has_no_decision(book, docs):
    fake = FakeClient(ex(city="other_city", city_evidence="Vaughan"))
    body = (
        make_client(book, docs, fake)
        .post("/api/assess", json={"description": "A deck in Vaughan"})
        .json()
    )
    assert body["decision"] is None
    assert "Toronto, Mississauga and Brampton" in body["intake"]["cannot_assess"]


@pytest.mark.parametrize(
    ("description", "fake", "status"),
    [
        ("   ", FakeClient(ex()), 422),
        ("x" * 4001, FakeClient(ex()), 422),
        ("A deck", FakeClient(None, stop_reason="refusal"), 422),
    ],
)
def test_assess_errors(book, docs, description, fake, status):
    response = make_client(book, docs, fake).post(
        "/api/assess", json={"description": description}
    )
    assert response.status_code == status
    assert response.json()["detail"]


def test_assess_without_credentials_points_to_manual_entry(book, docs):
    def no_credentials():
        raise anthropic.AnthropicError("Could not resolve authentication method")

    api = TestClient(create_app(book, docs, client_factory=no_credentials))
    response = api.post("/api/assess", json={"description": "A deck"})
    assert response.status_code == 503
    assert "pick the city and job type yourself" in response.json()["detail"]
    # The rest of the app still works.
    assert (
        api.post(
            "/api/decide", json={"city": "toronto", "job_type": "deck"}
        ).status_code
        == 200
    )


def test_assess_rejects_unknown_keys(api):
    response = api.post("/api/assess", json={"description": "A deck", "model": "x"})
    assert response.status_code == 422


# ------------------------------------------------------------------ /api/decide


def test_decide_with_nothing_asks_city_and_job_type(api):
    body = api.post("/api/decide", json={}).json()
    assert body["decision"]["verdict"] == "needs_more_info"
    assert [q["field"] for q in body["decision"]["questions"]] == ["city", "job_type"]


def test_answers_with_units_are_converted_on_the_server(api):
    body = api.post(
        "/api/decide",
        json={
            "answers": [
                {"field": "city", "value": "mississauga"},
                {"field": "job_type", "value": "deck"},
                {"field": "height_above_grade_m", "value": 24, "unit": "in"},
            ]
        },
    ).json()
    assert body["job"]["fields"]["height_above_grade_m"] == 0.6096
    assert body["decision"]["rule_id"] == "mis-deck-height-gap"


def test_answers_build_on_known_fields(api):
    known = {
        "city": "toronto",
        "job_type": "deck",
        "fields": {"height_above_grade_m": 0.4},
    }
    answers = [
        {"field": "attached_to_building", "value": False},
        {"field": "covered", "value": False},
        {"field": "part_of_required_exit", "value": False},
        {"field": "encloses_existing", "value": False},
    ]
    body = api.post("/api/decide", json=known | {"answers": answers}).json()
    assert (body["decision"]["verdict"], body["decision"]["rule_id"]) == (
        "permit_not_required",
        "tor-deck-low-exempt",
    )
    assert body["job"]["fields"]["height_above_grade_m"] == 0.4


def test_area_in_square_feet(api):
    body = api.post(
        "/api/decide",
        json={
            "city": "toronto",
            "job_type": "accessory_structure",
            "answers": [{"field": "area_m2", "value": 100, "unit": "ft2"}],
        },
    ).json()
    assert body["job"]["fields"]["area_m2"] == 9.290304


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ({"field": "colour", "value": "red"}, "unknown field"),
        (
            {"field": "height_above_grade_m", "value": 2, "unit": "furlongs"},
            "unit must be one of",
        ),
        ({"field": "height_above_grade_m", "value": 2}, "unit must be one of"),
        (
            {"field": "height_above_grade_m", "value": "tall", "unit": "m"},
            "is not a valid answer",
        ),
        *(
            (
                {"field": "height_above_grade_m", "value": value, "unit": "m"},
                "is not a valid answer",
            )
            for value in ("inf", "nan", "1e40", -1)
        ),
        ({"field": "covered", "value": True, "unit": "m"}, "takes no unit"),
        ({"field": "city", "value": "vaughan"}, "is not a valid answer"),
        ({"field": "storeys", "value": 0}, "storeys"),
        ({"field": "scope_items", "value": ["juggling"]}, "scope_items"),
    ],
)
def test_bad_answers_are_rejected(api, answer, message):
    response = api.post(
        "/api/decide",
        json={"city": "toronto", "job_type": "deck", "answers": [answer]},
    )
    assert response.status_code == 422
    assert message in response.json()["detail"]


def test_infinite_known_fields_are_rejected(api):
    response = api.post(
        "/api/decide",
        json={
            "city": "toronto",
            "job_type": "deck",
            "fields": {"height_above_grade_m": "inf"},
        },
    )
    assert response.status_code == 422


def test_work_types_are_described_in_plain_words(api):
    options = api.get("/api/vocabulary").json()["fields"]["scope_items"]["options"]
    labels = {o["value"]: o["label"] for o in options}
    assert labels["other_work"].startswith("Anything else")
    assert "load-bearing" in labels["structural_change"]


def test_checklist_items_carry_their_sources(api):
    body = api.post("/api/decide", json=TORONTO_DECK).json()
    for entry in body["decision"]["checklist"]:
        assert entry["citations"][0]["url"].startswith("https://www.toronto.ca/")


# ------------------------------------------------------------------ /api/package

TORONTO_DECK = {
    "city": "toronto",
    "job_type": "deck",
    "fields": {"height_above_grade_m": 1.2},
}


def upload(api, job, files):
    return api.post(
        "/api/package",
        data={"job": json.dumps(job)},
        files=[("files", (name, data, "application/pdf")) for name, data in files],
    )


def test_package_upload_reports_found_and_missing(api):
    response = upload(
        api,
        TORONTO_DECK,
        [
            (
                "forms.pdf",
                make_pdf(
                    "Application for a Permit to Construct or Demolish", "Schedule 1"
                ),
            ),
            ("drawings.pdf", make_pdf("SITE PLAN", "FOOTING DETAIL")),
            ("locked.pdf", encrypted(make_pdf("GUARD DETAIL"), "pw")),
        ],
    )
    assert response.status_code == 200
    body = response.json()
    results = {i["id"]: i["result"] for i in body["report"]["items"]}
    assert results["tor-deck-site-plan"] == "found"
    assert results["tor-deck-guards"] == "not_found"
    assert set(body["missing_required"]) == {"tor-deck-framing", "tor-deck-guards"}
    assert body["report"]["files"][2]["problem"] == "password-protected"


def test_package_file_names_are_reduced_to_the_base_name(api):
    body = upload(
        api, TORONTO_DECK, [("../../etc/site-plan.pdf", make_pdf("x"))]
    ).json()
    assert body["report"]["files"][0]["name"] == "site-plan.pdf"


def test_package_needs_a_settled_decision(api):
    body = upload(
        api, {"city": "toronto", "job_type": "deck"}, [("a.pdf", make_pdf("SITE PLAN"))]
    ).json()
    assert body["decision"]["verdict"] == "needs_more_info"
    assert body["report"]["items"] == [] and body["report"]["message"]


def test_package_rejects_bad_job_json(api):
    response = upload(api, {"city": "atlantis"}, [("a.pdf", make_pdf("x"))])
    assert response.status_code == 422


def test_package_limits_file_count(api):
    files = [(f"{i}.pdf", make_pdf("x")) for i in range(31)]
    assert upload(api, TORONTO_DECK, files).status_code == 413


def test_assess_with_no_credentials_at_all_is_a_503_not_a_crash(book, docs, monkeypatch, tmp_path):
    from test_intake import no_credentials_env

    no_credentials_env(monkeypatch, tmp_path)
    real = anthropic.Anthropic
    api = make_client(book, docs, real(base_url="http://127.0.0.1:9", max_retries=0))
    response = api.post("/api/assess", json={"description": "A deck in Toronto"})
    assert response.status_code == 503
    assert "pick the city and job type yourself" in response.json()["detail"]
