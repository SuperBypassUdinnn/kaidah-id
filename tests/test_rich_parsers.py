# Purpose: Unit tests for DOCX, GenOffice JSON, PDF parsers and the parser registry.
# Data & Logic Flow: Generates real DOCX, JSON, and PDF fixtures plus mocked pdfminer layout trees, verifies style fidelity (italic/bold/code/link), XML field and placeholder handling, PDF de-hyphenation and pdf_style_limited degradation, and format dispatch/rejection in registry.py.
# Key Components: test_docx_parser_*, test_genoffice_parser_*, test_pdf_parser_*, test_registry_*

from __future__ import annotations

import json
from pathlib import Path

import docx
import pytest
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement, ns
from pdfminer.layout import (
    LTAnno,
    LTChar,
    LTContainer,
    LTPage,
    LTTextBoxHorizontal,
    LTTextLineHorizontal,
)
from pdfminer.pdfcolor import PDFColorSpace
from pdfminer.pdffont import PDFFont
from pdfminer.pdfinterp import PDFGraphicState

from kaidah_id.audit.sections import apply_section_filters
from kaidah_id.config import AuditConfig
from kaidah_id.parsers import (
    UnsupportedFormatError,
    parse_docx,
    parse_file,
    parse_genoffice_json,
    parse_pdf,
    parse_text,
)
from kaidah_id.parsers.ir import Document


def _assert_spans_aligned(doc: Document) -> None:
    """Verify every block's spans align contiguously with plain_text and span_at."""
    for block in doc.blocks:
        text = block.plain_text
        cursor = 0
        for span in block.spans:
            assert span.text != ""
            assert span.start_offset == cursor
            assert span.end_offset == cursor + len(span.text)
            assert text[span.start_offset : span.end_offset] == span.text
            assert block.span_at(span.start_offset) == span
            assert block.span_at(span.end_offset - 1) == span
            cursor = span.end_offset
        assert cursor == len(text)
        assert block.span_at(-1) is None
        assert block.span_at(len(text)) is None


def _append_complex_field(
    paragraph: docx.text.paragraph.Paragraph,
    instruction: str,
    display_text: str,
) -> None:
    """Append a WordprocessingML complex field (begin/instr/separate/text/end) to a paragraph."""
    p_el = paragraph._p

    r_begin = OxmlElement("w:r")
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(ns.qn("w:fldCharType"), "begin")
    r_begin.append(fld_begin)
    p_el.append(r_begin)

    r_instr = OxmlElement("w:r")
    instr = OxmlElement("w:instrText")
    instr.text = instruction
    r_instr.append(instr)
    p_el.append(r_instr)

    r_sep = OxmlElement("w:r")
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(ns.qn("w:fldCharType"), "separate")
    r_sep.append(fld_sep)
    p_el.append(r_sep)

    r_disp = OxmlElement("w:r")
    t_disp = OxmlElement("w:t")
    t_disp.text = display_text
    r_disp.append(t_disp)
    p_el.append(r_disp)

    r_end = OxmlElement("w:r")
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(ns.qn("w:fldCharType"), "end")
    r_end.append(fld_end)
    p_el.append(r_end)


def _append_hyperlink(
    paragraph: docx.text.paragraph.Paragraph,
    url: str,
    display_text: str,
    *,
    italic: bool = False,
) -> None:
    """Append an external <w:hyperlink> element with relationship target to a paragraph."""
    part = paragraph.part
    r_id = part.relate_to(
        url,
        docx.opc.constants.RELATIONSHIP_TYPE.HYPERLINK,
        is_external=True,
    )
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(ns.qn("r:id"), r_id)
    run_el = OxmlElement("w:r")
    if italic:
        r_pr = OxmlElement("w:rPr")
        r_pr.append(OxmlElement("w:i"))
        run_el.append(r_pr)
    t_el = OxmlElement("w:t")
    t_el.text = display_text
    run_el.append(t_el)
    hyperlink.append(run_el)
    paragraph._p.append(hyperlink)


