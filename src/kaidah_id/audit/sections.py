# Purpose: Section-aware audit filtering and direct-quotation span tagging for parsed documents.
# Data & Logic Flow: Walks Document blocks in order, tracks heading-level skip scopes (bibliography, English Abstract/Keywords, config.ignore_sections), flags code/math blocks and English-dominant prose paragraphs with skip_audit=True, and splits/tags quote_block and double-quoted spans with quote=True without mutating the input Document.
# Key Components: ENGLISH_STOPWORDS, INDONESIAN_STOPWORDS, is_english_dominant, apply_section_filters

from __future__ import annotations

import re
from dataclasses import replace
from itertools import pairwise

from kaidah_id.config import AuditConfig
from kaidah_id.parsers.ir import Block, Document, Span, align_spans

ENGLISH_DOMINANT_MIN_TOKENS = 12
ENGLISH_STOPWORD_MIN_RATIO = 0.35
INDONESIAN_STOPWORD_MAX_RATIO = 0.05

ENGLISH_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "about",
        "above",
        "after",
        "against",
        "all",
        "also",
        "although",
        "an",
        "and",
        "another",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "below",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "down",
        "during",
        "each",
        "few",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "her",
        "here",
        "his",
        "how",
        "however",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "many",
        "may",
        "might",
        "more",
        "most",
        "much",
        "must",
        "no",
        "nor",
        "not",
        "now",
        "of",
        "off",
        "on",
        "only",
        "onto",
        "or",
        "other",
        "our",
        "out",
        "over",
        "own",
        "same",
        "shall",
        "she",
        "should",
        "since",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "therefore",
        "these",
        "they",
        "this",
        "those",
        "though",
        "through",
        "thus",
        "to",
        "too",
        "under",
        "unless",
        "until",
        "up",
        "upon",
        "very",
        "was",
        "we",
        "well",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "whose",
        "why",
        "will",
        "with",
        "within",
        "without",
        "would",
        "you",
        "your",
    }
)

INDONESIAN_STOPWORDS: frozenset[str] = frozenset(
    {
        "ada",
        "adalah",
        "agar",
        "akan",
        "antara",
        "apa",
        "apabila",
        "atau",
        "bagi",
        "bahwa",
        "banyak",
        "beliau",
        "belum",
        "bila",
        "bisa",
        "dalam",
        "dan",
        "dapat",
        "dari",
        "dengan",
        "di",
        "dilakukan",
        "digunakan",
        "hanya",
        "harus",
        "hasil",
        "hingga",
        "ia",
        "ini",
        "itu",
        "jadi",
        "jika",
        "juga",
        "kami",
        "karena",
        "ke",
        "ketika",
        "kita",
        "lain",
        "lebih",
        "masih",
        "maupun",
        "melalui",
        "menjadi",
        "menunjukkan",
        "mereka",
        "merupakan",
        "namun",
        "oleh",
        "pada",
        "para",
        "perlu",
        "saat",
        "sampai",
        "sangat",
        "sebagai",
        "secara",
        "sedang",
        "sedangkan",
        "sehingga",
        "semua",
        "seperti",
        "serta",
        "setiap",
        "suatu",
        "sudah",
        "supaya",
        "telah",
        "tentang",
        "terhadap",
        "tersebut",
        "tetapi",
        "tidak",
        "untuk",
        "yang",
    }
)

_BIBLIOGRAPHY_HEADING_RE = re.compile(
    r"^(?:daftar pustaka|references|bibliography|daftar rujukan)$",
    re.IGNORECASE,
)
_ENGLISH_HEADING_RE = re.compile(r"^(?:abstract|keywords)$", re.IGNORECASE)
_HEADING_NUM_PREFIX_RE = re.compile(
    r"^(?:bab\s+(?:[ivxlcdm]+|\d+)[.)]?|\d+(?:\.\d+)*[.)]?|[ivxlcdm]+[.)])\s+",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"\s+")
_ALPHA_TOKEN_RE = re.compile(r"[A-Za-z]+")


def is_english_dominant(text: str) -> bool:
    """Return True when text meets the conservative English-dominant block threshold."""
    tokens = _ALPHA_TOKEN_RE.findall(text.lower())
    total = len(tokens)
    if total < ENGLISH_DOMINANT_MIN_TOKENS:
        return False
    en_count = sum(1 for tok in tokens if tok in ENGLISH_STOPWORDS)
    id_count = sum(1 for tok in tokens if tok in INDONESIAN_STOPWORDS)
    return (en_count / total) >= ENGLISH_STOPWORD_MIN_RATIO and (
        id_count / total
    ) < INDONESIAN_STOPWORD_MAX_RATIO


def _normalize_heading(text: str) -> tuple[str, str]:
    """Return lowercased normalized heading text with and without leading numbering."""
    collapsed = _WHITESPACE_RE.sub(" ", text).strip().rstrip(":").strip().lower()
    without_num = _HEADING_NUM_PREFIX_RE.sub("", collapsed).strip()
    return collapsed, without_num


