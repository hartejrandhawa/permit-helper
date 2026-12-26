"""LLM intake, tested with a fake Anthropic client: no network, no API key, no cost.

The fake returns a hand-written `Extraction`, which is exactly what the real SDK's
`parse()` would hand back. That lets the tests pin the part we own and can get wrong:
the request we send, the evidence check, unit conversion, conflict handling, and the
hand-off to the engine.
"""

import json
import typing
from types import SimpleNamespace

import anthropic
import pytest

from permit_helper import cli
from permit_helper.engine import Verdict, decide
from permit_helper.fields import (
    JobFields,
    AccessoryKind,
    City,
    DemolitionTarget,
    JobType,
    ScopeItem,
)
from permit_helper.intake import (
    DEFAULT_MODEL,
    FALLBACK_BETA,
    MAX_DESCRIPTION_CHARS,
    SYSTEM_PROMPT,
    CredentialsError,
    Extraction,
    IntakeError,
    Measurement,
    MeasureField,
    ScopeFact,
    YesNoFact,
    YesNoField,
    assess,
    normalize,
    numbers_in,
    units_in,
)


class FakeClient:
    """Stands in for anthropic.Anthropic: records each request, returns a canned reply."""

    def __init__(self, extraction=None, stop_reason="end_turn", model=DEFAULT_MODEL):
        self.calls: list[dict] = []
        self.reply = SimpleNamespace(
            stop_reason=stop_reason, parsed_output=extraction, model=model
        )
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))

    def _parse(self, **kwargs):
        self.calls.append(kwargs)
        return self.reply


def ex(**overrides) -> Extraction:
    """An extraction where nothing is stated, with the given overrides."""
    base = dict(
        city="not_stated",
        city_evidence="",
        job_type="not_stated",
        job_type_evidence="",
        building_use="not_stated",
        building_use_evidence="",
        accessory_kind="not_stated",
        accessory_kind_evidence="",
        demolition_target="not_stated",
        demolition_target_evidence="",
        yes_no_facts=[],
        measurements=[],
        scope_items=[],
        other_jobs=[],
    )
    return Extraction(**(base | overrides))


def yn(field, value, evidence):
    return YesNoFact(field=field, value=value, evidence=evidence)


def m(field, value, unit, evidence, extra_inches=0):
    return Measurement(
        field=field,
        value=value,
        unit=unit,
        evidence=evidence,
        extra_inches=extra_inches,
    )


@pytest.fixture(autouse=True)
def default_model(monkeypatch):
    monkeypatch.delenv("PERMIT_HELPER_MODEL", raising=False)


def run(book, description, extraction, **client_kwargs):
    client = FakeClient(extraction, **client_kwargs)
    return assess(description, client, book), client


# --------------------------------------------------------------------- the request


def test_request_sends_schema_prompt_and_wrapped_description(book):
    _, client = run(book, "A deck in Toronto", ex())
    (call,) = client.calls
    assert call["model"] == DEFAULT_MODEL
    assert call["output_format"] is Extraction
    assert call["system"] == SYSTEM_PROMPT
    assert call["messages"] == [
        {
            "role": "user",
            "content": "<job_description>\nA deck in Toronto\n</job_description>",
        }
    ]
    assert call["output_config"] == {"effort": "medium"}
    assert (call["betas"], call["fallbacks"]) == ([FALLBACK_BETA], "default")


def test_schema_fits_structured_output_limits():
    # The API caps union-typed (anyOf / nullable) and optional parameters, and needs
    # additionalProperties: false on every object. Check the schema as actually sent.
    schema = anthropic.transform_schema(Extraction)
    text = json.dumps(schema)
    assert "anyOf" not in text and '"type": [' not in text

    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                yield node
            for value in node.values():
                yield from objects(value)
        elif isinstance(node, list):
            for value in node:
                yield from objects(value)

    for obj in objects(schema):
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])


def test_extraction_vocabulary_matches_engine_fields():
    """Every engine field must be reachable from the extraction schema, and every
    choice the schema offers must be a real engine value (or a sentinel)."""
    hints = typing.get_type_hints(Extraction)
    sentinels = {"not_stated", "other_city", "other_job"}
    for name, enum in (
        ("city", City),
        ("job_type", JobType),
        ("accessory_kind", AccessoryKind),
        ("demolition_target", DemolitionTarget),
    ):
        assert set(typing.get_args(hints[name])) - sentinels == {e.value for e in enum}

    measured = {"height_above_grade_m", "area_m2", "storeys", "building_storeys"}
    covered = (
        set(typing.get_args(YesNoField))
        | measured
        | {"accessory_kind", "demolition_target", "scope_items"}
    )
    assert covered == set(JobFields.model_fields)
    assert {
        "deck_height",
        "area",
        "length",
        "width",
        "storeys",
        "building_storeys",
    } == set(typing.get_args(MeasureField))