def _build_minimal_pdf(
    pages_streams: list[bytes],
    fonts: dict[str, str],
) -> bytes:
    """Build a valid multi-page PDF 1.4 byte payload with explicit Type1 font descriptors."""
    font_objs: list[tuple[int, bytes]] = []
    font_entries: list[str] = []
    next_id = 3 + len(pages_streams) * 2
    widths = "[ " + " ".join(["500"] * 95) + " ]"

    for alias, basefont in fonts.items():
        fd_id = next_id + 1
        font_entries.append(f"/{alias} {next_id} 0 R")
        font_objs.append(
            (
                next_id,
                (
                    f"<< /Type /Font /Subtype /Type1 /BaseFont /{basefont} "
                    f"/FirstChar 32 /LastChar 126 /Widths {widths} "
                    f"/FontDescriptor {fd_id} 0 R >>"
                ).encode("ascii"),
            )
        )
        font_objs.append(
            (
                fd_id,
                (
                    f"<< /Type /FontDescriptor /FontName /{basefont} "
                    "/Flags 32 /FontBBox [-166 -250 1000 900] "
                    "/ItalicAngle 0 /Ascent 891 /Descent -216 "
                    "/CapHeight 693 /StemV 80 >>"
                ).encode("ascii"),
            )
        )
        next_id += 2

    font_dict = "<< " + " ".join(font_entries) + " >>"
    page_ids: list[int] = []
    page_objs: list[tuple[int, bytes]] = []
    for idx, stream in enumerate(pages_streams):
        page_id = 3 + idx * 2
        content_id = page_id + 1
        page_ids.append(page_id)
        page_objs.append(
            (
                page_id,
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    f"/Resources << /Font {font_dict} >> /Contents {content_id} 0 R >>"
                ).encode("ascii"),
            )
        )
        page_objs.append(
            (
                content_id,
                f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
                + stream
                + b"\nendstream",
            )
        )

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs: list[tuple[int, bytes]] = [
        (1, b"<< /Type /Catalog /Pages 2 0 R >>"),
        (
            2,
            f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii"),
        ),
        *page_objs,
        *font_objs,
    ]
    objs.sort(key=lambda item: item[0])

    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for oid, body in objs:
        offsets[oid] = len(out)
        out.extend(f"{oid} 0 obj\n".encode("ascii") + body + b"\nendobj\n")

    xref_pos = len(out)
    total_objs = len(objs) + 1
    out.extend(f"xref\n0 {total_objs}\n0000000000 65535 f \n".encode("ascii"))
    for oid in range(1, total_objs):
        out.extend(f"{offsets[oid]:010d} 00000 n \n".encode("ascii"))
    out.extend(
        (
            f"trailer\n<< /Size {total_objs} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


class _DummyPDFFont(PDFFont):
    """Minimal PDFFont stub supplying fontname metadata for layout unit tests."""

    def __init__(self, fontname: str) -> None:
        self.fontname = fontname
        self.descriptor = {"FontName": fontname}

    def is_vertical(self) -> bool:
        return False

    def get_descent(self) -> float:
        return -0.2


def _make_lt_line(
    segments: list[tuple[str, str, float]],
    *,
    x0: float = 72.0,
    y0: float = 700.0,
    size: float = 12.0,
) -> LTTextLineHorizontal:
    """Construct an LTTextLineHorizontal populated with LTChar glyphs."""
    line = LTTextLineHorizontal(word_margin=0.1)
    cs = PDFColorSpace("DeviceRGB", 3)
    gs = PDFGraphicState()
    cursor_x = x0
    for text, fontname, char_width in segments:
        font = _DummyPDFFont(fontname)
        for ch in text:
            lt_char = LTChar(
                matrix=(1.0, 0.0, 0.0, 1.0, cursor_x, y0),
                font=font,
                fontsize=size,
                scaling=1.0,
                rise=0.0,
                text=ch,
                textwidth=char_width / max(size, 1.0),
                textdisp=0.0,
                ncs=cs,
                graphicstate=gs,
            )
            line.add(lt_char)
            cursor_x += char_width
    LTContainer.add(line, LTAnno("\n"))
    line.set_bbox((x0, y0, cursor_x, y0 + size))
    return line


def test_docx_parser_preserves_headings_runs_inherited_styles_and_tables(
    tmp_path: Path,
) -> None:
    doc_in = docx.Document()
    doc_in.add_heading("Bab 1 Pendahuluan", level=1)

    p_body = doc_in.add_paragraph("Pengujian ")
    r_italic = p_body.add_run("throughput")
    r_italic.italic = True
    p_body.add_run(" dan ")
    r_bold = p_body.add_run("bobot")
    r_bold.bold = True
    p_body.add_run(" serta ")
    r_style_em = p_body.add_run("latency")
    r_style_em.style = doc_in.styles["Emphasis"]
    p_body.add_run(".")

    para_italic_style = doc_in.styles.add_style("ItalicBody", WD_STYLE_TYPE.PARAGRAPH)
    para_italic_style.font.italic = True
    p_inherited = doc_in.add_paragraph(style=para_italic_style)
    p_inherited.add_run("packet")
    r_override = p_inherited.add_run(" baku")
    r_override.italic = False

    table = doc_in.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Metrik"
    table.cell(0, 1).text = "Nilai"
    c_cell = table.cell(1, 0)
    c_para = c_cell.paragraphs[0]
    c_run = c_para.add_run("jitter")
    c_run.italic = True
    table.cell(1, 1).text = "10 ms"

    doc_in.add_paragraph("Penutup pengujian.")

    docx_path = tmp_path / "laporan.docx"
    doc_in.save(str(docx_path))

    parsed = parse_docx(docx_path)
    _assert_spans_aligned(parsed)
    assert parsed.file_path == str(docx_path)
    assert parsed.format_name == "docx"

    assert len(parsed.blocks) == 8
    heading = parsed.blocks[0]
    assert heading.kind == "heading"
    assert heading.heading_level == 1
    assert heading.plain_text == "Bab 1 Pendahuluan"
    assert heading.locator.format_short() == f"{docx_path}:paragraph 1"

    body = parsed.blocks[1]
    assert body.kind == "paragraph"
    assert body.section_title == "Bab 1 Pendahuluan"
    assert body.locator.format_short() == f"{docx_path}:paragraph 2"
    tp_span = body.span_at(body.plain_text.index("throughput"))
    assert tp_span is not None and tp_span.italic is True and tp_span.bold is False
    bold_span = body.span_at(body.plain_text.index("bobot"))
    assert (
        bold_span is not None and bold_span.bold is True and bold_span.italic is False
    )
    em_span = body.span_at(body.plain_text.index("latency"))
    assert em_span is not None and em_span.italic is True

    inherited = parsed.blocks[2]
    assert inherited.locator.format_short() == f"{docx_path}:paragraph 3"
    pkt_span = inherited.span_at(inherited.plain_text.index("packet"))
    assert pkt_span is not None and pkt_span.italic is True
    baku_span = inherited.span_at(inherited.plain_text.index("baku"))
    assert baku_span is not None and baku_span.italic is False

    cells = [b for b in parsed.blocks if b.kind == "table_cell"]
    assert [c.plain_text for c in cells] == ["Metrik", "Nilai", "jitter", "10 ms"]
    assert cells[2].spans[0].italic is True
    assert cells[2].locator.format_short() == f"{docx_path}:paragraph 6"

    assert parsed.blocks[-1].plain_text == "Penutup pengujian."
    assert parsed.blocks[-1].locator.format_short() == f"{docx_path}:paragraph 8"


def test_docx_parser_ignores_xml_fields_and_preserves_hyperlink_display_text(
    tmp_path: Path,
) -> None:
    doc_in = docx.Document()

    p_toc = doc_in.add_paragraph()
    _append_complex_field(p_toc, ' TOC \\o "1-3" ', "Bab 1 Pendahuluan 1")

    p_link = doc_in.add_paragraph("Lihat ")
    _append_hyperlink(
        p_link,
        "https://example.com/analisa",
        "dokumentasi resmi",
        italic=False,
    )
    p_link.add_run(" pada halaman ")
    _append_complex_field(p_link, " PAGEREF _Toc12345 \\h ", "14")
    p_link.add_run("dan ")
    _append_hyperlink(
        p_link,
        "https://example.com/ref",
        "https://example.com/ref",
    )
    p_link.add_run(".")

    docx_path = tmp_path / "fields.docx"
    doc_in.save(str(docx_path))

    parsed = parse_docx(docx_path)
    _assert_spans_aligned(parsed)

    assert len(parsed.blocks) == 1
    p = parsed.blocks[0]
    assert "TOC" not in p.plain_text
    assert "PAGEREF" not in p.plain_text
    assert "_Toc12345" not in p.plain_text
    assert "Bab 1 Pendahuluan 1" not in p.plain_text
    assert "https://example.com/analisa" not in p.plain_text

    link_span = p.span_at(p.plain_text.index("dokumentasi resmi"))
    assert link_span is not None and link_span.link is True and link_span.code is False

    url_link_span = p.span_at(p.plain_text.index("https://example.com/ref"))
    assert (
        url_link_span is not None
        and url_link_span.link is True
        and url_link_span.code is True
    )


def test_genoffice_parser_ops_dict_preserves_italics_skips_placeholders_and_tracks_lines(
    tmp_path: Path,
) -> None:
    payload = {
        "document_id": "laporan-akhir",
        "ops": [
            {
                "op": "insert_content",
                "target": "#bab-1",
                "html": "<h1>Bab 1 Pengujian</h1>",
            },
            {
                "op": "replace_blocks",
                "target": "section-2",
                "blocks": [
                    {
                        "html": (
                            "<p>Pengujian <i>throughput</i> pada {{NAMA}} "
                            "memakai <code>analisa()</code> dan <strong>bobot</strong>.</p>"
                        )
                    },
                    {
                        "html": (
                            "<ul><li>Butir <em>latency</em> pertama</li></ul>"
                            "<table><tr><th>Metrik</th><td><i>jitter</i></td></tr></table>"
                            "<blockquote><p>Kutipan analisa langsung.</p></blockquote>"
                            "<pre><code>analisa = 1</code></pre>"
                        )
                    },
                ],
            },
        ],
    }
    json_text = json.dumps(payload, indent=2)
    json_path = tmp_path / "ops_blocks.json"
    json_path.write_text(json_text, encoding="utf-8")

    lines = json_text.splitlines()
    op1_line = next(
        i + 1 for i, ln in enumerate(lines) if '"<h1>Bab 1 Pengujian</h1>"' in ln
    )
    op2_line = next(
        i + 1 for i, ln in enumerate(lines) if "Pengujian <i>throughput</i>" in ln
    )
    op3_line = next(
        i + 1 for i, ln in enumerate(lines) if "Butir <em>latency</em>" in ln
    )

    parsed = parse_genoffice_json(json_path)
    _assert_spans_aligned(parsed)
    assert parsed.file_path == str(json_path)
    assert parsed.format_name == "genoffice"

    headings = [b for b in parsed.blocks if b.kind == "heading"]
    assert len(headings) == 1
    assert headings[0].plain_text == "Bab 1 Pengujian"
    assert headings[0].heading_level == 1
    assert headings[0].locator.line == op1_line
    assert headings[0].locator.format_short() == f"{json_path}:{op1_line}"

    paras = [b for b in parsed.blocks if b.kind == "paragraph"]
    assert len(paras) == 1
    p = paras[0]
    assert p.section_title == "Bab 1 Pengujian"
    assert p.locator.line == op2_line

    tp_span = p.span_at(p.plain_text.index("throughput"))
    assert tp_span is not None and tp_span.italic is True and tp_span.code is False

    placeholder_span = p.span_at(p.plain_text.index("{{NAMA}}"))
    assert placeholder_span is not None and placeholder_span.code is True

    code_span = p.span_at(p.plain_text.index("analisa()"))
    assert code_span is not None and code_span.code is True

    bold_span = p.span_at(p.plain_text.index("bobot"))
    assert bold_span is not None and bold_span.bold is True

    list_items = [b for b in parsed.blocks if b.kind == "list_item"]
    assert len(list_items) == 1
    assert list_items[0].locator.line == op3_line
    lat_span = list_items[0].span_at(list_items[0].plain_text.index("latency"))
    assert lat_span is not None and lat_span.italic is True

    cells = [b for b in parsed.blocks if b.kind == "table_cell"]
    assert [c.plain_text for c in cells] == ["Metrik", "jitter"]
    assert cells[1].spans[0].italic is True

    quotes = [b for b in parsed.blocks if b.kind == "quote_block"]
    assert len(quotes) == 1
    assert quotes[0].plain_text == "Kutipan analisa langsung."

    code_blocks = [b for b in parsed.blocks if b.kind == "code_block"]
    assert len(code_blocks) == 1
    assert code_blocks[0].skip_audit is True
    assert code_blocks[0].skip_reason == "code_block"
    assert code_blocks[0].spans[0].code is True


def test_genoffice_parser_top_level_list_and_links(tmp_path: Path) -> None:
    payload = [
        {
            "op": "insert_content",
            "html": (
                "<!-- komentar analisa -->"
                '<p>Lihat <a href="https://example.com/analisa">panduan resmi</a> '
                "tentang {{TOPIK_UTAMA}}.</p>"
            ),
        }
    ]
    json_path = tmp_path / "list_ops.json"
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    parsed = parse_genoffice_json(json_path)
    _assert_spans_aligned(parsed)

    assert len(parsed.blocks) == 1
    p = parsed.blocks[0]
    assert "komentar analisa" not in p.plain_text
    assert "https://example.com/analisa" not in p.plain_text
    link_span = p.span_at(p.plain_text.index("panduan resmi"))
    assert link_span is not None and link_span.link is True and link_span.code is False
    tok_span = p.span_at(p.plain_text.index("{{TOPIK_UTAMA}}"))
    assert tok_span is not None and tok_span.code is True


def test_pdf_parser_real_pdf_italic_bold_dehyphenation_and_locators(
    tmp_path: Path,
) -> None:
    page1_stream = (
        b"BT "
        b"/F1 12 Tf 72 720 Td (Pengujian ) Tj /F2 12 Tf (through-) Tj "
        b"/F2 12 Tf 0 -15 Td (put) Tj /F1 12 Tf ( menggu-) Tj "
        b"/F1 12 Tf 0 -15 Td (nakan ) Tj /F3 12 Tf (metode) Tj /F1 12 Tf ( baru.) Tj "
        b"/F1 12 Tf 0 -36 Td (Kata-) Tj "
        b"/F1 12 Tf 0 -15 Td (kata berbeda-beda tetap utuh.) Tj "
        b"ET"
    )
    page2_stream = b"BT /F1 12 Tf 72 720 Td (Paragraf halaman kedua.) Tj ET"

    pdf_bytes = _build_minimal_pdf(
        [page1_stream, page2_stream],
        {
            "F1": "TimesNewRomanPSMT",
            "F2": "TimesNewRomanPS-ItalicMT",
            "F3": "TimesNewRomanPS-BoldMT",
        },
    )
    pdf_path = tmp_path / "laporan.pdf"
    pdf_path.write_bytes(pdf_bytes)

    parsed = parse_pdf(pdf_path)
    _assert_spans_aligned(parsed)
    assert parsed.file_path == str(pdf_path)
    assert parsed.format_name == "pdf"
    assert "pdf_style_limited" not in parsed.warnings

    assert len(parsed.blocks) == 3
    p1 = parsed.blocks[0]
    assert p1.locator.format_short() == f"{pdf_path}:page 1 para 1"
    assert "throughput" in p1.plain_text
    assert "menggunakan" in p1.plain_text

    tp_span = p1.span_at(p1.plain_text.index("throughput"))
    assert tp_span is not None and tp_span.italic is True and tp_span.bold is False
    bold_span = p1.span_at(p1.plain_text.index("metode"))
    assert bold_span is not None and bold_span.bold is True

    p2 = parsed.blocks[1]
    assert p2.locator.format_short() == f"{pdf_path}:page 1 para 2"
    assert "Kata-kata" in p2.plain_text

    p3 = parsed.blocks[2]
    assert p3.locator.format_short() == f"{pdf_path}:page 2 para 1"
    assert p3.plain_text == "Paragraf halaman kedua."


def test_pdf_parser_without_italic_metadata_emits_pdf_style_limited(
    tmp_path: Path,
) -> None:
    stream = (
        b"BT /F1 12 Tf 72 720 Td (Pengujian throughput dilakukan secara offline.) Tj ET"
    )
    pdf_bytes = _build_minimal_pdf(
        [stream],
        {"F1": "Helvetica", "F2": "Helvetica-Bold"},
    )
    pdf_path = tmp_path / "flat_fonts.pdf"
    pdf_path.write_bytes(pdf_bytes)

    parsed = parse_pdf(pdf_path)
    _assert_spans_aligned(parsed)
    assert "pdf_style_limited" in parsed.warnings
    assert len(parsed.blocks) == 1
    assert all(span.italic is False for span in parsed.blocks[0].spans)


def test_pdf_parser_mocked_pdfminer_layout_handles_italic_oblique_and_slant(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf_path = tmp_path / "mocked.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    line = _make_lt_line(
        [
            ("Nilai ", "ABCDEF+ArialMT", 6.0),
            ("throughput", "ABCDEF+TimesNewRomanPS-ItalicMT", 6.0),
            (" dan ", "ABCDEF+ArialMT", 6.0),
            ("latency", "ABCDEF+Helvetica-Oblique", 6.0),
            (" serta ", "ABCDEF+ArialMT", 6.0),
            ("jitter", "ABCDEF+Futura-Slant", 6.0),
            (".", "ABCDEF+ArialMT", 6.0),
        ]
    )
    box = LTTextBoxHorizontal()
    box.add(line)
    box.set_bbox(line.bbox)
    page = LTPage(pageid=1, bbox=(0.0, 0.0, 612.0, 792.0))
    page.add(box)

    monkeypatch.setattr("pdfminer.high_level.extract_pages", lambda _p: iter([page]))

    parsed = parse_pdf(pdf_path)
    _assert_spans_aligned(parsed)
    assert "pdf_style_limited" not in parsed.warnings
    assert len(parsed.blocks) == 1
    p = parsed.blocks[0]
    assert p.locator.format_short() == f"{pdf_path}:page 1 para 1"
    for term in ("throughput", "latency", "jitter"):
        span = p.span_at(p.plain_text.index(term))
        assert span is not None and span.italic is True


def test_registry_parse_file_and_parse_text_dispatch_and_rejection(
    tmp_path: Path,
) -> None:
    md_path = tmp_path / "doc.md"
    md_path.write_text("# Judul\n\nParagraf *throughput*.", encoding="utf-8")

    markdown_path = tmp_path / "doc.markdown"
    markdown_path.write_text("# Judul\n\nParagraf _latency_.", encoding="utf-8")

    txt_path = tmp_path / "doc.txt"
    txt_path.write_text("Paragraf teks biasa.", encoding="utf-8")

    typ_path = tmp_path / "doc.typ"
    typ_path.write_text("= Judul\n\nPengukuran _throughput_.", encoding="utf-8")

    docx_path = tmp_path / "doc.docx"
    d = docx.Document()
    d.add_paragraph("Paragraf DOCX.")
    d.save(str(docx_path))

    json_path = tmp_path / "doc.json"
    json_path.write_text(
        json.dumps([{"op": "insert_content", "html": "<p>Paragraf JSON.</p>"}]),
        encoding="utf-8",
    )

    pdf_path = tmp_path / "doc.pdf"
    pdf_path.write_bytes(
        _build_minimal_pdf(
            [b"BT /F1 12 Tf 72 720 Td (Paragraf PDF.) Tj ET"],
            {"F1": "TimesNewRomanPSMT"},
        )
    )

    assert parse_file(md_path).format_name == "markdown"
    assert parse_file(markdown_path).format_name == "markdown"
    assert parse_file(txt_path).format_name == "txt"
    assert parse_file(typ_path).format_name == "typst"
    assert parse_file(docx_path).format_name == "docx"
    assert parse_file(json_path).format_name == "genoffice"
    assert parse_file(pdf_path).format_name == "pdf"

    custom_ext = tmp_path / "notes.raw"
    custom_ext.write_text("Pengujian *throughput*.", encoding="utf-8")
    custom_doc = parse_file(custom_ext, explicit_format="markdown")
    assert custom_doc.format_name == "markdown"
    assert custom_doc.blocks[0].span_at(10).italic is True  # type: ignore[union-attr]

    with pytest.raises(UnsupportedFormatError):
        parse_file(tmp_path / "diagram.png")

    with pytest.raises(UnsupportedFormatError):
        parse_file(md_path, explicit_format="png")

    stdin_md = parse_text(
        "Uji *throughput*.", format_name="markdown", virtual_path="<stdin>"
    )
    assert stdin_md.file_path == "<stdin>"
    assert stdin_md.format_name == "markdown"

    stdin_typ = parse_text("Uji _throughput_.", format_name="typst")
    assert stdin_typ.format_name == "typst"

    stdin_json = parse_text(
        '[{"op": "insert_content", "html": "<p>Halo</p>"}]', format_name="json"
    )
    assert stdin_json.format_name == "genoffice"

    with pytest.raises(UnsupportedFormatError):
        parse_text("binary", format_name="docx")

    with pytest.raises(UnsupportedFormatError):
        parse_text("binary", format_name="unknown")

    with pytest.raises(UnsupportedFormatError):
        parse_file(tmp_path / "no_extension")

    with pytest.raises(FileNotFoundError):
        parse_file(tmp_path / "missing.md")

    with pytest.raises(IsADirectoryError):
        dir_md = tmp_path / "folder.md"
        dir_md.mkdir()
        parse_file(dir_md)


def test_docx_edge_cases_merged_cells_multiparagraph_toc_and_errors(
    tmp_path: Path,
) -> None:
    doc_in = docx.Document()

    # Multi-paragraph TOC complex field spanning two paragraphs.
    p_toc1 = doc_in.add_paragraph()
    r1 = OxmlElement("w:r")
    fc_begin = OxmlElement("w:fldChar")
    fc_begin.set(ns.qn("w:fldCharType"), "begin")
    r1.append(fc_begin)
    p_toc1._p.append(r1)
    r2 = OxmlElement("w:r")
    instr = OxmlElement("w:instrText")
    instr.text = ' TOC \\o "1-3" '
    r2.append(instr)
    p_toc1._p.append(r2)
    r3 = OxmlElement("w:r")
    fc_sep = OxmlElement("w:fldChar")
    fc_sep.set(ns.qn("w:fldCharType"), "separate")
    r3.append(fc_sep)
    p_toc1._p.append(r3)
    p_toc1.add_run("Bab 1 Pendahuluan 1")

    p_toc2 = doc_in.add_paragraph("Bab 2 Metode 4")
    r_end = OxmlElement("w:r")
    fc_end = OxmlElement("w:fldChar")
    fc_end.set(ns.qn("w:fldCharType"), "end")
    r_end.append(fc_end)
    p_toc2._p.append(r_end)

    doc_in.add_heading("Bab 1 Pendahuluan", level=1)
    table = doc_in.add_table(rows=2, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1))
    table.cell(0, 0).text = "Header Gabungan"
    table.cell(1, 0).text = "Sel Kiri"
    table.cell(1, 1).text = "Sel Kanan"

    doc_in.add_heading("Daftar Pustaka", level=1)
    doc_in.add_paragraph("Tanenbaum, A. S. (2021). Computer Networks.")

    docx_path = tmp_path / "edge.docx"
    doc_in.save(str(docx_path))

    parsed = apply_section_filters(parse_docx(docx_path), AuditConfig())
    _assert_spans_aligned(parsed)

    texts = [b.plain_text for b in parsed.blocks]
    assert "Bab 2 Metode 4" not in texts
    assert texts.count("Header Gabungan") == 1
    assert "Sel Kiri" in texts and "Sel Kanan" in texts

    bib = next(b for b in parsed.blocks if "Tanenbaum" in b.plain_text)
    assert bib.skip_audit is True and bib.skip_reason == "bibliography"

    bad_docx = tmp_path / "corrupt.docx"
    bad_docx.write_bytes(b"not a zip archive")
    with pytest.raises(ValueError):
        parse_docx(bad_docx)

    with pytest.raises(FileNotFoundError):
        parse_docx(tmp_path / "missing.docx")


def test_genoffice_edge_cases_nested_lists_inline_css_and_invalid_json(
    tmp_path: Path,
) -> None:
    payload = {
        "ops": [
            {
                "op": "insert_content",
                "html": (
                    "<ul><li>Induk<ul><li>Anak <i>throughput</i></li></ul></li></ul>"
                    '<p><span style="font-style: italic">latency</span> dan '
                    '<span style="font-weight: bold">bobot</span> pada '
                    "<i>{{VARIABEL}}</i> serta https://example.com/analisa.</p>"
                    "<figcaption>Gambar arsitektur jaringan</figcaption>"
                ),
            }
        ]
    }
    json_path = tmp_path / "nested.json"
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    parsed = parse_genoffice_json(json_path)
    _assert_spans_aligned(parsed)

    items = [b for b in parsed.blocks if b.kind == "list_item"]
    assert [it.plain_text for it in items] == ["Induk", "Anak throughput"]
    tp_span = items[1].span_at(items[1].plain_text.index("throughput"))
    assert tp_span is not None and tp_span.italic is True

    para = next(b for b in parsed.blocks if b.kind == "paragraph")
    lat_span = para.span_at(para.plain_text.index("latency"))
    assert lat_span is not None and lat_span.italic is True
    bold_span = para.span_at(para.plain_text.index("bobot"))
    assert bold_span is not None and bold_span.bold is True
    var_span = para.span_at(para.plain_text.index("{{VARIABEL}}"))
    assert var_span is not None and var_span.code is True
    url_span = para.span_at(para.plain_text.index("https://example.com/analisa"))
    assert url_span is not None and url_span.code is True and url_span.link is True

    captions = [b for b in parsed.blocks if b.kind == "caption"]
    assert len(captions) == 1 and captions[0].plain_text == "Gambar arsitektur jaringan"

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{invalid", encoding="utf-8")
    with pytest.raises(ValueError):
        parse_genoffice_json(bad_json)


def test_pdf_edge_cases_headings_false_italic_names_and_section_filter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf_path = tmp_path / "headings_and_fonts.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    h_line = _make_lt_line(
        [("Bab 1 Pendahuluan", "Digital-Bold", 8.0)],
        x0=72.0,
        y0=740.0,
        size=18.0,
    )
    b_line1 = _make_lt_line(
        [("Pengujian sistem menggunakan font standar.", "Digital-Regular", 6.0)],
        x0=72.0,
        y0=700.0,
        size=12.0,
    )
    b_line2 = _make_lt_line(
        [("Paragraf kedua berindentasi awal.", "Capital-Bold", 6.0)],
        x0=100.0,
        y0=684.0,
        size=12.0,
    )

    box = LTTextBoxHorizontal()
    box.add(h_line)
    box.add(b_line1)
    box.add(b_line2)
    box.set_bbox((72.0, 684.0, 320.0, 758.0))
    page = LTPage(pageid=1, bbox=(0.0, 0.0, 612.0, 792.0))
    page.add(box)

    monkeypatch.setattr("pdfminer.high_level.extract_pages", lambda _p: iter([page]))

    parsed = apply_section_filters(parse_pdf(pdf_path), AuditConfig())
    _assert_spans_aligned(parsed)

    # Font names "Digital-Regular" / "Capital-Bold" must NOT trigger false italic matches.
    assert "pdf_style_limited" in parsed.warnings
    assert len(parsed.blocks) == 3
    assert parsed.blocks[0].kind == "heading"
    assert parsed.blocks[0].heading_level == 1
    assert parsed.blocks[1].section_title == "Bab 1 Pendahuluan"
    assert parsed.blocks[1].kind == "paragraph"
    assert parsed.blocks[2].kind == "paragraph"
    assert all(span.italic is False for block in parsed.blocks for span in block.spans)

    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"not a pdf")
    monkeypatch.undo()
    with pytest.raises(ValueError):
        parse_pdf(bad_pdf)

    with pytest.raises(FileNotFoundError):
        parse_pdf(tmp_path / "missing.pdf")


