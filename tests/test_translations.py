"""Tests of the translation files."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

TRANSLATIONS = (
    Path(__file__).parent.parent / "custom_components/maro_community/translations"
)
PLACEHOLDER = re.compile(r"{(\w+)}")


def _flatten(data: dict[str, Any], prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            flat.update(_flatten(value, f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = value
    return flat


def _load(language: str) -> dict[str, str]:
    return _flatten(json.loads((TRANSLATIONS / f"{language}.json").read_text()))


@pytest.mark.parametrize("language", ["en", "de"])
def test_no_tags(language: str) -> None:
    """The frontend parses "<" as an ICU message tag, e.g. "</dev/null" fails."""
    assert [key for key, value in _load(language).items() if "<" in value] == []


def test_languages_match() -> None:
    """Every language has the same keys and placeholders as English."""
    english = _load("en")
    german = _load("de")
    assert german.keys() == english.keys()
    for key, value in english.items():
        assert set(PLACEHOLDER.findall(german[key])) == set(
            PLACEHOLDER.findall(value)
        ), key
