from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


def load_validator_module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "agent" / "validate_pr_metadata.py"
    spec = importlib.util.spec_from_file_location("validate_pr_metadata_module", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def validator():
    return load_validator_module()


def pr_body(issue_id: str = "ANY-338") -> str:
    return f"""## Linear issue

https://linear.app/paveldik/issue/{issue_id}/propagate-core-closed-enums

## Summary

Something changed.
"""


@pytest.mark.parametrize("issue_id", ["ANY-338", "DEV-1043"])
def test_accepts_matching_title_and_linear_url(validator, issue_id: str) -> None:
    validator.validate_pr_metadata(
        f"{issue_id} - Update PR validation",
        pr_body(issue_id),
    )


@pytest.mark.parametrize("wrapper", ["{}", "<{}>", "[Ticket]({})"])
def test_accepts_full_url_without_slug(validator, wrapper: str) -> None:
    url = wrapper.format("https://linear.app/paveldik/issue/DEV-1043")
    validator.validate_pr_metadata("DEV-1043 - Update PR validation", f"## Linear issue\n\n{url}")


@pytest.mark.parametrize(
    "title",
    [
        "ANY-338: Propagate Core closed enums",
        "ANY-0 - Something",
        "DEV-0 - Something",
        "DEV-0338 - Something",
        "OTHER-338 - Something",
        "ANY-338 -",
    ],
)
def test_rejects_invalid_title_formats(validator, title: str) -> None:
    with pytest.raises(validator.MetadataError, match="Invalid PR title"):
        validator.validate_pr_metadata(title, pr_body())


def test_rejects_missing_linear_url(validator) -> None:
    body = "## Linear issue\n\nNot supplied.\n\n## Summary\n\nSomething changed.\n"

    with pytest.raises(validator.MetadataError, match="exactly one full Linear issue URL"):
        validator.validate_pr_metadata("ANY-338 - Something", body)


@pytest.mark.parametrize("issue_id", ["ANY-337", "DEV-338"])
def test_rejects_different_ticket_ids(validator, issue_id: str) -> None:
    with pytest.raises(validator.MetadataError, match="does not match"):
        validator.validate_pr_metadata("ANY-338 - Something", pr_body(issue_id))


@pytest.mark.parametrize(
    "second_path", ["paveldik/issue/ANY-339", "paveldik/issue/DEV-338", "other/issue/DEV-338"]
)
def test_rejects_multiple_urls_in_linear_section(validator, second_path: str) -> None:
    body = pr_body().replace(
        "\n\n## Summary",
        f"\nhttps://linear.app/{second_path}/other\n\n## Summary",
    )

    with pytest.raises(validator.MetadataError, match="exactly one full Linear issue URL"):
        validator.validate_pr_metadata("ANY-338 - Something", body)


def test_rejects_linear_section_inside_fenced_code_block(validator) -> None:
    body = """## Summary

```markdown
## Linear issue

https://linear.app/paveldik/issue/ANY-338/not-rendered-metadata
```
"""

    with pytest.raises(validator.MetadataError, match="exactly one rendered"):
        validator.validate_pr_metadata("ANY-338 - Something", body)


def test_rejects_commented_section(validator) -> None:
    with pytest.raises(validator.MetadataError, match="exactly one rendered"):
        validator.validate_pr_metadata("ANY-338 - Check", "<!--\n" + pr_body() + "-->")


@pytest.mark.parametrize(
    "hidden", ["<!-- {} -->", "<!--\n{}\n-->", "<!--\n{}", "    {}", "\t{}", "  \t{}"]
)
def test_rejects_hidden_url(validator, hidden: str) -> None:
    body = "## Linear issue\n\n" + hidden.format("https://linear.app/paveldik/issue/DEV-1043/check")
    with pytest.raises(validator.MetadataError, match="exactly one full Linear issue URL"):
        validator.validate_pr_metadata("DEV-1043 - Check", body)


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_counts_only_visible_links(validator, ending: str) -> None:
    body = (
        "<!--\n## Linear issue\n```\n-->\n"
        "~~~\n<!--\n~~~\n"
        "## Linear issue\n\n    https://linear.app/paveldik/issue/ANY-337\n\n"
        "https://linear.app/paveldik/issue/DEV-1043 "
        "<!-- https://linear.app/paveldik/issue/ANY-338 -->\n"
    )
    validator.validate_pr_metadata("DEV-1043 - Check", body.replace("\n", ending))


def test_indented_continuation_is_still_visible(validator) -> None:
    body = (
        "## Linear issue\n\n[One](https://linear.app/paveldik/issue/DEV-1043/check)\n"
        "    [Two](https://linear.app/paveldik/issue/ANY-338/other)"
    )
    with pytest.raises(validator.MetadataError, match="exactly one full Linear issue URL"):
        validator.validate_pr_metadata("DEV-1043 - Check", body)


@pytest.mark.parametrize(
    "content",
    [
        "`Related`\n    [Ticket]({url})",
        "- ```md\n  https://linear.app/paveldik/issue/ANY-338\n  ```\n\n{url}",
        "- Context\n\n    - [Ticket]({url})",
        "Example: `start\nhttps://linear.app/paveldik/issue/ANY-338\nend`\n{url}",
        "Unmatched `tick\n  \n{url}\n\nnext`",
        "> [Ticket]({url})",
        "[{url}]({url})",
        '[See][ref]\n\n[ref]: {url} "Title"',
        "> ```\n> https://linear.app/paveldik/issue/ANY-338\n\n{url}",
        "[Ticket]({url})\n\n> ## Linear issue\n> Example",
        "See the issue\n[ref]: <{url}>",
        "[Ticket][ref]\n\n## Notes\n\n[REF]: <{url}>",
        "[ref][]\n\n[ref]: {url}",
        "[ref]\n\n[ref]:\n  {url}",
        "[Ticket]({url})\n\n[unused]: https://linear.app/paveldik/issue/ANY-338",
        "> ```\n> https://linear.app/paveldik/issue/ANY-338\n> ```\n\n{url}",
    ],
)
def test_pr_metadata_accepts_one_rendered_target(validator, content: str) -> None:
    url = "https://linear.app/paveldik/issue/DEV-1043/first"
    body = "## Linear issue\n\n" + content.format(url=url)
    validator.validate_pr_metadata("DEV-1043 - Check", body)


@pytest.mark.parametrize(
    "content",
    [
        "[One]({url})\n\n`Related`\n    [Two](https://linear.app/paveldik/issue/ANY-1043/next)",
        "- [One]({url})\n\n    - [Two](https://linear.app/paveldik/issue/ANY-1043/next)",
        "- ```md\n  [Example]({url})\n  ```",
        "1. ~~~\n   {url}\n   ~~~",
        "Example: `start\n[Example]({url})\nend`",
        "[ref]: {url}",
        "[ref]:\n  <{url}>",
        "> [ref]:\n> {url}",
        "[ref]: {url}\n    [Code]({url})",
        "[One]({url})\n[ref]: <https://linear.app/paveldik/issue/ANY-338>",
        "![Ticket]({url})",
        "[]({url})",
        "[ref]: {url}\n\n## Notes\n\n[See][ref]",
        "> ```\n> {url}\n> ```",
        ">     {url}",
        "> > ~~~\n> > {url}\n> > ~~~",
        "[One][ref] and [Two][ref]\n\n[ref]: {url}",
        "[{url}](https://example.org/other)",
    ],
)
def test_pr_metadata_rejects_missing_or_duplicate_targets(validator, content: str) -> None:
    url = "https://linear.app/paveldik/issue/DEV-1043/first"
    body = "## Linear issue\n\n" + content.format(url=url)
    with pytest.raises(validator.MetadataError, match="exactly one full Linear issue URL"):
        validator.validate_pr_metadata("DEV-1043 - Check", body)


@pytest.mark.parametrize("item", ["- ", "1. "])
def test_pr_metadata_ignores_fenced_section_in_list(validator, item: str) -> None:
    indent = " " * len(item)
    body = (
        f"{item}```markdown\n{indent}## Linear issue\n"
        f"{indent}https://linear.app/paveldik/issue/ANY-338/first\n{indent}```"
    )
    with pytest.raises(validator.MetadataError, match="exactly one rendered"):
        validator.validate_pr_metadata("ANY-338 - Check", body)


@pytest.mark.parametrize("link", ["[{label}]({target})", "[{label}][ref]\n\n[ref]: {target}"])
def test_pr_metadata_checks_destination_instead_of_label(validator, link: str) -> None:
    body = "## Linear issue\n\n" + link.format(
        label="https://linear.app/paveldik/issue/DEV-1043/slug",
        target="https://linear.app/paveldik/issue/ANY-1043/other",
    )
    with pytest.raises(
        validator.MetadataError, match="DEV-1043 does not match Linear URL issue ANY-1043"
    ):
        validator.validate_pr_metadata("DEV-1043 - Check", body)


@pytest.mark.parametrize("width", [1, 2, 8000])
def test_only_matching_backtick_runs_hide_links(validator, width: int) -> None:
    ticks = "`" * width
    url = "https://linear.app/paveldik/issue/DEV-1043"
    hidden = f"Example {ticks}https://linear.app/paveldik/issue/ANY-338{ticks}"
    visible = f"Ticket {ticks} {url} {ticks}`"
    body = f"## Linear issue\n\n{hidden}\n{visible}\n  ## Follow-up\n{url}"
    validator.validate_pr_metadata("DEV-1043 - Check", body)


def test_ignores_inline_code(validator) -> None:
    example = "``[Example](https://linear.app/paveldik/issue/DEV-1043/check)``"
    body = "Mention `<!--` in code.\n\n## Linear issue\n\n" + example
    with pytest.raises(validator.MetadataError, match="exactly one full Linear issue URL"):
        validator.validate_pr_metadata("DEV-1043 - Check", body)
    validator.validate_pr_metadata(
        "DEV-1043 - Check", body + "\nhttps://linear.app/paveldik/issue/DEV-1043"
    )


def test_adjacent_markdown_links_are_counted_separately(validator) -> None:
    first = "## Linear issue\n\n[One](https://linear.app/paveldik/issue/DEV-1043/slug)"
    validator.validate_pr_metadata("DEV-1043 - Check", first + "[Docs](https://example.org)")
    with pytest.raises(validator.MetadataError, match="exactly one full Linear issue URL"):
        validator.validate_pr_metadata(
            "DEV-1043 - Check", first + "[Two](https://linear.app/paveldik/issue/ANY-338/other)"
        )


@pytest.mark.parametrize("extra_section", [pr_body(), "## Linear issue", "  ## Linear issue"])
def test_rejects_multiple_rendered_linear_sections(validator, extra_section: str) -> None:
    body = pr_body() + extra_section

    with pytest.raises(validator.MetadataError, match="exactly one rendered"):
        validator.validate_pr_metadata("ANY-338 - Something", body)


def test_ignores_follow_up_ticket_links_outside_linear_section(validator) -> None:
    body = pr_body() + "\n## Follow-up debt\n\nhttps://linear.app/paveldik/issue/ANY-339/other\n"

    validator.validate_pr_metadata("ANY-338 - Something", body)


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r", ""])
@pytest.mark.parametrize("marker", ["```", "~~~~", "`" * 8000])
def test_fence_line_endings(validator, ending, marker):
    # Keep rendered metadata outside the fence, including an unterminated final fence.
    body = pr_body() + marker + ending
    validator.validate_pr_metadata("ANY-338 - Something", body)
    visible, references = validator._visible_pr_markdown(marker + ending)
    assert visible == ("\n" if ending.endswith("\n") else "")
    assert not references


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
@pytest.mark.parametrize("marker", ["```", "~~~~"])
def test_fenced_duplicate_sections_are_ignored(validator, ending, marker):
    body = pr_body() + marker + "markdown\n" + pr_body() + marker + "\n"
    validator.validate_pr_metadata("ANY-338 - Something", body.replace("\n", ending))


@pytest.mark.parametrize(
    "source,expected",
    [
        ("   ```info\nhidden\n   ````\nvisible", "\n\n\nvisible"),
        ("    ```\nvisible", "\nvisible"),
        ("```bad`info\nvisible", "```bad`info\nvisible"),
        ("````\nhidden\n```\nstill hidden", "\n\n\n"),
        ("~~~\nhidden\n```\nstill hidden", "\n\n\n"),
        ("```\nhidden\n```not closing\nstill hidden", "\n\n\n"),
        ("```\rhidden\r```\rvisible", "visible"),
    ],
)
def test_fence_contract(validator, source, expected):
    assert validator._visible_pr_markdown(source) == (expected, {})
