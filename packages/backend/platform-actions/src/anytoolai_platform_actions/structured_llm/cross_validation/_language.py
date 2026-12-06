"""Local language identification for explicitly opted-in action contracts."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any

from langdetect.detector_factory import PROFILES_DIRECTORY, DetectorFactory
from langdetect.lang_detect_exception import LangDetectException
from lingua import LanguageDetector, LanguageDetectorBuilder

from ._shared import _cross_validation_error

_WORD = re.compile(r"[^\W\d_]+")
# Only positive noise evidence permits a fallback; an uncertain detector result does not.
_KEYBOARD_RUN = re.compile(
    r"(?:asdf(?:ghjkl)?|qwerty(?:uiop)?|zxcv(?:bnm)?|фыва(?:пролдж)?|йцук(?:енгшщз)?)",
    re.I,
)
_CURRENCIES = frozenset(
    {
        "USD",
        "EUR",
        "RUB",
        "GBP",
        "CAD",
        "AUD",
        "CHF",
        "JPY",
        "CNY",
        "INR",
        "BRL",
        "MXN",
        "PLN",
        "SEK",
        "NOK",
        "DKK",
        "UAH",
        "KZT",
        "AED",
    }
)
_TECH_TOKEN = re.compile(r"\b(?:[A-Z]{2,}[a-z]?|[A-Za-z]+[A-Z][A-Za-z]+|[A-Za-z]+\d+[\w.-]*)\b")
_QUOTED = re.compile(r'"([^"\n]+)"|“([^”\n]+)”|«([^»\n]+)»|„([^“\n]+)“')
_PASSAGE = re.compile(r"(?<=[.!?。！？])\s+|[。！？]|\n+")
_MIN_CONFIDENCE = 0.09
_MIN_MARGIN = 0.035
_MIN_PASSAGE_WORDS = 3
_SUBSTANTIVE_PASSAGE_WORDS = 6
_SHORT_PASSAGE_CONFIDENCE = 0.45
_SHORT_PASSAGE_MARGIN = 0.15
_SECONDARY_MIN_CONFIDENCE = 0.95
_SECONDARY_MIN_LINGUA_SCORE = 0.05


@lru_cache(maxsize=1)
def _detector() -> LanguageDetector:
    return LanguageDetectorBuilder.from_all_languages().build()


@lru_cache(maxsize=1)
def _secondary_detector() -> DetectorFactory:
    factory = DetectorFactory()
    factory.load_profile(PROFILES_DIRECTORY)
    factory.set_seed(0)
    return factory


def _low_information(text: str) -> bool:
    return all(word in _CURRENCIES or _KEYBOARD_RUN.fullmatch(word) for word in _WORD.findall(text))


def _identify(text: str, *, short_passage: bool = False) -> str | None:
    # Acronyms and mixed-case tools are not natural-language evidence.
    cleaned = _TECH_TOKEN.sub(" ", text)
    if not _WORD.search(cleaned):
        cleaned = text
    scores = _detector().compute_language_confidence_values(cleaned)
    if not scores:
        return None
    best = scores[0]
    second = scores[1].value if len(scores) > 1 else 0.0
    min_confidence = _SHORT_PASSAGE_CONFIDENCE if short_passage else _MIN_CONFIDENCE
    min_margin = _SHORT_PASSAGE_MARGIN if short_passage else _MIN_MARGIN
    if best.value >= min_confidence and best.value - second >= min_margin:
        return best.language.iso_code_639_1.name.lower()

    # A second model can resolve a close decision on short prose, but must agree
    # with a near-leading Lingua candidate. Never narrow the primary language set.
    if short_passage or len(_WORD.findall(cleaned)) < _MIN_PASSAGE_WORDS:
        return None
    detector = _secondary_detector().create()
    detector.append(cleaned)
    try:
        alternative = next(iter(detector.get_probabilities()), None)
    except LangDetectException:
        alternative = None
    if alternative is None:
        return None
    language = _primary(alternative.lang)
    if alternative.prob >= _SECONDARY_MIN_CONFIDENCE and any(
        score.language.iso_code_639_1.name.lower() == language
        and score.value >= _SECONDARY_MIN_LINGUA_SCORE
        and best.value - score.value <= _MIN_MARGIN
        for score in scores
    ):
        return language
    return None


def source_language(text: str, *, field: str) -> str | None:
    """Return None only for a positively low-information source; reject unresolved prose."""
    if _low_information(text):
        return None
    language = _identify(text)
    if language is None:
        raise _cross_validation_error(f"language_source_unresolved:{field}")
    return language


def _primary(locale: str) -> str:
    return locale.split("-", 1)[0].lower()


def persuasive_language(context: Mapping[str, Any], constraints: Mapping[str, Any]) -> str:
    explicit = constraints.get("language")
    if explicit:
        return _primary(explicit)
    field = constraints["language_source_field"]
    source = context.get(field)
    if not isinstance(source, str):
        raise _cross_validation_error("language_source_not_string")
    language = source_language(source, field=field)
    recovery = constraints.get("language_recovery")
    if (
        language is None
        and recovery
        and any(
            claim.get("category") == recovery["claim_category"]
            for claim in constraints.get("claims_to_avoid", [])
        )
    ):
        recovery_field = recovery["source_field"]
        recovery_source = context.get(recovery_field)
        if not isinstance(recovery_source, str):
            raise _cross_validation_error("language_recovery_source_not_string")
        language = source_language(recovery_source, field=recovery_field)
    return language or _primary(constraints.get("fallback_language", "en"))


def require_language(
    text: str,
    expected: str,
    *,
    field: str,
    sources: Iterable[str] = (),
) -> None:
    """Require whole-text agreement and check substantive reader-visible passages."""
    source_texts = tuple(sources)

    def remove_grounded_quote(match: re.Match[str]) -> str:
        quote = next(group for group in match.groups() if group is not None)
        return " " if any(quote in source for source in source_texts) else match.group(0)

    authored = _QUOTED.sub(remove_grounded_quote, text)
    reason = (
        f"language_mismatch:{field}:expected_{expected}; "
        "restate the full answer preserving source facts"
    )
    if _low_information(authored) or _identify(authored) != expected:
        raise _cross_validation_error(reason)
    for passage in _PASSAGE.split(authored):
        if _low_information(passage):
            continue
        word_count = len(_WORD.findall(passage))
        language = _identify(passage, short_passage=word_count < _MIN_PASSAGE_WORDS)
        if (language is not None and language != expected) or (
            language is None and word_count >= _SUBSTANTIVE_PASSAGE_WORDS
        ):
            raise _cross_validation_error(reason)
