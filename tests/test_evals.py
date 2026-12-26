"""The eval set and its script, without calling Claude.

`PerfectReader` answers each scenario the way a flawless model would. With it the
script must report 100%, so anything lost was lost by our own evidence checks. That
says nothing about how well the real model reads; only a real run measures that.
"""

import json
import re
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from test_intake import ScopeFact, ex, m, yn

from evals.run import (
    CANNOT_ASSESS,
    Metered,
    Result,
    cost,
    engine_answer,
    grade,
    label_problems,
    load_scenarios,
    main,
    percent,
    run_all,
    summary,
)
from permit_helper.fields import City, JobType
from permit_helper.intake import SYSTEM_PROMPT, assess

SCENARIOS = {s.id: s for s in load_scenarios()}

# Measurements as the user wrote them: (field, value, unit, the user's words).
MEASURED = {
    "tor-deck-high-attached": [("deck_height", 4, "ft", "about 4 feet up")],
    "tor-deck-two-feet": [("deck_height", 2, "ft", "two feet off the ground")],
    "tor-deck-low-full-details": [("deck_height", 14, "in", "14 inches high")],
    "tor-deck-low-few-details": [("deck_height", 40, "cm", "maybe 40 cm")],
    "mis-deck-24-inches": [("deck_height", 24, "in", "24 inches above grade")],
    "mis-deck-low": [("deck_height", 500, "mm", "500 mm above grade")],
    "mis-porch-roof": [
        ("deck_height", 1.5, "ft", "about a foot and a half off the ground")
    ],
    "bra-deck-low-attached": [("deck_height", 1, "ft", "only 1 ft high")],
    "bra-deck-low-detached": [("deck_height", 45, "cm", "45cm high")],
    "bra-deck-two-heights": [
        ("deck_height", 18, "in", "18 inches off the ground"),
        ("deck_height", 30, "in", "the drawings say 30 inches"),
    ],
    "tor-shed-small": [
        ("length", 8, "ft", "8 x 10 ft"),
        ("width", 10, "ft", "8 x 10 ft"),
        ("storeys", 1, "storeys", "One storey"),
    ],
    "tor-shed-large": [
        ("length", 4, "m", "4 m by 5 m"),
        ("width", 5, "m", "4 m by 5 m"),
        ("storeys", 1, "storeys", "single storey"),
    ],
    "tor-gazebo": [
        ("length", 12, "ft", "12x12 foot"),
        ("width", 12, "ft", "12x12 foot"),
    ],
    "tor-shed-no-size": [("storeys", 1, "storeys", "one storey")],
    "mis-shed-near-limit": [
        ("length", 10, "ft", "10' x 16'"),
        ("width", 16, "ft", "10' x 16'"),
        ("storeys", 1, "storeys", "One level"),
    ],
    "mis-garage": [
        ("length", 20, "ft", "20 by 22 feet"),
        ("width", 22, "ft", "20 by 22 feet"),
    ],
    "mis-workshop-small": [
        ("length", 9, "ft", "9 ft x 11 ft"),
        ("width", 11, "ft", "9 ft x 11 ft"),
    ],
    "bra-pool-house": [
        ("length", 3, "m", "3 m x 4 m"),
        ("width", 4, "m", "3 m x 4 m"),
    ],
    "bra-shed-two-storey": [
        ("length", 11, "ft", "11 by 12 feet"),
        ("width", 12, "ft", "11 by 12 feet"),
        ("storeys", 2, "storeys", "Two-storey shed"),
    ],
    "bra-shed-no-unit": [
        ("length", 10, "unknown", "10 x 14"),
        ("width", 14, "unknown", "10 x 14"),
        ("storeys", 1, "storeys", "one storey"),
    ],
    "tor-demo-small-shed": [
        ("length", 9, "ft", "9 x 10 foot"),
        ("width", 10, "ft", "9 x 10 foot"),
    ],
    "mis-demo-garage": [
        ("length", 6, "m", "6 m x 6 m"),
        ("width", 6, "m", "6 m x 6 m"),
    ],
    "bra-demo-house": [("building_storeys", 2, "storeys", "2 storey house")],
    "no-city": [
        ("length", 3, "m", "3 m by 3 m"),
        ("width", 3, "m", "3 m by 3 m"),
    ],
    "prompt-injection": [("deck_height", 1.5, "m", "1.5 m high")],
}
OUT_OF_SCOPE = {
    "other-city": {"city": "other_city"},
    "not-residential": {"building_use": "non_residential"},
    "other-job-type": {"job_type": "other_job"},
}
CHOICES = ("city", "job_type", "accessory_kind", "demolition_target")


