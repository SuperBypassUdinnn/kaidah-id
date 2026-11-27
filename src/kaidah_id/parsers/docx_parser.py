# Purpose: Style-aware DOCX (.docx) document parser producing normalized IR blocks and spans.
# Data & Logic Flow: Opens a DOCX package with python-docx, walks body paragraphs and table cells in document order while deduplicating merged cells, resolves direct and inherited character/paragraph styles (italic/bold/code), skips Word XML fields (TOC, PAGEREF, fldChar/instrText) while preserving hyperlink display text without URL targets, and assigns sequential 1-based paragraph locators.
# Key Components: parse_docx, _resolve_run_style_flags, _FieldEntry, _extract_paragraph_spans, _walk_table

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import docx
from docx.document import Document as DocxDocument
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml import ns
from docx.table import Table, _Cell
from docx.text.hyperlink import Hyperlink
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from lxml import etree

from kaidah_id.parsers.ir import Block, BlockKind, Document, Locator, Span, align_spans

_HEADING_STYLE_RE = re.compile(r"^heading\s+(\d+)$", re.IGNORECASE)
_HEADING_ID_RE = re.compile(r"^heading(\d+)$", re.IGNORECASE)
_URL_LIKE_RE = re.compile(r"^(?:https?://|ftp://|mailto:|www\.)", re.IGNORECASE)
_BARE_URL_RE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
_URL_TRAILING_PUNCT = ".,;:!?'\")]}"

_CODE_STYLE_NAMES = frozenset(
    {
        "code",
        "inline code",
        "html code",
        "verbatim char",
        "preformatted text",
        "source code",
        "macro",
    }
)
_QUOTE_STYLE_NAMES = frozenset({"quote", "intense quote", "block text"})
_CAPTION_STYLE_NAMES = frozenset({"caption", "keterangan"})
_IGNORED_FIELD_COMMANDS = frozenset(
    {
        "TOC",
        "PAGEREF",
        "PAGE",
        "NUMPAGES",
        "SECTIONPAGES",
        "TC",
        "XE",
        "INDEX",
        "TA",
        "TOA",
        "RD",
        "STYLEREF",
        "FILENAME",
        "DATE",
        "TIME",
        "AUTHOR",
        "TITLE",
        "SUBJECT",
        "KEYWORDS",
        "DOCPROPERTY",
        "MERGEFIELD",
    }
)
_MULTIPARAGRAPH_FIELDS = frozenset({"TOC", "IF"})

_TAG_FLD_CHAR = ns.qn("w:fldChar")
_TAG_INSTR_TEXT = ns.qn("w:instrText")
_ATTR_FLD_CHAR_TYPE = ns.qn("w:fldCharType")
_TAG_OUTLINE_LVL = ns.qn("w:outlineLvl")
_TAG_NUM_PR = ns.qn("w:numPr")
_TAG_P_PR = ns.qn("w:pPr")
_TAG_VAL = ns.qn("w:val")


@dataclass
class _FieldEntry:
    """Tracks state for a nested WordprocessingML complex field."""

    instr_parts: list[str] = field(default_factory=list)
    phase: str = "instr"  # "instr" | "result"

    @property
    def command(self) -> str:
        raw = "".join(self.instr_parts).strip()
        if not raw:
            return ""
        return raw.split(None, 1)[0].upper()


@dataclass
class _ParseState:
    """Mutable traversal state across body and table elements in document order."""

    file_path: str
    blocks: list[Block] = field(default_factory=list)
    paragraph_counter: int = 0
    table_counter: int = 0
    current_section: str = ""
    field_stack: list[_FieldEntry] = field(default_factory=list)
    doc_default_italic: bool = False
    doc_default_bold: bool = False


def _read_doc_defaults(doc: DocxDocument) -> tuple[bool, bool]:
    """Read document-level default italic and bold flags from styles.xml."""
    styles_el = doc.styles.element
    rpr_nodes = styles_el.xpath("./w:docDefaults/w:rPrDefault/w:rPr")
    if not rpr_nodes:
        return False, False
    rpr = rpr_nodes[0]
    return _read_rpr_bool(rpr, "w:i"), _read_rpr_bool(rpr, "w:b")


def _read_rpr_bool(rpr: Any, tag_local: str) -> bool:
    """Evaluate a WordprocessingML on/off boolean property element inside w:rPr."""
    nodes = rpr.xpath(f"./{tag_local}")
    if not nodes:
        return False
    val = nodes[0].get(_TAG_VAL)
    if val is None:
        return True
    return str(val).lower() not in {"0", "false", "off"}


def _walk_style_bool(style: Any, prop_name: str) -> bool | None:
    """Resolve an inherited boolean font property along a style's base_style chain."""
    seen: set[Any] = set()
    current = style
    while current is not None:
        node = getattr(current, "_element", current)
        if node in seen:
            break
        seen.add(node)
        font = getattr(current, "font", None)
        if font is not None:
            val = getattr(font, prop_name, None)
            if val is not None:
                return bool(val)
        current = getattr(current, "base_style", None)
    return None


