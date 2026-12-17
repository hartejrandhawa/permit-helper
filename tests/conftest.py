from pathlib import Path
from typing import Any

import pytest
import yaml

from permit_helper.rules import RuleBook


@pytest.fixture(scope="session")
def book() -> RuleBook:
    """The real rules in rules/*.yaml."""
    return RuleBook.load()


SOURCE = {
    "id": "src-a",
    "title": "Test page",
    "publisher": "City of Toronto",
    "url": "https://example.test/page",
    "page_date": "Date modified: July 1, 2026",
    "last_checked": "2026-12-16",
}


def ref(quote: str = "a quote") -> list[dict[str, str]]:
    return [{"source": "src-a", "quote": quote}]


def write_rules(
    tmp_path: Path,
    toronto_job_types: dict[str, Any],
    ontario_job_types: dict[str, Any] | None = None,
    sources: list[dict[str, Any]] | None = None,
) -> Path:
    """Write a minimal rules folder (sources, ontario, toronto) and return its path."""
    files = {
        "sources.yaml": {"sources": sources if sources is not None else [SOURCE]},
        "ontario.yaml": {
            "jurisdiction": "ontario",
            "disclaimer": "Not legal advice.",
            "job_types": ontario_job_types or {},
        },
        "toronto.yaml": {
            "city": "toronto",
            "display_name": "Toronto",
            "notes": [{"text": "Zoning applies.", "sources": ref("zoning")}],
            "job_types": toronto_job_types,
        },
    }
    for name, data in files.items():
        (tmp_path / name).write_text(yaml.safe_dump(data, sort_keys=False))
    return tmp_path
