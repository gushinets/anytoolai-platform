"""Local language identification for explicitly opted-in action contracts."""

from __future__ import annotations

import re
import unicodedata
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
_PUNCTUATION_RUN = re.compile(r"[^\w\s]+")
# A closed set of joiners inside tokens (rather than a list of clause delimiters).
_TOKEN_JOINERS = frozenset((".", "'", "’", "-", "‐", "‑", "/"))
_MIN_CONFIDENCE = 0.09
_MIN_MARGIN = 0.035
_MIN_PASSAGE_WORDS = 3
_SUBSTANTIVE_PASSAGE_WORDS = 6
_SHORT_PASSAGE_CONFIDENCE = 0.45
_SHORT_PASSAGE_MARGIN = 0.15
_SECONDARY_MIN_CONFIDENCE = 0.95
_SECONDARY_MIN_LINGUA_SCORE = 0.05
_MAX_LABEL_WORDS = 4
_MAX_SHORT_LABEL_PART = 3
_MAX_ACRONYM_LENGTH = 5


@lru_cache(maxsize=1)
def _detector() -> LanguageDetector:
    return LanguageDetectorBuilder.from_all_languages().build()


@lru_cache(maxsize=1)
def _secondary_detector() -> DetectorFactory:
    factory = DetectorFactory()
    factory.load_profile(PROFILES_DIRECTORY)
    factory.set_seed(0)
    return factory


def _is_currency_code(word: str) -> bool:
    return word.upper() in _CURRENCIES


def _low_information(text: str) -> bool:
    return all(
        _is_currency_code(word) or _KEYBOARD_RUN.fullmatch(word)
        for word in _WORD.findall(text)
    )


def _next_to_amount(text: str, index: int, direction: int) -> bool:
    while 0 <= index < len(text):
        char = text[index]
        if not (char.isspace() or unicodedata.category(char) == "Sc" or char in "+-−"):
            return char.isdigit()
        index += direction
    return False


def _language_evidence(text: str) -> str:
    def remove_amount_code(match: re.Match[str]) -> str:
        # A known code next to an amount is language-neutral, regardless of case;
        # ordinary words such as "rub" elsewhere are left intact.
        word = match.group()
        if _is_currency_code(word) and (
            _next_to_amount(text, match.start() - 1, -1)
            or _next_to_amount(text, match.end(), 1)
        ):
            return " "
        return word

    # Acronyms and mixed-case tools are not natural-language evidence.
    cleaned = _TECH_TOKEN.sub(" ", _WORD.sub(remove_amount_code, text))
    return cleaned if _WORD.search(cleaned) else text


def _identify(text: str, *, short_passage: bool = False) -> str | None:
    cleaned = _language_evidence(text)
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


def source_language(text: str, *, field: str, allow_unresolved: bool = False) -> str | None:
    """Return None for low-information text; permit abstention only for missing-task recovery."""
    if _low_information(text):
        return None
    language = _identify(text)
    if language is None and not allow_unresolved:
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
        # The recovery text is a missing-task notice, never a proposal to publish.
        language = source_language(recovery_source, field=recovery_field, allow_unresolved=True)
    return language or _primary(constraints.get("fallback_language", "en"))


def _matches_language(detected: str | None, expected: str) -> bool:
    return detected == expected or (expected == "no" and detected in ("nb", "nn"))


def _clause_spans(passage: str) -> Iterable[tuple[int, int]]:
    """Split structural punctuation, but not punctuation joining words or numbers."""
    start = 0
    for match in _PUNCTUATION_RUN.finditer(passage):
        separator = match.group()
        left = passage[match.start() - 1] if match.start() else ""
        right = passage[match.end():match.end() + 1]
        if not any(unicodedata.category(c).startswith("P") for c in separator) and not (
            left.isspace() and right.isspace()
        ):
            continue
        if left.isalnum() and right.isalnum() and (
            separator in _TOKEN_JOINERS or (left.isdigit() and right.isdigit())
        ):
            continue
        yield start, match.start()
        start = match.end()
    yield start, len(passage)


def _grounded_label(span: str, sources: tuple[str, ...]) -> bool:
    label = span.strip()
    words = label.split()
    if not words or len(words) > _MAX_LABEL_WORDS:
        return False

    def name_part(word: str) -> bool:
        return word[0].isupper() and (not word.isupper() or len(word) <= _MAX_ACRONYM_LENGTH)

    # Isolated, short name-like labels are not prose evidence if grounded verbatim
    # in the inputs. Internal short connectors allow names such as "Café de Paris".
    name_like = (
        name_part(words[0]) and name_part(words[-1])
        and (len(words) == 1 or any(not word.isupper() for word in words))
        and all(
            name_part(word) or (word.islower() and len(word) <= _MAX_SHORT_LABEL_PART)
            for word in words[1:-1]
        )
    )
    uncased_label = (
        label.isalpha() and label.upper() == label.lower()
        and len(label) <= _MAX_SHORT_LABEL_PART
    )
    return (name_like or uncased_label) and any(
        re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", source)
        for source in sources
    )


def _without_grounded_labels(text: str, sources: tuple[str, ...]) -> str:
    spans = list(_clause_spans(text))
    if not sources or len(spans) <= 1:
        return text
    evidence = list(text)
    for start, end in spans:
        if _grounded_label(text[start:end], sources):
            evidence[start:end] = " " * (end - start)
    return "".join(evidence)


def _span_conflicts(span: str, expected: str, *, fragment: bool = False) -> bool:
    word_count = len(_WORD.findall(span))
    detected = _identify(span, short_passage=word_count < _MIN_PASSAGE_WORDS)
    if detected is None:
        return word_count >= _SUBSTANTIVE_PASSAGE_WORDS
    if _matches_language(detected, expected):
        return False
    if fragment and word_count == 1:
        # An isolated token may be a shared word or name. It does not prove a mismatch
        # when the same detector gives the expected language meaningful support.
        scores = _detector().compute_language_confidence_values(_language_evidence(span))
        return not any(
            _matches_language(score.language.iso_code_639_1.name.lower(), expected)
            and score.value >= _MIN_CONFIDENCE
            for score in scores
        )
    return True


def require_language(
    text: str,
    expected: str,
    *,
    field: str,
    sources: Iterable[str] = (),
) -> None:
    """Require agreement for the whole text, sentences and structurally separated clauses."""
    source_texts = tuple(sources)

    def remove_grounded_quote(match: re.Match[str]) -> str:
        quote = next(group for group in match.groups() if group is not None)
        return " " if any(quote in source for source in source_texts) else match.group(0)

    authored = _without_grounded_labels(_QUOTED.sub(remove_grounded_quote, text), source_texts)
    reason = (
        f"language_mismatch:{field}:expected_{expected}; "
        "restate the full answer preserving source facts"
    )
    if _low_information(authored) or not _matches_language(_identify(authored), expected):
        raise _cross_validation_error(reason)
    for passage in _PASSAGE.split(authored):
        if _low_information(passage):
            continue
        if _span_conflicts(passage, expected):
            raise _cross_validation_error(reason)
        clauses = [
            passage[start:end] for start, end in _clause_spans(passage)
            if not _low_information(passage[start:end])
        ]
        if len(clauses) > 1 and any(
            _span_conflicts(clause, expected, fragment=True) for clause in clauses
        ):
            raise _cross_validation_error(reason)