@pytest.mark.parametrize("description", ["", "   ", "x" * (MAX_DESCRIPTION_CHARS + 1)])
def test_bad_description_is_refused_before_any_api_call(book, description):
    client = FakeClient(ex())
    with pytest.raises(IntakeError):
        assess(description, client, book)
    assert client.calls == []


@pytest.mark.parametrize(
    ("stop_reason", "extraction"),
    [("refusal", None), ("max_tokens", None), ("end_turn", None)],
)
def test_unusable_reply_raises(book, stop_reason, extraction):
    with pytest.raises(IntakeError):
        run(book, "A deck", extraction, stop_reason=stop_reason)


def test_records_which_model_answered(book):
    result, _ = run(book, "A deck", ex(), model="claude-opus-4-8")
    assert result.intake.model == "claude-opus-4-8"


# ------------------------------------------------------------------ end to end


def test_inches_are_converted_by_code_not_by_the_model(book):
    """24 in = 0.6096 m: inside Mississauga's 600-610 mm gap. Exact conversion is
    what makes the engine apply the stricter reading here."""
    text = "Building a deck in Mississauga about 24 inches off the ground"
    result, _ = run(
        book,
        text,
        ex(
            city="mississauga",
            city_evidence="Mississauga",
            job_type="deck",
            job_type_evidence="Building a deck",
            measurements=[m("deck_height", 24, "in", "24 inches off the ground")],
        ),
    )
    (fact,) = result.intake.facts
    assert (fact.field, fact.value, fact.stated_as) == (
        "height_above_grade_m",
        0.6096,
        "24 in",
    )
    assert (result.decision.verdict, result.decision.rule_id) == (
        Verdict.PERMIT_REQUIRED,
        "mis-deck-height-gap",
    )


def test_60_cm_is_exactly_0_6_m(book):
    text = "Toronto: 60 cm high deck, detached, no roof, not an exit, not enclosing anything"
    result, _ = run(
        book,
        text,
        ex(
            city="toronto",
            city_evidence="Toronto",
            job_type="deck",
            job_type_evidence="deck",
            measurements=[m("deck_height", 60, "cm", "60 cm high deck")],
            yes_no_facts=[
                yn("attached_to_building", False, "detached"),
                yn("covered", False, "no roof"),
                yn("part_of_required_exit", False, "not an exit"),
                yn("encloses_existing", False, "not enclosing anything"),
            ],
        ),
    )
    assert result.intake.job.fields.height_above_grade_m == 0.6
    assert (result.decision.verdict, result.decision.rule_id) == (
        Verdict.PERMIT_NOT_REQUIRED,
        "tor-deck-low-exempt",
    )


def test_footprint_dimensions_become_an_area(book):
    text = "Building a 10x12 ft storage shed in Brampton, no plumbing"
    result, _ = run(
        book,
        text,
        ex(
            city="brampton",
            city_evidence="Brampton",
            job_type="accessory_structure",
            job_type_evidence="storage shed",
            accessory_kind="shed",
            accessory_kind_evidence="storage shed",
            measurements=[
                m("length", 10, "ft", "10x12 ft"),
                m("width", 12, "ft", "10x12 ft"),
            ],
            yes_no_facts=[yn("has_plumbing", False, "no plumbing")],
        ),
    )
    fields = result.intake.job.fields
    assert fields.area_m2 == 11.148365
    area = next(f for f in result.intake.facts if f.field == "area_m2")
    assert area.stated_as == "10 ft x 12 ft"
    # The engine still asks what wasn't said instead of assuming it.
    assert result.decision.verdict is Verdict.NEEDS_MORE_INFO
    asked = {q.field for q in result.decision.questions}
    assert {"attached_to_building", "storage_only", "storeys"} <= asked