def test_pdf_parser_preserves_italic_across_ltanno_space(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf_path = tmp_path / "ltanno.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    line = LTTextLineHorizontal(word_margin=0.1)
    cs = PDFColorSpace("DeviceRGB", 3)
    gs = PDFGraphicState()
    font_it = _DummyPDFFont("TimesNewRomanPS-ItalicMT")
    font_reg = _DummyPDFFont("TimesNewRomanPSMT")

    def add_word(text: str, font: PDFFont, x_start: float) -> float:
        x = x_start
        for ch in text:
            line.add(
                LTChar(
                    matrix=(1.0, 0.0, 0.0, 1.0, x, 700.0),
                    font=font,
                    fontsize=12.0,
                    scaling=1.0,
                    rise=0.0,
                    text=ch,
                    textwidth=0.5,
                    textdisp=0.0,
                    ncs=cs,
                    graphicstate=gs,
                )
            )
            x += 6.0
        return x

    x = add_word("machine", font_it, 72.0)
    x = add_word("learning", font_it, x + 6.0)
    add_word("adalah", font_reg, x + 6.0)
    LTContainer.add(line, LTAnno("\n"))
    line.set_bbox((72.0, 700.0, x + 42.0, 712.0))

    box = LTTextBoxHorizontal()
    box.add(line)
    box.set_bbox(line.bbox)
    page = LTPage(pageid=1, bbox=(0.0, 0.0, 612.0, 792.0))
    page.add(box)

    monkeypatch.setattr("pdfminer.high_level.extract_pages", lambda _p: iter([page]))

    parsed = parse_pdf(pdf_path)
    _assert_spans_aligned(parsed)
    p = parsed.blocks[0]
    assert p.plain_text == "machine learning adalah"
    ml_span = p.span_at(p.plain_text.index("machine"))
    assert (
        ml_span is not None
        and ml_span.text == "machine learning"
        and ml_span.italic is True
    )
    adalah_span = p.span_at(p.plain_text.index("adalah"))
    assert adalah_span is not None and adalah_span.italic is False


def test_docx_parser_large_unmerged_table_drops_zero_cells_and_dedups_merged(
    tmp_path: Path,
) -> None:
    doc_in = docx.Document()

    # 10x4 unmerged table (40 unique cells) to guard against lxml proxy id() reuse.
    large_table = doc_in.add_table(rows=10, cols=4)
    expected_cells: list[str] = []
    for r in range(10):
        for c in range(4):
            label = f"R{r + 1}C{c + 1}"
            large_table.cell(r, c).text = label
            expected_cells.append(label)

    # Separate table with horizontal and vertical merges must still deduplicate.
    merged_table = doc_in.add_table(rows=2, cols=3)
    merged_table.cell(0, 0).merge(merged_table.cell(0, 1))
    merged_table.cell(0, 0).text = "Gabung Horizontal"
    merged_table.cell(0, 2).merge(merged_table.cell(1, 2))
    merged_table.cell(0, 2).text = "Gabung Vertikal"
    merged_table.cell(1, 0).text = "Kiri Bawah"
    merged_table.cell(1, 1).text = "Tengah Bawah"

    docx_path = tmp_path / "large_table.docx"
    doc_in.save(str(docx_path))

    parsed = parse_docx(docx_path)
    _assert_spans_aligned(parsed)

    cell_texts = [b.plain_text for b in parsed.blocks if b.kind == "table_cell"]
    assert cell_texts[:40] == expected_cells
    assert cell_texts[40:] == [
        "Gabung Horizontal",
        "Gabung Vertikal",
        "Kiri Bawah",
        "Tengah Bawah",
    ]
    assert len(cell_texts) == 44


def test_pdf_parser_preserves_contiguous_italic_and_bold_across_line_wraps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf_path = tmp_path / "wrapped_italic.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    line1 = _make_lt_line(
        [
            ("Metode ", "TimesNewRomanPSMT", 6.0),
            ("machine", "TimesNewRomanPS-ItalicMT", 6.0),
        ],
        x0=72.0,
        y0=700.0,
        size=12.0,
    )
    line2 = _make_lt_line(
        [
            ("learning", "TimesNewRomanPS-ItalicMT", 6.0),
            (" untuk ", "TimesNewRomanPSMT", 6.0),
            ("analisis", "TimesNewRomanPS-BoldMT", 6.0),
        ],
        x0=72.0,
        y0=684.0,
        size=12.0,
    )
    line3 = _make_lt_line(
        [
            ("data", "TimesNewRomanPS-BoldMT", 6.0),
            (" modern.", "TimesNewRomanPSMT", 6.0),
        ],
        x0=72.0,
        y0=668.0,
        size=12.0,
    )

    box = LTTextBoxHorizontal()
    box.add(line1)
    box.add(line2)
    box.add(line3)
    box.set_bbox((72.0, 668.0, 260.0, 712.0))
    page = LTPage(pageid=1, bbox=(0.0, 0.0, 612.0, 792.0))
    page.add(box)

    monkeypatch.setattr("pdfminer.high_level.extract_pages", lambda _p: iter([page]))

    parsed = parse_pdf(pdf_path)
    _assert_spans_aligned(parsed)
    assert "pdf_style_limited" not in parsed.warnings
    assert len(parsed.blocks) == 1

    p = parsed.blocks[0]
    assert p.plain_text == "Metode machine learning untuk analisis data modern."

    ml_start = p.plain_text.index("machine learning")
    ml_spans = p.spans_in_range(ml_start, ml_start + len("machine learning"))
    assert len(ml_spans) == 1
    assert ml_spans[0].text == "machine learning"
    assert ml_spans[0].italic is True
    assert ml_spans[0].bold is False

    ad_start = p.plain_text.index("analisis data")
    ad_spans = p.spans_in_range(ad_start, ad_start + len("analisis data"))
    assert len(ad_spans) == 1
    assert ad_spans[0].text == "analisis data"
    assert ad_spans[0].bold is True
    assert ad_spans[0].italic is False
