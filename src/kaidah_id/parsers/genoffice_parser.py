# Purpose: GenOffice JSON operations parser extracting style-aware IR blocks from embedded HTML fragments.
# Data & Logic Flow: Validates and walks GenOffice JSON payloads with a line-tracking cursor to locate HTML fragments alongside their 1-based JSON line numbers, parses each HTML fragment with BeautifulSoup into headings, paragraphs, lists, table cells, quotes, and code blocks while preserving <em>/<i>/<strong>/<b>/<code>/<a> formatting and tagging {{PLACEHOLDER}} template tokens as code=True.
# Key Components: parse_genoffice_json, parse_genoffice_json_text, _extract_html_fragments_with_lines, _parse_html_fragment

from __future__ import annotations

import json
import re
from bisect import bisect_right
from dataclasses import dataclass
from json.decoder import scanstring
from pathlib import Path

from bs4 import (
    BeautifulSoup,
    Comment,
    Declaration,
    Doctype,
    NavigableString,
    ProcessingInstruction,
    Tag,
)

from kaidah_id.parsers.ir import Block, BlockKind, Document, Locator, Span, align_spans

_HTML_KEYS = frozenset({"html", "new_html", "html_fragment"})
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_CONTAINER_TAGS = frozenset(
    {
        "[document]",
        "html",
        "body",
        "div",
        "section",
        "article",
        "main",
        "header",
        "footer",
        "aside",
        "figure",
        "ul",
        "ol",
        "dl",
        "table",
        "thead",
        "tbody",
        "tfoot",
        "tr",
    }
)
_IGNORED_TAGS = frozenset({"script", "style", "noscript", "template"})
_WHITESPACE_RE = re.compile(r"[ \t\r\n]+")
_PLACEHOLDER_RE = re.compile(r"\{\{[^{}]+\}\}")
_URL_LIKE_RE = re.compile(r"^(?:https?://|ftp://|mailto:|www\.)", re.IGNORECASE)
_BARE_URL_RE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
_URL_TRAILING_PUNCT = ".,;:!?'\")]}"
_STYLE_ITALIC_RE = re.compile(r"font-style\s*:\s*italic\b", re.IGNORECASE)
_STYLE_BOLD_RE = re.compile(
    r"font-weight\s*:\s*(?:bold|bolder|[6-9]00)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class _InlineStyle:
    """Inherited inline styling state while traversing BeautifulSoup HTML nodes."""

    italic: bool = False
    bold: bool = False
    code: bool = False
    link: bool = False
    quote: bool = False


def _offset_to_line(newline_offsets: list[int], offset: int) -> int:
    """Return 1-based line number for a character offset."""
    return bisect_right(newline_offsets, offset) + 1


def _skip_ws(text: str, idx: int) -> int:
    """Advance index past JSON whitespace."""
    n = len(text)
    while idx < n and text[idx] in " \t\r\n":
        idx += 1
    return idx


def _skip_primitive(text: str, idx: int) -> int:
    """Advance index past a JSON number, boolean, or null literal."""
    n = len(text)
    while idx < n and text[idx] not in ",]} \t\r\n":
        idx += 1
    return idx


def _scan_json_value(
    text: str,
    idx: int,
    newline_offsets: list[int],
    fragments: list[tuple[int, str]],
) -> int:
    """Walk a validated JSON value in document order collecting (line, html) fragments."""
    idx = _skip_ws(text, idx)
    if idx >= len(text):
        return idx

    ch = text[idx]
    if ch == '"':
        _, end_idx = scanstring(text, idx + 1)
        return end_idx

    if ch == "[":
        idx = _skip_ws(text, idx + 1)
        if idx < len(text) and text[idx] == "]":
            return idx + 1
        while idx < len(text):
            idx = _scan_json_value(text, idx, newline_offsets, fragments)
            idx = _skip_ws(text, idx)
            if idx < len(text) and text[idx] == ",":
                idx += 1
                continue
            if idx < len(text) and text[idx] == "]":
                return idx + 1
            break
        return idx

    if ch == "{":
        idx = _skip_ws(text, idx + 1)
        if idx < len(text) and text[idx] == "}":
            return idx + 1
        while idx < len(text):
            key_start = _skip_ws(text, idx)
            if key_start >= len(text) or text[key_start] != '"':
                break
            key, after_key = scanstring(text, key_start + 1)
            colon_idx = _skip_ws(text, after_key)
            if colon_idx < len(text) and text[colon_idx] == ":":
                val_start = _skip_ws(text, colon_idx + 1)
            else:
                val_start = colon_idx

            if key in _HTML_KEYS and val_start < len(text):
                key_line = _offset_to_line(newline_offsets, key_start)
                if text[val_start] == '"':
                    html_val, idx = scanstring(text, val_start + 1)
                    if html_val.strip():
                        fragments.append((key_line, html_val))
                elif text[val_start] == "[":
                    idx = _scan_html_array(text, val_start, newline_offsets, fragments)
                else:
                    idx = _scan_json_value(text, val_start, newline_offsets, fragments)
            else:
                idx = _scan_json_value(text, val_start, newline_offsets, fragments)

            idx = _skip_ws(text, idx)
            if idx < len(text) and text[idx] == ",":
                idx += 1
                continue
            if idx < len(text) and text[idx] == "}":
                return idx + 1
            break
        return idx

    return _skip_primitive(text, idx)


def _scan_html_array(
    text: str,
    idx: int,
    newline_offsets: list[int],
    fragments: list[tuple[int, str]],
) -> int:
    """Walk an array assigned to an HTML key, extracting string fragments with lines."""
    idx = _skip_ws(text, idx + 1)
    if idx < len(text) and text[idx] == "]":
        return idx + 1
    while idx < len(text):
        elem_start = _skip_ws(text, idx)
        if elem_start < len(text) and text[elem_start] == '"':
            html_val, idx = scanstring(text, elem_start + 1)
            if html_val.strip():
                fragments.append(
                    (_offset_to_line(newline_offsets, elem_start), html_val)
                )
        else:
            idx = _scan_json_value(text, elem_start, newline_offsets, fragments)
        idx = _skip_ws(text, idx)
        if idx < len(text) and text[idx] == ",":
            idx += 1
            continue
        if idx < len(text) and text[idx] == "]":
            return idx + 1
        break
    return idx


def _extract_html_fragments_with_lines(
    text: str,
    file_path: str,
) -> list[tuple[int, str]]:
    """Validate GenOffice JSON and extract (1-based line, html_fragment) pairs."""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid GenOffice JSON in '{file_path}': {exc}") from exc

    if not isinstance(parsed, (list, dict)):
        raise ValueError(
            f"GenOffice JSON root in '{file_path}' must be a list or object"
        )

    newline_offsets = [i for i, ch in enumerate(text) if ch == "\n"]
    fragments: list[tuple[int, str]] = []
    _scan_json_value(text, 0, newline_offsets, fragments)
    return fragments


def _split_prose_placeholders_and_urls(
    text: str,
    style: _InlineStyle,
) -> list[Span]:
    """Split {{PLACEHOLDER}} tokens and bare URLs into code=True Spans."""
    if style.code:
        return [
            Span(
                text=text,
                italic=style.italic,
                bold=style.bold,
                code=True,
                link=style.link,
                quote=style.quote,
            )
        ]

    spans: list[Span] = []
    cursor = 0
    for match in _PLACEHOLDER_RE.finditer(text):
        start, end = match.span()
        if start > cursor:
            spans.extend(_split_bare_urls(text[cursor:start], style))
        spans.append(
            Span(
                text=match.group(0),
                italic=style.italic,
                bold=style.bold,
                code=True,
                link=style.link,
                quote=style.quote,
            )
        )
        cursor = end

    if cursor < len(text):
        spans.extend(_split_bare_urls(text[cursor:], style))
    return spans


def _split_bare_urls(text: str, style: _InlineStyle) -> list[Span]:
    """Split bare http(s) URLs inside non-code text into code=True, link=True Spans."""
    if "http://" not in text.lower() and "https://" not in text.lower():
        return [
            Span(
                text=text,
                italic=style.italic,
                bold=style.bold,
                code=False,
                link=style.link,
                quote=style.quote,
            )
        ]

    spans: list[Span] = []
    cursor = 0
    for match in _BARE_URL_RE.finditer(text):
        start = match.start()
        if start > 0 and text[start - 1] not in " \t\n([\"'":
            continue
        trimmed = match.group(0).rstrip(_URL_TRAILING_PUNCT)
        if not trimmed:
            continue
        if start > cursor:
            spans.append(
                Span(
                    text=text[cursor:start],
                    italic=style.italic,
                    bold=style.bold,
                    code=False,
                    link=style.link,
                    quote=style.quote,
                )
            )
        spans.append(
            Span(
                text=trimmed,
                italic=style.italic,
                bold=style.bold,
                code=True,
                link=True,
                quote=style.quote,
            )
        )
        cursor = start + len(trimmed)

    if cursor < len(text):
        spans.append(
            Span(
                text=text[cursor:],
                italic=style.italic,
                bold=style.bold,
                code=False,
                link=style.link,
                quote=style.quote,
            )
        )
    return spans


def _apply_css_style(tag: Tag, style: _InlineStyle) -> _InlineStyle:
    """Detect inline CSS italic/bold declarations on span-like HTML tags."""
    raw_css = tag.get("style")
    if not isinstance(raw_css, str) or not raw_css:
        return style
    return _InlineStyle(
        italic=style.italic or bool(_STYLE_ITALIC_RE.search(raw_css)),
        bold=style.bold or bool(_STYLE_BOLD_RE.search(raw_css)),
        code=style.code,
        link=style.link,
        quote=style.quote,
    )


def _collect_inline_spans(
    node: Tag | NavigableString,
    style: _InlineStyle,
    out: list[Span],
) -> None:
    """Recursively lex HTML inline nodes into style-tagged Spans."""
    if isinstance(node, (Comment, Doctype, ProcessingInstruction, Declaration)):
        return

    if isinstance(node, NavigableString):
        raw = str(node)
        if style.code:
            cleaned = raw.replace("\r\n", "\n").replace("\r", "\n")
            if cleaned:
                out.append(
                    Span(
                        text=cleaned,
                        italic=style.italic,
                        bold=style.bold,
                        code=True,
                        link=style.link,
                        quote=style.quote,
                    )
                )
        else:
            collapsed = _WHITESPACE_RE.sub(" ", raw)
            if collapsed:
                out.extend(_split_prose_placeholders_and_urls(collapsed, style))
        return

    tag_name = (node.name or "").lower()
    if tag_name in _IGNORED_TAGS:
        return
    if tag_name == "br":
        out.append(
            Span(
                text=" ",
                italic=style.italic,
                bold=style.bold,
                code=style.code,
                link=style.link,
                quote=style.quote,
            )
        )
        return

    next_style = _apply_css_style(node, style)
    if tag_name in {"em", "i"}:
        next_style = _InlineStyle(
            italic=True,
            bold=next_style.bold,
            code=next_style.code,
            link=next_style.link,
            quote=next_style.quote,
        )
    elif tag_name in {"strong", "b"}:
        next_style = _InlineStyle(
            italic=next_style.italic,
            bold=True,
            code=next_style.code,
            link=next_style.link,
            quote=next_style.quote,
        )
    elif tag_name in {"code", "kbd", "samp", "var"}:
        next_style = _InlineStyle(
            italic=next_style.italic,
            bold=next_style.bold,
            code=True,
            link=next_style.link,
            quote=next_style.quote,
        )
    elif tag_name == "q":
        next_style = _InlineStyle(
            italic=next_style.italic,
            bold=next_style.bold,
            code=next_style.code,
            link=next_style.link,
            quote=True,
        )
    elif tag_name == "a":
        link_buf: list[Span] = []
        link_style = _InlineStyle(
            italic=next_style.italic,
            bold=next_style.bold,
            code=next_style.code,
            link=True,
            quote=next_style.quote,
        )
        for child in node.children:
            _collect_inline_spans(child, link_style, link_buf)
        joined = "".join(s.text for s in link_buf).strip()
        if _URL_LIKE_RE.match(joined):
            for span in link_buf:
                out.append(
                    Span(
                        text=span.text,
                        italic=span.italic,
                        bold=span.bold,
                        code=True,
                        link=True,
                        quote=span.quote,
                    )
                )
        else:
            out.extend(link_buf)
        return

    for child in node.children:
        _collect_inline_spans(child, next_style, out)


def _trim_and_align(spans: list[Span]) -> tuple[Span, ...]:
    """Strip leading and trailing whitespace across edge spans and align offsets."""
    trimmed = list(spans)
    while trimmed:
        first = trimmed[0]
        stripped = first.text.lstrip()
        if stripped:
            if stripped != first.text:
                trimmed[0] = Span(
                    text=stripped,
                    italic=first.italic,
                    bold=first.bold,
                    code=first.code,
                    math=first.math,
                    link=first.link,
                    quote=first.quote,
                )
            break
        trimmed.pop(0)

    while trimmed:
        last = trimmed[-1]
        stripped = last.text.rstrip()
        if stripped:
            if stripped != last.text:
                trimmed[-1] = Span(
                    text=stripped,
                    italic=last.italic,
                    bold=last.bold,
                    code=last.code,
                    math=last.math,
                    link=last.link,
                    quote=last.quote,
                )
            break
        trimmed.pop()

    if not any(s.text.strip() for s in trimmed):
        return ()
    return align_spans(trimmed, merge_adjacent=True)


def _emit_inline_block(
    spans: list[Span],
    *,
    kind: BlockKind,
    locator: Locator,
    blocks: list[Block],
    current_section: str,
    heading_level: int | None = None,
) -> str:
    """Finalize inline spans into a Block and return updated current_section."""
    aligned = _trim_and_align(spans)
    if not aligned:
        return current_section

    next_section = current_section
    if kind == "heading":
        next_section = "".join(s.text for s in aligned).strip()

    blocks.append(
        Block(
            kind=kind,
            locator=locator,
            spans=aligned,
            heading_level=heading_level,
            section_title=next_section,
        )
    )
    return next_section


def _is_block_tag(tag_name: str) -> bool:
    """Return True if an HTML tag establishes a block-level boundary."""
    return (
        tag_name in _HEADING_TAGS
        or tag_name
        in {
            "p",
            "li",
            "td",
            "th",
            "blockquote",
            "pre",
            "figcaption",
            "caption",
            "dt",
            "dd",
        }
        or tag_name in _CONTAINER_TAGS
    )


def _walk_html_node(
    node: Tag,
    *,
    locator: Locator,
    blocks: list[Block],
    current_section: str,
    default_kind: BlockKind = "paragraph",
) -> str:
    """Walk an HTML subtree in document order emitting IR Blocks."""
    pending_inline: list[Span] = []

    def flush_inline(kind: BlockKind = default_kind) -> None:
        nonlocal current_section
        if pending_inline:
            current_section = _emit_inline_block(
                pending_inline,
                kind=kind,
                locator=locator,
                blocks=blocks,
                current_section=current_section,
            )
            pending_inline.clear()

    for child in node.children:
        if isinstance(child, (Comment, Doctype, ProcessingInstruction, Declaration)):
            continue

        if isinstance(child, NavigableString):
            _collect_inline_spans(child, _InlineStyle(), pending_inline)
            continue

        tag_name = (child.name or "").lower()
        if tag_name in _IGNORED_TAGS:
            continue

        if not _is_block_tag(tag_name):
            _collect_inline_spans(child, _InlineStyle(), pending_inline)
            continue

        flush_inline()

        if tag_name in _HEADING_TAGS:
            spans: list[Span] = []
            _collect_inline_spans(child, _InlineStyle(), spans)
            current_section = _emit_inline_block(
                spans,
                kind="heading",
                heading_level=int(tag_name[1]),
                locator=locator,
                blocks=blocks,
                current_section=current_section,
            )
        elif tag_name == "pre":
            raw_code = (
                child.get_text().replace("\r\n", "\n").replace("\r", "\n").strip("\n")
            )
            code_spans = (Span(text=raw_code, code=True),) if raw_code else ()
            blocks.append(
                Block(
                    kind="code_block",
                    locator=locator,
                    spans=code_spans,
                    section_title=current_section,
                    skip_audit=True,
                    skip_reason="code_block",
                )
            )
        elif tag_name == "blockquote":
            current_section = _walk_html_node(
                child,
                locator=locator,
                blocks=blocks,
                current_section=current_section,
                default_kind="quote_block",
            )
        elif tag_name in {"figcaption", "caption"}:
            spans = []
            _collect_inline_spans(child, _InlineStyle(), spans)
            current_section = _emit_inline_block(
                spans,
                kind="caption",
                locator=locator,
                blocks=blocks,
                current_section=current_section,
            )
        elif tag_name == "li":
            current_section = _walk_html_node(
                child,
                locator=locator,
                blocks=blocks,
                current_section=current_section,
                default_kind="list_item",
            )
        elif tag_name in {"td", "th"}:
            current_section = _walk_html_node(
                child,
                locator=locator,
                blocks=blocks,
                current_section=current_section,
                default_kind="table_cell",
            )
        elif tag_name in {"p", "dt", "dd"}:
            # Handle malformed HTML where <p> wraps nested block elements.
            has_nested_block = any(
                isinstance(gc, Tag) and _is_block_tag((gc.name or "").lower())
                for gc in child.children
            )
            if has_nested_block:
                current_section = _walk_html_node(
                    child,
                    locator=locator,
                    blocks=blocks,
                    current_section=current_section,
                    default_kind=default_kind,
                )
            else:
                spans = []
                _collect_inline_spans(child, _InlineStyle(), spans)
                current_section = _emit_inline_block(
                    spans,
                    kind=default_kind,
                    locator=locator,
                    blocks=blocks,
                    current_section=current_section,
                )
        else:
            current_section = _walk_html_node(
                child,
                locator=locator,
                blocks=blocks,
                current_section=current_section,
                default_kind=default_kind,
            )

    flush_inline()
    return current_section


def _parse_html_fragment(
    html_fragment: str,
    *,
    locator: Locator,
    blocks: list[Block],
    current_section: str,
) -> str:
    """Parse one HTML fragment into style-aware IR blocks at the given Locator."""
    soup = BeautifulSoup(html_fragment, "html.parser")
    for tag in soup.find_all(list(_IGNORED_TAGS)):
        tag.decompose()
    return _walk_html_node(
        soup,
        locator=locator,
        blocks=blocks,
        current_section=current_section,
    )


def parse_genoffice_json_text(text: str, file_path: str) -> Document:
    """Parse GenOffice JSON text into a style-aware Document with JSON line locators."""
    fragments = _extract_html_fragments_with_lines(text, file_path)
    blocks: list[Block] = []
    current_section = ""

    for line_no, html_fragment in fragments:
        locator = Locator(file_path=file_path, line=line_no)
        current_section = _parse_html_fragment(
            html_fragment,
            locator=locator,
            blocks=blocks,
            current_section=current_section,
        )

    return Document(
        file_path=file_path,
        format_name="genoffice",
        blocks=tuple(blocks),
    )


def parse_genoffice_json(path: Path) -> Document:
    """Parse a GenOffice JSON file into a style-aware Document."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"GenOffice JSON file not found: {target}")
    raw_text = target.read_text(encoding="utf-8")
    return parse_genoffice_json_text(raw_text, str(target))
