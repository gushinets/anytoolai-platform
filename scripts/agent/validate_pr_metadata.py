#!/usr/bin/env python3
from __future__ import annotations

import os
import re
import sys

LINEAR_ISSUE_KEY = r"(?:DEV|ANY)-[1-9][0-9]*"
PR_LINE_PREFIX = re.compile(r"^ {0,3}(?:(?:[-+*]|[0-9]{1,9}[.)]) {1,4})?")
PR_FENCE = re.compile(r"(?:> ?)?(`{3,}+|~{3,}+)(.*)")
TITLE_PATTERN = re.compile(rf"^({LINEAR_ISSUE_KEY}) - \S.*$")
LINEAR_SECTION_PATTERN = re.compile(
    r"^ {0,3}## Linear issue[ \t]*(?:\n|\Z)(?P<content>.*?)(?=(?:^ {0,3}#{1,2}(?:[ \t]|$))|\Z)",
    re.MULTILINE | re.DOTALL,
)
LINEAR_URL_PATTERN = re.compile(
    rf"https://linear\.app/paveldik/issue/({LINEAR_ISSUE_KEY})(?:/[A-Za-z0-9_-]+)?/?"
)


class MetadataError(ValueError):
    pass


def _without_pr_comments(line: str, in_comment: bool) -> tuple[str, bool]:
    parts = []
    while line:
        text, marker, line = line.partition("-->" if in_comment else "<!--")
        if not in_comment:
            parts.append(text)
        if marker:
            in_comment = not in_comment
    return " ".join(parts), in_comment


def _visible_pr_markdown(markdown: str) -> str:
    """Keep headings and link lines outside comments and fenced examples."""
    lines = []
    fence = ""
    in_comment = False
    for raw in markdown.splitlines(keepends=True):
        line = raw.rstrip("\r\n")
        if not fence:
            line, in_comment = _without_pr_comments(line, in_comment)
        marker = PR_FENCE.fullmatch(PR_LINE_PREFIX.sub("", line))
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            line = ""
        elif marker and (marker[1][0] != "`" or "`" not in marker[2]):
            fence = marker[1]
            line = ""
        lines.append(line + ("\n" if raw.endswith("\n") else ""))
    return "".join(lines)


def _pr_issue_url(section: str) -> str:
    """Read one standalone URL, autolink or inline link from the template."""
    # Mask paired backticks, including code that wraps within a paragraph.
    section = "\n\n".join(
        re.sub(r"(?<!`)(`++)[^`]++\1(?!`)", " ", part) for part in section.split("\n\n")
    )
    if re.search(r"(?m)^[ \t]*\[[^\]\n]+\]:", section):
        return ""  # Reference definitions are not direct links.
    lines = [
        line for line in section.splitlines() if re.search(r"https?://linear\.app\b", line, re.I)
    ]
    if len(lines) != 1:
        return ""
    value = PR_LINE_PREFIX.sub("", lines[0].rstrip())
    link = re.fullmatch(r"\[[^\[\]]+\]\(([^()\s]+)\)", value)
    if link:
        return link[1]
    if value.startswith("<") and value.endswith(">"):
        return value[1:-1]
    return value


def validate_pr_metadata(title: str, body: str) -> None:
    title_match = TITLE_PATTERN.fullmatch(title)
    if title_match is None:
        raise MetadataError(
            'Invalid PR title. Required format: "DEV-<number> - <summary>" '
            'or "ANY-<number> - <summary>".'
        )

    visible = _visible_pr_markdown(body)
    sections = list(LINEAR_SECTION_PATTERN.finditer(visible))
    if len(sections) != 1:
        raise MetadataError(
            "The PR body must contain exactly one rendered '## Linear issue' section."
        )

    issue = LINEAR_URL_PATTERN.fullmatch(_pr_issue_url(sections[0].group("content")))
    if issue is None:
        raise MetadataError(
            "The PR body must contain exactly one full Linear issue URL in "
            "the '## Linear issue' section: https://linear.app/paveldik/issue/<key> "
            "with DEV-<number> or ANY-<number> and an optional /slug. "
            "Put the direct link on its own line."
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