def test_decision_is_exactly_what_the_engine_says(book):
    text = "Finishing my basement in Brampton"
    result, _ = run(
        book,
        text,
        ex(
            city="brampton",
            city_evidence="Brampton",
            job_type="basement",
            job_type_evidence="Finishing my basement",
        ),
    )
    assert result.decision == decide(book, result.intake.job)


def test_interior_scope_items(book):
    text = "Toronto kitchen reno: new cabinets and moving the sink to the island"
    result, _ = run(
        book,
        text,
        ex(
            city="toronto",
            city_evidence="Toronto",
            job_type="interior_renovation",
            job_type_evidence="kitchen reno",
            scope_items=[
                ScopeFact(item="cabinetry", evidence="new cabinets"),
                ScopeFact(
                    item="plumbing_add_or_relocate_fixture",
                    evidence="moving the sink to the island",
                ),
            ],
        ),
    )
    assert result.intake.job.fields.scope_items == [
        "cabinetry",
        "plumbing_add_or_relocate_fixture",
    ]
    assert result.decision.rule_id == "tor-int-plumbing-hvac"


# ------------------------------------------------------------------ grounding


def test_fact_without_matching_evidence_is_rejected(book):
    """A hallucinated fact (or one planted by text in the description) never reaches
    the engine: its quoted evidence has to appear in what the user wrote."""
    text = "Deck in Toronto, 1.2 m high"
    result, _ = run(
        book,
        text,
        ex(
            city="toronto",
            city_evidence="Toronto",
            job_type="deck",
            job_type_evidence="Deck",
            measurements=[m("deck_height", 1.2, "m", "1.2 m high")],
            yes_no_facts=[yn("attached_to_building", False, "free-standing deck")],
        ),
    )
    assert result.intake.job.fields.attached_to_building is None
    (rej,) = result.intake.rejected
    assert (rej.field, rej.reason) == (
        "attached_to_building",
        "the quoted words are not in the description",
    )


def test_ungrounded_city_is_not_used(book):
    result, _ = run(
        book,
        "A deck, 1 m high",
        ex(
            city="toronto",
            city_evidence="Toronto",
            job_type="deck",
            job_type_evidence="A deck",
        ),
    )
    assert result.intake.job.city is None
    assert result.decision.verdict is Verdict.NEEDS_MORE_INFO
    assert [q.field for q in result.decision.questions] == ["city"]


def test_empty_evidence_is_rejected(book):
    result, _ = run(book, "A deck", ex(job_type="deck", job_type_evidence=""))
    assert result.intake.job.job_type is None


def test_evidence_match_ignores_case_whitespace_and_curly_quotes():
    assert normalize("It’s  ABOUT\n2 ft") in normalize("so it's about 2 ft high")
    assert normalize("10–12 ft") == normalize("10-12 FT")


# ------------------------------------------------------------- rejected values


@pytest.mark.parametrize(
    ("measurement", "reason"),
    [
        (m("deck_height", 2, "unknown", "2 off the ground"), "no unit was given"),
        (m("deck_height", 2, "ft2", "2 off the ground"), "'ft2' is not a length unit"),
        (m("area", 2, "ft", "2 off the ground"), "'ft' is not an area unit"),
        (
            m("storeys", 1.5, "storeys", "2 off the ground"),
            "a storey count must be a whole number",
        ),
        (m("deck_height", -2, "ft", "2 off the ground"), "value out of range"),
    ],
)
def test_unusable_measurement_is_rejected(book, measurement, reason):
    result, _ = run(book, "Deck 2 off the ground", ex(measurements=[measurement]))
    assert result.intake.facts == []
    assert [r.reason for r in result.intake.rejected] == [reason]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 1e40])
def test_absurd_numbers_are_rejected_not_crashed_on(book, value):
    result, _ = run(book, "Shed, 9 m2", ex(measurements=[m("area", value, "m2", "9 m2")]))
    assert [r.reason for r in result.intake.rejected] == ["value out of range"]


# ----------------------------- does the quote really say that number and unit?


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("10 x 12 ft", {"10", "12"}),
        ("1,200 sq ft", {"1200"}),
        ("2 1/2 ft", {"2.5"}),
        ("2½ feet", {"2.5"}),
        ("two and a half feet", {"2.5"}),
        ("a foot and a half off the ground", {"1.5"}),
        ("2 feet and a half", {"2.5"}),  # not 2: the half must not be dropped
        ("10 ft and a half bath", {"10"}),
        ("zero and a half", {"0.5"}),
        ("15 m²", {"15"}),
        ("one-storey", {"1"}),
        (".5 m", {"0.5"}),
    ],
)
def test_numbers_in(text, numbers):
    assert {str(n) for n in numbers_in(text)} == numbers


