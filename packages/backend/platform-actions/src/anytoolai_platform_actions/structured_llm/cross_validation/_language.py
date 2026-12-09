"""Local language identification for explicitly opted-in action contracts."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from enum import Enum, auto
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

from anytoolai_platform_core.actions.input_validation import LanguageSourceUnresolvedError
from langdetect.detector_factory import PROFILES_DIRECTORY, DetectorFactory
from langdetect.lang_detect_exception import LangDetectException
from lingua import ConfidenceValue, Language, LanguageDetector, LanguageDetectorBuilder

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
# Closed vocabulary: capitalization by itself does not prove an identifier.
# Unknown abbreviations remain authored/ambiguous; do not mask arbitrary prose.
_NEUTRAL_ABBREVIATIONS = frozenset(
    "UI UX PDF PPT PPTX DOC DOCX XLS XLSX CSV JSON XML HTML CSS JS TS SQL "
    "API SDK CRM CMS ERP HTTP HTTPS URL URI DNS SSL TLS TCP QA SEO SVG PNG JPG JPEG "
    "GIF WebP AWS".upper().split()
)
_ABBREVIATION_TOKEN = re.compile(
    r"(?<![\w/])[A-Za-z][A-Za-z0-9]*(?:/[A-Za-z][A-Za-z0-9]*)*(?![\w/])"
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
_QUOTED = re.compile(r'"([^"\n]+)"|“([^”\n]+)”|«([^»\n]+)»|„([^“\n]+)“')
_PASSAGE = re.compile(r"(?<=[.!?。！？])\s+|[。！？]|\n+")
# Field syntax only: an explicit name label is metadata, a bare client label
# may introduce authored speech. The captured value is not necessarily a name.
_FIELD_START = r"(?:^|(?<=[\r\n.!?;,:。！？；，：]))[^\S\r\n]*"
_FIELD_SEPARATOR = r"(?:[^\S\r\n]*[:：]|[^\S\r\n]+[-–—][^\S\r\n]+)[^\S\r\n]*"
_FIELD_END = r"(?=[^\S\r\n]*(?:$|[\r\n;,!?。！？；，]|\.(?=\s|$)))"
_CLIENT_OR_NAME_FIELD = re.compile(
    _FIELD_START
    + r"(?i:(?P<name_label>client[^\S\r\n]+name|name)"
    r"|(?P<signature_label>signature|signed)|(?P<client_label>client|клиент))"
    + _FIELD_SEPARATOR
    + r"(?P<value>[^\r\n.!?;,:。！？；，：]+)"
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


def _neutral_word(text: str, match: re.Match[str]) -> bool:
    # Bare lowercase code-like words (e.g. "all", "try") are not proof of noise.
    return (
        _KEYBOARD_RUN.fullmatch(match.group()) is not None
        or (_is_currency_code(match.group()) and match.group().isupper())
        or _amount_code(text, match)
    )


def _low_information(text: str) -> bool:
    return all(_neutral_word(text, match) for match in _WORD.finditer(text))


def _structured_data_value(token: str) -> str | None:
    value = token.rstrip(_URI_TRAILING_PUNCTUATION)
    if "://" not in value:
        return value
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme in ("http", "https") and parsed.hostname else None
    except ValueError:
        return None


def _without_neutral_identifiers(text: str, sources: tuple[str, ...]) -> str:
    """Project proven neutral data once, before passage or clause segmentation."""
    grounded_data = {
        value for source in sources for match in _STRUCTURED_DATA_TOKEN.finditer(source)
        if (value := _structured_data_value(match.group())) is not None
    }

    def data_evidence(match: re.Match[str]) -> str:
        value = _structured_data_value(match.group())
        if value is not None and value in grounded_data:
            return " " * len(value) + match.group()[len(value):]
        return match.group()

    def abbreviation_evidence(match: re.Match[str]) -> str:
        token = match.group()
        if (token.isupper() or "/" in token) and all(
            part.upper() in _NEUTRAL_ABBREVIATIONS for part in token.split("/")
        ):
            return " " * len(token)
        return token

    return _ABBREVIATION_TOKEN.sub(
        abbreviation_evidence, _STRUCTURED_DATA_TOKEN.sub(data_evidence, text)
    )


def _language_evidence(text: str) -> str:
    def remove_amount_code(match: re.Match[str]) -> str:
        # A known code next to an amount is language-neutral, regardless of case;
        # ordinary words such as "rub" elsewhere are left intact.
        return " " if _amount_code(text, match) else match.group()

    # Acronyms and mixed-case tools are not natural-language evidence.
    cleaned = _TECH_TOKEN.sub(" ", _WORD.sub(remove_amount_code, text))
    return cleaned if _WORD.search(cleaned) else text


def _source_language_evidence(text: str) -> str:
    # Keep record boundaries intact. Project each evidence value, not its
    # enclosing field, so identifier-only authored content remains unresolved.
    cleaned = _without_neutral_identifiers(text, (text,))
    return _language_evidence(_WORD.sub(
        lambda match: " " if _neutral_word(cleaned, match) else match.group(), cleaned,
    ))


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


class _SourceState(Enum):
    NO_EVIDENCE = auto()
    UNRESOLVED = auto()


_SourceEvidence = str | _SourceState
MISSING_INPUT_CATEGORIES = ("missing_task_description", "missing_profile_information")


def missing_input_only(issues: Iterable[Any]) -> bool:
    items = tuple(issues)
    return bool(items) and all(
        isinstance(issue, Mapping) and issue.get("category") in MISSING_INPUT_CATEGORIES
        for issue in items
    )


def _identify_source(text: str) -> str | None:
    cleaned = _source_language_evidence(text)
    if len(_WORD.findall(cleaned)) >= _SUBSTANTIVE_PASSAGE_WORDS:
        return _identify(cleaned)
    # A short segmented source cannot establish user language intent by
    # statistical agreement. The caller must select a language or add prose.
    letters = [char for char in cleaned if char.isalpha()]
    if len(letters) < _SUBSTANTIVE_PASSAGE_WORDS or not all(
        unicodedata.name(char, "").startswith(_UNSEGMENTED_SCRIPT_PREFIXES)
        for char in letters
    ):
        return None
    # Preserve the prior strong detector policy for unsegmented writing systems.
    scores = _detector().compute_language_confidence_values(cleaned)
    language = _decisive_primary(scores, short_passage=True)
    if language is None:
        return None
    secondary_language = "no" if language in ("nb", "nn") else language
    supported = {_primary(code) for code in _secondary_detector().get_lang_list()}
    if secondary_language in supported:
        support = sum(
            score.prob for score in _secondary_scores(cleaned)
            if _primary(score.lang) == secondary_language
        )
        if support < _SECONDARY_MIN_CONFIDENCE:
            return None
    return language


def _text_evidence(text: str) -> _SourceEvidence:
    if _low_information(text):
        return _SourceState.NO_EVIDENCE
    # Unmarked code-like words alone are ambiguous, not proof of noise or language.
    if all(_is_currency_code(word) for word in _WORD.findall(text)):
        return _SourceState.UNRESOLVED
    return _identify_source(text) or _SourceState.UNRESOLVED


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


def _unanchored_entry(
    entry: str, key: str | None, value: str,
) -> tuple[str, set[str | None]]:
    # Without a declared record, a colon can introduce a header or continue
    # prose. An independently identifiable prefix can remain prose, but an
    # unresolved prefix cannot pad an unresolved value into eligibility.
    if key is None or _low_information(value):
        return entry, set()
    prefix_language = _identify_source(key)
    return (
        entry if prefix_language is not None else value,
        {prefix_language, _identify_source(value)},
    )


def _source_evidence(text: str, fields: Mapping[str, str]) -> _SourceEvidence:
    if _low_information(text):
        return _SourceState.NO_EVIDENCE
    record = False

    def normalize_field(match: re.Match[str]) -> str:
        nonlocal record
        record = True
        if match.group("name_label") or match.group("signature_label"):
            return " "
        # Every explicit speaker boundary starts a record; retain its value.
        return "\n" + match.group("client_label") + ": " + match.group("value")

    without_duplicates = _without_context_duplicates(text, fields)
    authored = _CLIENT_OR_NAME_FIELD.sub(normalize_field, without_duplicates)
    if _low_information(authored):
        return _SourceState.NO_EVIDENCE
    entries = list(_record_entries(authored))
    has_fields = any(key is not None for _, key, _, _ in entries)
    if (
        (has_fields and (record or without_duplicates != text))
        or any(key is not None and _field_key(key) in fields for _, key, _, _ in entries)
    ):
        return _record_evidence(entries, declared_record=record, fields=fields)
    # Without a record anchor, a bare key-like word is not proof of authored
    # language or metadata. Multiword prose with a colon remains authored.
    if entries and all(
        key is not None and key.isidentifier() and _low_information(value)
        for _, key, value, _ in entries
    ):
        return _SourceState.UNRESOLVED
    evidence = _text_evidence(authored)
    if isinstance(evidence, str):
        values = []
        votes = set()
        for entry, key, value, _ in entries:
            projected, independent = _unanchored_entry(entry, key, value)
            values.append(projected)
            votes.update(independent)
            votes.add(_identify_source(entry))
        # Independently identifiable spans must agree, even when the whole
        # source would otherwise select a dominant language.
        if (
            values != [entry for entry, _, _, _ in entries]
            and _text_evidence("\n".join(values)) != evidence
        ) or votes - {None, evidence}:
            return _SourceState.UNRESOLVED
    return evidence


def source_language(
    text: str, *, field: str, allow_unresolved: bool = False,
    context_fields: Mapping[str, Any] | None = None,
    explicit: str | None = None,
) -> str | None:
    """None means positive absence of evidence, except in missing-input recovery."""
    if explicit is not None:
        if not is_supported_language(explicit):
            raise _cross_validation_error(f"language_source_unsupported:{field}")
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


def persuasive_language(context: Mapping[str, Any], constraints: Mapping[str, Any]) -> str:
    explicit = constraints.get("language")
    if explicit:
        return _primary(explicit)
    field = constraints["language_source_field"]
    source = context.get(field)
    if not isinstance(source, str):
        raise _cross_validation_error("language_source_not_string")
    recovery = constraints.get("language_recovery")
    claims = constraints.get("claims_to_avoid", [])
    # Missing-input notices are internal field guidance, never ordinary copy-ready
    # output. Both notice categories share this recovery policy.
    notice_recovery = bool(
        recovery and recovery["claim_category"] in MISSING_INPUT_CATEGORIES
        and missing_input_only(claims)
    )
    language = source_language(
        source, field=field, context_fields=context, allow_unresolved=notice_recovery,
    )
    if (
        language is None
        and recovery
        and (
            notice_recovery
            or (
                recovery["claim_category"] not in MISSING_INPUT_CATEGORIES
                and any(claim.get("category") == recovery["claim_category"] for claim in claims)
            )
        )
    ):
        recovery_field = recovery["source_field"]
        recovery_source = context.get(recovery_field)
        if not isinstance(recovery_source, str):
            raise _cross_validation_error("language_recovery_source_not_string")
        # The recovery text is a missing-task notice, never a proposal to publish.
        language = source_language(
            recovery_source, field=recovery_field, allow_unresolved=True, context_fields=context,
            explicit=recovery.get("language"),
        )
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


def _record_entries(text: str) -> Iterable[tuple[str, str | None, str, bool]]:
    for passage in _PASSAGE.split(text):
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
                yield entry, key, entry[start:], len(colons) > 1
            else:
                yield entry, None, entry, False


def _record_evidence(
    entries: Iterable[tuple[str, str | None, str, bool]],
    *, declared_record: bool, fields: Mapping[str, str],
) -> _SourceEvidence:
    candidates: list[tuple[int, bool, _SourceEvidence]] = []
    speaker_evidence: list[_SourceEvidence] = []
    independent_languages: set[str | None] = set()
    unresolved_data = False
    for entry, raw_key, field_value, inner_colon in entries:
        typed = raw_key is not None and _field_key(raw_key) in fields
        # Typed fields do not turn unknown neighbouring prose into metadata.
        labelled = raw_key is not None and (declared_record or typed)
        if (
            not labelled and raw_key is not None and raw_key.isidentifier()
            and _low_information(field_value)
        ):
            unresolved_data = True
            continue
        if labelled:
            value = field_value
        else:
            value, independent = _unanchored_entry(entry, raw_key, field_value)
            independent_languages.update(independent)
        evidence = _text_evidence(value)
        if evidence is _SourceState.NO_EVIDENCE:
            # A multiword unknown key could itself be prose. In a declared
            # record it cannot vote against a speaker, nor prove absence alone.
            unresolved_data |= labelled and not typed and not raw_key.isidentifier()
            continue
        size = len(_WORD.findall(_source_language_evidence(value)))
        field_match = _CLIENT_OR_NAME_FIELD.match(entry)
        speaker = field_match is not None and field_match.group("client_label") is not None
        if speaker:
            # A single-token bare client value may be a name or speech; never guess.
            if size <= 1 or len(value.split()) <= 1:
                evidence = _SourceState.UNRESOLVED
            if inner_colon:
                initial = field_match.group("value")
                initial_language = _identify_source(initial)
                if initial_language is None or evidence != initial_language:
                    return _SourceState.UNRESOLVED
            speaker_evidence.append(evidence)
        # Unconfirmed typed values may contradict authored prose, but cannot
        # establish the target on their own. Unknown labels do not weaken prose.
        candidates.append((size, not typed, evidence))
    if not candidates:
        return _SourceState.UNRESOLVED if unresolved_data else _SourceState.NO_EVIDENCE
    return _select_record_evidence(candidates, speaker_evidence, independent_languages)


def _select_record_evidence(
    candidates: list[tuple[int, bool, _SourceEvidence]], speaker_evidence: list[_SourceEvidence],
    independent_languages: set[str | None],
) -> _SourceEvidence:
    # Every independent speaker value must agree, not merely those whose
    # language happened to be identifiable.
    if len(speaker_evidence) > 1 and (
        _SourceState.UNRESOLVED in speaker_evidence or len(set(speaker_evidence)) > 1
    ):
        return _SourceState.UNRESOLVED
    # Every retained authored value participates, including labelled fields
    # and unconfirmed typed data. Only positive neutral evidence was excluded.
    languages = {evidence for _, _, evidence in candidates if isinstance(evidence, str)}
    languages.update(language for language in independent_languages if language is not None)
    if len(languages) != 1:
        return _SourceState.UNRESOLVED
    eligible = [(size, evidence) for size, can_select, evidence in candidates if can_select]
    if not eligible:
        return _SourceState.UNRESOLVED
    # Never promote unresolved tokens by aggregating them or letting a
    # mismatched structured value decide a target.
    longest = max(size for size, _ in eligible)
    strongest = {evidence for size, evidence in eligible if size == longest}
    language = next(iter(languages))
    return language if language in strongest else _SourceState.UNRESOLVED


def _bounded_value_pattern(values: Iterable[str]) -> re.Pattern[str]:
    joiners = re.escape("".join(sorted(_TOKEN_JOINERS)))
    alternatives = "|".join(re.escape(value) for value in sorted(values, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?<!\w[{joiners}])(?:{alternatives})(?!\w|[{joiners}]\w)")


# Closed source identity roles, not inference from titlecase or generated greetings.
_NAME_TOKEN = r"[^\W\d_]+(?:[-’'‐‑][^\W\d_]+)*"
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
            match.group("value").strip() for match in _CLIENT_OR_NAME_FIELD.finditer(source)
            if match.group("signature_label") and match.group("value").strip()
        )
        for pattern in (_DIRECT_ADDRESS, _RECIPIENT_ADDRESS):
            match = pattern.match(source)
            if match and match.group(1).casefold() not in salutations:
                names.add(match.group(1))
        lines = [line.strip() for line in source.splitlines() if line.strip()]
        if (
            len(lines) > 1 and lines[-2].rstrip(",，.!").casefold() in _SIGNOFFS
            and re.fullmatch(_NAME_TOKEN, lines[-1])
        ):
            names.add(lines[-1])
    return names


def _without_declared_names(text: str, sources: tuple[str, ...], expected: str) -> str:
    # A bare Client field is not identity evidence. Only explicit declarations
    # and source-defined address roles can ground a name.
    explicit_names = {
        match.group("value").strip()
        for source in sources for match in _CLIENT_OR_NAME_FIELD.finditer(source)
        if match.group("name_label") and match.group("value").strip()
    }
    names = explicit_names | _source_address_names(sources)
    if not names:
        return text
    evidence = list(text)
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
        if opening[end:start] in (",", "，") and (
            opening[:end].strip() in names or opening[start:next_end].strip() in names
        ):
            end = next_end
    address = opening[:end]
    pattern = _bounded_value_pattern(names)
    for match in pattern.finditer(address):
        remainder = address[:match.start()] + address[match.end():]
        if match.group() in explicit_names:
            allowed = len(_WORD.findall(remainder)) < _MIN_PASSAGE_WORDS
        else:
            # A source address role is only relevant inside a positive greeting.
            greeting = remainder.strip().strip(",，").strip().casefold()
            allowed = greeting in _ADDRESS_GREETINGS.get(expected, ())
        if allowed:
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
        # Short sentences, like clauses, can have positive cross-model evidence
        # of a mismatch even when the primary detector abstains.
        return word_count >= _SUBSTANTIVE_PASSAGE_WORDS or _brief_fragment_conflicts(span, expected)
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

    authored = _without_declared_names(
        _QUOTED.sub(remove_grounded_quote, text), source_texts, expected,
    )
    authored = _without_neutral_identifiers(authored, source_texts)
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
