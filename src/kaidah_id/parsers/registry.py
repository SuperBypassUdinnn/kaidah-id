# Purpose: Format dispatcher and registry routing file paths and raw text buffers to style-aware document parsers.
# Data & Logic Flow: Normalizes file extensions and explicit format aliases, rejects unsupported or binary-as-text formats with UnsupportedFormatError, and dispatches to parse_markdown, parse_typst, parse_docx, parse_genoffice_json, or parse_pdf.
# Key Components: UnsupportedFormatError, resolve_format_name, parse_file, parse_text

from __future__ import annotations

from pathlib import Path

from kaidah_id.parsers.docx_parser import parse_docx
from kaidah_id.parsers.genoffice_parser import (
    parse_genoffice_json,
    parse_genoffice_json_text,
)
from kaidah_id.parsers.ir import Document
from kaidah_id.parsers.markdown_parser import parse_markdown
from kaidah_id.parsers.pdf_parser import parse_pdf
from kaidah_id.parsers.typst_parser import parse_typst

_FORMAT_ALIASES: dict[str, str] = {
    "md": "markdown",
    "markdown": "markdown",
    "mkd": "markdown",
    "txt": "txt",
    "text": "txt",
    "plain": "txt",
    "typ": "typst",
    "typst": "typst",
    "docx": "docx",
    "json": "genoffice",
    "genoffice": "genoffice",
    "genoffice_json": "genoffice",
    "genoffice-json": "genoffice",
    "pdf": "pdf",
}

_BINARY_FORMATS = frozenset({"docx", "pdf"})


class UnsupportedFormatError(ValueError):
    """Raised when a target file extension or format name is not supported."""


def resolve_format_name(raw_format: str) -> str:
    """Normalize a file extension or format alias to its canonical parser identifier."""
    normalized = raw_format.strip().lower().lstrip(".")
    canonical = _FORMAT_ALIASES.get(normalized)
    if canonical is None:
        label = raw_format.strip() or "<empty>"
        raise UnsupportedFormatError(f"Unsupported document format: '{label}'")
    return canonical


def parse_file(path: Path, explicit_format: str | None = None) -> Document:
    """Parse a supported document file by explicit format or filename extension."""
    target = Path(path)
    raw_key = explicit_format if explicit_format is not None else target.suffix
    if not raw_key or not raw_key.strip():
        raise UnsupportedFormatError(
            f"Cannot infer document format from path without extension: '{target}'"
        )

    canonical = resolve_format_name(raw_key)
    if not target.exists():
        raise FileNotFoundError(f"Document file not found: {target}")
    if target.is_dir():
        raise IsADirectoryError(f"Expected a file path, got directory: {target}")

    if canonical == "markdown":
        return parse_markdown(
            target.read_text(encoding="utf-8"),
            str(target),
            format_name="markdown",
        )
    if canonical == "txt":
        return parse_markdown(
            target.read_text(encoding="utf-8"),
            str(target),
            format_name="txt",
        )
    if canonical == "typst":
        return parse_typst(target.read_text(encoding="utf-8"), str(target))
    if canonical == "docx":
        return parse_docx(target)
    if canonical == "genoffice":
        return parse_genoffice_json(target)
    if canonical == "pdf":
        return parse_pdf(target)

    raise UnsupportedFormatError(f"Unsupported document format: '{canonical}'")


def parse_text(
    text: str,
    format_name: str = "markdown",
    virtual_path: str = "<stdin>",
) -> Document:
    """Parse an in-memory text document in Markdown, TXT, Typst, or GenOffice JSON."""
    canonical = resolve_format_name(format_name)
    if canonical in _BINARY_FORMATS:
        raise UnsupportedFormatError(
            f"Format '{format_name}' requires a file path and cannot be parsed from raw text"
        )
    if canonical == "markdown":
        return parse_markdown(text, virtual_path, format_name="markdown")
    if canonical == "txt":
        return parse_markdown(text, virtual_path, format_name="txt")
    if canonical == "typst":
        return parse_typst(text, virtual_path)
    if canonical == "genoffice":
        return parse_genoffice_json_text(text, virtual_path)

    raise UnsupportedFormatError(f"Unsupported text format: '{format_name}'")