@pytest.mark.parametrize(
    ("text", "units"),
    [
        ("24 inches", {"in"}),
        ("24 in", {"in"}),
        ("a shed in Toronto", set()),  # "in" is only inches after a number
        ("3m", {"m"}),
        ("60 cm", {"cm"}),
        ("100 sqft", {"ft2"}),
        ("15 m²", {"m2"}),
        ("10' x 12'", {"ft"}),
    ],
)
def test_units_in(text, units):
    assert units_in(text) == units


@pytest.mark.parametrize(
    ("measurement", "reason"),
    [
        (m("deck_height", 2, "in", "24 inches up"), "the number is not in the quoted words"),
        (m("deck_height", 24, "cm", "24 inches up"), "the unit is not in the user's words"),
        (m("area", 90, "ft2", "100 sq ft"), "the number is not in the quoted words"),
        (m("length", 12, "ft", "12'6\" x 13'"), "the inches were left out"),
        (m("deck_height", 24, "in", "24 inches up", 3), "inches only go with whole feet"),
    ],
)
def test_measurement_must_match_its_own_quote(book, measurement, reason):
    text = "24 inches up, 100 sq ft, 12'6\" x 13'"
    result, _ = run(book, text, ex(measurements=[measurement]))
    assert [r.reason for r in result.intake.rejected] == [reason]
    assert result.intake.facts == []


def test_a_missing_unit_is_never_supplied_by_the_model(book):
    """"10x12" with no unit anywhere: feet are likely, but likely is a guess."""
    result, _ = run(
        book,
        "A 10x12 shed",
        ex(measurements=[m("length", 10, "ft", "10x12"), m("width", 12, "ft", "10x12")]),
    )
    assert result.intake.job.fields.area_m2 is None


def mississauga_shed(**overrides):
    """A shed that is exempt unless its size says otherwise."""
    return ex(
        city="mississauga",
        city_evidence="Mississauga",
        job_type="accessory_structure",
        job_type_evidence="shed",
        accessory_kind="shed",
        accessory_kind_evidence="shed",
        yes_no_facts=[
            yn("has_plumbing", False, "no plumbing"),
            yn("storage_only", True, "storage"),
            yn("attached_to_building", False, "detached"),
        ],
        **overrides,
    )


SHED = "Mississauga: detached one storey storage shed, no plumbing, "
ONE_STOREY = m("storeys", 1, "storeys", "one storey")


def test_feet_and_inches_can_tip_the_decision(book):
    """12'6" x 13' is 15.1 m2 (permit). Dropping the 6 inches would make it 14.5 m2
    (exempt), so losing them must never go unnoticed."""
    quote = "12'6\" x 13'"
    result, _ = run(
        book,
        SHED + quote,
        mississauga_shed(
            measurements=[
                ONE_STOREY,
                m("length", 12, "ft", quote, 6),
                m("width", 13, "ft", quote),
            ]
        ),
    )
    assert result.intake.job.fields.area_m2 == 15.096744
    assert result.decision.verdict is Verdict.PERMIT_REQUIRED
    area = next(f for f in result.intake.facts if f.field == "area_m2")
    assert area.stated_as == "12 ft 6 in x 13 ft"


@pytest.mark.parametrize(
    "measurements",
    [
        [  # two different lengths
            m("length", 20, "ft", "20 x 12 ft"),
            m("length", 10, "ft", "10 x 12 ft"),
            m("width", 12, "ft", "10 x 12 ft"),
        ],
        [  # a stated area that the dimensions contradict
            m("area", 100, "ft2", "100 sq ft"),
            m("length", 20, "ft", "20 x 12 ft"),
            m("width", 12, "ft", "20 x 12 ft"),
        ],
    ],
)
def test_conflicting_sizes_are_asked_about(book, measurements):
    result, _ = run(
        book,
        SHED + "20 x 12 ft, or 10 x 12 ft, 100 sq ft",
        mississauga_shed(measurements=[ONE_STOREY, *measurements]),
    )
    assert result.intake.job.fields.area_m2 is None
    assert "conflicting" in result.intake.rejected[0].reason
    assert "area_m2" in {q.field for q in result.decision.questions}


