# Purpose: Document parsers subpackage exporting style-aware IR types, format parsers, and dispatch registry.
# Data & Logic Flow: Re-exports Locator, Span, Block, Document, Markdown/Typst/DOCX/GenOffice/PDF parsers, and parse_file/parse_text registry helpers for audit pipelines.
# Key Components: BlockKind, Locator, Span, Block, Document, align_spans, parse_markdown, parse_typst, parse_docx, parse_genoffice_json, parse_pdf, parse_file, parse_text, UnsupportedFormatError

from __future__ import annotations

from kaidah_id.parsers.docx_parser import parse_docx
from kaidah_id.parsers.genoffice_parser import (
    parse_genoffice_json,
    parse_genoffice_json_text,
)
from kaidah_id.parsers.ir import Block, BlockKind, Document, Locator, Span, align_spans
from kaidah_id.parsers.markdown_parser import parse_markdown
from kaidah_id.parsers.pdf_parser import parse_pdf
from kaidah_id.parsers.registry import (
    UnsupportedFormatError,
    parse_file,
    parse_text,
    resolve_format_name,
)
from kaidah_id.parsers.typst_parser import parse_typst

__all__ = [
    "Block",
    "BlockKind",
    "Document",
    "Locator",
    "Span",
    "UnsupportedFormatError",
    "align_spans",
    "parse_docx",
    "parse_file",
    "parse_genoffice_json",
    "parse_genoffice_json_text",
    "parse_markdown",
    "parse_pdf",
    "parse_text",
    "parse_typst",
    "resolve_format_name",
]
