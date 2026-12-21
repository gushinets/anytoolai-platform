#!/usr/bin/env python3
from __future__ import annotations

import os
import re
import sys

LINEAR_ISSUE_KEY = r"(?:DEV|ANY)-[1-9][0-9]*"
PR_INLINE_PATTERN = re.compile(r"<!--|`+")
PR_QUOTE = re.compile(r" {0,3}>[ \t]?")
PR_LIST_ITEM = re.compile(r" {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?: {1,4}(?! )|[ \t])")
PR_LINK_TITLE = r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?[ \t]*"""
PR_DEFINITION = re.compile(
    r" {0,3}\[([^\[\]\n]{1,999})\]:[ \t]*(<[^<>\n]+>|[^\s<>]+)" + PR_LINK_TITLE
)
PR_LINK = re.compile(
    r"(?P<image>!?)\[(?P<label>[^\[\]\n]*)\]"
    r"(?:\([ \t]*(?P<target><[^<>\n]*>|[^\s<>)]+)" + PR_LINK_TITLE + r"\)"
    r"|\[(?P<ref>[^\[\]\n]*)\])?"
)
TITLE_PATTERN = re.compile(rf"^({LINEAR_ISSUE_KEY}) - \S.*$")
LINEAR_SECTION_PATTERN = re.compile(
    r"^ {0,3}## Linear issue[ \t]*(?:\n|\Z)(?P<content>.*?)(?=(?:^ {0,3}#{1,2}(?:[ \t]|$))|\Z)",
    re.MULTILINE | re.DOTALL,
)
FENCE_PATTERN = re.compile(r" {0,3}(`{3,}|~{3,})")
LINEAR_URL_PATTERN = re.compile(
    rf"https://linear\.app/paveldik/issue/({LINEAR_ISSUE_KEY})(?:/[A-Za-z0-9_-]+)?/?"
)


class MetadataError(ValueError):
    pass


def _next_pr_marker(line: str, start: int) -> tuple[int, int, bool]:
    """Return the next comment opener or code span, or the end of the line."""
    for marker in PR_INLINE_PATTERN.finditer(line, start):
        if marker[0] == "<!--":
            return marker.start(), marker.end(), True
        # Compare whole backtick runs once. A partial closing run leaves the text visible.
        close = line.find("`", marker.end())
        if close == -1:
            continue
        end = close + len(marker[0])
        if line.startswith(marker[0], close) and not line.startswith("`", end):
            return marker.start(), end, False
    return len(line), len(line), False


def _visible_pr_text(line: str, in_comment: bool, in_paragraph: bool) -> tuple[str, bool]:
    """Mask comments and paired code spans without joining adjacent URLs."""
    # An indented code block cannot interrupt a paragraph.
    if not (in_comment or in_paragraph) and re.match(r" {4}| {0,3}\t", line):
        return "", False
    visible: list[str] = []
    start = 0
    while start < len(line):
        if in_comment:
            end = line.find("-->", start)
            if end == -1:
                break
            start = end + 3
            in_comment = False
        else:
            before, end, in_comment = _next_pr_marker(line, start)
            visible.append(line[start:before])
            if end > before and not in_comment:
                # A completed span forms a paragraph but cannot open another span.
                visible.append("\ufffc")
            start = end
    return " ".join(visible), in_comment


def _pr_quote_content(line: str, limit: int | None) -> tuple[int, str]:
    """Inside code or a comment, only consume markers of the enclosing quote."""
    depth = start = 0
    while depth != limit and (marker := PR_QUOTE.match(line, start)):
        depth += 1
        start = marker.end()
    return depth, line[start:]


def _pr_block_content(
    line: str, quote_depth: int, indent: int, literal: bool
) -> tuple[int, int, str]:
    """Measure code indentation relative to the enclosing list item."""
    depth, line = _pr_quote_content(line, quote_depth if literal else None)
    if depth != quote_depth or (line.strip() and not line.startswith(" " * indent)):
        indent = 0
        literal = False
    if not literal and (item := PR_LIST_ITEM.match(line, indent)):
        # Keep the outer margin for later siblings of a nested item.
        return depth, indent or item.end(), line[item.end() :]
    return depth, indent, line[indent:]


def _pr_fence(line: str, fence: str) -> str:
    marker = FENCE_PATTERN.match(line)
    if not marker:
        return fence
    run = marker[1]
    rest = line[marker.end() :]
    if fence:
        return "" if run.startswith(fence) and not rest.strip() else fence
    return "" if run[0] == "`" and "`" in rest else run


def _pr_reference_key(label: str) -> str:
    return " ".join(label.split()).casefold()


def _pr_definition(
    line: str, following: str, depth: int, references: dict[str, str]
) -> tuple[str, int]:
    """Hide definitions and count any extra line used for a destination."""
    if not line.lstrip().startswith("["):
        return line, 0
    extra = 0
    candidate = line
    if line.rstrip().endswith(":") and following:
        next_depth, destination = _pr_quote_content(following.rstrip("\r\n"), None)
        if next_depth == depth:
            candidate += " " + destination.lstrip()
            extra = 1
    match = PR_DEFINITION.fullmatch(candidate)
    if not match:
        return line, 0
    # The first definition wins, even when it follows the Linear section.
    references.setdefault(_pr_reference_key(match[1]), match[2].strip("<>"))
    return "", extra


def _pr_rendered_line(raw: str, visible: str, nested: bool) -> str:
    # Headings inside quotes or lists must not delimit top-level PR sections.
    ending = "\n" if raw.endswith("\n") else ""
    if not visible.strip():
        return ending
    prefix = "> " if nested else ""
    return prefix + visible + ending


def _visible_pr_markdown(markdown: str) -> tuple[str, dict[str, str]]:
    """Mask code, definitions and comments before locating top-level sections."""
    references: dict[str, str] = {}
    rendered_lines: list[str] = []
    fence = ""
    quote_depth = list_indent = 0
    in_comment = in_paragraph = False
    lines = markdown.splitlines(keepends=True)
    lines.append("")  # Look ahead once for a reference destination on the next line.
    index = 0
    while index < len(lines) - 1:
        raw = lines[index]
        index += 1
        depth, indent, line = _pr_block_content(
            raw.rstrip("\r\n"), quote_depth, list_indent, bool(fence) or in_comment
        )
        if (depth, indent) != (quote_depth, list_indent):
            quote_depth, list_indent = depth, indent
            fence = ""
            in_comment = in_paragraph = False

        was_fenced = bool(fence)
        if not in_comment:
            fence = _pr_fence(line, fence)
        visible = ""
        if not (was_fenced or fence):
            visible, in_comment = _visible_pr_text(line, in_comment, in_paragraph)
        if not in_paragraph:
            visible, extra = _pr_definition(visible, lines[index], depth, references)
            index += extra
        in_paragraph = bool(visible.strip()) and not re.match(r" {0,3}#{1,6}(?:[ \t]|$)", visible)
        rendered_lines.append(_pr_rendered_line(raw, visible, bool(depth or indent)))
    return "".join(rendered_lines), references


def _pr_linear_urls(section: str, references: dict[str, str]) -> list[str]:
    """Count actual destinations at the point of use, without expanding the document."""
    urls: list[str] = []

    def collect(match: re.Match[str]) -> str:
        target = match["target"]
        if target is None:
            key = _pr_reference_key(match["ref"] or match["label"])
            target = references.get(key)
        if target is None:
            return match[0]
        if not match["image"] and match["label"].strip():
            urls.append(target.strip("<>"))
        return " "

    # Remaining backtick pairs may span soft line breaks within a paragraph.
    if "`" in section:
        section = "\n\n".join(
            _visible_pr_text(part, False, True)[0] for part in section.split("\n\n")
        )
    plain = PR_LINK.sub(collect, section)
    urls.extend(re.findall(r"https?://[^\s<>)]+", plain))
    return [url for url in urls if re.match(r"https?://linear\.app(?:/|:|$)", url, re.IGNORECASE)]


def validate_pr_metadata(title: str, body: str) -> None:
    title_match = TITLE_PATTERN.fullmatch(title)
    if title_match is None:
        raise MetadataError(
            'Invalid PR title. Required format: "DEV-<number> - <summary>" '
            'or "ANY-<number> - <summary>".'
        )

    visible, references = _visible_pr_markdown(body)
    sections = list(LINEAR_SECTION_PATTERN.finditer(visible))
    if len(sections) != 1:
        raise MetadataError(
            "The PR body must contain exactly one rendered '## Linear issue' section."
        )

    linear_urls = _pr_linear_urls(sections[0].group("content"), references)
    issue = LINEAR_URL_PATTERN.fullmatch(linear_urls[0]) if len(linear_urls) == 1 else None
    if issue is None:
        raise MetadataError(
            "The PR body must contain exactly one full Linear issue URL in "
            "the '## Linear issue' section: https://linear.app/paveldik/issue/<key> "
            "with DEV-<number> or ANY-<number> and an optional /slug."
        )

    title_issue = title_match.group(1)
    url_issue = issue.group(1)
    if url_issue != title_issue:
        raise MetadataError(
            f"PR title issue {title_issue} does not match Linear URL issue {url_issue}."
        )


def main() -> int:
    try:
        validate_pr_metadata(os.environ.get("PR_TITLE", ""), os.environ.get("PR_BODY", ""))
    except MetadataError as exc:
        print(f"PR metadata validation failed: {exc}", file=sys.stderr)
        return 1
    print("PR metadata is valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