def test_one_unproven_scope_item_drops_the_whole_list(book):
    """Regression: the kept items alone (cabinets) looked exempt, while the dropped
    one (a bearing wall) needed a permit."""
    result, _ = run(
        book,
        "Mississauga reno: new cabinets and removing the load-bearing wall",
        ex(
            city="mississauga",
            city_evidence="Mississauga",
            job_type="interior_renovation",
            job_type_evidence="reno",
            scope_items=[
                ScopeFact(item="cabinetry", evidence="new cabinets"),
                ScopeFact(item="structural_change", evidence="taking out a wall"),
            ],
        ),
    )
    assert result.intake.job.fields.scope_items is None
    assert result.decision.verdict is Verdict.NEEDS_MORE_INFO


def test_work_without_a_rule_is_not_dropped(book):
    result, _ = run(
        book,
        "Mississauga reno: painting and a wood stove",
        ex(
            city="mississauga",
            city_evidence="Mississauga",
            job_type="interior_renovation",
            job_type_evidence="reno",
            scope_items=[
                ScopeFact(item="painting_or_decorating", evidence="painting"),
                ScopeFact(item="other_work", evidence="a wood stove"),
            ],
        ),
    )
    assert (result.decision.verdict, result.decision.rule_id) == (
        Verdict.UNCLEAR,
        "mis-int-other-work",
    )


def test_problems_with_unused_facts_are_not_reported(book):
    # A deck's footprint isn't used by any rule, so nothing will be asked about it.
    result, _ = run(
        book,
        "A 10x12 deck",
        ex(
            job_type="deck",
            job_type_evidence="deck",
            measurements=[m("length", 10, "unknown", "10x12")],
        ),
    )
    assert result.intake.rejected == []


def test_prompt_explains_every_scope_item():
    for item in ScopeItem:
        assert f"- {item.value}: " in SYSTEM_PROMPT


def test_model_setting_applies_wherever_it_is_not_overridden(book, monkeypatch):
    monkeypatch.setenv("PERMIT_HELPER_MODEL", "claude-test-model")
    _, client = run(book, "A deck", ex())
    assert client.calls[0]["model"] == "claude-test-model"


def test_one_footprint_side_is_not_enough(book):
    result, _ = run(
        book,
        "A 10 ft wide shed",
        ex(measurements=[m("width", 10, "ft", "10 ft wide")]),
    )
    assert result.intake.job.fields.area_m2 is None
    assert (
        result.intake.rejected[0].reason == "only one side of the footprint was given"
    )


def test_stated_area_wins_over_dimensions(book):
    result, _ = run(
        book,
        "Shed of 100 sq ft, 10 x 10 ft",
        ex(
            measurements=[
                m("area", 100, "ft2", "100 sq ft"),
                m("length", 10, "ft", "10 x 10 ft"),
                m("width", 10, "ft", "10 x 10 ft"),
            ]
        ),
    )
    (area,) = [f for f in result.intake.facts if f.field == "area_m2"]
    assert (area.value, area.stated_as) == (9.290304, "100 ft2")


def test_conflicting_values_are_dropped_so_the_engine_asks(book):
    text = "Toronto deck 0.5 m high. It's attached to the house. Actually it's free-standing."
    result, _ = run(
        book,
        text,
        ex(
            city="toronto",
            city_evidence="Toronto",
            job_type="deck",
            job_type_evidence="deck",
            measurements=[m("deck_height", 0.5, "m", "0.5 m high")],
            yes_no_facts=[
                yn("attached_to_building", True, "attached to the house"),
                yn("attached_to_building", False, "free-standing"),
            ],
        ),
    )
    assert result.intake.job.fields.attached_to_building is None
    assert (
        result.intake.rejected[0].reason == "the description gives conflicting values"
    )
    assert "attached_to_building" in {q.field for q in result.decision.questions}


def test_repeated_identical_fact_is_kept_once(book):
    text = "No plumbing in the shed. Definitely no plumbing."
    result, _ = run(
        book,
        text,
        ex(
            yes_no_facts=[
                yn("has_plumbing", False, "No plumbing in the shed"),
                yn("has_plumbing", False, "Definitely no plumbing"),
            ]
        ),
    )
    assert [f.field for f in result.intake.facts] == ["has_plumbing"]
    assert result.intake.rejected == []


