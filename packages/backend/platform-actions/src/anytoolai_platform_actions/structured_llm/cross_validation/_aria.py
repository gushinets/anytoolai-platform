"""Language evidence in ARIA role token lists used by HTML and CSS selectors."""

import re

# Concrete roles from the W3C recommendations WAI-ARIA 1.2, DPUB-ARIA 1.1 and Graphics-ARIA 1.0.
_ARIA_ROLES = frozenset("""
    alert alertdialog application article banner blockquote button caption cell checkbox code
    columnheader combobox complementary contentinfo definition deletion dialog directory document
    emphasis feed figure form generic grid gridcell group heading img insertion link list listbox
    listitem log main marquee math meter menu menubar menuitem menuitemcheckbox menuitemradio
    navigation none note option paragraph presentation progressbar radio radiogroup region row
    rowgroup rowheader scrollbar search searchbox separator slider spinbutton status strong
    subscript superscript switch tab table tablist tabpanel term textbox time timer toolbar
    tooltip tree treegrid treeitem
    doc-abstract doc-acknowledgments doc-afterword doc-appendix doc-backlink doc-biblioentry
    doc-bibliography doc-biblioref doc-chapter doc-colophon doc-conclusion doc-cover doc-credit
    doc-credits doc-dedication doc-endnote doc-endnotes doc-epigraph doc-epilogue doc-errata
    doc-example doc-footnote doc-foreword doc-glossary doc-glossref doc-index doc-introduction
    doc-noteref doc-notice doc-pagebreak doc-pagefooter doc-pageheader doc-pagelist doc-part
    doc-preface doc-prologue doc-pullquote doc-qna doc-subtitle doc-tip doc-toc
    graphics-document graphics-object graphics-symbol
""".split())
# HTML space-separated tokens use exactly these five ASCII whitespace characters.
_ROLE_TOKEN = re.compile(r"[^ \t\n\f\r]+")


def role_language_text(value: str) -> str:
    def keep_unknown(match: re.Match[str]) -> str:
        token = match.group()
        return "" if token.isascii() and token.lower() in _ARIA_ROLES else token

    return _ROLE_TOKEN.sub(keep_unknown, value).strip(" \t\n\f\r")