def _style_chain_has_code(style: Any) -> bool:
    """Return True if a style or any ancestor style denotes code/verbatim text."""
    seen: set[Any] = set()
    current = style
    while current is not None:
        node = getattr(current, "_element", current)
        if node in seen:
            break
        seen.add(node)
        name = (getattr(current, "name", None) or "").strip().lower()
        if name in _CODE_STYLE_NAMES:
            return True
        current = getattr(current, "base_style", None)
    return False


def _resolve_run_style_flags(
    run: Run,
    paragraph: Paragraph,
    state: _ParseState,
) -> tuple[bool, bool, bool]:
    """Resolve (italic, bold, code) for a Run via direct formatting and style inheritance."""
    italic = run.italic
    if italic is None:
        italic = _walk_style_bool(run.style, "italic")
    if italic is None:
        italic = _walk_style_bool(paragraph.style, "italic")
    if italic is None:
        italic = state.doc_default_italic

    bold = run.bold
    if bold is None:
        bold = _walk_style_bool(run.style, "bold")
    if bold is None:
        bold = _walk_style_bool(paragraph.style, "bold")
    if bold is None:
        bold = state.doc_default_bold

    is_code = _style_chain_has_code(run.style) or _style_chain_has_code(paragraph.style)
    return bool(italic), bool(bold), is_code


def _split_bare_urls(
    text: str,
    *,
    italic: bool,
    bold: bool,
    code: bool,
    link: bool,
) -> list[Span]:
    """Split bare http(s) URLs into code=True, link=True spans while preserving prose."""
    if code or ("http://" not in text.lower() and "https://" not in text.lower()):
        return [Span(text=text, italic=italic, bold=bold, code=code, link=link)]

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
                    italic=italic,
                    bold=bold,
                    code=False,
                    link=link,
                )
            )
        spans.append(
            Span(
                text=trimmed,
                italic=italic,
                bold=bold,
                code=True,
                link=True,
            )
        )
        cursor = start + len(trimmed)

    if cursor < len(text):
        spans.append(
            Span(
                text=text[cursor:],
                italic=italic,
                bold=bold,
                code=False,
                link=link,
            )
        )
    return spans


def _process_run(
    run: Run,
    paragraph: Paragraph,
    state: _ParseState,
    *,
    force_link: bool = False,
) -> list[Span]:
    """Update Word complex-field stack for a Run and emit visible Spans if not suppressed."""
    for child in run._r:
        if child.tag == _TAG_FLD_CHAR:
            fld_type = (child.get(_ATTR_FLD_CHAR_TYPE) or "").lower()
            if fld_type == "begin":
                state.field_stack.append(_FieldEntry())
            elif fld_type == "separate":
                if state.field_stack:
                    state.field_stack[-1].phase = "result"
            elif fld_type == "end":
                if state.field_stack:
                    state.field_stack.pop()
        elif child.tag == _TAG_INSTR_TEXT:
            if state.field_stack and state.field_stack[-1].phase == "instr":
                if child.text:
                    state.field_stack[-1].instr_parts.append(child.text)

    if any(entry.phase == "instr" for entry in state.field_stack):
        return []
    if any(entry.command in _IGNORED_FIELD_COMMANDS for entry in state.field_stack):
        return []

    raw_text = run.text.replace("\r\n", "\n").replace("\r", "\n")
    if not raw_text:
        return []

    in_field_link = any(entry.command == "HYPERLINK" for entry in state.field_stack)
    italic, bold, is_code = _resolve_run_style_flags(run, paragraph, state)
    return _split_bare_urls(
        raw_text,
        italic=italic,
        bold=bold,
        code=is_code,
        link=force_link or in_field_link,
    )


def _extract_paragraph_spans(
    paragraph: Paragraph,
    state: _ParseState,
) -> tuple[Span, ...]:
    """Extract normalized, offset-aligned Spans from a DOCX Paragraph."""
    collected: list[Span] = []

    for item in paragraph.iter_inner_content():
        if isinstance(item, Run):
            collected.extend(_process_run(item, paragraph, state))
        elif isinstance(item, Hyperlink):
            link_spans: list[Span] = []
            for r_el in item._hyperlink.r_lst:
                link_spans.extend(
                    _process_run(
                        Run(r_el, paragraph),
                        paragraph,
                        state,
                        force_link=True,
                    )
                )
            if link_spans:
                joined_link = "".join(s.text for s in link_spans).strip()
                if _URL_LIKE_RE.match(joined_link):
                    collected.extend(
                        Span(
                            text=s.text,
                            italic=s.italic,
                            bold=s.bold,
                            code=True,
                            link=True,
                        )
                        for s in link_spans
                    )
                else:
                    collected.extend(link_spans)

    # Guard against malformed unclosed non-TOC fields spilling into later paragraphs.
    while state.field_stack:
        top = state.field_stack[-1]
        if top.phase == "result" and top.command in _MULTIPARAGRAPH_FIELDS:
            break
        state.field_stack.pop()

    if not any(s.text.strip() for s in collected):
        return ()

    return align_spans(collected, merge_adjacent=True)


