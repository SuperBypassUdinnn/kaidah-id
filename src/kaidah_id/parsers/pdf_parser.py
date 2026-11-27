# Purpose: Style-aware PDF (.pdf) document parser using pdfminer.six with graceful style degradation.
# Data & Logic Flow: Extracts LTTextLine elements per page with font-name italic/bold detection (Italic, Oblique, Slant, Bold), groups lines into visual paragraphs using box boundaries, vertical gaps, indentation, and font-size transitions, de-hyphenates line-end wraps while preserving Indonesian reduplications, detects headings and bare URLs, and emits pdf_style_limited in Document.warnings when no font exposes italic/oblique metadata.
# Key Components: parse_pdf, _collect_lines_from_container, _group_lines_into_paragraphs, _join_line_segments, _is_italic_font

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any

from pdfminer import high_level
from pdfminer.layout import LTAnno, LTChar, LTContainer, LTTextLine
from pdfminer.pdfexceptions import PDFException
from pdfminer.psparser import PSException

from kaidah_id.parsers.ir import Block, BlockKind, Document, Locator, Span, align_spans

_ITALIC_FONT_RE = re.compile(
    r"(?:"
    r"italic|oblique|slant|kursiv"
    r"|(?:^|[-_,.\s]|regu|bold|medi|semi|demi|book|light)ital(?=$|[-_,.\s\dA-Z])"
    r"|(?:^|[-_,.\s])(?:bi|it)(?=$|[-_,.\s\d])"
    r"|cm(?:ti|sl|bxti)\d*"
    r")",
    re.IGNORECASE,
)
_BOLD_FONT_RE = re.compile(
    r"(?:"
    r"bold|black|heavy|semibold|extrabold|ultrabold|demibold"
    r"|(?:^|[-_,.\s])(?:bd|demi|bx)(?=$|[-_,.\s\d])"
    r"|cmbx\d*"
    r")",
    re.IGNORECASE,
)
_LIST_STARTER_RE = re.compile(
    r"^(?:[\u2022\u25cf\u25e6\u25aa\u25a0\u25a1\u2013\u2014-]|\d+[.)]|\([a-z0-9]+\))\s+",
    re.IGNORECASE,
)
_HEADING_CUE_RE = re.compile(
    r"^(?:bab\s+(?:[ivxlcdm]+|\d+)|\d+(?:\.\d+)*\.?\s+\S|"
    r"abstrak|abstract|daftar\s+pustaka|daftar\s+rujukan|"
    r"references|bibliography|pendahuluan|metodologi|kesimpulan|lampiran)\b",
    re.IGNORECASE,
)
_TRAILING_HYPHEN_WORD_RE = re.compile(r"([A-Za-zÀ-ÿ]+)-$")
_LEADING_LOWER_WORD_RE = re.compile(r"^([a-zà-ÿ]+)")
_BARE_URL_RE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
_URL_TRAILING_PUNCT = ".,;:!?'\")]}"


@dataclass(frozen=True)
class _StyledText:
    """Intermediate styled fragment inside a PDF text line or paragraph."""

    text: str
    italic: bool = False
    bold: bool = False


@dataclass(frozen=True)
class _ExtractedLine:
    """Normalized visual text line extracted from a PDF page."""

    box_id: int
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    segments: tuple[_StyledText, ...]
    plain_text: str


@dataclass(frozen=True)
class _PendingParagraph:
    """Paragraph assembled on a single PDF page prior to document-wide heading classification."""

    page_num: int
    para_num: int
    size: float
    segments: tuple[_StyledText, ...]
    plain_text: str


def _is_italic_font(fontname: str) -> bool:
    """Return True if a PDF font name carries italic, oblique, or slant metadata."""
    return bool(_ITALIC_FONT_RE.search(fontname))


def _is_bold_font(fontname: str) -> bool:
    """Return True if a PDF font name carries bold or heavy weight metadata."""
    return bool(_BOLD_FONT_RE.search(fontname))


def _merge_styled_runs(runs: list[_StyledText]) -> list[_StyledText]:
    """Collapse consecutive _StyledText fragments sharing identical italic/bold flags."""
    merged: list[_StyledText] = []
    for run in runs:
        if not run.text:
            continue
        if merged and merged[-1].italic == run.italic and merged[-1].bold == run.bold:
            prev = merged[-1]
            merged[-1] = _StyledText(
                text=prev.text + run.text,
                italic=prev.italic,
                bold=prev.bold,
            )
        else:
            merged.append(run)
    return merged


