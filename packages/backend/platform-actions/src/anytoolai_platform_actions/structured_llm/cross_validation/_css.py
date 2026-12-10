"""W3C CSS Syntax Level 3 tokenization and role-based authored-text extraction.

Used by HTML/Markdown language validation to separate structural CSS metadata
(font names, colors, spacing, URLs, grid identifiers, media queries, selectors)
from authored human text (comments, generated content strings, custom/unknown
string values, non-metadata attribute selectors, and malformed CSS fallbacks).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_WS_CHARS = frozenset(" \t\n")
_NON_ASCII_MIN = 0x80
_MAX_UNICODE_CODE_POINT = 0x10FFFF
_SURROGATE_MIN = 0xD800
_SURROGATE_MAX = 0xDFFF
_NON_PRINTABLE_LOW_MAX = 0x08
_NON_PRINTABLE_CTRL_MIN = 0x0E
_NON_PRINTABLE_CTRL_MAX = 0x1F
_MAX_OPENTYPE_TAG_LEN = 4
_IMPORTANT_TOKEN_COUNT = 2
_MIN_DECLARATION_NODES = 3

_CSS_PROPERTY_NAME = re.compile(r"^(?:--[A-Za-z0-9_-]+|-?[A-Za-z][A-Za-z0-9-]*)$")
_ASCII_IDENT_TOKEN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:-]*$")
_LOCALE_TOKEN = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")

_FONT_FAMILY_PROPERTIES = frozenset({"font-family", "font"})
_FONT_TAG_PROPERTIES = frozenset(
    {"font-feature-settings", "font-variation-settings", "font-language-override"}
)
_GRID_AREA_PROPERTIES = frozenset({"grid-template-areas", "grid-template", "grid"})
_VALUE_DELIMS = frozenset({",", "/", "+", "-", "*"})
_SELECTOR_DELIMS = frozenset({".", ",", ">", "+", "~", "*", ":", "|", "/", "-", "&"})
_PRELUDE_DELIMS = frozenset({",", ":", "/", ">", "<", "=", "+", "-", "*", ".", "#", "(", ")"})
_ATTR_OPERATORS = frozenset({"=", "~=", "|=", "^=", "$=", "*="})

_DECLARATION_AT_RULES = frozenset(
    {"font-face", "page", "counter-style", "property", "font-palette-values", "position-try"}
)
_NESTED_RULE_AT_RULES = frozenset(
    {
        "media",
        "supports",
        "layer",
        "container",
        "scope",
        "document",
        "starting-style",
        "keyframes",
        "-webkit-keyframes",
        "-moz-keyframes",
    }
)
_CLOSE_FOR = {"(": ")", "[": "]", "{": "}"}
_CLOSERS = frozenset(_CLOSE_FOR.values())


@dataclass(frozen=True, slots=True)
class _CssToken:
    kind: str
    value: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _CssFunction:
    name: str
    items: tuple[_CssNode, ...]
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _CssBlock:
    open_char: str
    items: tuple[_CssNode, ...]
    start: int
    end: int


type _CssNode = _CssToken | _CssFunction | _CssBlock


def _preprocess_css(value: str) -> str:
    return (
        value.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\f", "\n")
        .replace("\x00", "\ufffd")
    )


def _is_ident_start(char: str) -> bool:
    return (
        ("a" <= char <= "z")
        or ("A" <= char <= "Z")
        or char == "_"
        or ord(char) >= _NON_ASCII_MIN
    )


def _is_ident_char(char: str) -> bool:
    return _is_ident_start(char) or ("0" <= char <= "9") or char == "-"


def _is_valid_escape(text: str, pos: int) -> bool:
    return pos + 1 < len(text) and text[pos] == "\\" and text[pos + 1] != "\n"


def _is_non_printable_url_char(char: str) -> bool:
    code = ord(char)
    return (
        code <= _NON_PRINTABLE_LOW_MAX
        or char == "\x0b"
        or _NON_PRINTABLE_CTRL_MIN <= code <= _NON_PRINTABLE_CTRL_MAX
        or char == "\x7f"
    )


def _would_start_ident(text: str, pos: int) -> bool:
    if pos >= len(text):
        return False
    char = text[pos]
    if _is_ident_start(char):
        return True
    if char == "-":
        if pos + 1 >= len(text):
            return False
        nxt = text[pos + 1]
        return _is_ident_start(nxt) or nxt == "-" or _is_valid_escape(text, pos + 1)
    return char == "\\" and _is_valid_escape(text, pos)


def _would_start_number(text: str, pos: int) -> bool:
    length = len(text)
    if pos >= length:
        return False
    char = text[pos]
    if "0" <= char <= "9":
        return True
    if char in "+-":
        if pos + 1 >= length:
            return False
        nxt = text[pos + 1]
        return ("0" <= nxt <= "9") or (
            nxt == "." and pos + 2 < length and "0" <= text[pos + 2] <= "9"
        )
    return char == "." and pos + 1 < length and "0" <= text[pos + 1] <= "9"


def _consume_escape(text: str, pos: int) -> tuple[str, int]:
    length = len(text)
    pos += 1
    if pos >= length:
        return "\ufffd", pos
    if text[pos] in _HEX_DIGITS:
        hex_end = pos
        limit = min(pos + 6, length)
        while hex_end < limit and text[hex_end] in _HEX_DIGITS:
            hex_end += 1
        code_point = int(text[pos:hex_end], 16)
        pos = hex_end
        if pos < length and text[pos] in _WS_CHARS:
            pos += 1
        if (
            code_point == 0
            or code_point > _MAX_UNICODE_CODE_POINT
            or _SURROGATE_MIN <= code_point <= _SURROGATE_MAX
        ):
            return "\ufffd", pos
        return chr(code_point), pos
    return text[pos], pos + 1


def _consume_ident(text: str, pos: int) -> tuple[str, int]:
    length = len(text)
    chars: list[str] = []
    while pos < length:
        char = text[pos]
        if _is_ident_char(char):
            chars.append(char)
            pos += 1
        elif _is_valid_escape(text, pos):
            decoded, pos = _consume_escape(text, pos)
            chars.append(decoded)
        else:
            break
    return "".join(chars), pos


def _consume_number(text: str, pos: int) -> tuple[str, int]:
    length = len(text)
    start = pos
    if pos < length and text[pos] in "+-":
        pos += 1
    while pos < length and "0" <= text[pos] <= "9":
        pos += 1
    if pos + 1 < length and text[pos] == "." and "0" <= text[pos + 1] <= "9":
        pos += 2
        while pos < length and "0" <= text[pos] <= "9":
            pos += 1
    if pos < length and text[pos] in "eE":
        exp = pos + 1
        if exp < length and text[exp] in "+-":
            exp += 1
        if exp < length and "0" <= text[exp] <= "9":
            pos = exp + 1
            while pos < length and "0" <= text[pos] <= "9":
                pos += 1
    return text[start:pos], pos


def _consume_string(text: str, pos: int) -> tuple[_CssToken, int]:
    start = pos
    quote = text[pos]
    pos += 1
    length = len(text)
    chars: list[str] = []
    while pos < length:
        char = text[pos]
        if char == quote:
            return _CssToken("string", "".join(chars), start, pos + 1), pos + 1
        if char == "\n":
            return _CssToken("bad-string", text[start:pos], start, pos), pos
        if char == "\\":
            if pos + 1 >= length:
                return _CssToken("bad-string", text[start:length], start, length), length
            if text[pos + 1] == "\n":
                pos += 2
            else:
                decoded, pos = _consume_escape(text, pos)
                chars.append(decoded)
        else:
            chars.append(char)
            pos += 1
    return _CssToken("bad-string", text[start:length], start, length), length


def _consume_bad_url_remnants(text: str, pos: int) -> int:
    length = len(text)
    while pos < length:
        char = text[pos]
        if char == ")":
            return pos + 1
        if _is_valid_escape(text, pos):
            _, pos = _consume_escape(text, pos)
        else:
            pos += 1
    return pos


def _consume_unquoted_url(text: str, start: int, pos: int) -> tuple[_CssToken, int]:
    length = len(text)
    while pos < length and text[pos] in _WS_CHARS:
        pos += 1
    chars: list[str] = []
    while pos < length:
        char = text[pos]
        if char == ")":
            return _CssToken("url", "".join(chars), start, pos + 1), pos + 1
        if char in _WS_CHARS:
            while pos < length and text[pos] in _WS_CHARS:
                pos += 1
            if pos < length and text[pos] == ")":
                return _CssToken("url", "".join(chars), start, pos + 1), pos + 1
            end = _consume_bad_url_remnants(text, pos)
            return _CssToken("bad-url", text[start:end], start, end), end
        if char in "\"'(" or _is_non_printable_url_char(char):
            end = _consume_bad_url_remnants(text, pos)
            return _CssToken("bad-url", text[start:end], start, end), end
        if char == "\\":
            if _is_valid_escape(text, pos):
                decoded, pos = _consume_escape(text, pos)
                chars.append(decoded)
            else:
                end = _consume_bad_url_remnants(text, pos)
                return _CssToken("bad-url", text[start:end], start, end), end
        else:
            chars.append(char)
            pos += 1
    return _CssToken("bad-url", text[start:length], start, length), length


def _consume_ident_like(text: str, start: int) -> tuple[_CssToken, int]:
    length = len(text)
    name, pos = _consume_ident(text, start)
    if pos < length and text[pos] == "(":
        if name.lower() == "url":
            peek = pos + 1
            while peek < length and text[peek] in _WS_CHARS:
                peek += 1
            if peek < length and text[peek] in "\"'":
                return _CssToken("function", name, start, pos + 1), pos + 1
            return _consume_unquoted_url(text, start, pos + 1)
        return _CssToken("function", name, start, pos + 1), pos + 1
    return _CssToken("ident", name, start, pos), pos


def _consume_numeric_token(text: str, start: int) -> tuple[_CssToken, int]:
    length = len(text)
    num, pos = _consume_number(text, start)
    if _would_start_ident(text, pos):
        unit, pos = _consume_ident(text, pos)
        return _CssToken("dimension", unit, start, pos), pos
    if pos < length and text[pos] == "%":
        return _CssToken("percentage", num, start, pos + 1), pos + 1
    return _CssToken("number", num, start, pos), pos


def _consume_comment(text: str, pos: int) -> tuple[_CssToken, int]:
    end = text.find("*/", pos + 2)
    if end == -1:
        return _CssToken("comment", text[pos + 2 :], pos, len(text)), len(text)
    return _CssToken("comment", text[pos + 2 : end], pos, end + 2), end + 2


def _next_token(text: str, pos: int) -> tuple[_CssToken, int]:
    length = len(text)
    char = text[pos]
    if char == "/" and pos + 1 < length and text[pos + 1] == "*":
        result = _consume_comment(text, pos)
    elif char in _WS_CHARS:
        end = pos + 1
        while end < length and text[end] in _WS_CHARS:
            end += 1
        result = (_CssToken("ws", text[pos:end], pos, end), end)
    elif char in "\"'":
        result = _consume_string(text, pos)
    elif char == "#" and pos + 1 < length and (
        _is_ident_char(text[pos + 1]) or _is_valid_escape(text, pos + 1)
    ):
        name, end = _consume_ident(text, pos + 1)
        result = (_CssToken("hash", name, pos, end), end)
    elif char == "@" and _would_start_ident(text, pos + 1):
        name, end = _consume_ident(text, pos + 1)
        result = (_CssToken("at-keyword", name, pos, end), end)
    elif _would_start_number(text, pos):
        result = _consume_numeric_token(text, pos)
    elif _would_start_ident(text, pos):
        result = _consume_ident_like(text, pos)
    else:
        result = (_CssToken("delim", char, pos, pos + 1), pos + 1)
    return result


def _tokenize_css(text: str) -> list[_CssToken]:
    tokens: list[_CssToken] = []
    pos = 0
    length = len(text)
    while pos < length:
        token, pos = _next_token(text, pos)
        tokens.append(token)
    return tokens


def _parse_component_values(
    tokens: Sequence[_CssToken],
) -> tuple[tuple[_CssNode, ...] | None, list[str]]:
    comments: list[str] = []
    stack: list[tuple[str, str | None, int, list[_CssNode]]] = [("", None, 0, [])]
    malformed = False
    for token in tokens:
        if token.kind == "comment":
            comments.append(token.value)
            continue
        if token.kind in ("bad-string", "bad-url"):
            malformed = True
            continue
        if token.kind == "function":
            stack.append((")", token.value, token.start, []))
            continue
        if token.kind == "delim" and token.value in _CLOSE_FOR:
            stack.append((_CLOSE_FOR[token.value], token.value, token.start, []))
            continue
        if token.kind == "delim" and token.value in _CLOSERS:
            if len(stack) == 1 or stack[-1][0] != token.value:
                malformed = True
                continue
            _, opener, start, items = stack.pop()
            if opener in _CLOSE_FOR:
                node: _CssNode = _CssBlock(opener, tuple(items), start, token.end)
            else:
                assert opener is not None
                node = _CssFunction(opener, tuple(items), start, token.end)
            stack[-1][3].append(node)
            continue
        stack[-1][3].append(token)
    if malformed or len(stack) != 1:
        return None, comments
    return tuple(stack[0][3]), comments


def _is_token(node: _CssNode, kind: str, value: str | None = None) -> bool:
    return isinstance(node, _CssToken) and node.kind == kind and (
        value is None or node.value == value
    )


def _trim_ws(nodes: Sequence[_CssNode]) -> tuple[_CssNode, ...]:
    start = 0
    end = len(nodes)
    while start < end and _is_token(nodes[start], "ws"):
        start += 1
    while end > start and _is_token(nodes[end - 1], "ws"):
        end -= 1
    return tuple(nodes[start:end])


def _is_valid_css_url(value: str) -> bool:
    return bool(value) and not any(char.isspace() for char in value)


def _is_grid_area_template(value: str) -> bool:
    tokens = value.split()
    return bool(tokens) and all(
        token == "." or _ASCII_IDENT_TOKEN.fullmatch(token) is not None for token in tokens
    )


def _is_property_syntax(value: str) -> bool:
    stripped = value.strip()
    return bool(stripped) and stripped.isascii() and (
        stripped == "*" or ("<" in stripped and ">" in stripped)
    )


def _is_metadata_string(
    value: str, *, prop: str | None, at_rule: str | None, in_func: str | None
) -> bool:
    if in_func == "url":
        return _is_valid_css_url(value)
    if prop == "src" and in_func in ("local", "format", "tech"):
        return ("\n" not in value) if in_func == "local" else (
            _ASCII_IDENT_TOKEN.fullmatch(value) is not None
        )
    if in_func not in (None, "var"):
        return False
    return (
        (prop in _FONT_FAMILY_PROPERTIES and "\n" not in value)
        or (
            prop in _FONT_TAG_PROPERTIES
            and 1 <= len(value) <= _MAX_OPENTYPE_TAG_LEN
            and value.isascii()
        )
        or (prop in _GRID_AREA_PROPERTIES and _is_grid_area_template(value))
        or (prop == "syntax" and at_rule == "property" and _is_property_syntax(value))
    )


def _inspect_value_token(
    node: _CssToken,
    *,
    prop: str | None,
    at_rule: str | None,
    in_func: str | None,
    authored: list[str],
) -> bool:
    kind = node.kind
    if kind in ("ws", "number", "percentage"):
        return True
    if kind in ("dimension", "hash", "ident"):
        return node.value.isascii()
    if kind == "url":
        if not _is_valid_css_url(node.value):
            authored.append(node.value)
        return True
    if kind == "delim":
        return (
            node.value in _VALUE_DELIMS
            or (node.value == "?" and prop == "unicode-range")
            or (node.value == "|" and in_func == "attr")
        )
    if kind == "string":
        if not _is_metadata_string(node.value, prop=prop, at_rule=at_rule, in_func=in_func):
            authored.append(node.value)
        return True
    return False


def _inspect_src_function(
    inner: tuple[_CssNode, ...],
    *,
    func: str,
    prop: str | None,
    at_rule: str | None,
    authored: list[str],
) -> bool:
    if len(inner) != 1 or not isinstance(inner[0], _CssToken):
        return False
    token = inner[0]
    if token.kind == "ident":
        return token.value.isascii()
    if token.kind == "string":
        if not _is_metadata_string(token.value, prop=prop, at_rule=at_rule, in_func=func):
            authored.append(token.value)
        return True
    return False


def _inspect_value_function(
    node: _CssFunction,
    *,
    prop: str | None,
    at_rule: str | None,
    authored: list[str],
) -> bool:
    if not node.name.isascii():
        return False
    func = node.name.lower()
    inner = _trim_ws(node.items)
    if func == "url":
        if len(inner) != 1 or not _is_token(inner[0], "string"):
            return False
        assert isinstance(inner[0], _CssToken)
        if not _is_valid_css_url(inner[0].value):
            authored.append(inner[0].value)
        return True
    if func in ("local", "format", "tech") and prop == "src":
        return _inspect_src_function(
            inner, func=func, prop=prop, at_rule=at_rule, authored=authored
        )
    child_prop = prop if func == "var" else None
    return _inspect_value_nodes(
        node.items, prop=child_prop, at_rule=at_rule, in_func=func, authored=authored
    )


def _inspect_value_block(
    node: _CssBlock,
    *,
    prop: str | None,
    at_rule: str | None,
    in_func: str | None,
    authored: list[str],
) -> bool:
    if node.open_char == "(":
        return _inspect_value_nodes(
            node.items, prop=prop, at_rule=at_rule, in_func=in_func, authored=authored
        )
    if node.open_char == "[":
        # CSS Grid named lines: `[main-start main-end]`.
        return all(
            isinstance(item, _CssToken)
            and (item.kind == "ws" or (item.kind == "ident" and item.value.isascii()))
            for item in node.items
        )
    return False


def _inspect_value_nodes(
    nodes: Sequence[_CssNode],
    *,
    prop: str | None,
    at_rule: str | None,
    in_func: str | None,
    authored: list[str],
) -> bool:
    """Inspect CSS declaration value nodes by semantic role."""
    for node in nodes:
        if isinstance(node, _CssToken):
            ok = _inspect_value_token(
                node, prop=prop, at_rule=at_rule, in_func=in_func, authored=authored
            )
        elif isinstance(node, _CssFunction):
            ok = _inspect_value_function(node, prop=prop, at_rule=at_rule, authored=authored)
        else:
            ok = _inspect_value_block(
                node, prop=prop, at_rule=at_rule, in_func=in_func, authored=authored
            )
        if not ok:
            return False
    return True


def _strip_important(nodes: tuple[_CssNode, ...]) -> tuple[_CssNode, ...]:
    non_ws = [index for index, node in enumerate(nodes) if not _is_token(node, "ws")]
    if len(non_ws) >= _IMPORTANT_TOKEN_COUNT:
        bang = nodes[non_ws[-2]]
        word = nodes[non_ws[-1]]
        if (
            _is_token(bang, "delim", "!")
            and isinstance(word, _CssToken)
            and word.kind == "ident"
            and word.value.lower() == "important"
        ):
            return _trim_ws(nodes[: non_ws[-2]])
    return nodes


def _extract_declaration_parts(
    nodes: Sequence[_CssNode],
    raw: str,
    *,
    at_rule: str | None,
    authored: list[str],
) -> None:
    trimmed = _trim_ws(nodes)
    if not trimmed:
        return
    start, end = trimmed[0].start, trimmed[-1].end
    if (
        len(trimmed) < _MIN_DECLARATION_NODES
        or not isinstance(trimmed[0], _CssToken)
        or trimmed[0].kind != "ident"
        or _CSS_PROPERTY_NAME.fullmatch(trimmed[0].value) is None
    ):
        authored.append(raw[start:end])
        return
    prop = trimmed[0].value.lower()
    colon_index = 1
    while colon_index < len(trimmed) and _is_token(trimmed[colon_index], "ws"):
        colon_index += 1
    if colon_index >= len(trimmed) or not _is_token(trimmed[colon_index], "delim", ":"):
        authored.append(raw[start:end])
        return
    value_nodes = _strip_important(_trim_ws(trimmed[colon_index + 1 :]))
    if not value_nodes:
        authored.append(raw[start:end])
        return
    local_authored: list[str] = []
    if _inspect_value_nodes(
        value_nodes, prop=prop, at_rule=at_rule, in_func=None, authored=local_authored
    ):
        authored.extend(local_authored)
    else:
        authored.append(raw[start:end])


def _extract_declaration_list_parts(
    nodes: Sequence[_CssNode],
    raw: str,
    *,
    at_rule: str | None,
    allow_nested_rules: bool,
    is_markup_metadata: Callable[[str, str], bool],
    authored: list[str],
) -> None:
    index = 0
    length = len(nodes)
    while index < length:
        if _is_token(nodes[index], "ws") or _is_token(nodes[index], "delim", ";"):
            index += 1
            continue
        if allow_nested_rules and _is_token(nodes[index], "at-keyword"):
            index = _consume_at_rule(
                nodes, index, raw, is_markup_metadata=is_markup_metadata, authored=authored
            )
            continue
        segment_start = index
        saw_block = False
        while index < length:
            node = nodes[index]
            if _is_token(node, "delim", ";"):
                break
            if allow_nested_rules and isinstance(node, _CssBlock) and node.open_char == "{":
                saw_block = True
                index += 1
                break
            index += 1
        segment = nodes[segment_start:index]
        if index < length and _is_token(nodes[index], "delim", ";"):
            index += 1
        if saw_block:
            _extract_qualified_rule_parts(
                segment[:-1],
                segment[-1],
                raw,
                is_markup_metadata=is_markup_metadata,
                authored=authored,
            )
        else:
            _extract_declaration_parts(segment, raw, at_rule=at_rule, authored=authored)


def _parse_attr_matcher(tokens: Sequence[_CssNode]) -> tuple[str, int] | None:
    if len(tokens) < _MIN_DECLARATION_NODES or not isinstance(tokens[1], _CssToken):
        return None
    if tokens[1].kind != "delim":
        return None
    if tokens[1].value == "=":
        return "=", 2
    if (
        len(tokens) > _MIN_DECLARATION_NODES
        and _is_token(tokens[2], "delim", "=")
        and (tokens[1].value + "=") in _ATTR_OPERATORS
    ):
        return tokens[1].value + "=", 3
    return None


def _inspect_attribute_selector(
    items: Sequence[_CssNode],
    raw: str,
    start: int,
    end: int,
    *,
    is_markup_metadata: Callable[[str, str], bool],
    authored: list[str],
) -> None:
    tokens = [item for item in items if not _is_token(item, "ws")]
    if (
        not tokens
        or not isinstance(tokens[0], _CssToken)
        or tokens[0].kind != "ident"
        or not tokens[0].value.isascii()
    ):
        authored.append(raw[start:end])
        return
    if len(tokens) == 1:
        return
    parsed_op = _parse_attr_matcher(tokens)
    if parsed_op is None:
        authored.append(raw[start:end])
        return
    _, val_index = parsed_op
    val_node = tokens[val_index]
    rest = tokens[val_index + 1 :]
    valid_flag = not rest or (
        len(rest) == 1
        and isinstance(rest[0], _CssToken)
        and rest[0].kind == "ident"
        and rest[0].value.lower() in ("i", "s")
    )
    if (
        not valid_flag
        or not isinstance(val_node, _CssToken)
        or val_node.kind not in ("string", "ident")
    ):
        authored.append(raw[start:end])
        return
    if not is_markup_metadata(tokens[0].value.lower(), val_node.value):
        authored.append(val_node.value)


def _inspect_lang_pseudo(items: Sequence[_CssNode], authored: list[str]) -> bool:
    for item in items:
        if _is_token(item, "ws") or _is_token(item, "delim", ","):
            continue
        if isinstance(item, _CssToken) and item.kind in ("ident", "string"):
            if _LOCALE_TOKEN.fullmatch(item.value) is None:
                authored.append(item.value)
            continue
        return False
    return True


def _inspect_selector_nodes(
    nodes: Sequence[_CssNode],
    raw: str,
    *,
    is_markup_metadata: Callable[[str, str], bool],
    authored: list[str],
) -> bool:
    for node in nodes:
        if isinstance(node, _CssToken):
            ok = (
                node.kind in ("ws", "number", "percentage")
                or (node.kind in ("ident", "hash", "dimension") and node.value.isascii())
                or (node.kind == "delim" and node.value in _SELECTOR_DELIMS)
            )
            if not ok:
                return False
        elif isinstance(node, _CssBlock):
            if node.open_char != "[":
                return False
            _inspect_attribute_selector(
                node.items,
                raw,
                node.start,
                node.end,
                is_markup_metadata=is_markup_metadata,
                authored=authored,
            )
        else:
            if not node.name.isascii():
                return False
            child_ok = (
                _inspect_lang_pseudo(node.items, authored)
                if node.name.lower() == "lang"
                else _inspect_selector_nodes(
                    node.items, raw, is_markup_metadata=is_markup_metadata, authored=authored
                )
            )
            if not child_ok:
                return False
    return True


def _inspect_prelude_token(node: _CssToken, authored: list[str]) -> bool:
    if node.kind in ("ws", "number", "percentage"):
        return True
    if node.kind in ("ident", "hash", "dimension"):
        return node.value.isascii()
    if node.kind == "delim":
        return node.value in _PRELUDE_DELIMS
    if node.kind == "url":
        if not _is_valid_css_url(node.value):
            authored.append(node.value)
        return True
    if node.kind == "string":
        authored.append(node.value)
        return True
    return False


def _inspect_prelude_nodes(nodes: Sequence[_CssNode], authored: list[str]) -> bool:
    for node in nodes:
        if isinstance(node, _CssToken):
            if not _inspect_prelude_token(node, authored):
                return False
        elif isinstance(node, _CssFunction):
            if not node.name.isascii():
                return False
            if node.name.lower() == "url":
                inner = _trim_ws(node.items)
                if len(inner) != 1 or not _is_token(inner[0], "string"):
                    return False
                assert isinstance(inner[0], _CssToken)
                if not _is_valid_css_url(inner[0].value):
                    authored.append(inner[0].value)
            elif not _inspect_prelude_nodes(node.items, authored):
                return False
        elif node.open_char != "(" or not _inspect_prelude_nodes(node.items, authored):
            return False
    return True


def _extract_qualified_rule_parts(
    prelude: Sequence[_CssNode],
    block: _CssNode,
    raw: str,
    *,
    is_markup_metadata: Callable[[str, str], bool],
    authored: list[str],
) -> None:
    trimmed_prelude = _trim_ws(prelude)
    if not trimmed_prelude or not isinstance(block, _CssBlock) or block.open_char != "{":
        start = trimmed_prelude[0].start if trimmed_prelude else block.start
        authored.append(raw[start : block.end])
        return
    local_selector: list[str] = []
    if _inspect_selector_nodes(
        trimmed_prelude, raw, is_markup_metadata=is_markup_metadata, authored=local_selector
    ):
        authored.extend(local_selector)
    else:
        authored.append(raw[trimmed_prelude[0].start : trimmed_prelude[-1].end])
    _extract_declaration_list_parts(
        block.items,
        raw,
        at_rule=None,
        allow_nested_rules=True,
        is_markup_metadata=is_markup_metadata,
        authored=authored,
    )


def _inspect_import_at_rule(
    prelude: tuple[_CssNode, ...],
    block: _CssBlock | None,
    raw_rule: str,
    authored: list[str],
) -> None:
    if block is not None or not prelude:
        authored.append(raw_rule)
        return
    first = prelude[0]
    local_authored: list[str] = []
    valid_target = False
    if isinstance(first, _CssToken) and first.kind in ("string", "url"):
        valid_target = True
        if not _is_valid_css_url(first.value):
            local_authored.append(first.value)
    elif isinstance(first, _CssFunction) and first.name.lower() == "url":
        inner = _trim_ws(first.items)
        if len(inner) == 1 and _is_token(inner[0], "string"):
            assert isinstance(inner[0], _CssToken)
            valid_target = True
            if not _is_valid_css_url(inner[0].value):
                local_authored.append(inner[0].value)
    if valid_target and _inspect_prelude_nodes(prelude[1:], local_authored):
        authored.extend(local_authored)
    else:
        authored.append(raw_rule)


def _inspect_block_at_rule(
    at_name: str,
    prelude: tuple[_CssNode, ...],
    block: _CssBlock,
    raw: str,
    *,
    is_markup_metadata: Callable[[str, str], bool],
    authored: list[str],
) -> None:
    local_prelude: list[str] = []
    if _inspect_prelude_nodes(prelude, local_prelude):
        authored.extend(local_prelude)
    elif prelude:
        authored.append(raw[prelude[0].start : prelude[-1].end])
    if at_name in _DECLARATION_AT_RULES:
        _extract_declaration_list_parts(
            block.items,
            raw,
            at_rule=at_name,
            allow_nested_rules=(at_name == "page"),
            is_markup_metadata=is_markup_metadata,
            authored=authored,
        )
    else:
        _extract_stylesheet_nodes(
            block.items, raw, is_markup_metadata=is_markup_metadata, authored=authored
        )


def _consume_at_rule(
    nodes: Sequence[_CssNode],
    index: int,
    raw: str,
    *,
    is_markup_metadata: Callable[[str, str], bool],
    authored: list[str],
) -> int:
    head = nodes[index]
    assert isinstance(head, _CssToken) and head.kind == "at-keyword"
    start = head.start
    at_name = head.value.lower()
    cursor = index + 1
    prelude: list[_CssNode] = []
    block: _CssBlock | None = None
    end: int | None = None
    while cursor < len(nodes):
        node = nodes[cursor]
        if _is_token(node, "delim", ";"):
            end = node.end
            cursor += 1
            break
        if isinstance(node, _CssBlock) and node.open_char == "{":
            block = node
            end = node.end
            cursor += 1
            break
        prelude.append(node)
        cursor += 1
    if end is None or not head.value.isascii():
        fallback_end = nodes[cursor - 1].end if cursor > index else head.end
        authored.append(raw[start:fallback_end])
        return cursor
    raw_rule = raw[start:end]
    trimmed = _trim_ws(prelude)
    if at_name == "charset":
        valid_charset = (
            block is None
            and len(trimmed) == 1
            and isinstance(trimmed[0], _CssToken)
            and trimmed[0].kind == "string"
            and _ASCII_IDENT_TOKEN.fullmatch(trimmed[0].value) is not None
        )
        if not valid_charset:
            authored.append(raw_rule)
    elif at_name == "import":
        _inspect_import_at_rule(trimmed, block, raw_rule, authored)
    elif block is not None and (
        at_name in _DECLARATION_AT_RULES or at_name in _NESTED_RULE_AT_RULES
    ):
        _inspect_block_at_rule(
            at_name, trimmed, block, raw, is_markup_metadata=is_markup_metadata, authored=authored
        )
    elif at_name == "layer" and block is None and _inspect_prelude_nodes(trimmed, authored):
        pass
    else:
        authored.append(raw_rule)
    return cursor


def _extract_stylesheet_nodes(
    nodes: Sequence[_CssNode],
    raw: str,
    *,
    is_markup_metadata: Callable[[str, str], bool],
    authored: list[str],
) -> None:
    index = 0
    length = len(nodes)
    while index < length:
        node = nodes[index]
        if _is_token(node, "ws"):
            index += 1
            continue
        if _is_token(node, "at-keyword"):
            index = _consume_at_rule(
                nodes, index, raw, is_markup_metadata=is_markup_metadata, authored=authored
            )
            continue
        rule_start = index
        block: _CssBlock | None = None
        while index < length:
            current = nodes[index]
            if isinstance(current, _CssBlock) and current.open_char == "{":
                block = current
                index += 1
                break
            if _is_token(current, "delim", ";"):
                index += 1
                break
            index += 1
        if block is None:
            authored.append(raw[nodes[rule_start].start : nodes[index - 1].end])
            continue
        _extract_qualified_rule_parts(
            nodes[rule_start : index - 1],
            block,
            raw,
            is_markup_metadata=is_markup_metadata,
            authored=authored,
        )


def _malformed_fallback(raw: str, tokens: Sequence[_CssToken]) -> tuple[str, ...]:
    # Retain raw CSS plus any already-decoded strings/comments so CSS escapes
    # before a trailing syntax error cannot bypass language validation.
    parts = [raw]
    for token in tokens:
        if token.kind in ("string", "comment") and token.value.strip():
            parts.append(token.value)
    return tuple(dict.fromkeys(parts))


def style_attribute_language_parts(
    value: str, *, is_markup_metadata: Callable[[str, str], bool]
) -> tuple[str, ...]:
    """Extract authored text from an inline HTML `style` attribute."""
    normalized = _preprocess_css(value)
    if not normalized.strip():
        return ()
    tokens = _tokenize_css(normalized)
    nodes, comments = _parse_component_values(tokens)
    if nodes is None:
        return _malformed_fallback(normalized, tokens)
    authored: list[str] = [comment for comment in comments if comment.strip()]
    _extract_declaration_list_parts(
        nodes,
        normalized,
        at_rule=None,
        allow_nested_rules=False,
        is_markup_metadata=is_markup_metadata,
        authored=authored,
    )
    return tuple(part for part in authored if part.strip())


def stylesheet_language_parts(
    value: str, *, is_markup_metadata: Callable[[str, str], bool]
) -> tuple[str, ...]:
    """Extract authored text from a CSS `<style>` stylesheet block."""
    normalized = _preprocess_css(value)
    if not normalized.strip():
        return ()
    tokens = _tokenize_css(normalized)
    nodes, comments = _parse_component_values(tokens)
    if nodes is None:
        return _malformed_fallback(normalized, tokens)
    authored: list[str] = [comment for comment in comments if comment.strip()]
    _extract_stylesheet_nodes(
        nodes, normalized, is_markup_metadata=is_markup_metadata, authored=authored
    )
    return tuple(part for part in authored if part.strip())
