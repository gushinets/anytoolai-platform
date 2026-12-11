"""W3C CSS Syntax Module Level 3 tokenizer and fail-closed authored-text extractor.

Used by HTML and Markdown language projection to exclude only syntactically valid
structural CSS metadata while retaining authored text: CSS comments, generated
text properties, unrecognized or user-defined declarations containing words or
strings, text-bearing at-rules such as `@counter-style`, non-metadata attribute
selectors, and malformed CSS.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from ._aria import role_language_text

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_WS_CHARS = frozenset(" \t\n")
_NON_ASCII_MIN = 0x80
_MAX_UNICODE = 0x10FFFF
_SURROGATE_MIN = 0xD800
_SURROGATE_MAX = 0xDFFF
_MAX_HEX_ESCAPE_LEN = 6
_NON_PRINTABLE_LOW_MAX = 0x08
_NON_PRINTABLE_MID_MIN = 0x0E
_NON_PRINTABLE_MID_MAX = 0x1F
_NON_PRINTABLE_DEL = 0x7F
_HEX_COLOR_LENGTHS = frozenset((3, 4, 6, 8))
_IMPORTANT_LEN = 2
_SIMPLE_ATTR_MATCHER_LEN = 3
_COMPOUND_ATTR_MATCHER_LEN = 4

_LOCALE_TOKEN = re.compile(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*")
_ASCII_IDENT = re.compile(r"[A-Za-z_-][A-Za-z0-9_-]*")
_CUSTOM_PROP_NAME = re.compile(r"--[A-Za-z0-9_-]+")
_CHARSET_TOKEN = re.compile(r"[A-Za-z0-9._-]+")
_UNICODE_RANGE_ITEM = re.compile(r"^[uU]\+[0-9a-fA-F?]{1,6}(?:-[0-9a-fA-F]{1,6})?$")
_ATTR_MATCHERS = frozenset(("=", "~=", "|=", "^=", "$=", "*="))
_VALUE_DELIMS = frozenset((",", "/", "+", "-", "*", ":", "!"))
_PRIMITIVE_DELIMS = frozenset((",", "/", "+", "-", "*"))
_SELECTOR_DELIMS = frozenset((",", ">", "+", "~", "*", ".", ":", "|"))
_AN_PLUS_B = re.compile(r"^(?:odd|even|[+-]?\d*n(?:[+-]\d+)?|[+-]?\d+)$", re.I)

# Closed W3C CSS unit set (lengths, angles, durations, frequencies, resolutions, flex).
_CSS_UNITS = frozenset({
    "px", "em", "rem", "ex", "ch", "cap", "ic", "lh", "rlh",
    "vw", "vh", "vi", "vb", "vmin", "vmax",
    "svw", "svh", "svi", "svb", "svmin", "svmax",
    "lvw", "lvh", "lvi", "lvb", "lvmin", "lvmax",
    "dvw", "dvh", "dvi", "dvb", "dvmin", "dvmax",
    "cqw", "cqh", "cqi", "cqb", "cqmin", "cqmax",
    "cm", "mm", "q", "in", "pt", "pc",
    "deg", "grad", "rad", "turn",
    "s", "ms", "hz", "khz", "dpi", "dpcm", "dppx", "x", "fr",
})

# Closed standard W3C CSS styling properties that do not generate human prose.
# Intentionally excludes text-bearing properties (`content`, `quotes`, `string-set`,
# `bookmark-label`, `alt`, etc.) and arbitrary unrecognized property names.
_STRUCTURAL_PROPERTIES = frozenset({
    "accent-color", "align-content", "align-items", "align-self", "all",
    "animation", "animation-composition", "animation-delay", "animation-direction",
    "animation-duration", "animation-fill-mode", "animation-iteration-count",
    "animation-name", "animation-play-state", "animation-timing-function",
    "-webkit-animation", "-webkit-animation-name", "appearance", "aspect-ratio",
    "backdrop-filter", "backface-visibility", "background", "background-attachment",
    "background-blend-mode", "background-clip", "background-color", "background-image",
    "background-origin", "background-position", "background-position-x",
    "background-position-y", "background-repeat", "background-size",
    "block-size", "border", "border-block", "border-block-color", "border-block-end",
    "border-block-end-color", "border-block-end-style", "border-block-end-width",
    "border-block-start", "border-block-start-color", "border-block-start-style",
    "border-block-start-width", "border-block-style", "border-block-width",
    "border-bottom", "border-bottom-color", "border-bottom-left-radius",
    "border-bottom-right-radius", "border-bottom-style", "border-bottom-width",
    "border-collapse", "border-color", "border-end-end-radius", "border-end-start-radius",
    "border-image", "border-image-outset", "border-image-repeat", "border-image-slice",
    "border-image-source", "border-image-width", "border-inline", "border-inline-color",
    "border-inline-end", "border-inline-end-color", "border-inline-end-style",
    "border-inline-end-width", "border-inline-start", "border-inline-start-color",
    "border-inline-start-style", "border-inline-start-width", "border-inline-style",
    "border-inline-width", "border-left", "border-left-color", "border-left-style",
    "border-left-width", "border-radius", "border-right", "border-right-color",
    "border-right-style", "border-right-width", "border-spacing", "border-start-end-radius",
    "border-start-start-radius", "border-style", "border-top", "border-top-color",
    "border-top-left-radius", "border-top-right-radius", "border-top-style",
    "border-top-width", "border-width", "bottom", "box-decoration-break", "box-shadow",
    "box-sizing", "break-after", "break-before", "break-inside",
    "caption-side", "caret-color", "clear", "clip", "clip-path", "color", "color-scheme",
    "column-count", "column-fill", "column-gap", "column-rule", "column-rule-color",
    "column-rule-style", "column-rule-width", "column-span", "column-width", "columns",
    "contain", "contain-intrinsic-block-size", "contain-intrinsic-height",
    "contain-intrinsic-inline-size", "contain-intrinsic-size", "contain-intrinsic-width",
    "container-type", "content-visibility", "cursor",
    "direction", "display", "empty-cells",
    "fill", "fill-opacity", "fill-rule", "filter", "flex", "flex-basis", "flex-direction",
    "flex-flow", "flex-grow", "flex-shrink", "flex-wrap", "float",
    "font-kerning", "font-optical-sizing", "font-palette", "font-size", "font-size-adjust",
    "font-stretch", "font-style", "font-synthesis", "font-synthesis-small-caps",
    "font-synthesis-style", "font-synthesis-weight", "font-variant", "font-variant-alternates",
    "font-variant-caps", "font-variant-east-asian", "font-variant-emoji",
    "font-variant-ligatures", "font-variant-numeric", "font-variant-position", "font-weight",
    "forced-color-adjust", "gap", "grid", "grid-auto-columns", "grid-auto-flow",
    "grid-auto-rows", "grid-column", "grid-column-end", "grid-column-start",
    "grid-row", "grid-row-end", "grid-row-start", "grid-template-columns",
    "grid-template-rows", "hanging-punctuation", "height", "hyphenate-character", "hyphens",
    "image-orientation", "image-rendering", "inline-size", "inset", "inset-block",
    "inset-block-end", "inset-block-start", "inset-inline", "inset-inline-end",
    "inset-inline-start", "isolation",
    "justify-content", "justify-items", "justify-self",
    "left", "letter-spacing", "line-break", "line-height", "list-style",
    "list-style-image", "list-style-position", "list-style-type",
    "margin", "margin-block", "margin-block-end", "margin-block-start", "margin-bottom",
    "margin-inline", "margin-inline-end", "margin-inline-start", "margin-left",
    "margin-right", "margin-top", "mask", "mask-clip", "mask-composite", "mask-image",
    "mask-mode", "mask-origin", "mask-position", "mask-repeat", "mask-size", "mask-type",
    "max-block-size", "max-height", "max-inline-size", "max-width",
    "min-block-size", "min-height", "min-inline-size", "min-width", "mix-blend-mode",
    "object-fit", "object-position", "opacity", "order", "orphans", "outline",
    "outline-color", "outline-offset", "outline-style", "outline-width", "overflow",
    "overflow-anchor", "overflow-block", "overflow-clip-margin", "overflow-inline",
    "overflow-wrap", "overflow-x", "overflow-y", "overscroll-behavior",
    "overscroll-behavior-block", "overscroll-behavior-inline", "overscroll-behavior-x",
    "overscroll-behavior-y",
    "padding", "padding-block", "padding-block-end", "padding-block-start", "padding-bottom",
    "padding-inline", "padding-inline-end", "padding-inline-start", "padding-left",
    "padding-right", "padding-top", "page-break-after", "page-break-before",
    "page-break-inside", "paint-order", "perspective", "perspective-origin",
    "place-content", "place-items", "place-self", "pointer-events", "position",
    "print-color-adjust", "resize", "right", "rotate", "row-gap", "ruby-align",
    "ruby-position",
    "scale", "scroll-behavior", "scroll-margin", "scroll-margin-block",
    "scroll-margin-block-end", "scroll-margin-block-start", "scroll-margin-bottom",
    "scroll-margin-inline", "scroll-margin-inline-end", "scroll-margin-inline-start",
    "scroll-margin-left", "scroll-margin-right", "scroll-margin-top", "scroll-padding",
    "scroll-padding-block", "scroll-padding-block-end", "scroll-padding-block-start",
    "scroll-padding-bottom", "scroll-padding-inline", "scroll-padding-inline-end",
    "scroll-padding-inline-start", "scroll-padding-left", "scroll-padding-right",
    "scroll-padding-top", "scroll-snap-align", "scroll-snap-stop", "scroll-snap-type",
    "scrollbar-color", "scrollbar-gutter", "scrollbar-width", "shape-image-threshold",
    "shape-margin", "shape-outside", "shape-rendering", "stop-color", "stop-opacity",
    "stroke", "stroke-dasharray", "stroke-dashoffset", "stroke-linecap", "stroke-linejoin",
    "stroke-miterlimit", "stroke-opacity", "stroke-width",
    "tab-size", "table-layout", "text-align", "text-align-last", "text-anchor",
    "text-combine-upright", "text-decoration", "text-decoration-color",
    "text-decoration-line", "text-decoration-skip-ink", "text-decoration-style",
    "text-decoration-thickness", "text-emphasis", "text-emphasis-color",
    "text-emphasis-position", "text-emphasis-style", "text-indent", "text-justify",
    "text-orientation", "text-overflow", "text-rendering", "text-shadow", "text-transform",
    "text-underline-offset", "text-underline-position", "text-wrap", "text-wrap-mode",
    "text-wrap-style", "top", "touch-action", "transform", "transform-box",
    "transform-origin", "transform-style", "transition", "transition-behavior",
    "transition-delay", "transition-duration", "transition-property",
    "transition-timing-function", "translate",
    "unicode-bidi", "user-select", "vector-effect", "vertical-align", "visibility",
    "white-space", "white-space-collapse", "widows", "width", "will-change",
    "word-break", "word-spacing", "word-wrap", "writing-mode", "z-index", "zoom",
    "-webkit-appearance", "-webkit-box-orient", "-webkit-line-clamp",
    "-webkit-text-size-adjust", "-ms-text-size-adjust", "-webkit-font-smoothing",
    "-moz-osx-font-smoothing",
})

_FONT_FAMILY_PROPERTIES = frozenset({"font-family", "font"})

# Closed standard/web-safe/system font families. Quoted or unquoted names outside
# this set are not silently exempted, preventing prose smuggling via `font-family`.
_KNOWN_FONT_FAMILIES = frozenset({
    "serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui",
    "ui-serif", "ui-sans-serif", "ui-monospace", "ui-rounded", "emoji", "math", "fangsong",
    "-apple-system", "blinkmacsystemfont",
    "arial", "arial black", "arial narrow", "avenir", "avenir next",
    "baskerville", "book antiqua", "bookman", "calibri", "cambria", "candara",
    "cantarell", "century gothic", "charcoal", "comic sans ms", "consolas",
    "constantia", "corbel", "courier", "courier new", "dejavu sans", "dejavu sans mono",
    "dejavu serif", "didot", "droid sans", "droid serif", "fira code", "fira sans",
    "franklin gothic medium", "futura", "garamond", "geneva", "georgia", "gill sans",
    "helvetica", "helvetica neue", "ibm plex mono", "ibm plex sans", "ibm plex serif",
    "impact", "inter", "jetbrains mono", "lato", "liberation mono", "liberation sans",
    "liberation serif", "lucida bright", "lucida console", "lucida grande", "lucida sans",
    "lucida sans typewriter", "lucida sans unicode", "menlo", "merriweather", "monaco",
    "montserrat", "noto color emoji", "noto sans", "noto serif", "nunito", "open sans",
    "optima", "oxygen", "palatino", "palatino linotype", "playfair display", "poppins",
    "pt mono", "pt sans", "pt serif", "raleway", "roboto", "roboto mono", "roboto slab",
    "segoe ui", "segoe ui emoji", "segoe ui symbol", "sf mono", "sf pro",
    "sf pro display", "sf pro text", "source code pro", "source sans 3", "source sans pro",
    "source serif 4", "source serif pro", "tahoma", "times", "times new roman",
    "trebuchet ms", "ubuntu", "ubuntu mono", "verdana", "work sans",
    "apple color emoji", "apple sd gothic neo", "hiragino sans", "meiryo",
    "microsoft yahei", "pingfang sc", "pingfang tc", "yu gothic",
})

# Closed W3C CSS keyword and named-color vocabulary for structural property values.
_CSS_KEYWORDS = frozenset({
    # CSS-wide and common structural keywords
    "inherit", "initial", "unset", "revert", "revert-layer", "auto", "none", "normal",
    "all", "default", "transparent", "currentcolor", "canvas", "canvastext", "linktext",
    "visitedtext", "activetext", "buttonface", "buttontext", "buttonborder", "field",
    "fieldtext", "highlight", "highlighttext", "mark", "marktext", "graytext",
    # Display / layout / box / flex / grid / table
    "block", "inline", "inline-block", "flex", "inline-flex", "grid", "inline-grid",
    "flow", "flow-root", "contents", "table", "inline-table", "table-row", "table-cell",
    "table-row-group", "table-header-group", "table-footer-group", "table-column",
    "table-column-group", "table-caption", "list-item", "run-in", "ruby",
    "static", "relative", "absolute", "fixed", "sticky",
    "content-box", "border-box", "padding-box", "fill-box", "stroke-box", "view-box",
    "row", "row-reverse", "column", "column-reverse", "wrap", "nowrap", "wrap-reverse",
    "start", "end", "flex-start", "flex-end", "self-start", "self-end", "center",
    "left", "right", "top", "bottom", "middle", "baseline", "first", "last", "safe",
    "unsafe", "stretch", "space-between", "space-around", "space-evenly", "span",
    "dense", "subgrid", "min-content", "max-content", "fit-content",
    "collapse", "separate", "show", "hide", "both", "horizontal", "vertical",
    # Overflow / visibility / borders / backgrounds
    "visible", "hidden", "clip", "scroll", "overlay", "contain", "cover", "fill",
    "scale-down", "solid", "dashed", "dotted", "double", "groove", "ridge", "inset",
    "outset", "thin", "medium", "thick", "repeat", "repeat-x", "repeat-y", "no-repeat",
    "space", "round", "local", "closest-side", "closest-corner", "farthest-side",
    "farthest-corner", "circle", "ellipse", "at", "to", "from", "in", "of",
    # Typography / text / whitespace / list
    "bold", "bolder", "lighter", "italic", "oblique", "small-caps", "all-small-caps",
    "petite-caps", "tabular-nums", "lining-nums", "oldstyle-nums", "proportional-nums",
    "xx-small", "x-small", "small", "large", "x-large", "xx-large", "xxx-large",
    "smaller", "larger", "ultra-condensed", "extra-condensed", "condensed",
    "semi-condensed", "semi-expanded", "expanded", "extra-expanded", "ultra-expanded",
    "underline", "overline", "line-through", "wavy", "uppercase", "lowercase", "capitalize",
    "full-width", "justify", "match-parent", "ellipsis", "pre", "pre-wrap", "pre-line",
    "break-spaces", "break-all", "keep-all", "break-word", "anywhere", "manual", "balance",
    "pretty", "stable", "strict", "loose", "ltr", "rtl", "embed", "isolate", "bidi-override",
    "isolate-override", "plaintext", "horizontal-tb", "vertical-rl", "vertical-lr",
    "sub", "super", "text-top", "text-bottom",
    "disc", "square", "decimal", "decimal-leading-zero", "lower-roman", "upper-roman",
    "lower-alpha", "upper-alpha", "lower-latin", "upper-latin", "lower-greek",
    "inside", "outside",
    # Interaction / cursor / timing / animation / blend / color spaces / print
    "pointer", "grab", "grabbing", "move", "text", "wait", "progress", "help", "crosshair",
    "not-allowed", "no-drop", "copy", "alias", "zoom-in", "zoom-out", "col-resize",
    "row-resize", "ew-resize", "ns-resize", "nesw-resize", "nwse-resize",
    "ease", "ease-in", "ease-out", "ease-in-out", "linear", "step-start", "step-end",
    "infinite", "alternate", "alternate-reverse", "reverse", "forwards", "backwards",
    "running", "paused", "jump-start", "jump-end", "jump-none", "jump-both",
    "multiply", "screen", "darken", "lighten", "color-dodge", "color-burn", "hard-light",
    "soft-light", "difference", "exclusion", "hue", "saturation", "color", "luminosity",
    "srgb", "srgb-linear", "display-p3", "a98-rgb", "prophoto-rgb", "rec2020", "xyz",
    "xyz-d50", "xyz-d65", "hsl", "hwb", "lab", "lch", "oklab", "oklch", "shorter",
    "longer", "increasing", "decreasing",
    "light", "dark", "only", "exact", "economy", "always", "avoid", "avoid-page",
    "avoid-column", "page", "recto", "verso", "slice", "clone", "flat", "preserve-3d",
    "nonzero", "evenodd", "butt", "miter", "bevel", "crispedges", "geometricprecision",
    "optimizespeed", "optimizelegibility", "antialiased", "grayscale", "subpixel-antialiased",
    "smooth", "instant", "mandatory", "proximity", "x", "y",
    "swap", "fallback", "optional", "true", "false", "and", "or", "not",
    "print", "speech", "portrait", "landscape", "hover", "coarse", "fine", "reduce",
    "no-preference", "more", "less", "forced", "active", "standard", "high",
    "allow-discrete", "size", "inline-size", "layout", "paint", "style", "content",
    "pan-x", "pan-y", "manipulation", "pinch-zoom", "auto-fill", "auto-fit",
    # CSS Color Module Level 4 named colors
    "aliceblue", "antiquewhite", "aqua", "aquamarine", "azure", "beige", "bisque", "black",
    "blanchedalmond", "blue", "blueviolet", "brown", "burlywood", "cadetblue", "chartreuse",
    "chocolate", "coral", "cornflowerblue", "cornsilk", "crimson", "cyan", "darkblue",
    "darkcyan", "darkgoldenrod", "darkgray", "darkgreen", "darkgrey", "darkkhaki",
    "darkmagenta", "darkolivegreen", "darkorange", "darkorchid", "darkred", "darksalmon",
    "darkseagreen", "darkslateblue", "darkslategray", "darkslategrey", "darkturquoise",
    "darkviolet", "deeppink", "deepskyblue", "dimgray", "dimgrey", "dodgerblue", "firebrick",
    "floralwhite", "forestgreen", "fuchsia", "gainsboro", "ghostwhite", "gold", "goldenrod",
    "gray", "green", "greenyellow", "grey", "honeydew", "hotpink", "indianred", "indigo",
    "ivory", "khaki", "lavender", "lavenderblush", "lawngreen", "lemonchiffon", "lightblue",
    "lightcoral", "lightcyan", "lightgoldenrodyellow", "lightgray", "lightgreen", "lightgrey",
    "lightpink", "lightsalmon", "lightseagreen", "lightskyblue", "lightslategray",
    "lightslategrey", "lightsteelblue", "lightyellow", "lime", "limegreen", "linen",
    "magenta", "maroon", "mediumaquamarine", "mediumblue", "mediumorchid", "mediumpurple",
    "mediumseagreen", "mediumslateblue", "mediumspringgreen", "mediumturquoise",
    "mediumvioletred", "midnightblue", "mintcream", "mistyrose", "moccasin", "navajowhite",
    "navy", "oldlace", "olive", "olivedrab", "orange", "orangered", "orchid",
    "palegoldenrod", "palegreen", "paleturquoise", "palevioletred", "papayawhip",
    "peachpuff", "peru", "pink", "plum", "powderblue", "purple", "rebeccapurple", "red",
    "rosybrown", "royalblue", "saddlebrown", "salmon", "sandybrown", "seagreen", "seashell",
    "sienna", "silver", "skyblue", "slateblue", "slategray", "slategrey", "snow",
    "springgreen", "steelblue", "tan", "teal", "thistle", "tomato", "turquoise", "violet",
    "wheat", "white", "whitesmoke", "yellow", "yellowgreen",
})

# Closed standard CSS value functions allowed in structural declarations.
# Explicitly excludes `attr`, `counter`, `counters`, and unrecognized functions.
_STRUCTURAL_FUNCTIONS = frozenset({
    "rgb", "rgba", "hsl", "hsla", "hwb", "lab", "lch", "oklab", "oklch", "color",
    "color-mix", "light-dark",
    "calc", "min", "max", "clamp", "abs", "sign", "round", "mod", "rem",
    "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "pow", "sqrt", "hypot", "log", "exp",
    "linear-gradient", "repeating-linear-gradient", "radial-gradient",
    "repeating-radial-gradient", "conic-gradient", "repeating-conic-gradient",
    "url", "image-set", "cross-fade",
    "translate", "translatex", "translatey", "translatez", "translate3d",
    "scale", "scalex", "scaley", "scalez", "scale3d",
    "rotate", "rotatex", "rotatey", "rotatez", "rotate3d",
    "skew", "skewx", "skewy", "matrix", "matrix3d", "perspective",
    "blur", "brightness", "contrast", "drop-shadow", "grayscale", "hue-rotate",
    "invert", "opacity", "saturate", "sepia",
    "inset", "circle", "ellipse", "polygon", "rect", "xywh",
    "minmax", "repeat", "fit-content", "cubic-bezier", "steps", "linear", "env",
    "var",
})

_PRIMITIVE_FUNCTIONS = frozenset({
    "rgb", "rgba", "hsl", "hsla", "hwb", "lab", "lch", "oklab", "oklch", "color",
    "calc", "min", "max", "clamp", "abs", "sign", "round", "mod", "rem",
    "linear-gradient", "repeating-linear-gradient", "radial-gradient",
    "repeating-radial-gradient", "conic-gradient", "repeating-conic-gradient",
    "url", "var",
})

_FONT_FACE_DESCRIPTORS = frozenset({
    "font-family", "src", "font-weight", "font-style", "font-stretch",
    "font-display", "unicode-range", "ascent-override", "descent-override",
    "line-gap-override", "size-adjust",
})
_FONT_FORMATS = frozenset({
    "woff2", "woff", "truetype", "opentype", "svg", "embedded-opentype", "collection",
})
_FONT_TECHS = frozenset({
    "features-opentype", "features-aat", "features-graphite", "variations",
    "color-colrv0", "color-colrv1", "color-svg", "color-sbix", "color-cbdt",
    "palettes", "incremental",
})

_MEDIA_FEATURES = frozenset({
    "width", "min-width", "max-width", "height", "min-height", "max-height",
    "aspect-ratio", "min-aspect-ratio", "max-aspect-ratio", "orientation",
    "resolution", "min-resolution", "max-resolution", "scan", "grid", "update",
    "overflow-block", "overflow-inline", "color", "min-color", "max-color",
    "color-index", "monochrome", "color-gamut", "pointer", "any-pointer",
    "hover", "any-hover", "prefers-color-scheme", "prefers-reduced-motion",
    "prefers-contrast", "forced-colors", "inverted-colors", "scripting",
    "inline-size", "min-inline-size", "max-inline-size", "block-size",
    "min-block-size", "max-block-size",
})

_PROPERTY_SYNTAX_TYPES = frozenset({
    "length", "number", "percentage", "length-percentage", "color", "image", "url",
    "integer", "angle", "time", "resolution", "transform-function", "transform-list",
    "custom-ident", "string",
})

# Closed standard HTML and common SVG element tag names for type selectors.
_HTML_SVG_TAGS = frozenset({
    "a", "abbr", "address", "area", "article", "aside", "audio", "b", "base", "bdi",
    "bdo", "blockquote", "body", "br", "button", "canvas", "caption", "cite", "code",
    "col", "colgroup", "data", "datalist", "dd", "del", "details", "dfn", "dialog",
    "div", "dl", "dt", "em", "embed", "fieldset", "figcaption", "figure", "footer",
    "form", "h1", "h2", "h3", "h4", "h5", "h6", "head", "header", "hgroup", "hr",
    "html", "i", "iframe", "img", "input", "ins", "kbd", "label", "legend", "li",
    "link", "main", "map", "mark", "menu", "meta", "meter", "nav", "noscript", "object",
    "ol", "optgroup", "option", "output", "p", "picture", "pre", "progress", "q", "rp",
    "rt", "ruby", "s", "samp", "script", "search", "section", "select", "slot", "small",
    "source", "span", "strong", "style", "sub", "summary", "sup", "svg", "table",
    "tbody", "td", "template", "textarea", "tfoot", "th", "thead", "time", "title",
    "tr", "track", "u", "ul", "var", "video", "wbr",
    "circle", "defs", "ellipse", "g", "line", "path", "polygon", "polyline", "rect",
    "text", "tspan", "use",
})

_CSS_PSEUDOS = frozenset({
    "active", "after", "any-link", "autofill", "backdrop", "before", "blank", "checked",
    "cue", "default", "defined", "dir", "disabled", "empty", "enabled", "file-selector-button",
    "first", "first-child", "first-letter", "first-line", "first-of-type", "focus",
    "focus-visible", "focus-within", "fullscreen", "has", "host", "host-context", "hover",
    "in-range", "indeterminate", "invalid", "is", "lang", "last-child", "last-of-type",
    "left", "link", "marker", "modal", "not", "nth-child", "nth-last-child",
    "nth-last-of-type", "nth-of-type", "only-child", "only-of-type", "open", "optional",
    "out-of-range", "placeholder", "placeholder-shown", "popover-open", "read-only",
    "read-write", "required", "right", "root", "scope", "selection", "slotted", "target",
    "user-invalid", "user-valid", "valid", "visited", "where",
})

_QUERY_BLOCK_AT_RULES = frozenset({"media", "supports"})
_ANIMATION_NAME_PROPERTIES = frozenset({
    "animation", "animation-name", "-webkit-animation", "-webkit-animation-name",
})
_COUNTER_PROPERTIES = frozenset({"counter-reset", "counter-increment", "counter-set"})
_CONTAINER_TYPE_KEYWORDS = frozenset({"normal", "size", "inline-size"})
_FORBIDDEN_CONTAINER_NAMES = frozenset({"none", "and", "not", "or"})
_CSS_WIDE_KEYWORDS = frozenset({"initial", "inherit", "unset", "revert", "revert-layer"})
_GENERIC_FONT_FAMILIES = frozenset({
    "serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui",
    "ui-serif", "ui-sans-serif", "ui-monospace", "ui-rounded", "emoji", "math", "fangsong",
})
_FORBIDDEN_UNQUOTED_FONT_KEYWORDS = (
    _CSS_WIDE_KEYWORDS | _GENERIC_FONT_FAMILIES | frozenset({"default"})
)
_FONT_NAME_TOKEN = re.compile(r"[A-Za-z0-9_-]+")
_INT_TOKEN = re.compile(r"^[+-]?\d+$")
_GRID_REGION_NAMES = frozenset({
    "header", "footer", "aside", "main", "nav", "section", "article", "form", "search",
    "banner", "complementary", "contentinfo", "navigation", "region",
})
_OPENTYPE_PROPERTIES = frozenset({
    "font-feature-settings", "font-variation-settings", "font-language-override",
})
_FONT_TAG = re.compile(r"[ -~]{4}")
_LANGUAGE_SYSTEM_TAG = re.compile(r"[ -~]{1,4}")
_NONNEGATIVE_INT = re.compile(r"\+?[0-9]+|-0+")
_GRID_CELL = re.compile(r"[a-zA-Z0-9_\-\x80-\U0010ffff]+|\.+|[^ \t\n]")
_GRID_RESERVED = _CSS_WIDE_KEYWORDS | {"default", "auto", "span"}
_GRID_TEMPLATES = frozenset({
    "grid", "grid-template", "grid-template-columns", "grid-template-rows",
})
_GRID_LINE_COUNTS = {
    "grid-row-start": 1, "grid-row-end": 1, "grid-column-start": 1, "grid-column-end": 1,
    "grid-row": 2, "grid-column": 2, "grid-area": 4,
}

_MetadataCheck = Callable[[str, str], bool]


@dataclass(frozen=True)
class _CssDeclaredSymbols:
    keyframes: frozenset[str] = frozenset()
    font_families: frozenset[str] = frozenset()
    containers: frozenset[str] = frozenset()
    counters: frozenset[str] = frozenset()
    grid_placements: frozenset[str] = frozenset()


_EMPTY_SYMBOLS = _CssDeclaredSymbols()


@dataclass(frozen=True)
class _CssToken:
    kind: str
    value: str
    start: int
    end: int
    unit: str = ""


@dataclass(frozen=True)
class _CssBlock:
    open_char: str
    items: tuple[_CssNode, ...]
    start: int
    end: int


@dataclass(frozen=True)
class _CssFunction:
    name: str
    items: tuple[_CssNode, ...]
    start: int
    end: int


_CssNode = _CssToken | _CssBlock | _CssFunction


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
        or _NON_PRINTABLE_MID_MIN <= code <= _NON_PRINTABLE_MID_MAX
        or code == _NON_PRINTABLE_DEL
    )


def _would_start_ident(text: str, pos: int) -> bool:
    length = len(text)
    if pos >= length:
        return False
    char = text[pos]
    if char == "-":
        if pos + 1 >= length:
            return False
        nxt = text[pos + 1]
        return _is_ident_start(nxt) or nxt == "-" or _is_valid_escape(text, pos + 1)
    if _is_ident_start(char):
        return True
    return _is_valid_escape(text, pos)


def _would_start_number(text: str, pos: int) -> bool:
    length = len(text)
    if pos >= length:
        return False
    char = text[pos]
    if "0" <= char <= "9":
        return True
    if char == ".":
        return pos + 1 < length and "0" <= text[pos + 1] <= "9"
    if char in "+-" and pos + 1 < length:
        nxt = text[pos + 1]
        return ("0" <= nxt <= "9") or (
            nxt == "." and pos + 2 < length and "0" <= text[pos + 2] <= "9"
        )
    return False


def _consume_escape(text: str, pos: int) -> tuple[str, int]:
    """Consume a CSS escape sequence starting after the backslash."""
    length = len(text)
    if pos >= length:
        return "\ufffd", pos
    if text[pos] in _HEX_DIGITS:
        end = pos
        while end < length and end - pos < _MAX_HEX_ESCAPE_LEN and text[end] in _HEX_DIGITS:
            end += 1
        codepoint = int(text[pos:end], 16)
        if end < length and text[end] in _WS_CHARS:
            end += 1
        if (
            codepoint == 0
            or codepoint > _MAX_UNICODE
            or _SURROGATE_MIN <= codepoint <= _SURROGATE_MAX
        ):
            return "\ufffd", end
        return chr(codepoint), end
    return text[pos], pos + 1


def _consume_ident(text: str, pos: int) -> tuple[str, int]:
    length = len(text)
    chars: list[str] = []
    while pos < length:
        if _is_ident_char(text[pos]):
            chars.append(text[pos])
            pos += 1
        elif _is_valid_escape(text, pos):
            decoded, pos = _consume_escape(text, pos + 1)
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
    quote = text[pos]
    start = pos
    pos += 1
    length = len(text)
    chars: list[str] = []
    while pos < length:
        char = text[pos]
        if char == quote:
            return _CssToken("string", "".join(chars), start, pos + 1), pos + 1
        if char == "\n":
            return _CssToken("bad-string", "".join(chars), start, pos), pos
        if char == "\\":
            if pos + 1 >= length:
                return _CssToken("bad-string", "".join(chars), start, pos + 1), pos + 1
            if text[pos + 1] == "\n":
                pos += 2
                continue
            decoded, pos = _consume_escape(text, pos + 1)
            chars.append(decoded)
            continue
        chars.append(char)
        pos += 1
    return _CssToken("bad-string", "".join(chars), start, pos), pos


def _consume_bad_url_remnants(text: str, pos: int) -> int:
    length = len(text)
    while pos < length:
        if text[pos] == ")":
            return pos + 1
        if _is_valid_escape(text, pos):
            _, pos = _consume_escape(text, pos + 1)
        else:
            pos += 1
    return pos


def _consume_url(text: str, start: int, pos: int) -> tuple[_CssToken, int]:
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
            return _CssToken("bad-url", "".join(chars), start, end), end
        if char in "\"'(" or _is_non_printable_url_char(char):
            end = _consume_bad_url_remnants(text, pos + 1)
            return _CssToken("bad-url", "".join(chars), start, end), end
        if char == "\\":
            if _is_valid_escape(text, pos):
                decoded, pos = _consume_escape(text, pos + 1)
                chars.append(decoded)
                continue
            end = _consume_bad_url_remnants(text, pos + 1)
            return _CssToken("bad-url", "".join(chars), start, end), end
        chars.append(char)
        pos += 1
    return _CssToken("bad-url", "".join(chars), start, pos), pos


def _consume_ident_like(text: str, start: int) -> tuple[_CssToken, int]:
    name, pos = _consume_ident(text, start)
    length = len(text)
    if pos < length and text[pos] == "(":
        if name.lower() == "url":
            probe = pos + 1
            while probe < length and text[probe] in _WS_CHARS:
                probe += 1
            if probe >= length or text[probe] not in "\"'":
                return _consume_url(text, start, pos + 1)
        return _CssToken("function", name, start, pos + 1), pos + 1
    return _CssToken("ident", name, start, pos), pos


def _consume_numeric_token(text: str, start: int) -> tuple[_CssToken, int]:
    num, pos = _consume_number(text, start)
    length = len(text)
    if _would_start_ident(text, pos):
        unit, pos = _consume_ident(text, pos)
        return _CssToken("dimension", f"{num}{unit}", start, pos, unit=unit), pos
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
            stack[-1][3].append(token)
            continue
        if token.kind == "function":
            stack.append((")", token.value, token.start, []))
        elif token.kind == "delim" and token.value in "([{":
            closing = {"(": ")", "[": "]", "{": "}"}[token.value]
            stack.append((closing, None, token.start, []))
        elif token.kind == "delim" and token.value in ")]}":
            if len(stack) > 1 and stack[-1][0] == token.value:
                closing, fn_name, start, items = stack.pop()
                node: _CssNode = (
                    _CssFunction(fn_name, tuple(items), start, token.end)
                    if fn_name is not None
                    else _CssBlock({"": "", ")": "(", "]": "[", "}": "{"}[closing],
                                   tuple(items), start, token.end)
                )
                stack[-1][3].append(node)
            else:
                malformed = True
        else:
            stack[-1][3].append(token)
    if malformed or len(stack) != 1:
        return None, comments
    return tuple(stack[0][3]), comments


def _is_token(node: _CssNode, kind: str, value: str | None = None) -> bool:
    return (
        isinstance(node, _CssToken)
        and node.kind == kind
        and (value is None or node.value == value)
    )


def _trim_ws(nodes: Sequence[_CssNode]) -> tuple[_CssNode, ...]:
    start = 0
    end = len(nodes)
    while start < end and _is_token(nodes[start], "ws"):
        start += 1
    while end > start and _is_token(nodes[end - 1], "ws"):
        end -= 1
    return tuple(nodes[start:end])


def _split_top_level(nodes: Sequence[_CssNode], delimiter: str) -> list[tuple[_CssNode, ...]]:
    groups: list[tuple[_CssNode, ...]] = []
    current: list[_CssNode] = []
    for node in nodes:
        if _is_token(node, "delim", delimiter):
            groups.append(tuple(current))
            current = []
        else:
            current.append(node)
    groups.append(tuple(current))
    return groups


def _is_valid_css_url(value: str) -> bool:
    return bool(value) and not any(ch.isspace() for ch in value)


def _is_valid_hex_color(value: str) -> bool:
    return len(value) in _HEX_COLOR_LENGTHS and all(ch in _HEX_DIGITS for ch in value)


def _is_valid_css_dimension(unit: str) -> bool:
    return unit.lower() in _CSS_UNITS


def _is_property_syntax(value: str) -> bool:
    cleaned = value.strip()
    if cleaned == "*":
        return True
    parts = [part.strip() for part in cleaned.split("|")]
    for part in parts:
        if not part:
            return False
        base = part[:-1] if part[-1] in "+#" else part
        if base.startswith("<") and base.endswith(">"):
            if base[1:-1] not in _PROPERTY_SYNTAX_TYPES:
                return False
        elif _ASCII_IDENT.fullmatch(base) is None:
            return False
    return True


def _nodes_decoded_text(nodes: Sequence[_CssNode]) -> str:
    """Reconstruct clean human-readable text with CSS escapes decoded."""
    pieces: list[str] = []
    for node in nodes:
        if isinstance(node, _CssToken):
            if node.kind == "ws":
                pieces.append(" ")
            elif node.kind == "comment":
                continue
            elif node.kind == "percentage":
                pieces.append(f"{node.value}%")
            else:
                pieces.append(node.value)
        elif isinstance(node, _CssFunction):
            pieces.append(f"{node.name}({_nodes_decoded_text(node.items)})")
        else:
            pieces.append(_nodes_decoded_text(node.items))
    return " ".join("".join(pieces).split())


def _strip_important(nodes: Sequence[_CssNode]) -> tuple[tuple[_CssNode, ...], bool]:
    trimmed = _trim_ws(nodes)
    non_ws = [node for node in trimmed if not _is_token(node, "ws")]
    if (
        len(non_ws) >= _IMPORTANT_LEN
        and _is_token(non_ws[-2], "delim", "!")
        and isinstance(non_ws[-1], _CssToken)
        and non_ws[-1].kind == "ident"
        and non_ws[-1].value.lower() == "important"
    ):
        cut = len(trimmed) - 1
        seen_important = False
        while cut >= 0:
            if _is_token(trimmed[cut], "ws"):
                cut -= 1
                continue
            if not seen_important:
                seen_important = True
                cut -= 1
                continue
            return _trim_ws(trimmed[:cut]), True
    return trimmed, False


def _is_valid_font_var(node: _CssFunction, *, symbols: _CssDeclaredSymbols) -> bool:
    groups = _split_top_level(node.items, ",")
    name_nodes = _trim_ws(groups[0]) if groups else ()
    valid_name = (
        len(name_nodes) == 1
        and isinstance(name_nodes[0], _CssToken)
        and name_nodes[0].kind == "ident"
        and _CUSTOM_PROP_NAME.fullmatch(name_nodes[0].value) is not None
    )
    if not valid_name:
        return False
    return len(groups) == 1 or all(
        _is_known_font_family_item(group, symbols=symbols) for group in groups[1:]
    )


def _parse_quoted_font_family(value: str, *, allow_generic: bool) -> str | None:
    if any(ch in "\r\n\t\f\v" for ch in value):
        return None
    parts = value.strip().split()
    if not parts or not all(_FONT_NAME_TOKEN.fullmatch(part) for part in parts):
        return None
    if not any(any(ch.isalpha() for ch in part) for part in parts):
        return None
    normalized = " ".join(parts).lower()
    if not allow_generic and normalized in _CSS_WIDE_KEYWORDS:
        return None
    return normalized


def _parse_font_family_name(
    nodes: Sequence[_CssNode], *, allow_generic: bool = False
) -> str | None:
    """Parse a CSS `<family-name>` (`<string>` or `<custom-ident>+`) into a canonical key."""
    trimmed = _trim_ws(nodes)
    if not trimmed:
        return None
    first = trimmed[0]
    if len(trimmed) == 1 and isinstance(first, _CssToken) and first.kind == "string":
        return _parse_quoted_font_family(first.value, allow_generic=allow_generic)
    if all(isinstance(node, _CssToken) and node.kind in ("ident", "ws") for node in trimmed):
        idents = [
            node.value
            for node in trimmed
            if isinstance(node, _CssToken) and node.kind == "ident"
        ]
        if not idents or not all(_ASCII_IDENT.fullmatch(ident) for ident in idents):
            return None
        lowered = " ".join(idents).lower()
        if len(idents) == 1 and not allow_generic and lowered in _FORBIDDEN_UNQUOTED_FONT_KEYWORDS:
            return None
        return lowered
    return None


def _is_known_font_family_item(
    nodes: Sequence[_CssNode], *, symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS
) -> bool:
    trimmed = _trim_ws(nodes)
    if not trimmed:
        return False
    first = trimmed[0]
    if len(trimmed) == 1 and isinstance(first, _CssFunction) and first.name.lower() == "var":
        return _is_valid_font_var(first, symbols=symbols)
    family = _parse_font_family_name(trimmed, allow_generic=True)
    return family is not None and (
        family in _KNOWN_FONT_FAMILIES or family in symbols.font_families
    )


def _is_structural_font_family_value(
    nodes: Sequence[_CssNode], *, symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS
) -> bool:
    groups = _split_top_level(nodes, ",")
    if not groups:
        return False
    if len(groups) == 1:
        trimmed = _trim_ws(groups[0])
        if (
            len(trimmed) == 1
            and isinstance(trimmed[0], _CssToken)
            and trimmed[0].kind == "ident"
            and trimmed[0].value.lower() in _CSS_WIDE_KEYWORDS
        ):
            return True
    return all(_is_known_font_family_item(group, symbols=symbols) for group in groups)


def _is_structural_font_shorthand(
    nodes: Sequence[_CssNode], *, symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS
) -> bool:
    """Validate `font:` shorthand: optional size/style/weight prefix + known font-family list."""
    groups = _split_top_level(nodes, ",")
    if not groups:
        return False
    if len(groups) > 1 and not all(
        _is_known_font_family_item(g, symbols=symbols) for g in groups[1:]
    ):
        return False
    first = _trim_ws(groups[0])
    if not first:
        return False
    # Single CSS-wide keyword (e.g., `font: inherit`).
    if len(first) == 1 and isinstance(first[0], _CssToken) and first[0].kind == "ident":
        return first[0].value.lower() in _CSS_KEYWORDS
    for split_at in range(len(first)):
        family_part = _trim_ws(first[split_at:])
        prefix_part = _trim_ws(first[:split_at])
        if _is_known_font_family_item(family_part, symbols=symbols) and (
            not prefix_part
            or _is_structural_value_nodes(prefix_part, prop="font-size", symbols=symbols)
        ):
            return True
    return False


def _is_structural_unicode_range(nodes: Sequence[_CssNode]) -> bool:
    groups = _split_top_level(nodes, ",")
    if not groups:
        return False
    for group in groups:
        cleaned = "".join(
            node.value
            for node in group
            if isinstance(node, _CssToken) and node.kind != "ws"
        )
        if not cleaned or _UNICODE_RANGE_ITEM.fullmatch(cleaned) is None:
            return False
    return True


def _is_structural_src_function(node: _CssFunction, *, symbols: _CssDeclaredSymbols) -> bool:
    func = node.name.lower()
    inner = _trim_ws(node.items)
    if func == "local":
        family = _parse_font_family_name(inner, allow_generic=False)
        return family is not None and (
            family in _KNOWN_FONT_FAMILIES or family in symbols.font_families
        )
    if len(inner) != 1 or not isinstance(inner[0], _CssToken):
        return False
    token = inner[0]
    if func == "url":
        return token.kind == "string" and _is_valid_css_url(token.value)
    if func == "format":
        return token.kind in ("string", "ident") and token.value.lower() in _FONT_FORMATS
    if func == "tech":
        return token.kind in ("string", "ident") and token.value.lower() in _FONT_TECHS
    return False


def _src_item_is_external_or_known(item: _CssNode) -> bool:
    if isinstance(item, _CssToken) and item.kind == "url":
        return _is_valid_css_url(item.value)
    if isinstance(item, _CssFunction):
        func = item.name.lower()
        if func == "url":
            return _is_structural_url_function(item)
        if func == "local":
            family = _parse_font_family_name(item.items, allow_generic=False)
            return family is not None and family in _KNOWN_FONT_FAMILIES
    return False


def _is_structural_font_face_src(
    nodes: Sequence[_CssNode],
    *,
    symbols: _CssDeclaredSymbols,
    require_real_source: bool = False,
) -> bool:
    groups = _split_top_level(nodes, ",")
    if not groups:
        return False
    has_real_source = False
    for group in groups:
        items = [node for node in group if not _is_token(node, "ws")]
        if not items:
            return False
        for item in items:
            if isinstance(item, _CssToken) and item.kind == "url":
                if not _is_valid_css_url(item.value):
                    return False
                has_real_source = True
            elif isinstance(item, _CssFunction):
                if not _is_structural_src_function(item, symbols=symbols):
                    return False
                if _src_item_is_external_or_known(item):
                    has_real_source = True
            else:
                return False
    return has_real_source if require_real_source else True


def _is_structural_url_function(node: _CssFunction) -> bool:
    inner = _trim_ws(node.items)
    return (
        len(inner) == 1
        and isinstance(inner[0], _CssToken)
        and inner[0].kind == "string"
        and _is_valid_css_url(inner[0].value)
    )


def _is_structural_var_function(
    node: _CssFunction,
    *,
    prop: str | None,
    primitive_only: bool,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> bool:
    groups = _split_top_level(node.items, ",")
    if not groups:
        return False
    name_nodes = _trim_ws(groups[0])
    if (
        len(name_nodes) != 1
        or not isinstance(name_nodes[0], _CssToken)
        or name_nodes[0].kind != "ident"
        or _CUSTOM_PROP_NAME.fullmatch(name_nodes[0].value) is None
    ):
        return False
    if len(groups) == 1:
        return True
    fallback_groups = groups[1:]
    fallback = _trim_ws([item for group in fallback_groups for item in group])
    if not fallback:
        return False
    if primitive_only:
        return _is_primitive_value_nodes(fallback)
    if prop in _GRID_LINE_COUNTS:
        return len(fallback_groups) == 1 and _is_grid_line(fallback, prop=prop, symbols=symbols)
    return _is_structural_value_nodes(fallback, prop=prop, symbols=symbols)


def _is_primitive_token(token: _CssToken) -> bool:
    return (
        token.kind in ("ws", "number", "percentage")
        or (token.kind == "dimension" and _is_valid_css_dimension(token.unit))
        or (token.kind == "hash" and _is_valid_hex_color(token.value))
        or (token.kind == "url" and _is_valid_css_url(token.value))
        or (token.kind == "delim" and token.value in _PRIMITIVE_DELIMS)
    )


def _is_primitive_value_node(node: _CssNode) -> bool:
    """Strict non-lexical CSS primitive check for custom properties (`--*`)."""
    if isinstance(node, _CssToken):
        return _is_primitive_token(node)
    if isinstance(node, _CssBlock):
        return node.open_char == "(" and _is_primitive_value_nodes(node.items)
    func = node.name.lower()
    if func == "url":
        return _is_structural_url_function(node)
    if func == "var":
        return _is_structural_var_function(node, prop=None, primitive_only=True)
    return func in _PRIMITIVE_FUNCTIONS and _is_primitive_value_nodes(node.items)


def _is_primitive_value_nodes(nodes: Sequence[_CssNode]) -> bool:
    return bool(_trim_ws(nodes)) and all(_is_primitive_value_node(node) for node in nodes)


def _is_structural_token(
    token: _CssToken,
    *,
    prop: str | None,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> bool:
    if token.kind == "ident":
        lowered = token.value.lower()
        return (
            lowered in _CSS_KEYWORDS
            or (
                prop in ("transition", "transition-property", "will-change")
                and lowered in _STRUCTURAL_PROPERTIES
            )
            or (prop in _ANIMATION_NAME_PROPERTIES and token.value in symbols.keyframes)
        )
    return (
        _is_primitive_token(token)
        or (token.kind == "delim" and token.value in _VALUE_DELIMS)
    )


def _is_structural_value_node(
    node: _CssNode,
    *,
    prop: str | None,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> bool:
    if isinstance(node, _CssToken):
        return _is_structural_token(node, prop=prop, symbols=symbols)
    if isinstance(node, _CssBlock):
        return (
            node.open_char == "[" and prop in _GRID_TEMPLATES
            and all(
                _is_token(item, "ws") or (
                    isinstance(item, _CssToken) and item.kind == "ident"
                    and item.value.lower() not in _GRID_RESERVED
                ) for item in node.items
            )
        ) or (
            node.open_char == "("
            and _is_structural_value_nodes(node.items, prop=prop, symbols=symbols)
        )
    func = node.name.lower()
    if func == "url":
        return _is_structural_url_function(node)
    if func == "var":
        return _is_structural_var_function(
            node, prop=prop, primitive_only=False, symbols=symbols
        )
    if func == "env":
        inner = _trim_ws(node.items)
        return (
            len(inner) == 1
            and isinstance(inner[0], _CssToken)
            and inner[0].kind == "ident"
            and _ASCII_IDENT.fullmatch(inner[0].value) is not None
        )
    return func in _STRUCTURAL_FUNCTIONS and _is_structural_value_nodes(
        node.items, prop=prop if func == "repeat" else None, symbols=symbols
    )


def _is_structural_value_nodes(
    nodes: Sequence[_CssNode],
    *,
    prop: str | None,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> bool:
    return bool(_trim_ws(nodes)) and all(
        _is_structural_value_node(node, prop=prop, symbols=symbols) for node in nodes
    )


def _declared_container_name(nodes: Sequence[_CssNode]) -> str | None:
    """Parse a single structural container name (`container-name: card`)."""
    trimmed = _trim_ws(nodes)
    if len(trimmed) != 1 or not isinstance(trimmed[0], _CssToken):
        return None
    token = trimmed[0]
    if token.kind != "ident" or _ASCII_IDENT.fullmatch(token.value) is None:
        return None
    lowered = token.value.lower()
    if lowered in _FORBIDDEN_CONTAINER_NAMES or lowered in _CSS_WIDE_KEYWORDS:
        return None
    return token.value


def _is_structural_container_declaration(prop: str, cleaned: Sequence[_CssNode]) -> bool:
    if prop == "container-name":
        if (
            len(cleaned) == 1
            and isinstance(cleaned[0], _CssToken)
            and cleaned[0].kind == "ident"
            and cleaned[0].value.lower() in ("none", *_CSS_WIDE_KEYWORDS)
        ):
            return True
        return _declared_container_name(cleaned) is not None
    # `container: <name> [ / <type> ]`
    parts = _split_top_level(cleaned, "/")
    if len(parts) not in (1, 2):
        return False
    name_ok = _is_structural_container_declaration("container-name", _trim_ws(parts[0]))
    if not name_ok:
        return False
    if len(parts) == 1:
        return True
    type_nodes = _trim_ws(parts[1])
    return (
        len(type_nodes) == 1
        and isinstance(type_nodes[0], _CssToken)
        and type_nodes[0].kind == "ident"
        and type_nodes[0].value.lower() in _CONTAINER_TYPE_KEYWORDS
    )


_COUNTER_RESET_MAX_TOKENS = 2


def _declared_counter_reset_name(nodes: Sequence[_CssNode]) -> str | None:
    """Parse a single `counter-reset: <ident> [<integer>]` declaration."""
    items = [node for node in nodes if not _is_token(node, "ws")]
    if not items or len(items) > _COUNTER_RESET_MAX_TOKENS:
        return None
    first = items[0]
    if (
        not isinstance(first, _CssToken)
        or first.kind != "ident"
        or _ASCII_IDENT.fullmatch(first.value) is None
    ):
        return None
    lowered = first.value.lower()
    if lowered == "none" or lowered in _CSS_WIDE_KEYWORDS:
        return None
    if len(items) == _COUNTER_RESET_MAX_TOKENS and (
        not isinstance(items[1], _CssToken)
        or items[1].kind != "number"
        or _INT_TOKEN.fullmatch(items[1].value) is None
    ):
        return None
    return first.value


def _is_structural_counter_declaration(
    prop: str, cleaned: Sequence[_CssNode], *, symbols: _CssDeclaredSymbols
) -> bool:
    items = [node for node in cleaned if not _is_token(node, "ws")]
    if not items:
        return False
    if (
        len(items) == 1
        and isinstance(items[0], _CssToken)
        and items[0].kind == "ident"
        and items[0].value.lower() in ("none", *_CSS_WIDE_KEYWORDS)
    ):
        return True
    if prop == "counter-reset":
        return _declared_counter_reset_name(items) is not None
    # `counter-increment` / `counter-set`: only declared counter names (+ optional integers).
    idx = 0
    while idx < len(items):
        cur = items[idx]
        if (
            not isinstance(cur, _CssToken)
            or cur.kind != "ident"
            or cur.value not in symbols.counters
        ):
            return False
        idx += 1
        if (
            idx < len(items)
            and isinstance(items[idx], _CssToken)
            and items[idx].kind == "number"
            and _INT_TOKEN.fullmatch(items[idx].value) is not None
        ):
            idx += 1
    return True


def _is_structural_property_descriptor(prop: str, cleaned: Sequence[_CssNode]) -> bool:
    if prop == "syntax":
        return (
            len(cleaned) == 1
            and isinstance(cleaned[0], _CssToken)
            and cleaned[0].kind == "string"
            and _is_property_syntax(cleaned[0].value)
        )
    if prop == "inherits":
        return (
            len(cleaned) == 1
            and isinstance(cleaned[0], _CssToken)
            and cleaned[0].kind == "ident"
            and cleaned[0].value.lower() in ("true", "false")
        )
    if prop == "initial-value":
        return _is_primitive_value_nodes(cleaned) or _is_structural_value_nodes(
            cleaned, prop=None
        )
    return False


def _is_structural_font_face_descriptor(
    prop: str, cleaned: Sequence[_CssNode], *, symbols: _CssDeclaredSymbols
) -> bool:
    if prop not in _FONT_FACE_DESCRIPTORS:
        return False
    if prop == "font-family":
        family = _parse_font_family_name(cleaned, allow_generic=False)
        return family is not None and (
            family in _KNOWN_FONT_FAMILIES or family in symbols.font_families
        )
    if prop == "src":
        return _is_structural_font_face_src(cleaned, symbols=symbols)
    if prop == "unicode-range":
        return _is_structural_unicode_range(cleaned)
    return _is_structural_value_nodes(cleaned, prop=prop, symbols=symbols)


def _is_single_keyword(nodes: Sequence[_CssNode], allowed: frozenset[str]) -> bool:
    return (
        len(nodes) == 1 and isinstance(nodes[0], _CssToken)
        and nodes[0].kind == "ident" and nodes[0].value.lower() in allowed
    )


def _is_opentype_setting(prop: str, group: Sequence[_CssNode]) -> bool:
    items = [node for node in group if not _is_token(node, "ws")]
    if not items or not isinstance(items[0], _CssToken) or items[0].kind != "string":
        return False
    tag, *settings = items
    if prop == "font-language-override":
        return not settings and _LANGUAGE_SYSTEM_TAG.fullmatch(tag.value) is not None
    if not _FONT_TAG.fullmatch(tag.value):
        return False
    if prop == "font-variation-settings":
        return len(settings) == 1 and _is_token(settings[0], "number")
    if not settings or _is_single_keyword(settings, frozenset({"on", "off"})):
        return True
    return (
        len(settings) == 1 and isinstance(settings[0], _CssToken)
        and settings[0].kind == "number"
        and _NONNEGATIVE_INT.fullmatch(settings[0].value) is not None
    )


def _is_opentype_value(cleaned: Sequence[_CssNode], prop: str) -> bool:
    if _is_single_keyword(cleaned, _CSS_WIDE_KEYWORDS | {"normal"}):
        return True
    groups = _split_top_level(cleaned, ",")
    return (prop != "font-language-override" or len(groups) == 1) and all(
        _is_opentype_setting(prop, group) for group in groups
    )


def _is_grid_template(nodes: Sequence[_CssNode], placements: frozenset[str]) -> bool:
    if _is_single_keyword(nodes, _CSS_WIDE_KEYWORDS | {"none"}):
        return True
    # An arbitrary sentence is also a syntactically valid one-row template. Exclude
    # only layout region names or names corroborated by actual grid-area placements.
    areas: dict[str, list[tuple[int, int]]] = {}
    width = None
    for y, row in enumerate(node for node in nodes if not _is_token(node, "ws")):
        if not isinstance(row, _CssToken) or row.kind != "string":
            return False
        cells = _GRID_CELL.findall(row.value)
        if not cells or (width is not None and width != len(cells)):
            return False
        width = len(cells)
        for x, cell in enumerate(cells):
            if cell.startswith("."):
                continue
            if cell not in _GRID_REGION_NAMES and cell not in placements:
                return False
            areas.setdefault(cell, []).append((y, x))
    for positions in areas.values():
        ys, xs = zip(*positions, strict=True)
        if len(positions) != (max(ys) - min(ys) + 1) * (max(xs) - min(xs) + 1):
            return False
    return width is not None


def _is_declared_numeric_counter(node: _CssNode, symbols: _CssDeclaredSymbols) -> bool:
    if not isinstance(node, _CssFunction) or node.name.lower() != "counter":
        return False
    groups = [_trim_ws(group) for group in _split_top_level(node.items, ",")]
    name, *style = groups
    return (
        len(name) == 1 and isinstance(name[0], _CssToken) and name[0].kind == "ident"
        and name[0].value in symbols.counters
        and (not style or (
            len(style) == 1 and _is_single_keyword(style[0], frozenset({"decimal"}))
        ))
    )


def _is_grid_line(nodes: Sequence[_CssNode], *, prop: str, symbols: _CssDeclaredSymbols) -> bool:
    items = [item for item in nodes if not _is_token(item, "ws")]
    if _is_single_keyword(items, frozenset({"auto"})):
        return True
    if any(isinstance(item, _CssFunction) for item in items) and _is_structural_value_nodes(
        items, prop=prop, symbols=symbols,
    ):
        return True
    # CSS Grid accepts one custom line name and/or a nonzero index, in either
    # order. An explicit span only accepts a positive index.
    keywords = [item.value.lower() for item in items if _is_token(item, "ident")]
    indices = [item.value for item in items if _is_token(item, "number")]
    names = [key for key in keywords if key != "span"]
    return (
        len(keywords) + len(indices) == len(items)
        and bool(names or indices) and len(names) <= 1 and len(indices) <= 1
        and keywords.count("span") <= 1 and not _GRID_RESERVED.intersection(names)
        and all(re.fullmatch(r"[+-]?0*[1-9][0-9]*", value) for value in indices)
        and not ("span" in keywords and any(value.startswith("-") for value in indices))
    )


def _is_grid_shorthand(prop: str, nodes: Sequence[_CssNode], symbols: _CssDeclaredSymbols) -> bool:
    rows, *columns = _split_top_level(nodes, "/")
    if len(columns) > 1 or any(
        not _is_structural_value_nodes(column, prop=prop, symbols=symbols) for column in columns
    ):
        return False
    area_rows = [node for node in rows if _is_token(node, "string")]
    if area_rows and not _is_grid_template(area_rows, symbols.grid_placements):
        return False
    return bool(_trim_ws(rows)) and all(
        _is_token(node, "string") or _is_structural_value_node(node, prop=prop, symbols=symbols)
        for node in rows
    )


def _is_structural_regular_property(
    prop: str, cleaned: Sequence[_CssNode], *, symbols: _CssDeclaredSymbols
) -> bool:
    if prop in _FONT_FAMILY_PROPERTIES:
        return (
            _is_structural_font_family_value(cleaned, symbols=symbols)
            if prop == "font-family"
            else _is_structural_font_shorthand(cleaned, symbols=symbols)
        )
    if prop in ("container", "container-name"):
        return _is_structural_container_declaration(prop, cleaned)
    if prop in _COUNTER_PROPERTIES:
        return _is_structural_counter_declaration(prop, cleaned, symbols=symbols)
    if prop == "grid-template-areas":
        return _is_grid_template(cleaned, symbols.grid_placements)
    if prop in {"grid", "grid-template"}:
        return _is_grid_shorthand(prop, cleaned, symbols)
    if prop in _GRID_LINE_COUNTS:
        lines = _split_top_level(cleaned, "/")
        return _is_single_keyword(cleaned, _CSS_WIDE_KEYWORDS) or (
            len(lines) <= _GRID_LINE_COUNTS[prop]
            and all(_is_grid_line(line, prop=prop, symbols=symbols) for line in lines)
        )
    return (
        prop == "content"
        and len(cleaned) == 1
        and isinstance(cleaned[0], _CssToken)
        and cleaned[0].kind == "ident"
        and cleaned[0].value.lower() in ("none", "normal")
    ) or (
        prop in _STRUCTURAL_PROPERTIES
        and _is_structural_value_nodes(cleaned, prop=prop, symbols=symbols)
    )


def _is_structural_declaration_value(
    prop_raw: str,
    value_nodes: Sequence[_CssNode],
    *,
    at_rule: str | None,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> bool:
    cleaned, _ = _strip_important(value_nodes)
    if not cleaned:
        return False
    if _CUSTOM_PROP_NAME.fullmatch(prop_raw) is not None:
        return _is_primitive_value_nodes(cleaned)
    prop = prop_raw.lower()
    if at_rule == "property":
        return _is_structural_property_descriptor(prop, cleaned)
    if prop in _OPENTYPE_PROPERTIES:
        return _is_opentype_value(cleaned, prop)
    if at_rule == "font-face":
        return _is_structural_font_face_descriptor(prop, cleaned, symbols=symbols)
    return _is_structural_regular_property(prop, cleaned, symbols=symbols)


def _inspect_declaration_list(
    nodes: Sequence[_CssNode],
    raw: str,
    *,
    at_rule: str | None,
    authored: list[str],
    allow_structural: bool = True,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> None:
    for part in _split_top_level(nodes, ";"):
        trimmed = _trim_ws(part)
        if not trimmed:
            continue
        colon_index = next(
            (idx for idx, item in enumerate(trimmed) if _is_token(item, "delim", ":")),
            None,
        )
        if colon_index is None:
            authored.append(raw[trimmed[0].start : trimmed[-1].end])
            continue
        name_nodes = _trim_ws(trimmed[:colon_index])
        val_nodes = _trim_ws(trimmed[colon_index + 1 :])
        if (
            len(name_nodes) != 1
            or not isinstance(name_nodes[0], _CssToken)
            or name_nodes[0].kind != "ident"
            or not name_nodes[0].value.isascii()
            or _ASCII_IDENT.fullmatch(name_nodes[0].value) is None
            or not val_nodes
        ):
            authored.append(raw[trimmed[0].start : trimmed[-1].end])
            continue
        prop_raw = name_nodes[0].value
        if allow_structural and _is_structural_declaration_value(
            prop_raw, val_nodes, at_rule=at_rule, symbols=symbols
        ):
            continue
        if allow_structural and prop_raw.lower() == "content" and at_rule not in (
            "font-face", "property",
        ):
            val_nodes, _ = _strip_important(val_nodes)
            val_nodes = tuple(
                node for node in val_nodes if not _is_declared_numeric_counter(node, symbols)
            )
        decoded = _nodes_decoded_text(val_nodes)
        if decoded:
            authored.append(decoded)


def _parse_attr_matcher(tokens: Sequence[_CssNode]) -> tuple[str, int] | None:
    if len(tokens) >= _SIMPLE_ATTR_MATCHER_LEN and _is_token(tokens[1], "delim", "="):
        return "=", 2
    if (
        len(tokens) >= _COMPOUND_ATTR_MATCHER_LEN
        and isinstance(tokens[1], _CssToken)
        and tokens[1].kind == "delim"
        and _is_token(tokens[2], "delim", "=")
        and (tokens[1].value + "=") in _ATTR_MATCHERS
    ):
        return tokens[1].value + "=", 3
    return None


def _is_structural_attr_selector(
    node: _CssBlock, is_markup_metadata: _MetadataCheck, authored: list[str]
) -> bool:
    tokens = [item for item in node.items if not _is_token(item, "ws")]
    if (
        not tokens
        or not isinstance(tokens[0], _CssToken)
        or tokens[0].kind != "ident"
        or _ASCII_IDENT.fullmatch(tokens[0].value) is None
    ):
        return False
    if len(tokens) == 1:
        return True
    parsed = _parse_attr_matcher(tokens)
    if parsed is None:
        return False
    _, val_index = parsed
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
        return False
    name = tokens[0].value.lower()
    value = role_language_text(val_node.value) if name == "role" else val_node.value
    if value and not is_markup_metadata(name, value):
        authored.append(value)
    return True


def _is_structural_lang_pseudo(items: Sequence[_CssNode], authored: list[str]) -> bool:
    for item in items:
        if _is_token(item, "ws") or _is_token(item, "delim", ","):
            continue
        if isinstance(item, _CssToken) and item.kind in ("ident", "string"):
            if _LOCALE_TOKEN.fullmatch(item.value) is None:
                authored.append(item.value)
            continue
        return False
    return True


def _is_structural_selector_function(
    node: _CssFunction, is_markup_metadata: _MetadataCheck, authored: list[str]
) -> bool:
    func = node.name.lower()
    if func == "lang":
        return _is_structural_lang_pseudo(node.items, authored)
    if func in ("not", "is", "where", "has", "host", "host-context", "slotted"):
        return _is_structural_selector_nodes(node.items, is_markup_metadata, authored)
    if func in ("nth-child", "nth-last-child", "nth-of-type", "nth-last-of-type"):
        compact = "".join(
            item.value
            for item in node.items
            if isinstance(item, _CssToken) and item.kind != "ws"
        )
        return bool(compact) and _AN_PLUS_B.fullmatch(compact) is not None
    if func == "dir":
        inner = _trim_ws(node.items)
        return (
            len(inner) == 1
            and isinstance(inner[0], _CssToken)
            and inner[0].kind == "ident"
            and inner[0].value.lower() in ("ltr", "rtl")
        )
    return False


def _advance_pseudo_selector(
    nodes: Sequence[_CssNode],
    index: int,
    is_markup_metadata: _MetadataCheck,
    authored: list[str],
) -> int | None:
    has_double = index + 1 < len(nodes) and _is_token(nodes[index + 1], "delim", ":")
    next_idx = index + 2 if has_double else index + 1
    if next_idx >= len(nodes):
        return None
    target = nodes[next_idx]
    if isinstance(target, _CssToken) and target.kind == "ident":
        return next_idx + 1 if target.value.lower() in _CSS_PSEUDOS else None
    if isinstance(target, _CssFunction) and target.name.lower() in _CSS_PSEUDOS:
        ok = _is_structural_selector_function(target, is_markup_metadata, authored)
        return next_idx + 1 if ok else None
    return None


def _advance_selector_node(
    nodes: Sequence[_CssNode],
    index: int,
    is_markup_metadata: _MetadataCheck,
    authored: list[str],
) -> int | None:
    node = nodes[index]
    if _is_token(node, "ws"):
        return index + 1
    if isinstance(node, _CssBlock):
        ok = node.open_char == "[" and _is_structural_attr_selector(
            node, is_markup_metadata, authored
        )
        return index + 1 if ok else None
    if _is_token(node, "delim", "."):
        nxt = nodes[index + 1] if index + 1 < len(nodes) else None
        ok = (
            isinstance(nxt, _CssToken)
            and nxt.kind == "ident"
            and not any(ch.isspace() for ch in nxt.value)
            and is_markup_metadata("class", nxt.value)
        )
        return index + 2 if ok else None
    if _is_token(node, "delim", ":"):
        return _advance_pseudo_selector(nodes, index, is_markup_metadata, authored)
    if isinstance(node, _CssToken):
        valid = (
            (node.kind == "hash" and is_markup_metadata("id", node.value))
            or (node.kind == "ident" and node.value.lower() in _HTML_SVG_TAGS)
            or (node.kind == "delim" and node.value in _SELECTOR_DELIMS)
        )
        return index + 1 if valid else None
    return None


def _is_structural_selector_nodes(
    nodes: Sequence[_CssNode], is_markup_metadata: _MetadataCheck, authored: list[str]
) -> bool:
    index = 0
    length = len(nodes)
    while index < length:
        next_index = _advance_selector_node(nodes, index, is_markup_metadata, authored)
        if next_index is None:
            return False
        index = next_index
    return True


def _inspect_selector(
    prelude: Sequence[_CssNode],
    is_markup_metadata: _MetadataCheck,
    authored: list[str],
) -> None:
    trimmed = _trim_ws(prelude)
    if not trimmed:
        return
    local_authored: list[str] = []
    if _is_structural_selector_nodes(trimmed, is_markup_metadata, local_authored):
        authored.extend(local_authored)
        return
    decoded = _nodes_decoded_text(trimmed)
    if decoded:
        authored.append(decoded)


def _is_structural_query_block(
    node: _CssBlock, *, symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS
) -> bool:
    if node.open_char != "(":
        return False
    trimmed = _trim_ws(node.items)
    if not trimmed:
        return False
    colon_idx = next(
        (idx for idx, item in enumerate(trimmed) if _is_token(item, "delim", ":")),
        None,
    )
    if colon_idx is not None:
        name_nodes = _trim_ws(trimmed[:colon_idx])
        val_nodes = _trim_ws(trimmed[colon_idx + 1 :])
        if (
            len(name_nodes) != 1
            or not isinstance(name_nodes[0], _CssToken)
            or name_nodes[0].kind != "ident"
        ):
            return False
        prop = name_nodes[0].value.lower()
        if prop in _MEDIA_FEATURES:
            return _is_structural_value_nodes(val_nodes, prop=prop, symbols=symbols)
        return _is_structural_declaration_value(
            name_nodes[0].value, val_nodes, at_rule=None, symbols=symbols
        )
    return all(
        _is_structural_query_block(item, symbols=symbols)
        if isinstance(item, _CssBlock)
        else (
            isinstance(item, _CssToken)
            and (
                item.kind in ("ws", "number", "percentage")
                or (item.kind == "dimension" and _is_valid_css_dimension(item.unit))
                or (
                    item.kind == "ident"
                    and (
                        item.value.lower() in _CSS_KEYWORDS
                        or item.value.lower() in _MEDIA_FEATURES
                    )
                )
                or (item.kind == "delim" and item.value in ("<", ">", "=", "/"))
            )
        )
        for item in trimmed
    )


def _is_structural_query_prelude(
    prelude: Sequence[_CssNode], *, symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS
) -> bool:
    for node in prelude:
        if _is_token(node, "ws"):
            continue
        if isinstance(node, _CssBlock):
            if not _is_structural_query_block(node, symbols=symbols):
                return False
            continue
        if isinstance(node, _CssToken) and node.kind == "ident":
            if node.value.lower() not in _CSS_KEYWORDS:
                return False
            continue
        if isinstance(node, _CssToken) and node.kind == "delim" and node.value == ",":
            continue
        return False
    return True


def _is_valid_layer_name(nodes: Sequence[_CssNode]) -> bool:
    """Validate `<layer-name> = <ident> ('.' <ident>)*` with no inner whitespace."""
    trimmed = _trim_ws(nodes)
    if not trimmed:
        return False
    for idx, node in enumerate(trimmed):
        if idx % 2 == 0:
            if (
                not isinstance(node, _CssToken)
                or node.kind != "ident"
                or _ASCII_IDENT.fullmatch(node.value) is None
                or node.value.lower() in _CSS_WIDE_KEYWORDS
            ):
                return False
        elif not _is_token(node, "delim", "."):
            return False
    return len(trimmed) % 2 == 1


def _is_valid_container_prelude(
    prelude: Sequence[_CssNode], *, symbols: _CssDeclaredSymbols
) -> bool:
    trimmed = _trim_ws(prelude)
    if not trimmed:
        return False
    first = trimmed[0]
    if (
        isinstance(first, _CssToken)
        and first.kind == "ident"
        and first.value in symbols.containers
    ):
        rest = _trim_ws(trimmed[1:])
        return bool(rest) and _is_structural_query_prelude(rest, symbols=symbols)
    return _is_structural_query_prelude(trimmed, symbols=symbols)


def _is_valid_scope_prelude(
    prelude: Sequence[_CssNode],
    is_markup_metadata: _MetadataCheck,
    authored: list[str],
) -> bool:
    items = [node for node in prelude if not _is_token(node, "ws")]
    if not items:
        return True
    idx = 0
    if isinstance(items[idx], _CssBlock) and items[idx].open_char == "(":
        if not _is_structural_selector_nodes(items[idx].items, is_markup_metadata, authored):
            return False
        idx += 1
    if idx == len(items):
        return True
    if (
        idx + 1 == len(items) - 1
        and isinstance(items[idx], _CssToken)
        and items[idx].kind == "ident"
        and items[idx].value.lower() == "to"
        and isinstance(items[idx + 1], _CssBlock)
        and items[idx + 1].open_char == "("
    ):
        return _is_structural_selector_nodes(items[idx + 1].items, is_markup_metadata, authored)
    return False


def _is_keyframe_selector(prelude: Sequence[_CssNode]) -> bool:
    groups = _split_top_level(prelude, ",")
    if not groups:
        return False
    for group in groups:
        trimmed = _trim_ws(group)
        if len(trimmed) != 1 or not isinstance(trimmed[0], _CssToken):
            return False
        tok = trimmed[0]
        if tok.kind == "percentage":
            continue
        if tok.kind == "ident" and tok.value.lower() in ("from", "to"):
            continue
        return False
    return True


def _inspect_keyframes_body(
    nodes: Sequence[_CssNode],
    raw: str,
    authored: list[str],
    *,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> None:
    index = 0
    length = len(nodes)
    while index < length:
        if _is_token(nodes[index], "ws"):
            index += 1
            continue
        prelude: list[_CssNode] = []
        while index < length and not (
            isinstance(nodes[index], _CssBlock) and nodes[index].open_char == "{"
        ):
            prelude.append(nodes[index])
            index += 1
        if index >= length:
            decoded = _nodes_decoded_text(prelude)
            if decoded:
                authored.append(decoded)
            return
        block = nodes[index]
        assert isinstance(block, _CssBlock)
        index += 1
        if not _is_keyframe_selector(prelude):
            decoded = _nodes_decoded_text(prelude)
            if decoded:
                authored.append(decoded)
        _inspect_declaration_list(
            block.items, raw, at_rule="keyframes", authored=authored, symbols=symbols
        )


def _is_valid_import_target(node: _CssNode) -> bool:
    if isinstance(node, _CssToken) and node.kind in ("string", "url"):
        return _is_valid_css_url(node.value)
    return isinstance(node, _CssFunction) and node.name.lower() == "url" and (
        _is_structural_url_function(node)
    )


def _inspect_statement_at_rule(
    at_name: str,
    prelude: Sequence[_CssNode],
    authored: list[str],
    *,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> None:
    trimmed = _trim_ws(prelude)
    if at_name == "charset":
        if (
            len(trimmed) == 1
            and isinstance(trimmed[0], _CssToken)
            and trimmed[0].kind == "string"
            and _CHARSET_TOKEN.fullmatch(trimmed[0].value) is not None
        ):
            return
    elif at_name == "import" and trimmed:
        if _is_valid_import_target(trimmed[0]) and _is_structural_query_prelude(
            trimmed[1:], symbols=symbols
        ):
            return
    elif at_name == "layer" and trimmed:
        groups = _split_top_level(trimmed, ",")
        if groups and all(_is_valid_layer_name(group) for group in groups):
            return
    decoded = _nodes_decoded_text(trimmed)
    if decoded:
        authored.append(decoded)


def _valid_nested_at_rule_prelude(
    at_name: str,
    trimmed_prelude: Sequence[_CssNode],
    is_markup_metadata: _MetadataCheck,
    authored: list[str],
    *,
    symbols: _CssDeclaredSymbols,
) -> bool:
    if at_name in _QUERY_BLOCK_AT_RULES:
        return not trimmed_prelude or _is_structural_query_prelude(
            trimmed_prelude, symbols=symbols
        )
    if at_name == "layer":
        return not trimmed_prelude or _is_valid_layer_name(trimmed_prelude)
    if at_name == "container":
        return _is_valid_container_prelude(trimmed_prelude, symbols=symbols)
    return _is_valid_scope_prelude(trimmed_prelude, is_markup_metadata, authored)


def _append_decoded_nodes(nodes: Sequence[_CssNode], authored: list[str]) -> None:
    if not nodes:
        return
    decoded = _nodes_decoded_text(nodes)
    if decoded:
        authored.append(decoded)


def _inspect_block_at_rule(
    at_name: str,
    prelude: Sequence[_CssNode],
    block: _CssBlock,
    raw: str,
    is_markup_metadata: _MetadataCheck,
    authored: list[str],
    *,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> None:
    trimmed_prelude = _trim_ws(prelude)
    if at_name in (*_QUERY_BLOCK_AT_RULES, "layer", "container", "scope"):
        local_authored: list[str] = []
        if _valid_nested_at_rule_prelude(
            at_name, trimmed_prelude, is_markup_metadata, local_authored, symbols=symbols
        ):
            authored.extend(local_authored)
        else:
            _append_decoded_nodes(trimmed_prelude, authored)
        _inspect_rule_list(block.items, raw, is_markup_metadata, authored, symbols=symbols)
        return
    if at_name == "font-face":
        _append_decoded_nodes(trimmed_prelude, authored)
        _inspect_declaration_list(
            block.items, raw, at_rule="font-face", authored=authored, symbols=symbols
        )
        return
    if at_name in ("keyframes", "-webkit-keyframes"):
        if _declared_keyframe_name(trimmed_prelude) is None:
            _append_decoded_nodes(trimmed_prelude, authored)
        _inspect_keyframes_body(block.items, raw, authored, symbols=symbols)
        return
    if at_name == "page":
        if trimmed_prelude and not _is_structural_selector_nodes(
            trimmed_prelude, is_markup_metadata, authored
        ):
            _append_decoded_nodes(trimmed_prelude, authored)
        _inspect_declaration_list(
            block.items, raw, at_rule="page", authored=authored, symbols=symbols
        )
        return
    if at_name == "property":
        valid_prop = (
            len(trimmed_prelude) == 1
            and isinstance(trimmed_prelude[0], _CssToken)
            and trimmed_prelude[0].kind == "ident"
            and _CUSTOM_PROP_NAME.fullmatch(trimmed_prelude[0].value) is not None
        )
        if not valid_prop:
            _append_decoded_nodes(trimmed_prelude, authored)
        _inspect_declaration_list(
            block.items, raw, at_rule="property", authored=authored, symbols=symbols
        )
        return
    # Unrecognized or text-bearing at-rules (including `@counter-style`) fail closed:
    # extract prelude and every decoded declaration value (or raw text) as authored content.
    _append_decoded_nodes(trimmed_prelude, authored)
    _inspect_declaration_list(
        block.items, raw, at_rule=at_name, authored=authored, allow_structural=False
    )


def _consume_at_rule(
    nodes: Sequence[_CssNode],
    start_idx: int,
    raw: str,
    is_markup_metadata: _MetadataCheck,
    authored: list[str],
    *,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> int:
    at_token = nodes[start_idx]
    assert isinstance(at_token, _CssToken)
    at_name = at_token.value.lower()
    index = start_idx + 1
    length = len(nodes)
    prelude: list[_CssNode] = []
    while index < length:
        node = nodes[index]
        if _is_token(node, "delim", ";"):
            _inspect_statement_at_rule(at_name, prelude, authored, symbols=symbols)
            return index + 1
        if isinstance(node, _CssBlock) and node.open_char == "{":
            _inspect_block_at_rule(
                at_name, prelude, node, raw, is_markup_metadata, authored, symbols=symbols
            )
            return index + 1
        prelude.append(node)
        index += 1
    authored.append(raw[at_token.start : nodes[-1].end])
    return index


def _inspect_rule_list(
    nodes: Sequence[_CssNode],
    raw: str,
    is_markup_metadata: _MetadataCheck,
    authored: list[str],
    *,
    symbols: _CssDeclaredSymbols = _EMPTY_SYMBOLS,
) -> None:
    index = 0
    length = len(nodes)
    while index < length:
        node = nodes[index]
        if _is_token(node, "ws") or _is_token(node, "delim", ";"):
            index += 1
            continue
        if isinstance(node, _CssToken) and node.kind == "at-keyword":
            index = _consume_at_rule(
                nodes, index, raw, is_markup_metadata, authored, symbols=symbols
            )
            continue
        prelude: list[_CssNode] = []
        while index < length and not (
            isinstance(nodes[index], _CssBlock) and nodes[index].open_char == "{"
        ):
            prelude.append(nodes[index])
            index += 1
        if index >= length:
            authored.append(raw[prelude[0].start : prelude[-1].end])
            return
        block = nodes[index]
        assert isinstance(block, _CssBlock)
        index += 1
        _inspect_selector(prelude, is_markup_metadata, authored)
        _inspect_declaration_list(
            block.items, raw, at_rule=None, authored=authored, symbols=symbols
        )


def _declared_keyframe_name(prelude: Sequence[_CssNode]) -> str | None:
    trimmed = _trim_ws(prelude)
    if len(trimmed) != 1 or not isinstance(trimmed[0], _CssToken):
        return None
    token = trimmed[0]
    if token.kind != "ident" or _ASCII_IDENT.fullmatch(token.value) is None:
        return None
    return None if token.value.lower() in _CSS_WIDE_KEYWORDS else token.value


def _iter_declaration_pairs(
    nodes: Sequence[_CssNode],
) -> list[tuple[str, tuple[_CssNode, ...]]]:
    pairs: list[tuple[str, tuple[_CssNode, ...]]] = []
    for part in _split_top_level(nodes, ";"):
        trimmed = _trim_ws(part)
        colon_index = next(
            (idx for idx, item in enumerate(trimmed) if _is_token(item, "delim", ":")),
            None,
        )
        if colon_index is None:
            continue
        name_nodes = _trim_ws(trimmed[:colon_index])
        val_nodes = _trim_ws(trimmed[colon_index + 1 :])
        if (
            len(name_nodes) != 1
            or not isinstance(name_nodes[0], _CssToken)
            or name_nodes[0].kind != "ident"
            or not val_nodes
        ):
            continue
        cleaned, _ = _strip_important(val_nodes)
        if cleaned:
            pairs.append((name_nodes[0].value.lower(), cleaned))
    return pairs


def _collect_font_face_family(nodes: Sequence[_CssNode], font_families: set[str]) -> None:
    """Register `@font-face` family only when paired with a valid external/known `src`."""
    family: str | None = None
    src_values: list[tuple[_CssNode, ...]] = []
    for prop, cleaned in _iter_declaration_pairs(nodes):
        if prop == "font-family":
            family = _parse_font_family_name(cleaned, allow_generic=False)
        elif prop == "src":
            src_values.append(cleaned)
    if family is None or not src_values:
        return
    provisional = _CssDeclaredSymbols(font_families=frozenset({family}))
    if any(
        _is_structural_font_face_src(src, symbols=provisional, require_real_source=True)
        for src in src_values
    ):
        font_families.add(family)


def _collect_symbols_from_declarations(
    nodes: Sequence[_CssNode],
    *,
    containers: set[str],
    counters: set[str],
    grid_placements: set[str],
) -> None:
    for prop, cleaned in _iter_declaration_pairs(nodes):
        if prop in ("container-name", "container"):
            if _is_structural_container_declaration(prop, cleaned):
                name_part = _split_top_level(cleaned, "/")[0] if prop == "container" else cleaned
                cname = _declared_container_name(name_part)
                if cname is not None:
                    containers.add(cname)
        elif (
            prop == "grid-area" and len(cleaned) == 1
            and isinstance(cleaned[0], _CssToken) and cleaned[0].kind == "ident"
            and cleaned[0].value.lower() not in _GRID_RESERVED
        ):
            grid_placements.add(cleaned[0].value)
        elif prop == "counter-reset":
            counter_name = _declared_counter_reset_name(cleaned)
            if counter_name is not None:
                counters.add(counter_name)


def _collect_symbols_from_rule_list(
    nodes: Sequence[_CssNode],
    *,
    keyframes: set[str],
    font_families: set[str],
    containers: set[str],
    counters: set[str],
    grid_placements: set[str],
) -> None:
    index = 0
    length = len(nodes)
    while index < length:
        node = nodes[index]
        if _is_token(node, "ws") or _is_token(node, "delim", ";"):
            index += 1
            continue
        if isinstance(node, _CssToken) and node.kind == "at-keyword":
            at_name = node.value.lower()
            index += 1
            prelude: list[_CssNode] = []
            while index < length:
                cur = nodes[index]
                if _is_token(cur, "delim", ";"):
                    index += 1
                    break
                if isinstance(cur, _CssBlock) and cur.open_char == "{":
                    index += 1
                    if at_name in ("keyframes", "-webkit-keyframes"):
                        kf_name = _declared_keyframe_name(prelude)
                        if kf_name is not None:
                            keyframes.add(kf_name)
                    elif at_name == "font-face":
                        _collect_font_face_family(cur.items, font_families)
                    elif at_name in (*_QUERY_BLOCK_AT_RULES, "layer", "container", "scope"):
                        _collect_symbols_from_rule_list(
                            cur.items,
                            keyframes=keyframes,
                            font_families=font_families,
                            containers=containers,
                            counters=counters,
                            grid_placements=grid_placements,
                        )
                    break
                prelude.append(cur)
                index += 1
            continue
        while index < length and not (
            isinstance(nodes[index], _CssBlock) and nodes[index].open_char == "{"
        ):
            index += 1
        if index >= length:
            return
        block = nodes[index]
        assert isinstance(block, _CssBlock)
        index += 1
        _collect_symbols_from_declarations(
            block.items,
            containers=containers,
            counters=counters,
            grid_placements=grid_placements,
        )


def collect_css_symbols(
    stylesheets: Sequence[str], style_attributes: Sequence[str] = ()
) -> _CssDeclaredSymbols:
    """Collect stylesheet-declared CSS identifiers (keyframes, font-face, containers, counters)."""
    keyframes: set[str] = set()
    font_families: set[str] = set()
    containers: set[str] = set()
    counters: set[str] = set()
    grid_placements: set[str] = set()
    for sheet in stylesheets:
        raw = _preprocess_css(sheet)
        if not raw.strip():
            continue
        nodes, _ = _parse_component_values(_tokenize_css(raw))
        if nodes is not None:
            _collect_symbols_from_rule_list(
                nodes,
                keyframes=keyframes,
                font_families=font_families,
                containers=containers,
                counters=counters,
                grid_placements=grid_placements,
            )
    for attr in style_attributes:
        raw = _preprocess_css(attr)
        if not raw.strip():
            continue
        nodes, _ = _parse_component_values(_tokenize_css(raw))
        if nodes is not None:
            _collect_symbols_from_declarations(
                nodes,
                containers=containers,
                counters=counters,
                grid_placements=grid_placements,
            )
    return _CssDeclaredSymbols(
        keyframes=frozenset(keyframes),
        font_families=frozenset(font_families),
        containers=frozenset(containers),
        counters=frozenset(counters),
        grid_placements=frozenset(grid_placements),
    )


def _malformed_fallback_parts(
    raw: str, tokens: Sequence[_CssToken], comments: Sequence[str]
) -> tuple[str, ...]:
    authored: list[str] = [raw]
    authored.extend(comments)
    for token in tokens:
        if token.kind in ("string", "bad-string", "ident") and token.value:
            authored.append(token.value)
    return tuple(dict.fromkeys(part for part in authored if part.strip()))


def style_attribute_language_parts(
    value: str,
    *,
    is_markup_metadata: _MetadataCheck,
    declared_symbols: _CssDeclaredSymbols | None = None,
) -> tuple[str, ...]:
    """Return authored language parts inside an HTML `style` attribute."""
    del is_markup_metadata
    raw = _preprocess_css(value)
    if not raw.strip():
        return ()
    tokens = _tokenize_css(raw)
    nodes, comments = _parse_component_values(tokens)
    if nodes is None:
        return _malformed_fallback_parts(raw, tokens, comments)
    symbols = declared_symbols if declared_symbols is not None else _EMPTY_SYMBOLS
    authored: list[str] = list(comments)
    _inspect_declaration_list(nodes, raw, at_rule=None, authored=authored, symbols=symbols)
    return tuple(dict.fromkeys(part for part in authored if part.strip()))


def stylesheet_language_parts(
    value: str,
    *,
    is_markup_metadata: _MetadataCheck,
    declared_symbols: _CssDeclaredSymbols | None = None,
) -> tuple[str, ...]:
    """Return authored language parts inside an HTML `<style>` stylesheet."""
    raw = _preprocess_css(value)
    if not raw.strip():
        return ()
    tokens = _tokenize_css(raw)
    nodes, comments = _parse_component_values(tokens)
    if nodes is None:
        return _malformed_fallback_parts(raw, tokens, comments)
    if declared_symbols is None:
        keyframes: set[str] = set()
        font_families: set[str] = set()
        containers: set[str] = set()
        counters: set[str] = set()
        grid_placements: set[str] = set()
        _collect_symbols_from_rule_list(
            nodes,
            keyframes=keyframes,
            font_families=font_families,
            containers=containers,
            counters=counters,
            grid_placements=grid_placements,
        )
        symbols = _CssDeclaredSymbols(
            keyframes=frozenset(keyframes),
            font_families=frozenset(font_families),
            containers=frozenset(containers),
            counters=frozenset(counters),
            grid_placements=frozenset(grid_placements),
        )
    else:
        symbols = declared_symbols
    authored: list[str] = list(comments)
    _inspect_rule_list(nodes, raw, is_markup_metadata, authored, symbols=symbols)
    return tuple(dict.fromkeys(part for part in authored if part.strip()))
