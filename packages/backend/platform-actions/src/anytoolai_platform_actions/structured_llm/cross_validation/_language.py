"""Local language identification for explicitly opted-in action contracts."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Any

from langdetect.detector_factory import PROFILES_DIRECTORY, DetectorFactory
from langdetect.lang_detect_exception import LangDetectException
from lingua import ConfidenceValue, LanguageDetector, LanguageDetectorBuilder

from ._shared import _cross_validation_error

_WORD = re.compile(r"[^\W\d_]+")
# Only positive noise evidence permits a fallback; an uncertain detector result does not.
_KEYBOARD_RUN = re.compile(
    r"(?:asdf(?:ghjkl)?|qwerty(?:uiop)?|zxcv(?:bnm)?|фыва(?:пролдж)?|йцук(?:енгшщз)?)",
    re.I,
)
# ISO 4217 List One (SIX maintenance agency), snapshot 2026-09-17.
# https://www.six-group.com/dam/download/financial-information/data-center/iso-currrency/lists/list-one.xml
_CURRENCIES = frozenset(
    {
        "AED", "AFN", "ALL", "AMD", "AOA", "ARS", "AUD", "AWG",
        "AZN", "BAM", "BBD", "BDT", "BHD", "BIF", "BMD", "BND",
        "BOB", "BOV", "BRL", "BSD", "BTN", "BWP", "BYN", "BZD",
        "CAD", "CDF", "CHE", "CHF", "CHW", "CLF", "CLP", "CNY",
        "COP", "COU", "CRC", "CUP", "CVE", "CZK", "DJF", "DKK",
        "DOP", "DZD", "EGP", "ERN", "ETB", "EUR", "FJD", "FKP",
        "GBP", "GEL", "GHS", "GIP", "GMD", "GNF", "GTQ", "GYD",
        "HKD", "HNL", "HTG", "HUF", "IDR", "ILS", "INR", "IQD",
        "IRR", "ISK", "JMD", "JOD", "JPY", "KES", "KGS", "KHR",
        "KMF", "KPW", "KRW", "KWD", "KYD", "KZT", "LAK", "LBP",
        "LKR", "LRD", "LSL", "LYD", "MAD", "MDL", "MGA", "MKD",
        "MMK", "MNT", "MOP", "MRU", "MUR", "MVR", "MWK", "MXN",
        "MXV", "MYR", "MZN", "NAD", "NGN", "NIO", "NOK", "NPR",
        "NZD", "OMR", "PAB", "PEN", "PGK", "PHP", "PKR", "PLN",
        "PYG", "QAR", "RON", "RSD", "RUB", "RWF", "SAR", "SBD",
        "SCR", "SDG", "SEK", "SGD", "SHP", "SLE", "SOS", "SRD",
        "SSP", "STN", "SVC", "SYP", "SZL", "THB", "TJS", "TMT",
        "TND", "TOP", "TRY", "TTD", "TWD", "TZS", "UAH", "UGX",
        "USD", "USN", "UYI", "UYU", "UYW", "UZS", "VED", "VES",
        "VND", "VUV", "WST", "XAD", "XAF", "XAG", "XAU", "XBA",
        "XBB", "XBC", "XBD", "XCD", "XCG", "XDR", "XOF", "XPD",
        "XPF", "XPT", "XSU", "XTS", "XUA", "XXX", "YER", "ZAR",
        "ZMW", "ZWG",
    }
)
_TECH_TOKEN = re.compile(r"\b(?:[A-Z]{2,}[a-z]?|[A-Za-z]+[A-Z][A-Za-z]+|[A-Za-z]+\d+[\w.-]*)\b")
_QUOTED = re.compile(r'"([^"\n]+)"|“([^”\n]+)”|«([^»\n]+)»|„([^“\n]+)“')
_PASSAGE = re.compile(r"(?<=[.!?。！？])\s+|[。！？]|\n+")
# Explicit field labels, not capitalization or inferred entities. Values are bounded
# by field/clause punctuation; a spaced dash is also a documented declaration form.
_NAME_DECLARATION = re.compile(
    r"(?:^|(?<=[\r\n.!?;,:。！？；，：]))[^\S\r\n]*"
    r"(?i:(?P<name_label>client[^\S\r\n]+name|name)|client|клиент)"
    r"(?:[^\S\r\n]*[:：]|[^\S\r\n]+[-–—][^\S\r\n]+)[^\S\r\n]*"
    r"(?P<name>[^\r\n.!?;,:。！？；，：]+)"
)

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
_MIN_SECONDARY_FRAGMENT_WORDS = 2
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


def _is_currency_code(word: str) -> bool:
    return word.upper() in _CURRENCIES


def _next_to_amount(text: str, index: int, direction: int) -> bool:
    while 0 <= index < len(text):
        char = text[index]
        if not (char.isspace() or unicodedata.category(char) == "Sc" or char in "+-−"):
            return char.isdigit()
        index += direction
    return False


def _amount_code(text: str, match: re.Match[str]) -> bool:
    return _is_currency_code(match.group()) and (
        _next_to_amount(text, match.start() - 1, -1)
        or _next_to_amount(text, match.end(), 1)
    )


def _low_information(text: str) -> bool:
    # Bare lowercase code-like words (e.g. "all", "try") are not proof of noise.
    return all(
        _KEYBOARD_RUN.fullmatch(match.group())
        or (_is_currency_code(match.group()) and match.group().isupper())
        or _amount_code(text, match)
        for match in _WORD.finditer(text)
    )


def _language_evidence(text: str) -> str:
    def remove_amount_code(match: re.Match[str]) -> str:
        # A known code next to an amount is language-neutral, regardless of case;
        # ordinary words such as "rub" elsewhere are left intact.
        return " " if _amount_code(text, match) else match.group()

    # Acronyms and mixed-case tools are not natural-language evidence.
    cleaned = _TECH_TOKEN.sub(" ", _WORD.sub(remove_amount_code, text))
    return cleaned if _WORD.search(cleaned) else text


def _decisive_primary(scores: list[ConfidenceValue], *, short_passage: bool) -> str | None:
    if not scores:
        return None
    best = scores[0]
    second = scores[1].value if len(scores) > 1 else 0.0
    min_confidence = _SHORT_PASSAGE_CONFIDENCE if short_passage else _MIN_CONFIDENCE
    min_margin = _SHORT_PASSAGE_MARGIN if short_passage else _MIN_MARGIN
    if best.value >= min_confidence and best.value - second >= min_margin:
        return best.language.iso_code_639_1.name.lower()
    return None


def _secondary_scores(text: str) -> list[Any]:
    detector = _secondary_detector().create()
    detector.append(text)
    try:
        return detector.get_probabilities()
    except LangDetectException:
        return []


def _identify(text: str, *, short_passage: bool = False) -> str | None:
    cleaned = _language_evidence(text)
    scores = _detector().compute_language_confidence_values(cleaned)
    identified = _decisive_primary(scores, short_passage=short_passage)
    if identified is not None:
        return identified

    # A second model can resolve a close decision on short prose, but must agree
    # with a near-leading Lingua candidate. Never narrow the primary language set.
    if not scores or short_passage or len(_WORD.findall(cleaned)) < _MIN_PASSAGE_WORDS:
        return None
    best = scores[0]
    alternative = next(iter(_secondary_scores(cleaned)), None)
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
    # Explicit name fields are data, not the language of the requested work.
    authored = _NAME_DECLARATION.sub(" ", text)
    if _low_information(authored):
        # A bare client label may be a speaker prefix, not a name field.
        # Do not erase the only authored request on that assumption.
        authored = _NAME_DECLARATION.sub(
            lambda match: " " if match.group("name_label") else match.group(),
            text,
        )
    # Unmarked code-like words alone are ambiguous, not authored language evidence.
    code_only = all(_is_currency_code(word) for word in _WORD.findall(authored))
    language = None if code_only or _low_information(authored) else _identify(authored)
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


def _without_declared_names(text: str, sources: tuple[str, ...]) -> str:
    # shortcut: explicit declarations only, until structured name data exists.
    declarations = [
        match for source in sources for match in _NAME_DECLARATION.finditer(source)
    ]
    names = {match.group("name").strip() for match in declarations if match.group("name").strip()}
    if not names:
        return text
    evidence = list(text)
    # A bare Client label is also a speaker prefix; only explicit name fields
    # qualify for the existing standalone-name exception outside the address.
    explicit_names = {
        match.group("name").strip() for match in declarations if match.group("name_label")
    }
    for start, end in _clause_spans(text):
        if text[start:end].strip() in explicit_names:
            evidence[start:end] = " " * (end - start)

    # The opening address can attach the name to the greeting or separate it
    # with a comma. Keep the value match independent of capitalization and script.
    opening = _PASSAGE.split(text, maxsplit=1)[0]
    clauses = iter(_clause_spans(opening))
    _, end = next(clauses)
    following = next(clauses, None)
    if following is not None:
        start, next_end = following
        if opening[end:start] in (",", "，") and opening[start:next_end].strip() in names:
            end = next_end
    address = opening[:end]
    joiners = re.escape("".join(sorted(_TOKEN_JOINERS)))
    alternatives = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    pattern = re.compile(rf"(?<!\w)(?<!\w[{joiners}])(?:{alternatives})(?!\w|[{joiners}]\w)")
    # Only a short address is a greeting candidate, not an arbitrary body clause.
    if len(_WORD.findall(pattern.sub(" ", address))) < _MIN_PASSAGE_WORDS:
        for match in pattern.finditer(address):
            evidence[match.start():match.end()] = " " * len(match.group())
    return "".join(evidence)


def _brief_fragment_conflicts(span: str, expected: str) -> bool:
    cleaned = _language_evidence(span)
    scores = _detector().compute_language_confidence_values(cleaned)
    if not scores:
        return False
    target = max(
        (score.value for score in scores
         if _matches_language(score.language.iso_code_639_1.name.lower(), expected)),
        default=0.0,
    )
    # A fragment need not independently prove its language when the containing
    # passage already does. Reject only positive evidence against that language.
    if target >= _MIN_CONFIDENCE or _matches_language(
        scores[0].language.iso_code_639_1.name.lower(), expected
    ):
        return False
    detected = _decisive_primary(scores, short_passage=True)
    if detected is not None:
        return not _matches_language(detected, expected)
    if (
        len(_WORD.findall(cleaned)) < _MIN_SECONDARY_FRAGMENT_WORDS
        or scores[0].value - target < _MIN_MARGIN
    ):
        return False
    # A model cannot exclude languages it does not represent, or distinguish
    # Norwegian variants when it only represents the macrolanguage.
    secondary_target = "no" if expected in ("nb", "nn") else expected
    if not any(
        _primary(code) == secondary_target for code in _secondary_detector().get_lang_list()
    ):
        return False
    # The models need not agree on which other language it is, only that it is
    # not the requested one. Weak disagreement alone is insufficient.
    return sum(
        score.prob for score in _secondary_scores(cleaned)
        if _primary(score.lang) != secondary_target
    ) >= _SECONDARY_MIN_CONFIDENCE


def _span_conflicts(span: str, expected: str, *, fragment: bool = False) -> bool:
    word_count = len(_WORD.findall(span))
    if fragment and len(_WORD.findall(_language_evidence(span))) < _SUBSTANTIVE_PASSAGE_WORDS:
        return _brief_fragment_conflicts(span, expected)
    detected = _identify(span, short_passage=word_count < _MIN_PASSAGE_WORDS)
    if detected is None:
        return word_count >= _SUBSTANTIVE_PASSAGE_WORDS
    return not _matches_language(detected, expected)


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

    authored = _without_declared_names(_QUOTED.sub(remove_grounded_quote, text), source_texts)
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