def _trim_styled_runs(runs: list[_StyledText]) -> list[_StyledText]:
    """Strip leading and trailing horizontal whitespace from a list of _StyledText runs."""
    out = list(runs)
    while out:
        stripped = out[0].text.lstrip(" \t")
        if stripped:
            if stripped != out[0].text:
                out[0] = _StyledText(
                    text=stripped,
                    italic=out[0].italic,
                    bold=out[0].bold,
                )
            break
        out.pop(0)

    while out:
        stripped = out[-1].text.rstrip(" \t")
        if stripped:
            if stripped != out[-1].text:
                out[-1] = _StyledText(
                    text=stripped,
                    italic=out[-1].italic,
                    bold=out[-1].bold,
                )
            break
        out.pop()
    return _merge_styled_runs(out)


def _extract_line_data(
    line: LTTextLine,
    box_id: int,
    observed_fonts: set[str],
) -> _ExtractedLine | None:
    """Extract font styles, size, bbox, and normalized text from one LTTextLine."""
    raw_items = list(line)
    char_styles: list[tuple[bool, bool] | None] = []
    sizes: list[float] = []

    for item in raw_items:
        if isinstance(item, LTChar):
            fontname = str(getattr(item, "fontname", "") or "")
            if fontname:
                observed_fonts.add(fontname)
            char_styles.append((_is_italic_font(fontname), _is_bold_font(fontname)))
            char_size = float(getattr(item, "size", 0.0) or 0.0)
            if char_size > 0:
                sizes.append(char_size)
        else:
            char_styles.append(None)

    segments: list[_StyledText] = []
    has_lt_char = any(style is not None for style in char_styles)

    if has_lt_char:
        for idx, item in enumerate(raw_items):
            ch_text = item.get_text() if hasattr(item, "get_text") else ""
            if not ch_text:
                continue
            ch_text = ch_text.replace("\r\n", "\n").replace("\r", "\n")
            if isinstance(item, LTAnno):
                ch_text = ch_text.replace("\n", "")
                if not ch_text:
                    continue
                prev_style = next(
                    (
                        char_styles[j]
                        for j in range(idx - 1, -1, -1)
                        if char_styles[j] is not None
                    ),
                    None,
                )
                next_style = next(
                    (
                        char_styles[j]
                        for j in range(idx + 1, len(raw_items))
                        if char_styles[j] is not None
                    ),
                    None,
                )
                if prev_style is not None and prev_style == next_style:
                    italic, bold = prev_style
                else:
                    italic, bold = False, False
                segments.append(_StyledText(text=ch_text, italic=italic, bold=bold))
            elif isinstance(item, LTChar):
                cleaned = ch_text.replace("\n", "")
                if not cleaned:
                    continue
                italic, bold = char_styles[idx] or (False, False)
                segments.append(_StyledText(text=cleaned, italic=italic, bold=bold))
    else:
        fallback = (
            line.get_text().replace("\r\n", "\n").replace("\r", "\n").replace("\n", "")
        )
        if fallback.strip():
            segments.append(_StyledText(text=fallback, italic=False, bold=False))

    trimmed = _trim_styled_runs(segments)
    if not trimmed:
        return None

    plain_text = "".join(seg.text for seg in trimmed)
    if not plain_text.strip():
        return None

    x0, y0, x1, y1 = (float(v) for v in line.bbox)
    line_size = float(median(sizes)) if sizes else max(y1 - y0, 10.0)
    return _ExtractedLine(
        box_id=box_id,
        x0=x0,
        y0=y0,
        x1=x1,
        y1=y1,
        size=line_size,
        segments=tuple(trimmed),
        plain_text=plain_text,
    )


