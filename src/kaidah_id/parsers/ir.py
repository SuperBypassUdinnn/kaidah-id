# Purpose: Style-aware intermediate representation (IR) shared across all kaidah-id document parsers and audit rules.
# Data & Logic Flow: Defines immutable Locator, Span, Block, and Document dataclasses with contiguous offset normalization so prose rules can map any character offset in Block.plain_text back to its originating Span style flags.
# Key Components: BlockKind, Locator, Span, Block, Document, align_spans

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

BlockKind = Literal[
    "heading",
    "paragraph",
    "list_item",
    "table_cell",
    "caption",
    "code_block",
    "quote_block",
]


@dataclass(frozen=True)
class Locator:
    """Source location of a parsed block across text, document, and PDF formats."""

    file_path: str
    line: int | None = None
    page: int | None = None
    paragraph: int | None = None
    column: int | None = None
    detail: str | None = None

    def format_short(self) -> str:
        """Render a compact human- and pipeline-readable location string."""
        if self.line is not None:
            return f"{self.file_path}:{self.line}"
        if self.page is not None and self.paragraph is not None:
            return f"{self.file_path}:page {self.page} para {self.paragraph}"
        if self.page is not None:
            return f"{self.file_path}:page {self.page}"
        if self.paragraph is not None:
            return f"{self.file_path}:paragraph {self.paragraph}"
        if self.detail:
            return f"{self.file_path}:{self.detail}"
        return self.file_path


@dataclass(frozen=True)
class Span:
    """Styled text segment with character offsets aligned to parent Block.plain_text."""

    text: str
    italic: bool = False
    bold: bool = False
    code: bool = False
    math: bool = False
    link: bool = False
    quote: bool = False
    start_offset: int = 0
    end_offset: int = 0

    def style_key(self) -> tuple[bool, bool, bool, bool, bool, bool]:
        """Return a comparable tuple of all boolean style and semantic flags."""
        return (
            self.italic,
            self.bold,
            self.code,
            self.math,
            self.link,
            self.quote,
        )


def align_spans(
    spans: Sequence[Span],
    *,
    merge_adjacent: bool = False,
) -> tuple[Span, ...]:
    """Drop empty spans, optionally merge adjacent equal-style spans, and align offsets."""
    normalized: list[Span] = []
    for span in spans:
        if not span.text:
            continue
        if (
            merge_adjacent
            and normalized
            and normalized[-1].style_key() == span.style_key()
        ):
            prev = normalized[-1]
            normalized[-1] = replace(prev, text=prev.text + span.text)
        else:
            normalized.append(span)

    aligned: list[Span] = []
    cursor = 0
    for span in normalized:
        end = cursor + len(span.text)
        if span.start_offset == cursor and span.end_offset == end:
            aligned.append(span)
        else:
            aligned.append(replace(span, start_offset=cursor, end_offset=end))
        cursor = end
    return tuple(aligned)


def _spans_are_aligned(spans: tuple[Span, ...]) -> bool:
    """Check whether spans are non-empty and contiguously offset from 0."""
    cursor = 0
    for span in spans:
        if not span.text:
            return False
        end = cursor + len(span.text)
        if span.start_offset != cursor or span.end_offset != end:
            return False
        cursor = end
    return True


@dataclass(frozen=True)
class Block:
    """Logical document unit (heading, paragraph, list item, table cell, code, quote)."""

    kind: BlockKind
    locator: Locator
    spans: tuple[Span, ...]
    heading_level: int | None = None
    section_title: str = ""
    skip_audit: bool = False
    skip_reason: str | None = None

    def __post_init__(self) -> None:
        raw_spans = self.spans if isinstance(self.spans, tuple) else tuple(self.spans)
        if not _spans_are_aligned(raw_spans):
            object.__setattr__(self, "spans", align_spans(raw_spans))
        elif raw_spans is not self.spans:
            object.__setattr__(self, "spans", raw_spans)

    @property
    def plain_text(self) -> str:
        """Concatenate all span texts in order."""
        return "".join(span.text for span in self.spans)

    def span_at(self, offset: int) -> Span | None:
        """Return the span covering the 0-based character offset, or None."""
        if offset < 0 or not self.spans:
            return None
        lo = 0
        hi = len(self.spans) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            span = self.spans[mid]
            if offset < span.start_offset:
                hi = mid - 1
            elif offset >= span.end_offset:
                lo = mid + 1
            else:
                return span
        return None

    def spans_in_range(self, start: int, end: int) -> tuple[Span, ...]:
        """Return all spans overlapping the half-open character interval [start, end)."""
        if end <= start or not self.spans:
            return ()
        return tuple(
            span
            for span in self.spans
            if span.end_offset > start and span.start_offset < end
        )


@dataclass(frozen=True)
class Document:
    """Normalized document produced by a format parser and consumed by audit stages."""

    file_path: str
    format_name: str
    blocks: tuple[Block, ...] = ()
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.blocks, tuple):
            object.__setattr__(self, "blocks", tuple(self.blocks))
        if not isinstance(self.warnings, tuple):
            object.__setattr__(self, "warnings", tuple(self.warnings))
