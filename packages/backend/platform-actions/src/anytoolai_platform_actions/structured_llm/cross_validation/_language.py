"""Local language identification for explicitly opted-in action contracts."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from enum import Enum, auto
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

from anytoolai_platform_core.actions.input_validation import (
    ActionInputValidationError,
    LanguageSourceUnresolvedError,
)
from langdetect.detector_factory import PROFILES_DIRECTORY, DetectorFactory
from langdetect.lang_detect_exception import LangDetectException
from lingua import ConfidenceValue, Language, LanguageDetector, LanguageDetectorBuilder

from ..contextual_review import ContextualReviewRequired, DisputedLiteral, LiteralSourceSpan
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
# Closed vocabulary: capitalization by itself does not prove an identifier.
# Unknown abbreviations remain authored/ambiguous; do not mask arbitrary prose.
_NEUTRAL_ABBREVIATIONS = frozenset(
    "UI UX PDF PPT PPTX DOC DOCX XLS XLSX CSV JSON XML HTML CSS JS TS SQL "
    "API SDK CRM CMS ERP HTTP HTTPS URL URI DNS SSL TLS TCP QA SEO SVG PNG JPG JPEG "
    "GIF WebP AWS".upper().split()
)
_ABBREVIATION_TOKEN = re.compile(
    r"(?<!\w\.)(?<![\w/])[A-Za-z][A-Za-z0-9]*(?:/[A-Za-z][A-Za-z0-9]*)*(?![\w/]|\.\w)"
)
_FILE_SUFFIXES = (
    "pdf|ppt|pptx|doc|docx|xls|xlsx|csv|json|xml|yaml|yml|html|css|"
    "js|ts|svg|png|jpg|jpeg|gif|webp"
)
_STRUCTURED_DATA_TOKEN = re.compile(
    r"(?<![\w@./])(?:https?://[^\s<>\"'“”]+|"
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|"
    rf"(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:{_FILE_SUFFIXES}))(?![\w@/]|\.\w)",
    re.I,
)
_URI_TRAILING_PUNCTUATION = ".,;:!?)]}。！？，；："
# Python splitlines' complete line-break set, shared by every passage and field.
_LINE_BREAKS = r"\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
_QUOTED = re.compile(
    rf'"([^"{_LINE_BREAKS}]+)"|“([^”{_LINE_BREAKS}]+)”|'
    rf'«([^»{_LINE_BREAKS}]+)»|„([^“{_LINE_BREAKS}]+)“'
)
_PASSAGE = re.compile(rf"(?<=[.!?。！？])\s+|[。！？]|[{_LINE_BREAKS}]+")
# Field syntax is not identity proof. A generic Name can describe a project;
# even a role-qualified declaration must have a bounded identity value.
_FIELD_START = rf"(?:^|(?<=[{_LINE_BREAKS}.!?;,:。！？；，：]))[^\S{_LINE_BREAKS}]*"
_FIELD_SEPARATOR = (
    rf"(?:[^\S{_LINE_BREAKS}]*[:：]|[^\S{_LINE_BREAKS}]+[-–—][^\S{_LINE_BREAKS}]+)"
    rf"[^\S{_LINE_BREAKS}]*"
)
_FIELD_END = rf"(?=[^\S{_LINE_BREAKS}]*(?:$|[{_LINE_BREAKS};,!?。！？；，]|\.(?=\s|$)))"
_CLIENT_OR_NAME_FIELD = re.compile(
    _FIELD_START
    + rf"(?P<label>(?i:(?P<name_label>client[^\S{_LINE_BREAKS}]+name)"
    r"|name|(?P<signature_label>signature|signed)|(?P<client_label>client|клиент)))"
    + _FIELD_SEPARATOR
    + rf"(?P<value>[^{_LINE_BREAKS}.!?;,:。！？；，：]+)"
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
# Word counts do not measure evidence in writing systems without obligatory spaces.
_UNSEGMENTED_SCRIPT_PREFIXES = (
    "CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH", "HIRAGANA",
    "KATAKANA", "THAI CHARACTER", "HANGUL",
)

# Only languages the primary detector can affirm, plus its Norwegian macrolanguage alias.
_SUPPORTED_LANGUAGE_CODES = frozenset(
    language.iso_code_639_1.name.lower() for language in Language.all()
) | {"no"}

# Closed greeting vocabulary for ambiguous Client labels, covering the product UI languages.
# Other languages need explicit name provenance rather than a guessed greeting.
_ADDRESS_GREETINGS = {
    "en": frozenset(("hello", "hi")),
    "ru": frozenset(("здравствуйте",)),
    "es": frozenset(("hola",)),
    "fr": frozenset(("bonjour", "salut")),
    "de": frozenset(("hallo",)),
    "it": frozenset(("ciao", "salve")),
    "pt": frozenset(("olá", "oi")),
}
# Languages where each standalone greeting from `_ADDRESS_GREETINGS` is native,
# including non-UI homonyms (e.g. Dutch/Norwegian `hallo`, Catalan `hola`).
_GREETING_LANGUAGES: dict[str, frozenset[str]] = {
    "hello": frozenset(("en",)),
    "hi": frozenset(("en",)),
    "здравствуйте": frozenset(("ru",)),
    "hola": frozenset(("es", "ca")),
    "bonjour": frozenset(("fr",)),
    "salut": frozenset(("fr", "ro", "ca")),
    "hallo": frozenset(("de", "nl", "af", "nb", "nn", "no")),
    "ciao": frozenset(("it",)),
    "salve": frozenset(("it", "la")),
    "olá": frozenset(("pt",)),
    "oi": frozenset(("pt",)),
}
# Attested shared courtesy forms in the product's direct-validation controls.
_COURTESY_LANGUAGES = (
    (re.compile(r"\W*por\s+favor\W*", re.I), frozenset({"es", "pt"})),
    (re.compile(r"\W*per\s+favore\W*", re.I), frozenset({"it"})),
)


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


def _word_spans(text: str) -> Iterable[tuple[int, int, str]]:
    # Match on a mark-aware copy but retain the exact lexical value/offsets.
    for match in _WORD.finditer(_lexical_marks(text)):
        value = text[match.start():match.end()]
        if any(char.isalpha() for char in value):
            yield match.start(), match.end(), value


def _words(text: str) -> list[str]:
    return [value for _, _, value in _word_spans(text)]


def _source_word_count(text: str) -> int:
    # ISO homographs and letter fragments within alphanumeric identifiers
    # remain recognition evidence, but are not independent authored words.
    lexical = _lexical_marks(text)
    return sum(
        not _is_currency_code(word)
        and (start == 0 or not (lexical[start - 1].isalnum() or lexical[start - 1] == "_"))
        and (end == len(text) or not (lexical[end].isalnum() or lexical[end] == "_"))
        for start, end, word in _word_spans(text)
    )


def _amount_code(text: str, start: int, end: int, word: str) -> bool:
    return _is_currency_code(word) and (
        _next_to_amount(text, start - 1, -1) or _next_to_amount(text, end, 1)
    )


def _low_information(text: str) -> bool:
    # Legacy positive convention for wholly neutral sources. Bare code-like
    # words in mixed authored prose are not erased by this whole-source test.
    return all(
        _KEYBOARD_RUN.fullmatch(word) is not None
        or (_is_currency_code(word) and word.isupper())
        or _amount_code(text, start, end, word)
        for start, end, word in _word_spans(text)
    )


def _structured_data_value(token: str) -> str | None:
    value = token.rstrip(_URI_TRAILING_PUNCTUATION)
    if "://" not in value:
        return value
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme in ("http", "https") and parsed.hostname else None
    except ValueError:
        return None


def opaque_spans(text: str) -> Iterable[tuple[int, int, str]]:
    for match in _STRUCTURED_DATA_TOKEN.finditer(_lexical_marks(text)):
        value = _structured_data_value(text[match.start():match.end()])
        if value is not None:
            yield match.start(), match.start() + len(value), value


def opaque_values(text: str) -> set[str]:
    return {value for _, _, value in opaque_spans(text)}


def _language_evidence(
    text: str, sources: tuple[str, ...] = (), *, source: bool = False,
    grounded: str | None = None,
    normalize: bool = True,
) -> str:
    """Project proven neutral roles once; return a canonical analysis copy."""
    grounded_data = set().union(*(opaque_values(raw) for raw in sources))
    evidence = list(text if grounded is None else grounded)
    lexical = _lexical_marks(text)

    def mask(start: int, end: int) -> None:
        evidence[start:end] = " " * (end - start)

    # Every mask decision uses the original unmasked text, including
    # amount adjacency, so one removal cannot manufacture another role.
    for start, end, value in opaque_spans(text):
        if value in grounded_data:
            mask(start, end)
    for match in _ABBREVIATION_TOKEN.finditer(lexical):
        token = text[match.start():match.end()]
        if all(part.upper() in _NEUTRAL_ABBREVIATIONS for part in token.split("/")):
            mask(match.start(), match.end())
    for start, end, word in _word_spans(text):
        if _amount_code(text, start, end, word) or (source and _KEYBOARD_RUN.fullmatch(word)):
            mask(start, end)
    raw_evidence = "".join(evidence)
    return unicodedata.normalize("NFC", raw_evidence) if normalize else raw_evidence


def _source_language_evidence(text: str) -> str:
    return _language_evidence(text, (text,), source=True)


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
    # Callers pass already projected, canonical evidence.
    scores = _detector().compute_language_confidence_values(text)
    identified = _decisive_primary(scores, short_passage=short_passage)
    if identified is not None:
        return identified

    # A second model can resolve a close decision on short prose, but must agree
    # with a near-leading Lingua candidate. Never narrow the primary language set.
    if not scores or short_passage or len(_words(text)) < _MIN_PASSAGE_WORDS:
        return None
    best = scores[0]
    alternative = next(iter(_secondary_scores(text)), None)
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


class _SourceState(Enum):
    NO_EVIDENCE = auto()
    UNRESOLVED = auto()


_SourceEvidence = str | _SourceState
def notice_only(issues: Iterable[Any], categories: Iterable[str]) -> bool:
    items = tuple(issues)
    allowed = set(categories)
    return bool(items) and all(
        isinstance(issue, Mapping)
        and isinstance(issue.get("category"), str)
        and issue["category"] in allowed
        for issue in items
    )


def _substantive_unsegmented(text: str) -> bool:
    letters = [char for char in text if char.isalpha()]
    return len(letters) >= _SUBSTANTIVE_PASSAGE_WORDS and all(
        unicodedata.name(char, "").startswith(_UNSEGMENTED_SCRIPT_PREFIXES)
        for char in letters
    )


def _substantive_source_shape(evidence: str) -> bool:
    return (
        _source_word_count(evidence) >= _SUBSTANTIVE_PASSAGE_WORDS
        or _substantive_unsegmented(evidence)
    )


def _conflicting_source_passage(passage: str, language: str) -> bool:
    scores = _detector().compute_language_confidence_values(passage)
    detected = _decisive_primary(scores, short_passage=not _substantive_source_shape(passage))
    if detected is None or _matches_language(detected, language):
        return False
    secondary = next(iter(_secondary_scores(passage.lower())), None)
    return (
        secondary is not None and secondary.prob >= _SECONDARY_MIN_CONFIDENCE
        and _matches_language(detected, _primary(secondary.lang))
    )


def _source_spans_support(evidence: str, language: str, prose: list[str], *, strong: bool) -> bool:
    spans = _detector().detect_multiple_languages_of(evidence)
    # Preserve independently confirmed language switches, even when the whole
    # paragraph or both halves favour the majority language. A multilingual
    # segmenter can also merge the embedded clause into a neighbouring span.
    for span in spans:
        if (
            span.word_count >= _MIN_PASSAGE_WORDS
            and not _matches_language(span.language.iso_code_639_1.name.lower(), language)
            and _conflicting_source_passage(evidence[span.start_index:span.end_index], language)
        ):
            return False
    width = _SUBSTANTIVE_PASSAGE_WORDS
    words = _words(evidence)
    if len(words) > width:
        windows = dict.fromkeys(
            " ".join(words[start:start + width]) for start in range(len(words) - width + 1)
        )
        for passage in windows:
            if _conflicting_source_passage(passage, language):
                return False
    support = sum(
        span.word_count for span in spans if span.language.iso_code_639_1.name.lower() == language
    )
    total = sum(span.word_count for span in spans)
    if 2 * support > total:
        return True
    if not any(
        score.prob >= _SECONDARY_MIN_CONFIDENCE
        and _matches_language(language, _primary(score.lang))
        for score in _secondary_scores(evidence.lower())
    ):
        return False
    if strong and support and 2 * support == total:
        return True
    # The multilingual segmenter can label an entire monolingual sentence
    # incorrectly. Require agreement on disjoint authored text as corroboration.
    middle = len(prose) // 2
    if middle < _MIN_PASSAGE_WORDS:
        return False
    for words in (prose[:middle], prose[middle:]):
        part = " ".join(words)
        scores = _secondary_scores(part.lower())
        if (
            _identify(part) != language
            or not scores
            or not _matches_language(language, _primary(scores[0].lang))
        ):
            return False
    return True


def _identify_segmented_source(evidence: str) -> str | None:
    words = _words(evidence)
    if evidence.isupper() or all(word.istitle() for word in words):
        evidence = evidence.lower()
        words = _words(evidence)
    strong = _identify(evidence, short_passage=True)
    language = strong or _identify(evidence)
    if language is None:
        return None
    if strong is None:
        secondary = _secondary_scores(evidence.lower())
        if not secondary or not _matches_language(language, _primary(secondary[0].lang)):
            return None

    # Withhold possible names as a second reading. They cannot supply all
    # the evidence for a source target, and are never removed from the output.
    prose = [word for i, word in enumerate(words) if i == 0 or word == word.lower()]
    if prose != words and (
        len(prose) < _MIN_PASSAGE_WORDS or _identify(" ".join(prose)) != language
    ):
        return None

    if not _source_spans_support(evidence, language, prose, strong=strong is not None):
        return None
    # A long cluster of names can outvote the prose at either end. Respect
    # natural boundaries, e.g. a leading address has its own language role.
    clauses = [_words(evidence[start:end]) for start, end in _clause_spans(evidence)]
    clauses = [clause for clause in clauses if clause]
    for section in (clauses[0][:_MIN_PASSAGE_WORDS], clauses[-1][-_MIN_PASSAGE_WORDS:]):
        if len(section) == _MIN_PASSAGE_WORDS and _brief_fragment_conflicts(
            " ".join(section), language
        ):
            return None
    return language


def _identify_source(evidence: str) -> str | None:
    if _source_word_count(evidence) >= _SUBSTANTIVE_PASSAGE_WORDS:
        return _identify_segmented_source(evidence)
    # The short-source boundary is eligibility, not a detector confidence guess.
    if not _substantive_unsegmented(evidence):
        return None
    scores = _detector().compute_language_confidence_values(evidence)
    language = _decisive_primary(scores, short_passage=True)
    if language is None:
        return None
    secondary_language = "no" if language in ("nb", "nn") else language
    supported = {_primary(code) for code in _secondary_detector().get_lang_list()}
    if secondary_language in supported:
        support = sum(
            score.prob for score in _secondary_scores(evidence)
            if _primary(score.lang) == secondary_language
        )
        if support < _SECONDARY_MIN_CONFIDENCE:
            return None
    return language


def _text_evidence(text: str, evidence: str) -> _SourceEvidence:
    if _low_information(text):
        return _SourceState.NO_EVIDENCE
    return _identify_source(evidence) or _SourceState.UNRESOLVED


def _field_key(key: str) -> str:
    return "_".join(key.casefold().split())


def _without_context_duplicates(text: str, fields: Mapping[str, str]) -> str:
    # Match complete, explicitly labelled duplicates before sentence splitting;
    # structured values can contain their own punctuation (e.g. a textual date).
    for key, field_value in fields.items():
        value = field_value.strip().rstrip(".!?。！？").strip()
        if not value:
            continue
        label = r"(?:_|[^\S\r\n])+".join(re.escape(part) for part in key.split("_"))
        pattern = _FIELD_START + rf"(?i:{label})" + _FIELD_SEPARATOR + re.escape(value) + _FIELD_END
        text = re.sub(pattern, " ", text)
    return text


def _source_evidence(text: str, fields: Mapping[str, str]) -> _SourceEvidence:
    text = unicodedata.normalize("NFC", text)
    fields = {key: unicodedata.normalize("NFC", value) for key, value in fields.items()}
    if _low_information(text):
        return _SourceState.NO_EVIDENCE

    def normalize_field(match: re.Match[str]) -> str:
        if _declared_identity(match) is not None:
            return " "
        # Keep each unconfirmed value, including generic Name and Client
        # speech. A field boundary asserts no role for neighbouring content.
        return "\n" + match.group("label") + ": " + match.group("value")

    authored = _CLIENT_OR_NAME_FIELD.sub(normalize_field, _without_context_duplicates(text, fields))
    if _low_information(authored):
        return _SourceState.NO_EVIDENCE
    return _source_entry_evidence(_record_entries(authored), fields=fields)


def source_language(
    text: str, *, field: str, allow_unresolved: bool = False,
    context_fields: Mapping[str, Any] | None = None,
    explicit: str | None = None,
) -> str | None:
    """None means positive absence of evidence, except in missing-input recovery."""
    if explicit is not None:
        if not is_supported_language(explicit):
            raise ActionInputValidationError("Unsupported language source locale.")
        return _primary(explicit)
    fields = {
        _field_key(key): value for key, value in (context_fields or {}).items()
        if key != field and isinstance(value, str)
    }
    evidence = _source_evidence(text, fields)
    if isinstance(evidence, str):
        return evidence
    if evidence is _SourceState.UNRESOLVED and not allow_unresolved:
        raise LanguageSourceUnresolvedError(field)
    return None


def _primary(locale: str) -> str:
    return locale.split("-", 1)[0].lower()


def is_supported_language(locale: str) -> bool:
    return (
        re.fullmatch(r"[a-z]{2}(?:-[A-Z]{2})?", locale) is not None
        and _primary(locale) in _SUPPORTED_LANGUAGE_CODES
    )


def persuasive_language(context: Any, constraints: Mapping[str, Any]) -> str:
    for field in ("language", "fallback_language"):
        locale = constraints.get(field)
        if isinstance(locale, str) and not is_supported_language(locale):
            raise ActionInputValidationError(f"constraints.{field}: unsupported language")
    recovery = constraints.get("language_recovery")
    if isinstance(recovery, Mapping):
        locale = recovery.get("language")
        if isinstance(locale, str) and not is_supported_language(locale):
            raise ActionInputValidationError(
                "constraints.language_recovery.language: unsupported language"
            )
    if not isinstance(context, Mapping):
        raise ActionInputValidationError("Language source requires an object context.")
    explicit = constraints.get("language")
    if explicit:
        return _primary(explicit)
    field = constraints["language_source_field"]
    source = context.get(field)
    if not isinstance(source, str):
        raise ActionInputValidationError("Configured language source must be a string.")
    claims = constraints.get("claims_to_avoid", [])
    notice_recovery = bool(recovery and notice_only(claims, recovery.get("claim_categories", [])))
    metadata_fields = constraints.get("language_source_metadata_fields", [])
    metadata = {key: context[key] for key in metadata_fields if key in context}
    language = source_language(
        source, field=field, context_fields=metadata, allow_unresolved=notice_recovery,
    )
    if (
        language is None
        and recovery
        and (
            notice_recovery
            or (
                "claim_category" in recovery
                and any(claim.get("category") == recovery["claim_category"] for claim in claims)
            )
        )
    ):
        recovery_field = recovery["source_field"]
        recovery_source = context.get(recovery_field)
        if not isinstance(recovery_source, str):
            raise ActionInputValidationError(
                "Configured language recovery source must be a string."
            )
        # The recovery text is a missing-task notice, never a proposal to publish.
        language = source_language(
            recovery_source, field=recovery_field, allow_unresolved=True, context_fields=metadata,
            explicit=recovery.get("language"),
        )
    return language or _primary(constraints.get("fallback_language", "en"))


def _matches_language(detected: str | None, expected: str) -> bool:
    return detected == expected or (expected == "no" and detected in ("nb", "nn"))


def _lexical_marks(text: str) -> str:
    # Combining marks belong to lexical tokens, not structural punctuation.
    # This projection preserves offsets; actual identity values remain exact.
    return "".join("a" if unicodedata.category(char).startswith("M") else char for char in text)


def _passage_spans(text: str) -> Iterable[tuple[int, int]]:
    start = 0
    for match in _PASSAGE.finditer(text):
        yield start, match.start()
        start = match.end()
    yield start, len(text)


def _clause_spans(passage: str) -> Iterable[tuple[int, int]]:
    """Split structural punctuation, but not punctuation joining words or numbers."""
    lexical = _lexical_marks(passage)
    start = 0
    for match in _PUNCTUATION_RUN.finditer(lexical):
        separator = match.group()
        left = lexical[match.start() - 1] if match.start() else ""
        right = lexical[match.end():match.end() + 1]
        if not any(unicodedata.category(c).startswith("P") for c in separator) and not (
            left.isspace() and right.isspace()
        ):
            continue
        if left.isalnum() and right.isalnum() and (
            separator in _TOKEN_JOINERS or (left.isdigit() and right.isdigit())
        ):
            continue
        if separator in {"%", "％", "٪", "‰", "‱"} and _next_to_amount(
            lexical, match.start() - 1, -1,
        ):
            continue
        if separator in {"<", ">", "<=", ">=", "≤", "≥", "="} and _next_to_amount(
            lexical, match.end(), 1,
        ):
            continue
        yield start, match.start()
        start = match.end()
    yield start, len(passage)


def _record_entries(
    text: str,
) -> Iterable[tuple[str, str | None, str, tuple[str, ...]]]:
    for passage_start, passage_end in _passage_spans(text):
        passage = text[passage_start:passage_end]
        for entry in re.split(r"[;；]+", passage):
            if _low_information(entry):
                continue
            # Only the first structural colon introduces a field.
            spans = list(_clause_spans(entry))
            colons = [
                (end, start) for (_, end), (start, _) in zip(spans, spans[1:], strict=False)
                if entry[end:start] in (":", "：")
            ]
            if colons:
                end, start = colons[0]
                # Keep the key's original spelling for structural ambiguity checks.
                key = entry[:end].strip()
                nested = tuple(
                    entry[left:right]
                    for left, right in zip(
                        [start, *(right for _, right in colons[1:])],
                        [*(left for left, _ in colons[1:]), len(entry)],
                        strict=True,
                    )
                ) if len(colons) > 1 else ()
                yield entry, key, entry[start:], nested
            else:
                yield entry, None, entry, ()


def _source_clause_languages(evidence: str) -> set[str | None]:
    spans = list(_clause_spans(evidence))
    if len(spans) <= 1:
        return set()
    return {_identify_source(evidence[start:end]) for start, end in spans}


def _short_source_fragments(evidence: str) -> Iterable[str]:
    for start, end in _clause_spans(evidence):
        fragment = evidence[start:end]
        if (
            _source_word_count(fragment) >= _MIN_SECONDARY_FRAGMENT_WORDS
            and not _substantive_source_shape(fragment)
        ):
            yield fragment


def _nested_speaker_agrees(
    initial: str, nested: tuple[str, ...], evidence: _SourceEvidence,
) -> bool:
    if not isinstance(evidence, str):
        return False
    language = _identify_source(_source_language_evidence(initial))
    if language is not None and language != evidence:
        return False
    # The initial vote cannot excuse a later conflict. When it abstains,
    # a substantive unresolved prefix may not be rescued by metadata.
    sections = tuple(map(_source_language_evidence, nested))
    if language is None and _substantive_source_shape(sections[0]):
        return False
    positive_body = False
    for section in sections:
        if _low_information(section):
            continue
        language = _identify_source(section)
        if language is not None:
            if language != evidence:
                return False
            positive_body = True
        elif _substantive_source_shape(section) or _brief_fragment_conflicts(section, evidence):
            return False
    return positive_body


def _source_entry_evidence(
    entries: Iterable[tuple[str, str | None, str, tuple[str, ...]]],
    *, fields: Mapping[str, str],
) -> _SourceEvidence:
    candidates: list[tuple[int, bool, _SourceEvidence]] = []
    speaker_evidence: list[_SourceEvidence] = []
    independent_languages: set[str | None] = set()
    short_fragments: list[str] = []
    prose: list[str] = []
    unresolved_data = False
    for entry, key, value, sections in entries:
        typed = key is not None and _field_key(key) in fields
        field_match = _CLIENT_OR_NAME_FIELD.match(entry)
        speaker = field_match is not None and field_match.group("client_label") is not None
        prefix = (
            _source_language_evidence(key) if key is not None and not (typed or speaker) else ""
        )
        if key is None or _substantive_source_shape(prefix):
            # Free prose aggregates already projected evidence, never raw
            # fields that could create new token adjacency.
            projected = _source_language_evidence(entry)
            prose.append(projected)
            independent_languages.add(_identify_source(projected))
            independent_languages.update(_source_clause_languages(projected))
            short_fragments.extend(_short_source_fragments(projected))
            if key is not None:
                independent_languages.update((
                    _identify_source(prefix), _identify_source(_source_language_evidence(value)),
                ))
            continue
        projected = _source_language_evidence(value)
        evidence = _text_evidence(value, projected)
        if evidence is _SourceState.NO_EVIDENCE:
            unresolved_data |= not (typed or speaker)
            continue
        independent_languages.update(_source_clause_languages(projected))
        size = len(_words(projected))
        if speaker:
            if size <= 1 or len(value.split()) <= 1:
                evidence = _SourceState.UNRESOLVED
            if sections and not _nested_speaker_agrees(
                field_match.group("value"), sections, evidence,
            ):
                return _SourceState.UNRESOLVED
            speaker_evidence.append(evidence)
        # A short bare Client/Name value can still be an ambiguous identity.
        # Confirmed speech and ordinary authored values cannot hide a conflict.
        if not typed and (field_match is None or isinstance(evidence, str)):
            short_fragments.extend(_short_source_fragments(projected))
        candidates.append((size, not typed, evidence))
    if prose:
        text = "\n".join(prose)
        candidates.append((
            len(_words(text)), True, _identify_source(text) or _SourceState.UNRESOLVED,
        ))
    if not candidates:
        return _SourceState.UNRESOLVED if unresolved_data else _SourceState.NO_EVIDENCE
    return _select_source_evidence(
        candidates, speaker_evidence, independent_languages, short_fragments,
    )


def _select_source_evidence(
    candidates: list[tuple[int, bool, _SourceEvidence]], speaker_evidence: list[_SourceEvidence],
    independent_languages: set[str | None], short_fragments: list[str],
) -> _SourceEvidence:
    # Independent speaker values must agree, including unresolved speakers.
    if len(speaker_evidence) > 1 and (
        _SourceState.UNRESOLVED in speaker_evidence or len(set(speaker_evidence)) > 1
    ):
        return _SourceState.UNRESOLVED
    languages = {evidence for _, _, evidence in candidates if isinstance(evidence, str)}
    languages.update(language for language in independent_languages if language is not None)
    if len(languages) != 1:
        return _SourceState.UNRESOLVED
    eligible = [(size, evidence) for size, can_select, evidence in candidates if can_select]
    if not eligible:
        return _SourceState.UNRESOLVED
    # A shorter positive vote must not hide substantial unresolved prose.
    longest = max(size for size, _ in eligible)
    strongest = {evidence for size, evidence in eligible if size == longest}
    language = next(iter(languages))
    if language not in strongest or any(
        _brief_fragment_conflicts(fragment, language) for fragment in short_fragments
    ):
        return _SourceState.UNRESOLVED
    return language


def _bounded_value_pattern(values: Iterable[str]) -> re.Pattern[str]:
    joiners = re.escape("".join(sorted(_TOKEN_JOINERS)))
    alternatives = "|".join(re.escape(value) for value in sorted(values, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?<!\w[{joiners}])(?:{alternatives})(?!\w|[{joiners}]\w)")


# Closed source identity roles, not inference from titlecase or generated greetings.
_NAME_TOKEN = r"[^\W\d_]+(?:[-’'‐‑][^\W\d_]+)*"
_NAME_VALUE = re.compile(rf"{_NAME_TOKEN}(?:[^\S{_LINE_BREAKS}]+{_NAME_TOKEN})*")


def _bounded_identity_value(value: str) -> bool:
    # Ignore combining marks only when checking the name's shape; retain its
    # exact original spelling for source removal and output matching.
    shape = "".join(char for char in value if not unicodedata.category(char).startswith("M"))
    words = _words(shape)
    # Detector abstention is not proof of identity, including in scripts
    # where a complete sentence can occupy one lexical token.
    return (
        _NAME_VALUE.fullmatch(shape) is not None
        and len(words) < _SUBSTANTIVE_PASSAGE_WORDS
        and not any(_substantive_unsegmented(span) for span in (shape, *words))
    )


def _declared_identity(match: re.Match[str]) -> str | None:
    if not (match.group("name_label") or match.group("signature_label")):
        return None
    value = match.group("value").strip()
    # Never confirm a partial token or a value continuing into another colon.
    if re.match(_FIELD_END, match.string[match.end():]) and _bounded_identity_value(value):
        return value
    return None



_DIRECT_ADDRESS = re.compile(rf"^\s*({_NAME_TOKEN})\s*[,，]\s*(?=\w)")
_RECIPIENT_ADDRESS = re.compile(rf"^\s*(?i:for)\s+({_NAME_TOKEN})\s+(?i:at)\s+\S")
_SIGNOFFS = frozenset((
    "regards", "best regards", "kind regards", "thanks", "thank you",
    "с уважением", "saludos", "atentamente", "cordialement",
    "mit freundlichen grüßen", "cordiali saluti", "atenciosamente",
))


def _source_address_names(sources: tuple[str, ...]) -> set[str]:
    names: set[str] = set()
    salutations = _SIGNOFFS.union(*_ADDRESS_GREETINGS.values())
    for source in sources:
        names.update(
            name for match in _CLIENT_OR_NAME_FIELD.finditer(source)
            if match.group("signature_label") and (name := _declared_identity(match)) is not None
        )
        for pattern in (_DIRECT_ADDRESS, _RECIPIENT_ADDRESS):
            match = pattern.match(source)
            if (
                match and match.group(1).casefold() not in salutations
                and _bounded_identity_value(match.group(1))
            ):
                names.add(match.group(1))
        lines = [line.strip() for line in source.splitlines() if line.strip()]
        if (
            len(lines) > 1 and lines[-2].rstrip(",，.!").casefold() in _SIGNOFFS
            and re.fullmatch(_NAME_TOKEN, lines[-1]) and _bounded_identity_value(lines[-1])
        ):
            names.add(lines[-1])
    return names


def _canonical_name_mask(text: str, sources: tuple[str, ...], expected: str) -> str:
    # A bare Client field is not identity evidence. Only explicit declarations
    # and source-defined address roles can ground a name.
    explicit_names = {
        name for source in sources for match in _CLIENT_OR_NAME_FIELD.finditer(source)
        if match.group("name_label") and (name := _declared_identity(match)) is not None
    }
    names = explicit_names | _source_address_names(sources)
    if not names:
        return text
    evidence = list(text)
    # Source declaration is not proof of an independent output clause's role.
    # The opening address can attach the name to the greeting or separate it
    # with a comma. Keep the value match independent of capitalization and script.
    _, opening_end = next(iter(_passage_spans(text)))
    opening = text[:opening_end]
    clauses = iter(_clause_spans(opening))
    _, end = next(clauses)
    following = next(clauses, None)
    if following is not None:
        start, next_end = following
        if opening[end:start] in (",", "，") and (
            opening[:end].strip() in names or opening[start:next_end].strip() in names
        ):
            end = next_end
    address = opening[:end]
    pattern = _bounded_value_pattern(_lexical_marks(name) for name in names)
    for match in pattern.finditer(_lexical_marks(address)):
        value = address[match.start():match.end()]
        if value not in names:
            continue
        remainder = address[:match.start()] + address[match.end():]
        greeting = remainder.strip().strip(",，").strip().casefold()
        # Known greetings establish an address role. Outside the UI greeting
        # vocabulary, explicit provenance still permits a bounded prefix.
        allowed = greeting in _ADDRESS_GREETINGS.get(expected, ()) or (
            expected not in _ADDRESS_GREETINGS
            and value in explicit_names
            and len(address) < len(text)
            and not address[match.end():].strip()
            and 0 < len(_words(greeting)) < _MIN_PASSAGE_WORDS
            and not _brief_fragment_conflicts(greeting, expected)
        )
        if allowed:
            evidence[match.start():match.end()] = " " * len(match.group())
    return "".join(evidence)


def _canonical_boundaries(raw: str, canonical: str) -> list[int | None]:
    if raw == canonical:
        return list(range(len(raw) + 1))
    raw_boundaries = {0: 0}
    offset = 0
    for index, char in enumerate(raw, 1):
        offset += len(unicodedata.normalize("NFD", char))
        raw_boundaries[offset] = index
    result = [0]
    offset = 0
    for char in canonical:
        offset += len(unicodedata.normalize("NFD", char))
        result.append(raw_boundaries.get(offset))
    return result


def _overlaps_opaque(start: int, end: int, opaque: Iterable[tuple[int, int, str]]) -> bool:
    return any(start < right and left < end for left, right, _ in opaque)


def _grounded_human_spans(text: str, literal: str) -> Iterable[tuple[int, int]]:
    canonical = unicodedata.normalize("NFC", text)
    boundaries = _canonical_boundaries(text, canonical)
    opaque = tuple(opaque_spans(text))
    pattern = _bounded_value_pattern((_lexical_marks(literal),))
    for match in pattern.finditer(_lexical_marks(canonical)):
        left, right = boundaries[match.start()], boundaries[match.end()]
        if (
            left is not None and right is not None
            and canonical[match.start():match.end()] == literal
            and unicodedata.normalize("NFC", text[left:right]) == literal
            and not _overlaps_opaque(left, right, opaque)
        ):
            yield left, right


def _without_declared_names(text: str, sources: tuple[str, ...], expected: str) -> str:
    canonical = unicodedata.normalize("NFC", text)
    names_mask = _canonical_name_mask(
        canonical, tuple(unicodedata.normalize("NFC", source) for source in sources), expected,
    )
    if canonical == text:
        return names_mask
    if names_mask == canonical:
        return text

    # Map complete canonical lexical spans to raw boundaries via decomposition
    # lengths. This handles composed letters and Hangul without changing opaque data.
    boundaries = _canonical_boundaries(text, canonical)
    evidence = list(text)
    start = None
    for index in range(len(canonical) + 1):
        changed = index < len(canonical) and canonical[index] != names_mask[index]
        if changed and start is None:
            start = index
        elif not changed and start is not None:
            left, right = boundaries[start], boundaries[index]
            if left is not None and right is not None:
                evidence[left:right] = " " * (right - left)
            start = None
    return "".join(evidence)


def _is_native_greeting(word: str, expected: str) -> bool:
    key = word.casefold()
    if key in _ADDRESS_GREETINGS.get(expected, ()):
        return True
    allowed = _GREETING_LANGUAGES.get(key)
    return allowed is not None and any(_matches_language(code, expected) for code in allowed)


def _known_greeting_conflicts(span: str, expected: str) -> bool:
    words = _words(span)
    if len(words) != 1:
        return False
    allowed = _GREETING_LANGUAGES.get(words[0].casefold())
    return allowed is not None and not any(_matches_language(code, expected) for code in allowed)


def _unconfirmed_short_fragment(span: str, expected: str, *, anchor: str = "") -> bool:
    """Check local target support for a separated, non-substantive fragment."""
    words = _words(span)
    if not words or len(words) >= _SUBSTANTIVE_PASSAGE_WORDS or _substantive_unsegmented(span):
        return False
    if len(words) == 1 and _is_native_greeting(words[0], expected):
        return False
    for expression, languages in _COURTESY_LANGUAGES:
        if expression.fullmatch(span):
            return expected not in languages
    phrase = " ".join(words) if len(words) > 1 else span
    scores = _detector().compute_language_confidence_values(phrase)
    if not scores:
        return True
    # An inline word can corroborate adjacent target-language clauses.
    # A close vote or an isolated sentence still needs review.
    if (
        len(words) == 1 and anchor
        and _matches_language(_decisive_primary(scores, short_passage=False), expected)
        and _matches_language(_identify(anchor), expected)
    ):
        return False
    return not _confirmed_phrase(phrase, expected, scores)


def _confirmed_phrase(phrase: str, expected: str, scores: list[ConfidenceValue]) -> bool:
    if _matches_language(_decisive_primary(scores, short_passage=True), expected):
        return True
    if not _matches_language(_decisive_primary(scores, short_passage=False), expected):
        return False
    # A weaker primary decision needs independent confirmation. A runner-up,
    # or a vote for the target tied with another language, cannot confirm it.
    secondary_target = "no" if expected in ("nb", "nn") else expected
    secondary = next(iter(_secondary_scores(phrase)), None)
    if (
        secondary is not None and _primary(secondary.lang) == secondary_target
        and secondary.prob - (1 - secondary.prob) >= _MIN_MARGIN
    ):
        return True
    # A phrase may also retain its full-text decision on two disjoint parts.
    # Require both to favour the target, with a decisive margin on at least one.
    words = phrase.split()
    middle = len(words) // 2
    if not middle:
        return False
    decisive_part = False
    for part in (words[:middle], words[middle:]):
        part_scores = _detector().compute_language_confidence_values(" ".join(part))
        if not part_scores or part_scores[0].value < _MIN_CONFIDENCE or not _matches_language(
            part_scores[0].language.iso_code_639_1.name.lower(), expected
        ):
            return False
        decisive_part |= _matches_language(
            _decisive_primary(part_scores, short_passage=False), expected
        )
    return decisive_part


def _secondary_fragment_conflicts(span: str, expected: str) -> bool:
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
        score.prob for score in _secondary_scores(span)
        if _primary(score.lang) != secondary_target
    ) >= _SECONDARY_MIN_CONFIDENCE


def _brief_fragment_conflicts(span: str, expected: str) -> bool:
    if _known_greeting_conflicts(span, expected):
        return True
    scores = _detector().compute_language_confidence_values(span)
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
        len(_words(span)) < _MIN_SECONDARY_FRAGMENT_WORDS
        or scores[0].value - target < _MIN_MARGIN
    ):
        return False
    return _secondary_fragment_conflicts(span, expected)


def _span_conflicts(span: str, expected: str, *, fragment: bool = False) -> bool:
    word_count = len(_words(span))
    if fragment and word_count < _SUBSTANTIVE_PASSAGE_WORDS:
        return _brief_fragment_conflicts(span, expected)
    detected = _identify(span, short_passage=word_count < _MIN_PASSAGE_WORDS)
    if detected is None:
        # Short sentences, like clauses, can have positive cross-model evidence
        # of a mismatch even when the primary detector abstains.
        return word_count >= _SUBSTANTIVE_PASSAGE_WORDS or _brief_fragment_conflicts(span, expected)
    return not _matches_language(detected, expected)


def _positive_quote_anchor(evidence: str, expected: str) -> bool:
    anchor = unicodedata.normalize("NFC", evidence)
    return (
        (len(_words(anchor)) >= _MIN_PASSAGE_WORDS or _substantive_unsegmented(anchor))
        and _matches_language(_identify(anchor), expected)
    )


def _quote_anchor_spans(
    structure: str, quotes: tuple[re.Match[str], ...],
) -> Iterable[tuple[re.Match[str], list[tuple[int, int]]]]:
    """Associate each quote with its own clause and any direct introducer."""
    matches = iter(quotes)
    match = next(matches, None)
    for start, end in _passage_spans(structure):
        previous = None
        for local_left, local_right in _clause_spans(structure[start:end]):
            left, right = start + local_left, start + local_right
            while match is not None and match.start() < right:
                if left <= match.start():
                    spans = [(left, right)]
                    # Only a colon introduces a quote across a clause boundary.
                    if (
                        previous is not None
                        and structure[previous[1]:left] in (":", "：")
                        and not structure[left:match.start()].strip()
                    ):
                        spans.append(previous)
                    yield match, spans
                match = next(matches, None)
            previous = left, right
            if match is None:
                return


def _grounded_quote(match: re.Match[str], sources: tuple[str, ...]) -> bool:
    quote = next(group for group in match.groups() if group is not None)
    opaque = opaque_values(quote)
    return any(
        (quote in source and opaque <= opaque_values(source) if opaque
         else unicodedata.normalize("NFC", quote) in unicodedata.normalize("NFC", source))
        for source in sources
    )


def _mask_embedded_quotes(
    text: str, sources: tuple[str, ...], expected: str, grounded: list[str],
) -> list[tuple[int, int]]:
    """Mask only grounded excerpts attached to positive authored evidence."""
    quotes = tuple(_QUOTED.finditer(text))
    if not quotes:
        return []
    structure = list(text)
    anchors = grounded.copy()
    for match in quotes:
        start, end = match.span()
        # Shield quote punctuation, but preserve its terminal sentence boundary.
        structure[start:end] = "_" * (end - start)
        if text[start + 1:end - 1].rstrip().endswith((".", "!", "?", "。", "！", "？")):
            structure[end - 1] = "\n"
        anchors[start:end] = " " * (end - start)

    evidence = _language_evidence(text, sources, grounded="".join(anchors), normalize=False)
    allowed = {
        match.start() for match, spans in _quote_anchor_spans("".join(structure), quotes)
        if any(_positive_quote_anchor(evidence[left:right], expected) for left, right in spans)
        and _grounded_quote(match, sources)
    }
    independent = []
    for match in quotes:
        if match.start() in allowed:
            grounded[match.start():match.end()] = " " * (match.end() - match.start())
        else:
            independent.append((match.start() + 1, match.end() - 1))
    return independent


def _collect_source_grounding(
    source_texts: Sequence[str],
    literal: str,
) -> tuple[tuple[str, ...], tuple[LiteralSourceSpan, ...]]:
    matches: list[str] = []
    source_spans: list[LiteralSourceSpan] = []
    for source in source_texts:
        spans = tuple(_grounded_human_spans(source, literal))
        if spans:
            source_spans.extend(
                LiteralSourceSpan(len(matches), left, right) for left, right in spans
            )
            matches.append(source)
    return tuple(matches), tuple(source_spans)


def _build_short_fragment_literal(
    *,
    field: str,
    expected: str,
    text: str,
    start: int,
    end: int,
    boundaries: Sequence[int | None],
    ungrounded_opaque: Sequence[tuple[int, int, str]],
    source_texts: Sequence[str],
    reason: str,
) -> DisputedLiteral:
    left, right = boundaries[start], boundaries[end]
    if left is None or right is None:
        raise _cross_validation_error(reason)
    # Keep neutral terms inside the reviewed phrase (e.g. "en PDF y PPTX").
    # The detector's language-only projection cannot supply their original text.
    tokens = list(re.finditer(r"\w+", _lexical_marks(text[left:right])))
    raw_start, raw_end = left + tokens[0].start(), left + tokens[-1].end()
    if _overlaps_opaque(raw_start, raw_end, ungrounded_opaque):
        raise _cross_validation_error(reason)
    literal = unicodedata.normalize("NFC", text[raw_start:raw_end])
    literal_start = len(unicodedata.normalize("NFC", text[:raw_start]))
    matches, source_spans = _collect_source_grounding(source_texts, literal)
    return DisputedLiteral(
        field,
        expected,
        text,
        literal,
        matches,
        unicodedata.normalize("NFC", text),
        literal_start,
        literal_start + len(literal),
        raw_start,
        raw_end,
        source_spans,
        review_kind="short_fragment",
    )


def _build_grounded_literal(
    *,
    field: str,
    expected: str,
    text: str,
    authored: str,
    span: str,
    start: int,
    boundaries: Sequence[int | None],
    output_opaque: Sequence[tuple[int, int]],
    source_texts: Sequence[str],
    reason: str,
) -> DisputedLiteral:
    literal = span.strip().rstrip(".!?。！？").strip()
    literal_start = start + len(span) - len(span.lstrip())
    literal_end = literal_start + len(literal)
    raw_start, raw_end = boundaries[literal_start], boundaries[literal_end]
    if (
        raw_start is None
        or raw_end is None
        or not literal
        or unicodedata.normalize("NFC", text[raw_start:raw_end]) != literal
        or len(_words(literal)) >= _SUBSTANTIVE_PASSAGE_WORDS
        or _substantive_unsegmented(literal)
        or _overlaps_opaque(raw_start, raw_end, output_opaque)
    ):
        raise _cross_validation_error(reason)
    # Human identity is canonical, but provenance is always in the raw text.
    matches, source_spans = _collect_source_grounding(source_texts, literal)
    if not matches:
        raise _cross_validation_error(reason)
    return DisputedLiteral(
        field,
        expected,
        text,
        literal,
        matches,
        authored,
        literal_start,
        literal_end,
        raw_start,
        raw_end,
        source_spans,
    )


def require_language(
    text: str,
    expected: str,
    *,
    field: str,
    sources: Iterable[str] = (),
) -> None:
    """Require agreement for the whole text, sentences and structurally separated clauses."""
    source_texts = tuple(sources)

    grounded = list(_without_declared_names(text, source_texts, expected))
    independent_quotes = _mask_embedded_quotes(text, source_texts, expected, grounded)

    raw_evidence = _language_evidence(
        text, source_texts, grounded="".join(grounded), normalize=False,
    )
    authored = unicodedata.normalize("NFC", raw_evidence)
    boundaries = _canonical_boundaries(raw_evidence, authored)
    reason = (
        f"language_mismatch:{field}:expected_{expected}; "
        "restate the full answer preserving source facts"
    )
    pending: list[DisputedLiteral] = []
    projected = list(authored)
    language_evidence = list(authored)
    output_opaque = tuple(opaque_spans(text))
    ungrounded_opaque = tuple(
        item for item in output_opaque if raw_evidence[item[0]:item[1]].strip()
    )

    def check_span(
        start: int,
        end: int,
        *,
        fragment: bool = False,
        independent: bool = True,
        anchor: str = "",
    ) -> None:
        span = "".join(projected[start:end])
        if _low_information(span):
            return
        if not _span_conflicts(span, expected, fragment=fragment):
            if not independent or not _unconfirmed_short_fragment(span, expected, anchor=anchor):
                return
            pending.append(
                _build_short_fragment_literal(
                    field=field,
                    expected=expected,
                    text=text,
                    start=start,
                    end=end,
                    boundaries=boundaries,
                    ungrounded_opaque=ungrounded_opaque,
                    source_texts=source_texts,
                    reason=reason,
                )
            )
            projected[start:end] = " " * (end - start)
            return
        pending.append(
            _build_grounded_literal(
                field=field,
                expected=expected,
                text=text,
                authored=authored,
                span=span,
                start=start,
                boundaries=boundaries,
                output_opaque=output_opaque,
                source_texts=source_texts,
                reason=reason,
            )
        )
        language_evidence[start:end] = " " * (end - start)
        projected[start:end] = " " * (end - start)

    # A quote with no proven embedded role is its own authored evidence.
    # Check its content even if the closing delimiter conceals a sentence boundary.
    for raw_start, raw_end in independent_quotes:
        try:
            left, right = boundaries.index(raw_start), boundaries.index(raw_end)
        except ValueError as exc:
            raise _cross_validation_error(reason) from exc
        check_span(left, right)

    # Analyze independent clauses before their containing passage, then require
    # positive authored-language evidence after excluding *provisional* literals.
    # Those exclusions become valid only if the executor confirms every item.
    for start, end in _passage_spans(authored):
        passage = authored[start:end]
        if _low_information(passage):
            continue
        clauses = [
            (start + left, start + right) for left, right in _clause_spans(passage)
            if not _low_information(passage[left:right])
        ]
        if len(clauses) > 1:
            for index, (left, right) in enumerate(clauses):
                previous = clauses[max(0, index - 1)][0]
                following = clauses[min(index + 1, len(clauses) - 1)][1]
                check_span(
                    left, right, fragment=True,
                    anchor=authored[previous:left] + " " + authored[right:following],
                )
        check_span(start, end, independent=len(clauses) <= 1)
    remaining = "".join(projected)
    if _low_information(remaining) or not _matches_language(_identify(remaining), expected):
        # Grounded literals can only be neutral. Short phrases can be authored
        # evidence if both the whole-field detector and the reviewer affirm it.
        provisional = "".join(language_evidence)
        if not pending or _low_information(provisional) or not _matches_language(
            _identify(provisional), expected
        ):
            raise _cross_validation_error(reason)
        pending = [replace(item, requires_authored_evidence=True) for item in pending]
    if pending:
        raise ContextualReviewRequired(reason, tuple(pending))