def _collect_lines_from_container(
    container: Any,
    box_id: int,
    observed_fonts: set[str],
    out: list[_ExtractedLine],
) -> int:
    """Recursively walk a pdfminer container tree collecting _ExtractedLine items."""
    if isinstance(container, LTTextLine):
        extracted = _extract_line_data(container, box_id, observed_fonts)
        if extracted is not None:
            out.append(extracted)
        return box_id

    if isinstance(container, LTContainer) or (
        hasattr(container, "__iter__") and not isinstance(container, (str, bytes))
    ):
        next_box_id = box_id
        for child in container:
            if isinstance(child, LTTextLine):
                extracted = _extract_line_data(child, next_box_id, observed_fonts)
                if extracted is not None:
                    out.append(extracted)
            else:
                next_box_id += 1
                next_box_id = _collect_lines_from_container(
                    child, next_box_id, observed_fonts, out
                )
        return next_box_id

    return box_id


def _should_split_paragraph(
    prev: _ExtractedLine,
    curr: _ExtractedLine,
    box_left_margin: float,
) -> bool:
    """Return True if a visual paragraph boundary lies between prev and curr."""
    if curr.box_id != prev.box_id:
        return True

    line_h = max(prev.size, curr.size, 1.0)
    vertical_gap = prev.y0 - curr.y1
    if vertical_gap >= 0.85 * line_h or vertical_gap < -0.5 * line_h:
        return True

    if abs(prev.size - curr.size) >= 1.5:
        return True

    if _LIST_STARTER_RE.match(curr.plain_text):
        return True

    prev_ended_sentence = prev.plain_text.rstrip().endswith((".", "!", "?", ":"))
    indented = (curr.x0 - box_left_margin) >= 0.75 * line_h
    if indented and prev_ended_sentence:
        return True

    return False


def _should_keep_line_end_hyphen(left_word: str, right_word: str) -> bool:
    """Preserve hyphens in Indonesian reduplications (e.g. kata-kata, berbeda-beda)."""
    lw = left_word.lower()
    rw = right_word.lower()
    if lw == rw:
        return True
    if len(rw) >= 3 and lw.endswith(rw):
        return True
    return False


def _join_line_segments(
    acc: list[_StyledText],
    nxt: tuple[_StyledText, ...],
) -> list[_StyledText]:
    """Join two consecutive lines of a paragraph while de-hyphenating line-end wraps."""
    if not acc:
        return list(nxt)
    if not nxt:
        return acc

    acc_text = "".join(seg.text for seg in acc)
    nxt_text = "".join(seg.text for seg in nxt)

    left_match = _TRAILING_HYPHEN_WORD_RE.search(acc_text)
    right_match = _LEADING_LOWER_WORD_RE.match(nxt_text)

    if left_match and right_match:
        left_word = left_match.group(1)
        right_word = right_match.group(1)
        if _should_keep_line_end_hyphen(left_word, right_word):
            return _merge_styled_runs([*acc, *nxt])

        # Strip the soft wrap hyphen from the final segment of acc.
        trimmed_acc = list(acc)
        last = trimmed_acc[-1]
        if last.text.endswith("-"):
            new_last_text = last.text[:-1]
            if new_last_text:
                trimmed_acc[-1] = _StyledText(
                    text=new_last_text,
                    italic=last.italic,
                    bold=last.bold,
                )
            else:
                trimmed_acc.pop()
        return _merge_styled_runs([*trimmed_acc, *nxt])

    if acc_text[-1].isspace() or nxt_text[0].isspace():
        return _merge_styled_runs([*acc, *nxt])

    join_space = _StyledText(
        text=" ",
        italic=acc[-1].italic and nxt[0].italic,
        bold=acc[-1].bold and nxt[0].bold,
    )
    return _merge_styled_runs([*acc, join_space, *nxt])


