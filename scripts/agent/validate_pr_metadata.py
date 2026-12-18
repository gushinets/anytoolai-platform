#!/usr/bin/env python3
from __future__ import annotations

import os
import re
import sys

LINEAR_ISSUE_KEY = r"(?:DEV|ANY)-[1-9][0-9]*"
PR_INLINE_PATTERN = re.compile(r"<!--|(?<!`)(`+)(?!`)[^`]+\1(?!`)")
TITLE_PATTERN = re.compile(rf"^({LINEAR_ISSUE_KEY}) - \S.*$")
LINEAR_SECTION_PATTERN = re.compile(
    r"^ {0,3}## Linear issue[ \t]*(?:\n|\Z)(?P<content>.*?)(?=^ {0,3}#{1,2}(?:[ \t]|$)|\Z)",
    re.MULTILINE | re.DOTALL,
)
FENCE_PATTERN = re.compile(r" {0,3}(`{3,}+|~{3,}+)(.*)")
LINEAR_URL_PATTERN = re.compile(
    rf"https://linear\.app/paveldik/issue/({LINEAR_ISSUE_KEY})(?:/[^\s<>]*)?"
)


class MetadataError(ValueError):
    pass


def _visible_pr_text(line: str, in_comment: bool) -> tuple[str, bool]:
    """Skip HTML comments and single-line code spans without joining adjacent URLs."""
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
            marker = PR_INLINE_PATTERN.search(line, start)
            if not marker:
                visible.append(line[start:])
                break
            visible.append(line[start : marker.start()])
            start = marker.end()
            in_comment = marker[0] == "<!--"
    return " ".join(visible), in_comment


def _visible_pr_markdown(markdown: str) -> str:
    """Ignore code and comments in one pass so neither can open a block inside the other."""
    rendered_lines: list[str] = []
    fence = ""
    in_comment = False
    in_paragraph = False
    for raw in markdown.splitlines(keepends=True):
        line = raw.rstrip("\r\n")
        marker = FENCE_PATTERN.fullmatch(line)
        visible = ""
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif not in_comment and marker and (marker[1][0] != "`" or "`" not in marker[2]):
            fence = marker[1]
        # An indented code block cannot interrupt a paragraph.
        elif in_comment or in_paragraph or not re.match(r" {4}| {0,3}\t", line):
            visible, in_comment = _visible_pr_text(line, in_comment)
        in_paragraph = bool(visible.strip()) and not re.match(r" {0,3}#{1,6}(?:[ \t]|$)", visible)
        rendered_lines.append(visible)
        if raw.endswith("\n"):
            rendered_lines.append("\n")
    return "".join(rendered_lines)


def validate_pr_metadata(title: str, body: str) -> None:
    title_match = TITLE_PATTERN.fullmatch(title)
    if title_match is None:
        raise MetadataError(
            'Invalid PR title. Required format: "DEV-<number> - <summary>" '
            'or "ANY-<number> - <summary>".'
        )

    sections = list(LINEAR_SECTION_PATTERN.finditer(_visible_pr_markdown(body)))
    if len(sections) != 1:
        raise MetadataError(
            "The PR body must contain exactly one rendered '## Linear issue' section."
        )

    # A closing Markdown link can be followed immediately by another link.
    urls = re.findall(r"https?://[^\s<>)]+", sections[0].group("content"))
    linear_urls = [
        url for url in urls if re.match(r"https?://linear\.app(?:/|:|$)", url, re.IGNORECASE)
    ]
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