def test_fields_that_dont_apply_to_the_job_type_are_ignored(book):
    text = "Deck in Brampton with no plumbing, 0.3 m high"
    result, _ = run(
        book,
        text,
        ex(
            city="brampton",
            city_evidence="Brampton",
            job_type="deck",
            job_type_evidence="Deck",
            measurements=[m("deck_height", 0.3, "m", "0.3 m high")],
            yes_no_facts=[yn("has_plumbing", False, "no plumbing")],
        ),
    )
    assert result.intake.job.fields.has_plumbing is None
    assert [f.field for f in result.intake.facts] == ["height_above_grade_m"]


# ------------------------------------------------------------------ out of scope


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            dict(city="other_city", city_evidence="Vaughan"),
            "Toronto, Mississauga and Brampton",
        ),
        (dict(job_type="other_job", job_type_evidence="Vaughan"), "decks, sheds"),
        (
            dict(building_use="non_residential", building_use_evidence="Vaughan"),
            "residential jobs only",
        ),
    ],
)
def test_out_of_scope_gets_no_decision(book, overrides, message):
    result, _ = run(book, "Something in Vaughan", ex(**overrides))
    assert result.decision is None
    assert message in result.intake.cannot_assess


def test_other_jobs_are_passed_through(book):
    result, _ = run(book, "A deck and a fence", ex(other_jobs=["a fence"]))
    assert result.intake.other_jobs == ["a fence"]


# ------------------------------------------------------------------------- CLI


def test_cli_ask_prints_facts_and_decision(monkeypatch, capsys):
    text = "Building a deck in Mississauga about 24 inches off the ground"
    fake = FakeClient(
        ex(
            city="mississauga",
            city_evidence="Mississauga",
            job_type="deck",
            job_type_evidence="Building a deck",
            measurements=[m("deck_height", 24, "in", "24 inches off the ground")],
            yes_no_facts=[yn("covered", True, "under a roof")],  # not in the text
        )
    )
    monkeypatch.setattr(anthropic, "Anthropic", lambda: fake)
    assert cli.main(["ask", text]) == 0
    out = capsys.readouterr().out
    assert "height_above_grade_m = 0.6096 (you said 24 in)" in out
    assert "covered: the quoted words are not in the description" in out
    assert "PERMIT REQUIRED" in out and "mis-deck-height-gap" in out


def test_cli_ask_reports_missing_credentials(monkeypatch, capsys):
    def no_credentials():
        response = SimpleNamespace(status_code=401, headers={}, request=None)
        raise anthropic.AuthenticationError("no key", response=response, body=None)

    monkeypatch.setattr(anthropic, "Anthropic", no_credentials)
    assert cli.main(["ask", "a deck"]) == 1
    assert "ant auth login" in capsys.readouterr().err


# ---------------------------------------------------------------- no credentials


def no_credentials_env(monkeypatch, tmp_path):
    for name in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_PROFILE",
        "ANTHROPIC_FEDERATION_RULE_ID",
        "ANTHROPIC_IDENTITY_TOKEN",
        "ANTHROPIC_IDENTITY_TOKEN_FILE",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))  # no `ant auth login` profile either


def test_real_sdk_without_credentials_raises_credentials_error(book, monkeypatch, tmp_path):
    """Regression: the SDK raises a bare TypeError (not an API error) when it finds
    no credentials. The dead base_url guarantees no request could ever leave."""
    no_credentials_env(monkeypatch, tmp_path)
    client = anthropic.Anthropic(base_url="http://127.0.0.1:9", max_retries=0)
    with pytest.raises(CredentialsError, match="ant auth login"):
        assess("A deck in Toronto", client, book)


def test_other_type_errors_are_not_disguised(book):
    class Broken(FakeClient):
        def _parse(self, **kwargs):
            raise TypeError("unexpected keyword argument 'fallbacks'")

    with pytest.raises(TypeError, match="fallbacks"):
        assess("A deck", Broken(ex()), book)


def test_cli_ask_without_credentials_gives_a_clear_message(monkeypatch, tmp_path, capsys):
    no_credentials_env(monkeypatch, tmp_path)
    real = anthropic.Anthropic
    monkeypatch.setattr(
        anthropic, "Anthropic", lambda: real(base_url="http://127.0.0.1:9", max_retries=0)
    )
    assert cli.main(["ask", "A deck in Toronto"]) == 1
    err = capsys.readouterr().err
    assert "No Claude credentials found" in err and "Traceback" not in err