def _classify_heading(
    heading_text: str,
    ignored_sections: frozenset[str],
) -> str | None:
    """Classify a heading into a skip reason if it opens a skipped section."""
    normalized, without_num = _normalize_heading(heading_text)
    if not normalized:
        return None
    if normalized in ignored_sections or without_num in ignored_sections:
        return "ignored_section"
    if _BIBLIOGRAPHY_HEADING_RE.match(normalized) or _BIBLIOGRAPHY_HEADING_RE.match(
        without_num
    ):
        return "bibliography"
    if _ENGLISH_HEADING_RE.match(normalized) or _ENGLISH_HEADING_RE.match(without_num):
        return "english_section"
    return None


def _find_quoted_ranges(block: Block) -> list[tuple[int, int]]:
    """Locate matched straight ("...") and curly double-quoted ranges outside code/math."""
    ranges: list[tuple[int, int]] = []
    open_straight: int | None = None
    open_curly: int | None = None

    for span in block.spans:
        if span.code or span.math:
            continue
        base = span.start_offset
        for idx, ch in enumerate(span.text):
            offset = base + idx
            if ch == '"':
                if open_curly is not None:
                    continue
                if open_straight is None:
                    open_straight = offset
                else:
                    ranges.append((open_straight, offset + 1))
                    open_straight = None
            elif ch == "\u201c":
                if open_curly is None and open_straight is None:
                    open_curly = offset
            elif ch == "\u201d":
                if open_curly is not None:
                    ranges.append((open_curly, offset + 1))
                    open_curly = None

    return ranges


def _tag_quote_spans(block: Block) -> tuple[Span, ...]:
    """Tag quote_block spans and matched double-quoted passages with quote=True."""
    if not block.spans:
        return ()
    if block.kind == "quote_block":
        return align_spans([replace(span, quote=True) for span in block.spans])

    ranges = _find_quoted_ranges(block)
    if not ranges:
        return block.spans

    updated: list[Span] = []
    for span in block.spans:
        cuts = {span.start_offset, span.end_offset}
        for r_start, r_end in ranges:
            if span.start_offset < r_start < span.end_offset:
                cuts.add(r_start)
            if span.start_offset < r_end < span.end_offset:
                cuts.add(r_end)
        ordered = sorted(cuts)
        for seg_start, seg_end in pairwise(ordered):
            rel_start = seg_start - span.start_offset
            rel_end = seg_end - span.start_offset
            in_quote = span.quote or any(
                r_start <= seg_start and seg_end <= r_end for r_start, r_end in ranges
            )
            updated.append(
                replace(
                    span,
                    text=span.text[rel_start:rel_end],
                    quote=in_quote,
                )
            )
    return align_spans(updated)


def apply_section_filters(doc: Document, config: AuditConfig) -> Document:
    """Return a new Document with section skip flags and direct-quote span tags applied."""
    ignored_sections = frozenset(
        _WHITESPACE_RE.sub(" ", section).strip().rstrip(":").strip().lower()
        for section in config.ignore_sections
        if section.strip()
    )

    active_skip_reason: str | None = None
    active_skip_level: int | None = None
    current_section = ""
    filtered_blocks: list[Block] = []

    for block in doc.blocks:
        spans = _tag_quote_spans(block)
        section_title = block.section_title or current_section

        if block.kind == "heading":
            level = block.heading_level if block.heading_level is not None else 1
            heading_text = block.plain_text.strip()
            current_section = heading_text
            section_title = heading_text

            if active_skip_level is not None and level <= active_skip_level:
                active_skip_reason = None
                active_skip_level = None

            heading_skip = _classify_heading(heading_text, ignored_sections)
            if heading_skip is not None and active_skip_reason is None:
                active_skip_reason = heading_skip
                active_skip_level = level

            skip_audit = block.skip_audit or active_skip_reason is not None
            skip_reason = block.skip_reason or active_skip_reason
            filtered_blocks.append(
                Block(
                    kind=block.kind,
                    locator=block.locator,
                    spans=spans,
                    heading_level=block.heading_level,
                    section_title=section_title,
                    skip_audit=skip_audit,
                    skip_reason=skip_reason,
                )
            )
            continue

        has_prose = any(not s.code and not s.math and s.text.strip() for s in spans)
        if block.kind == "code_block":
            skip_audit = True
            skip_reason = block.skip_reason or "code_block"
        elif block.skip_audit:
            skip_audit = True
            skip_reason = block.skip_reason
        elif active_skip_reason is not None:
            skip_audit = True
            skip_reason = active_skip_reason
        elif not has_prose:
            skip_audit = True
            skip_reason = "code_block"
        else:
            prose_text = "".join(s.text for s in spans if not s.code and not s.math)
            if is_english_dominant(prose_text):
                skip_audit = True
                skip_reason = "english_section"
            else:
                skip_audit = False
                skip_reason = None

        filtered_blocks.append(
            Block(
                kind=block.kind,
                locator=block.locator,
                spans=spans,
                heading_level=block.heading_level,
                section_title=section_title,
                skip_audit=skip_audit,
                skip_reason=skip_reason,
            )
        )

    return Document(
        file_path=doc.file_path,
        format_name=doc.format_name,
        blocks=tuple(filtered_blocks),
        warnings=doc.warnings,
    )