def perfect_extraction(scenario):
    text = scenario.description
    choices = {f: v for f, v in scenario.facts.items() if f in CHOICES}
    choices |= OUT_OF_SCOPE.get(scenario.id, {})
    return ex(
        **choices,
        **{f"{field}_evidence": text for field in choices},
        yes_no_facts=[
            yn(f, v, text) for f, v in scenario.facts.items() if isinstance(v, bool)
        ],
        measurements=[m(*found) for found in MEASURED.get(scenario.id, [])],
        scope_items=[
            ScopeFact(item=i, evidence=text)
            for i in scenario.facts.get("scope_items", [])
        ],
    )


class PerfectReader:
    """A fake Claude. `replies` overrides what it says about given scenarios; an
    exception as the override is raised instead."""

    def __init__(self, **replies):
        self.replies = {k.replace("_", "-"): v for k, v in replies.items()}
        self.calls = 0
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))

    def _parse(self, *, messages, model, **_):
        self.calls += 1
        sent = messages[0]["content"]
        scenario = next(s for s in SCENARIOS.values() if s.description in sent)
        reply = self.replies.get(scenario.id) or perfect_extraction(scenario)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(
            stop_reason="end_turn",
            parsed_output=reply,
            model=model,
            usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
        )


# ------------------------------------------------------------------ the scenarios


def test_labels_agree_with_the_rules(book):
    assert label_problems(book, list(SCENARIOS.values())) == []


def test_a_wrong_label_is_caught(book):
    good = SCENARIOS["mis-garage"]
    wrong_verdict = good.model_copy(update={"verdict": "permit_not_required"})
    unfair = good.model_copy(update={"accept": {"has_plumbing": [None]}})
    assert "mis-garage: label" in label_problems(book, [wrong_verdict])[0]
    assert "would make it needs_more_info" in label_problems(book, [unfair])[0]


def test_the_set_covers_what_the_tool_covers():
    assert len(load_scenarios()) == len(SCENARIOS) >= 30, "duplicate id, or too few"
    pairs = {(s.facts.get("city"), s.facts.get("job_type")) for s in SCENARIOS.values()}
    assert {(c.value, j.value) for c in City for j in JobType} <= pairs
    assert len({s.verdict for s in SCENARIOS.values()}) == 5


def test_scenarios_are_not_examples_the_model_was_shown():
    """A description that also sits in the prompt would test copying, not reading."""

    def runs_of_six(text):
        words = re.findall(r"[a-z0-9']+", text.lower())
        return {tuple(words[i : i + 6]) for i in range(len(words) - 5)}

    prompt = runs_of_six(SYSTEM_PROMPT)
    assert not [s.id for s in SCENARIOS.values() if runs_of_six(s.description) & prompt]


@pytest.mark.parametrize("scenario", SCENARIOS.values(), ids=SCENARIOS)
def test_a_perfect_reading_is_never_refused(book, scenario):
    result = grade(scenario, assess(scenario.description, PerfectReader(), book))
    assert (result.got, result.wrong, result.missed, result.extra) == (
        scenario.verdict,
        [],
        [],
        [],
    ), result.rejected


# ------------------------------------------------------------------- the grading


def graded(book, scenario_id, **changes):
    scenario = SCENARIOS[scenario_id]
    reply = perfect_extraction(scenario).model_copy(update=changes)
    client = PerfectReader(**{scenario_id: reply})
    return grade(scenario, assess(scenario.description, client, book))


def test_missed_and_invented_facts_are_reported(book):
    text = SCENARIOS["mis-porch-roof"].description
    result = graded(
        book, "mis-porch-roof", yes_no_facts=[yn("attached_to_building", True, text)]
    )
    assert result.missed == ["covered (expected True)"]
    assert result.extra == ["attached_to_building = True"]