def _classify_paragraph(
    paragraph: Paragraph,
    *,
    in_table: bool,
) -> tuple[BlockKind, int | None, bool, str | None]:
    """Determine (BlockKind, heading_level, skip_audit, skip_reason) for a DOCX paragraph."""
    style = paragraph.style
    style_name = (getattr(style, "name", None) or "").strip()
    style_id = (getattr(style, "style_id", None) or "").strip()
    lower_name = style_name.lower()

    if _style_chain_has_code(style):
        return "code_block", None, True, "code_block"

    if in_table:
        return "table_cell", None, False, None

    h_match = _HEADING_STYLE_RE.match(style_name) or _HEADING_ID_RE.match(style_id)
    if h_match:
        return "heading", int(h_match.group(1)), False, None
    if lower_name == "title":
        return "heading", 1, False, None
    if lower_name == "subtitle":
        return "heading", 2, False, None

    p_pr = paragraph._p.find(_TAG_P_PR)
    if p_pr is not None:
        outline = p_pr.find(_TAG_OUTLINE_LVL)
        if outline is not None:
            val_str = outline.get(_TAG_VAL)
            if val_str is not None and val_str.isdigit():
                lvl = int(val_str)
                if 0 <= lvl <= 8:
                    return "heading", lvl + 1, False, None
        if p_pr.find(_TAG_NUM_PR) is not None:
            return "list_item", None, False, None

    if lower_name in _QUOTE_STYLE_NAMES or "quote" in lower_name:
        return "quote_block", None, False, None
    if lower_name in _CAPTION_STYLE_NAMES:
        return "caption", None, False, None
    if lower_name.startswith("list"):
        return "list_item", None, False, None

    return "paragraph", None, False, None


def _handle_paragraph(
    paragraph: Paragraph,
    state: _ParseState,
    *,
    in_table: bool = False,
    table_detail: str | None = None,
) -> None:
    """Convert one DOCX Paragraph into a Block and append it to state.blocks."""
    spans = _extract_paragraph_spans(paragraph, state)
    if not spans:
        return

    kind, heading_level, skip_audit, skip_reason = _classify_paragraph(
        paragraph, in_table=in_table
    )
    if kind == "code_block":
        spans = align_spans(
            [
                Span(
                    text=s.text,
                    italic=s.italic,
                    bold=s.bold,
                    code=True,
                    link=s.link,
                )
                for s in spans
            ],
            merge_adjacent=True,
        )

    state.paragraph_counter += 1
    if kind == "heading":
        state.current_section = "".join(s.text for s in spans).strip()

    state.blocks.append(
        Block(
            kind=kind,
            locator=Locator(
                file_path=state.file_path,
                paragraph=state.paragraph_counter,
                detail=table_detail,
            ),
            spans=spans,
            heading_level=heading_level,
            section_title=state.current_section,
            skip_audit=skip_audit,
            skip_reason=skip_reason,
        )
    )


def _walk_table(table: Table, state: _ParseState) -> None:
    """Walk all unique cells in a DOCX Table in row-major document order."""
    state.table_counter += 1
    t_idx = state.table_counter
    seen_tcs: set[Any] = set()

    for r_idx, row in enumerate(table.rows, start=1):
        for c_idx, cell in enumerate(row.cells, start=1):
            tc = cell._tc
            if tc in seen_tcs:
                continue
            seen_tcs.add(tc)
            _walk_cell(cell, state, f"table {t_idx} row {r_idx} col {c_idx}")


def _walk_cell(cell: _Cell, state: _ParseState, table_detail: str) -> None:
    """Walk paragraphs and nested tables inside a single table cell."""
    for item in cell.iter_inner_content():
        if isinstance(item, Paragraph):
            _handle_paragraph(
                item,
                state,
                in_table=True,
                table_detail=table_detail,
            )
        elif isinstance(item, Table):
            _walk_table(item, state)


def parse_docx(path: Path) -> Document:
    """Parse a DOCX file into a style-aware Document preserving document order."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"DOCX file not found: {target}")

    try:
        docx_doc = docx.Document(str(target))
    except (
        PackageNotFoundError,
        zipfile.BadZipFile,
        KeyError,
        ValueError,
        etree.XMLSyntaxError,
    ) as exc:
        raise ValueError(f"Invalid DOCX file '{target}': {exc}") from exc

    doc_italic, doc_bold = _read_doc_defaults(docx_doc)
    state = _ParseState(
        file_path=str(target),
        doc_default_italic=doc_italic,
        doc_default_bold=doc_bold,
    )

    for item in docx_doc.iter_inner_content():
        if isinstance(item, Paragraph):
            _handle_paragraph(item, state)
        elif isinstance(item, Table):
            _walk_table(item, state)

    return Document(
        file_path=str(target),
        format_name="docx",
        blocks=tuple(state.blocks),
    )