def _group_lines_into_paragraphs(
    lines: list[_ExtractedLine],
    page_num: int,
) -> list[_PendingParagraph]:
    """Group extracted lines on a PDF page into visual paragraphs."""
    if not lines:
        return []

    box_left_margins: dict[int, float] = {}
    for line in lines:
        cur_min = box_left_margins.get(line.box_id)
        if cur_min is None or line.x0 < cur_min:
            box_left_margins[line.box_id] = line.x0

    groups: list[list[_ExtractedLine]] = [[lines[0]]]
    for line in lines[1:]:
        prev = groups[-1][-1]
        margin = box_left_margins.get(line.box_id, line.x0)
        if _should_split_paragraph(prev, line, margin):
            groups.append([line])
        else:
            groups[-1].append(line)

    paragraphs: list[_PendingParagraph] = []
    for para_idx, group in enumerate(groups, start=1):
        acc_segments: list[_StyledText] = []
        size_weights: Counter[float] = Counter()
        for line in group:
            acc_segments = _join_line_segments(acc_segments, line.segments)
            size_weights[round(line.size, 1)] += len(line.plain_text)

        cleaned = _trim_styled_runs(acc_segments)
        if not cleaned:
            continue
        plain = "".join(seg.text for seg in cleaned)
        dominant_size = size_weights.most_common(1)[0][0] if size_weights else 12.0
        paragraphs.append(
            _PendingParagraph(
                page_num=page_num,
                para_num=para_idx,
                size=dominant_size,
                segments=tuple(cleaned),
                plain_text=plain,
            )
        )
    return paragraphs


def _split_bare_urls(seg: _StyledText) -> list[Span]:
    """Split bare http(s) URLs out of a PDF styled segment as code=True, link=True."""
    text = seg.text
    if "http://" not in text.lower() and "https://" not in text.lower():
        return [Span(text=text, italic=seg.italic, bold=seg.bold)]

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
                Span(text=text[cursor:start], italic=seg.italic, bold=seg.bold)
            )
        spans.append(
            Span(
                text=trimmed,
                italic=seg.italic,
                bold=seg.bold,
                code=True,
                link=True,
            )
        )
        cursor = start + len(trimmed)

    if cursor < len(text):
        spans.append(Span(text=text[cursor:], italic=seg.italic, bold=seg.bold))
    return spans


def _classify_pdf_block(
    para: _PendingParagraph,
    body_size: float,
) -> tuple[BlockKind, int | None]:
    """Classify a PDF paragraph as list_item, heading, or paragraph."""
    text = para.plain_text.strip()
    if _LIST_STARTER_RE.match(text):
        return "list_item", None

    words = text.split()
    is_short = len(words) <= 14 and not text.endswith(".")
    if is_short and para.size >= body_size + 1.5:
        level = 1 if para.size >= body_size + 3.0 else 2
        return "heading", level

    all_bold = all(seg.bold for seg in para.segments if seg.text.strip())
    if is_short and all_bold and _HEADING_CUE_RE.match(text):
        return "heading", 1

    return "paragraph", None


def parse_pdf(path: Path) -> Document:
    """Parse a PDF file via pdfminer.six into a style-aware Document."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"PDF file not found: {target}")

    observed_fonts: set[str] = set()
    pending_paragraphs: list[_PendingParagraph] = []
    size_histogram: Counter[float] = Counter()

    try:
        for page_num, page in enumerate(high_level.extract_pages(target), start=1):
            page_lines: list[_ExtractedLine] = []
            _collect_lines_from_container(page, 0, observed_fonts, page_lines)
            page_paras = _group_lines_into_paragraphs(page_lines, page_num)
            for para in page_paras:
                pending_paragraphs.append(para)
                size_histogram[para.size] += len(para.plain_text)
    except (PDFException, PSException) as exc:
        raise ValueError(f"Invalid PDF file '{target}': {exc}") from exc

    body_size = size_histogram.most_common(1)[0][0] if size_histogram else 12.0
    blocks: list[Block] = []
    current_section = ""

    for para in pending_paragraphs:
        raw_spans: list[Span] = []
        for seg in para.segments:
            raw_spans.extend(_split_bare_urls(seg))
        spans = align_spans(raw_spans, merge_adjacent=True)
        if not spans:
            continue

        kind, heading_level = _classify_pdf_block(para, body_size)
        if kind == "heading":
            current_section = "".join(s.text for s in spans).strip()

        blocks.append(
            Block(
                kind=kind,
                locator=Locator(
                    file_path=str(target),
                    page=para.page_num,
                    paragraph=para.para_num,
                ),
                spans=spans,
                heading_level=heading_level,
                section_title=current_section,
            )
        )

    warnings: tuple[str, ...] = ()
    if blocks and not any(_is_italic_font(font) for font in observed_fonts):
        warnings = ("pdf_style_limited",)

    return Document(
        file_path=str(target),
        format_name="pdf",
        blocks=tuple(blocks),
        warnings=warnings,
    )