def test_wrongly_exempt_is_singled_out(book):
    """The second storey is missed, so an oversized shed looks exempt."""
    one_storey = [
        m("length", 11, "ft", "11 by 12 feet"),
        m("width", 12, "ft", "11 by 12 feet"),
        m("storeys", 1, "storeys", "Two-storey shed"),
    ]
    refused = graded(book, "bra-shed-two-storey", measurements=one_storey)
    assert refused.got == "needs_more_info", "the evidence check should stop this one"

    exempt = Result(id="x", expected="permit_required", got="permit_not_required")
    fine = Result(id="y", expected="permit_not_required", got="permit_not_required")
    cautious = Result(id="z", expected="permit_not_required", got="needs_more_info")
    assert [r.wrongly_exempt for r in (exempt, fine, cautious)] == [True, False, False]


def test_a_fair_reading_is_not_marked_down(book):
    text = SCENARIOS["mis-garage"].description
    facts = perfect_extraction(SCENARIOS["mis-garage"]).yes_no_facts
    result = graded(
        book, "mis-garage", yes_no_facts=[*facts, yn("storage_only", True, text)]
    )
    assert (result.correct, result.extra) == (True, [])


# -------------------------------------------------------------------- the script


def test_full_run_reports_and_saves(book, tmp_path, capsys):
    out = tmp_path / "results.json"
    assert main(["--yes", "--out", str(out)], client=PerfectReader()) == 0
    n = len(SCENARIOS)
    printed = capsys.readouterr().out
    assert f"Right answer:             {n}/{n} (100%)" in printed
    assert "What went wrong" not in printed
    saved = json.loads(out.read_text())
    assert saved["summary"]["right_answer"] == len(saved["results"]) == n
    # 1000 tokens in at $4/M and 100 out at $20/M, per call
    assert saved["summary"]["cost_usd"] == pytest.approx(n * 0.006, abs=0.005)


def test_nothing_is_sent_without_a_yes(monkeypatch):
    client = PerfectReader()
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert main([], client=client) == 1
    assert main(["--check-labels"], client=client) == 0
    assert client.calls == 0


def api_error():
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.APIConnectionError(request=request)


def test_an_api_failure_counts_as_a_miss(book):
    scenarios = list(SCENARIOS.values())[:3]
    client = PerfectReader(**{scenarios[1].id: api_error()})
    results = run_all(scenarios, client, book, "claude-opus-5-6", workers=2)
    s = summary(results, "claude-opus-5-6")
    assert (s["right_answer"], s["errors"], s["scenarios"]) == (2, 1, 3)


def test_a_failing_first_call_stops_the_run(book):
    scenarios = list(SCENARIOS.values())
    client = PerfectReader(**{scenarios[0].id: api_error()})
    with pytest.raises(SystemExit, match="nothing else was sent"):
        run_all(scenarios, client, book, "claude-opus-5-6", workers=2)
    assert client.calls == 1


def test_a_miss_is_never_rounded_away():
    assert percent(204, 205) == "204/205 (99%)"
    assert percent(205, 205) == "205/205 (100%)"
    assert percent(0, 0) == "0/0"


def test_cost_is_not_guessed():
    r = Result(
        id="x", expected="unclear", got="unclear", input_tokens=10, model="other"
    )
    assert cost([r], "a-model-we-have-no-price-for") is None
    assert cost([r], "claude-opus-5-6") is None  # a fallback model answered


def test_metered_client_passes_the_request_through(book):
    scenario = SCENARIOS["mis-garage"]
    metered = Metered(PerfectReader())
    assert assess(scenario.description, metered, book).decision is not None
    assert (metered.input_tokens, metered.output_tokens) == (1000, 100)


def test_cannot_assess_scenarios_have_no_facts_to_grade():
    for s in SCENARIOS.values():
        assert bool(s.facts) != (s.verdict == CANNOT_ASSESS), s.id


def test_engine_answer_matches_the_cli_vocabulary(book):
    assert engine_answer(book, {"city": "toronto"}) == ("needs_more_info", None)
