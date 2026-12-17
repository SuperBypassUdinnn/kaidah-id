# Purpose: Unit tests for the style-aware document IR, Markdown/TXT parser, Typst parser, and section-aware audit filter.
# Data & Logic Flow: Constructs synthetic Markdown, Typst, and IR documents, exercises parse_markdown, parse_typst, and apply_section_filters, and verifies offsets, style flags, false-positive exclusions, and section skipping.
# Key Components: test_ir_locator_and_span_alignment, test_markdown_parser_*, test_typst_parser_*, test_apply_section_filters_*

from __future__ import annotations

from kaidah_id.audit.sections import (
    ENGLISH_STOPWORDS,
    INDONESIAN_STOPWORDS,
    apply_section_filters,
    is_english_dominant,
)
from kaidah_id.config import AuditConfig
from kaidah_id.parsers.ir import Block, Document, Locator, Span
from kaidah_id.parsers.markdown_parser import parse_markdown
from kaidah_id.parsers.typst_parser import parse_typst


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


def test_ir_locator_and_span_alignment() -> None:
    assert Locator("report.md", line=42).format_short() == "report.md:42"
    assert (
        Locator("report.docx", paragraph=14).format_short()
        == "report.docx:paragraph 14"
    )
    assert (
        Locator("report.pdf", page=3, paragraph=2).format_short()
        == "report.pdf:page 3 para 2"
    )
    assert Locator("report.pdf", page=5).format_short() == "report.pdf:page 5"
    assert Locator("plain.txt").format_short() == "plain.txt"

    block = Block(
        kind="paragraph",
        locator=Locator("doc.md", line=1),
        spans=(
            Span(text="Nilai "),
            Span(text="throughput", italic=True),
            Span(text=" stabil."),
        ),
    )
    assert block.plain_text == "Nilai throughput stabil."
    assert block.spans[0].start_offset == 0
    assert block.spans[0].end_offset == 6
    assert block.spans[1].start_offset == 6
    assert block.spans[1].end_offset == 16
    assert block.spans[2].start_offset == 16
    assert block.spans[2].end_offset == 24

    hit = block.span_at(8)
    assert hit is not None
    assert hit.text == "throughput"
    assert hit.italic is True
    assert block.span_at(-1) is None
    assert block.span_at(24) is None

    overlapping = block.spans_in_range(4, 10)
    assert [s.text for s in overlapping] == ["Nilai ", "throughput"]


def test_markdown_parser_skips_non_prose_and_preserves_lines_and_styles() -> None:
    md = (
        "---\n"
        "title: Laporan Analisa\n"
        "author: Penulis\n"
        "---\n"
        "\n"
        "<!-- komentar analisa\n"
        "multi baris -->\n"
        "# Bab 1 Pendahuluan\n"
        "\n"
        "Pengujian `analisa` dan $a + b$ terhadap *throughput* pada _router_ "
        "dijelaskan di [dokumentasi resmi](https://example.com/analisa).\n"
        "\n"
        "```python\n"
        "analisa = 'bukan prosa'\n"
        "```\n"
        "\n"
        "~~~bash\n"
        "echo analisa\n"
        "~~~\n"
        "\n"
        "$$\n"
        "x + y = z\n"
        "$$\n"
        "\n"
        "Variabel snake_case_var memiliki **bobot** dan ***tebal miring*** "
        "serta <em>latency</em> dan <i>packet</i>.\n"
    )

    doc = parse_markdown(md, "laporan.md")
    _assert_spans_aligned(doc)
    assert doc.file_path == "laporan.md"
    assert doc.format_name == "markdown"

    # Frontmatter and HTML comments are excluded; line numbers remain 1-based.
    headings = [b for b in doc.blocks if b.kind == "heading"]
    assert len(headings) == 1
    assert headings[0].plain_text == "Bab 1 Pendahuluan"
    assert headings[0].heading_level == 1
    assert headings[0].locator.line == 8

    # First prose paragraph on line 10.
    paragraphs = [b for b in doc.blocks if b.kind == "paragraph"]
    assert len(paragraphs) == 2
    p1 = paragraphs[0]
    assert p1.locator.line == 10
    assert p1.section_title == "Bab 1 Pendahuluan"

    # Link URL target must not appear anywhere in the block.
    assert "https://example.com/analisa" not in p1.plain_text

    # Inline code and inline math are marked code=True / math=True.
    analisa_idx = p1.plain_text.index("analisa")
    analisa_span = p1.span_at(analisa_idx)
    assert analisa_span is not None
    assert analisa_span.code is True

    math_idx = p1.plain_text.index("a + b")
    math_span = p1.span_at(math_idx)
    assert math_span is not None
    assert math_span.math is True

    # Italic markers *throughput* and _router_ set Span.italic=True.
    tp_span = p1.span_at(p1.plain_text.index("throughput"))
    assert tp_span is not None
    assert tp_span.italic is True
    assert tp_span.bold is False

    router_span = p1.span_at(p1.plain_text.index("router"))
    assert router_span is not None
    assert router_span.italic is True

    # Link text is preserved with link=True and audited.
    link_span = p1.span_at(p1.plain_text.index("dokumentasi resmi"))
    assert link_span is not None
    assert link_span.link is True
    assert link_span.code is False

    # Fenced code blocks (``` and ~~~) and display math block are skipped code_blocks.
    code_blocks = [b for b in doc.blocks if b.kind == "code_block"]
    assert len(code_blocks) == 3
    assert all(
        b.skip_audit is True and b.skip_reason == "code_block" for b in code_blocks
    )
    assert code_blocks[0].locator.line == 12
    assert code_blocks[1].locator.line == 16
    assert code_blocks[2].locator.line == 20
    assert code_blocks[2].spans[0].math is True

    # Second paragraph: intra-word underscores stay non-italic, bold/HTML italic work.
    p2 = paragraphs[1]
    assert p2.locator.line == 24
    snake_span = p2.span_at(p2.plain_text.index("snake_case_var"))
    assert snake_span is not None
    assert snake_span.italic is False

    bold_span = p2.span_at(p2.plain_text.index("bobot"))
    assert bold_span is not None
    assert bold_span.bold is True
    assert bold_span.italic is False

    both_span = p2.span_at(p2.plain_text.index("tebal miring"))
    assert both_span is not None
    assert both_span.bold is True
    assert both_span.italic is True

    em_span = p2.span_at(p2.plain_text.index("latency"))
    assert em_span is not None
    assert em_span.italic is True

    i_span = p2.span_at(p2.plain_text.index("packet"))
    assert i_span is not None
    assert i_span.italic is True


def test_markdown_parser_handles_nested_bold_and_italic_delimiter_runs() -> None:
    md = (
        "**Auto *Scaling*** Fitur cloud yang secara otomatis ... *traffic* menurun.\n"
        "\n"
        "***Auto Scaling***: ... *traffic* menurun.\n"
    )

    doc = parse_markdown(md, "laporan.md")
    _assert_spans_aligned(doc)
    paragraphs = [block for block in doc.blocks if block.kind == "paragraph"]
    assert len(paragraphs) == 2

    nested = paragraphs[0]
    assert nested.plain_text == (
        "Auto Scaling Fitur cloud yang secara otomatis ... traffic menurun."
    )
    scaling = nested.span_at(nested.plain_text.index("Scaling"))
    assert scaling is not None
    assert scaling.bold is True
    assert scaling.italic is True

    fitur = nested.span_at(nested.plain_text.index("Fitur"))
    assert fitur is not None
    assert fitur.bold is False
    assert fitur.italic is False

    traffic = nested.span_at(nested.plain_text.index("traffic"))
    assert traffic is not None
    assert traffic.italic is True

    standalone = paragraphs[1]
    assert standalone.plain_text == "Auto Scaling: ... traffic menurun."
    both = standalone.span_at(standalone.plain_text.index("Auto Scaling"))
    assert both is not None
    assert both.bold is True
    assert both.italic is True

    standalone_traffic = standalone.span_at(standalone.plain_text.index("traffic"))
    assert standalone_traffic is not None
    assert standalone_traffic.italic is True


def test_markdown_parser_lists_tables_quotes_urls_and_currency() -> None:
    md = (
        "# Pengujian\n"
        "\n"
        "> Kutipan langsung tentang analisa jaringan.\n"
        "\n"
        "- Butir *pertama* pada daftar\n"
        "- Butir kedua dengan <https://example.com/analisa>\n"
        "\n"
        "| Metrik | Nilai |\n"
        "| --- | --- |\n"
        "| *throughput* | 100 Mbps |\n"
        "\n"
        "Biaya $50 dan $100 bukan matematika; lihat https://example.com/analisa.\n"
        "\n"
        "[ref]: https://example.com/analisa-ref\n"
    )

    doc = parse_markdown(md, "uji.md")
    _assert_spans_aligned(doc)

    quotes = [b for b in doc.blocks if b.kind == "quote_block"]
    assert len(quotes) == 1
    assert quotes[0].locator.line == 3
    assert "Kutipan langsung" in quotes[0].plain_text

    items = [b for b in doc.blocks if b.kind == "list_item"]
    assert len(items) == 2
    assert items[0].locator.line == 5
    first_em = items[0].span_at(items[0].plain_text.index("pertama"))
    assert first_em is not None and first_em.italic is True
    url_span = items[1].span_at(
        items[1].plain_text.index("https://example.com/analisa")
    )
    assert url_span is not None and url_span.code is True and url_span.link is True

    cells = [b for b in doc.blocks if b.kind == "table_cell"]
    assert [c.plain_text for c in cells] == [
        "Metrik",
        "Nilai",
        "throughput",
        "100 Mbps",
    ]
    assert cells[2].spans[0].italic is True

    paras = [b for b in doc.blocks if b.kind == "paragraph"]
    assert len(paras) == 1
    assert "$50 dan $100" in paras[0].plain_text
    dollar_span = paras[0].span_at(paras[0].plain_text.index("$50"))
    assert dollar_span is not None and dollar_span.math is False
    bare_url = paras[0].span_at(
        paras[0].plain_text.index("https://example.com/analisa")
    )
    assert bare_url is not None and bare_url.code is True and bare_url.link is True

    # Reference link definition line is skipped.
    assert all("analisa-ref" not in b.plain_text for b in doc.blocks)


def test_typst_parser_skips_directives_comments_code_math_citations_and_styles() -> (
    None
):
    typ = (
        '#import "@preview/cetz:0.2.0": canvas\n'
        "#set page(\n"
        '  paper: "a4",\n'
        "  margin: 2.5cm,\n"
        ")\n"
        '#show heading: set text(weight: "bold")\n'
        "#let analisa_fn(x) = {\n"
        "  // komentar dalam fungsi\n"
        "  x + 1\n"
        "}\n"
        "\n"
        "// komentar baris analisa\n"
        "/* komentar blok /* bersarang */ analisa */\n"
        "= Bab 1 Pendahuluan <sec-intro>\n"
        "\n"
        "Penelitian @smith2024 mengukur _throughput_ dan #emph[latency] "
        "dengan *bobot* serta #strong[prioritas] pada `analisa` dan $a + b$ "
        'melalui #link("https://example.com/analisa")[sumber resmi].\n'
        "\n"
        "```python\n"
        "analisa = 42\n"
        "```\n"
        "\n"
        "$\n"
        "  x + y = z\n"
        "$\n"
        "\n"
        "Variabel snake_case_id tetap biasa // komentar ekor analisa\n"
    )

    doc = parse_typst(typ, "laporan.typ")
    _assert_spans_aligned(doc)
    assert doc.file_path == "laporan.typ"
    assert doc.format_name == "typst"

    # Directives and comments produce no blocks; line numbers stay exact.
    all_prose_text = "\n".join(
        "".join(s.text for s in b.spans if not s.code and not s.math)
        for b in doc.blocks
        if not b.skip_audit
    )
    assert "cetz" not in all_prose_text
    assert "analisa_fn" not in all_prose_text
    assert "komentar baris" not in all_prose_text
    assert "komentar blok" not in all_prose_text
    assert "komentar ekor" not in all_prose_text
    assert "https://example.com/analisa" not in all_prose_text
    assert "analisa" not in all_prose_text
    assert "@smith2024" not in all_prose_text

    headings = [b for b in doc.blocks if b.kind == "heading"]
    assert len(headings) == 1
    assert headings[0].plain_text == "Bab 1 Pendahuluan"
    assert headings[0].heading_level == 1
    assert headings[0].locator.line == 14

    paras = [b for b in doc.blocks if b.kind == "paragraph"]
    assert len(paras) == 2
    p1 = paras[0]
    assert p1.locator.line == 16
    assert p1.section_title == "Bab 1 Pendahuluan"

    # _throughput_ and #emph[latency] are italic; *bobot* and #strong[prioritas] are bold.
    tp_span = p1.span_at(p1.plain_text.index("throughput"))
    assert tp_span is not None and tp_span.italic is True and tp_span.bold is False

    lat_span = p1.span_at(p1.plain_text.index("latency"))
    assert lat_span is not None and lat_span.italic is True and lat_span.bold is False

    bold_span = p1.span_at(p1.plain_text.index("bobot"))
    assert (
        bold_span is not None and bold_span.bold is True and bold_span.italic is False
    )

    strong_span = p1.span_at(p1.plain_text.index("prioritas"))
    assert strong_span is not None and strong_span.bold is True

    # Inline raw code, math, and @citation are flagged so prose rules skip them.
    cite_span = p1.span_at(p1.plain_text.index("@smith2024"))
    assert cite_span is not None and cite_span.code is True

    code_span = p1.span_at(p1.plain_text.index("analisa"))
    assert code_span is not None and code_span.code is True

    math_span = p1.span_at(p1.plain_text.index("a + b"))
    assert math_span is not None and math_span.math is True

    link_span = p1.span_at(p1.plain_text.index("sumber resmi"))
    assert link_span is not None and link_span.link is True and link_span.code is False

    # Raw block and display math block are skipped code_blocks.
    code_blocks = [b for b in doc.blocks if b.kind == "code_block"]
    assert len(code_blocks) == 2
    assert all(
        b.skip_audit is True and b.skip_reason == "code_block" for b in code_blocks
    )
    assert code_blocks[0].locator.line == 18
    assert code_blocks[1].locator.line == 22
    assert code_blocks[1].spans[0].math is True

    # Second paragraph preserves snake_case without italic and strips trailing // comment.
    p2 = paras[1]
    assert p2.locator.line == 26
    assert p2.plain_text == "Variabel snake_case_id tetap biasa"
    snake_span = p2.span_at(p2.plain_text.index("snake_case_id"))
    assert snake_span is not None and snake_span.italic is False


def test_typst_parser_preserves_citation_punctuation_and_figure_caption() -> None:
    typ = (
        "== Metodologi\n"
        "\n"
        "Menurut @smith2024, hasil meningkat pada @fig-topologi.\n"
        "\n"
        "#figure(\n"
        '  image("analisa.png"),\n'
        "  caption: [Arsitektur _routing_ jaringan],\n"
        ")\n"
        "\n"
        "#pagebreak()\n"
        '#bibliography("refs.bib")\n'
    )
    doc = parse_typst(typ, "metode.typ")
    _assert_spans_aligned(doc)

    paras = [b for b in doc.blocks if b.kind == "paragraph"]
    assert len(paras) == 1
    p = paras[0]
    cite1 = p.span_at(p.plain_text.index("@smith2024"))
    assert cite1 is not None and cite1.code is True and cite1.text == "@smith2024"
    comma_span = p.span_at(p.plain_text.index(","))
    assert comma_span is not None and comma_span.code is False
    cite2 = p.span_at(p.plain_text.index("@fig-topologi"))
    assert cite2 is not None and cite2.code is True and cite2.text == "@fig-topologi"
    dot_span = p.span_at(len(p.plain_text) - 1)
    assert dot_span is not None and dot_span.text == "." and dot_span.code is False

    captions = [b for b in doc.blocks if b.kind == "caption"]
    assert len(captions) == 1
    assert captions[0].plain_text == "Arsitektur routing jaringan"
    routing_span = captions[0].span_at(captions[0].plain_text.index("routing"))
    assert routing_span is not None and routing_span.italic is True
    assert all("analisa.png" not in b.plain_text for b in doc.blocks)
    assert all("refs.bib" not in b.plain_text for b in doc.blocks)


def test_apply_section_filters_skips_english_bibliography_and_ignored_sections() -> (
    None
):
    md = (
        "# Abstract\n"
        "\n"
        "This paper evaluates network routing performance in an academic testbed.\n"
        "\n"
        "## Keywords\n"
        "\n"
        "routing, throughput, latency\n"
        "\n"
        "# Abstrak\n"
        "\n"
        "Penelitian ini mengevaluasi kinerja jaringan komputer secara sistematis.\n"
        "\n"
        "# Bab 1 Pendahuluan\n"
        "\n"
        "Pengukuran dilakukan pada jaringan lokal untuk memperoleh data yang akurat.\n"
        "\n"
        "In this section we describe the evaluation setup that was used for the "
        "experiments and we show all of the results from our testbed.\n"
        "\n"
        "# Lampiran Kode\n"
        "\n"
        "Lampiran ini berisi potongan skrip analisa mentah.\n"
        "\n"
        "## Sub Lampiran\n"
        "\n"
        "Rincian konfigurasi mentah.\n"
        "\n"
        "# Daftar Pustaka\n"
        "\n"
        "Tanenbaum, A. S. (2021). Computer Networks. Pearson.\n"
    )

    raw_doc = parse_markdown(md, "skripsi.md")
    config = AuditConfig(ignore_sections=frozenset({"Lampiran Kode"}))
    filtered = apply_section_filters(raw_doc, config)
    _assert_spans_aligned(filtered)

    # Original document is not mutated.
    assert all(b.skip_audit is False for b in raw_doc.blocks if b.kind != "code_block")

    by_text = {b.plain_text: b for b in filtered.blocks}

    # Abstract & Keywords skipped as english_section.
    assert by_text["Abstract"].skip_audit is True
    assert by_text["Abstract"].skip_reason == "english_section"
    assert (
        by_text[
            "This paper evaluates network routing performance in an academic testbed."
        ].skip_audit
        is True
    )
    assert (
        by_text[
            "This paper evaluates network routing performance in an academic testbed."
        ].skip_reason
        == "english_section"
    )
    assert by_text["Keywords"].skip_audit is True
    assert by_text["routing, throughput, latency"].skip_audit is True

    # Indonesian Abstrak & Bab 1 body paragraph stay audited.
    assert by_text["Abstrak"].skip_audit is False
    assert (
        by_text[
            "Penelitian ini mengevaluasi kinerja jaringan komputer secara sistematis."
        ].skip_audit
        is False
    )
    assert by_text["Bab 1 Pendahuluan"].skip_audit is False
    assert (
        by_text[
            "Pengukuran dilakukan pada jaringan lokal untuk memperoleh data yang akurat."
        ].skip_audit
        is False
    )

    # English-dominant paragraph inside Indonesian section is skipped.
    en_para = by_text[
        "In this section we describe the evaluation setup that was used for the "
        "experiments and we show all of the results from our testbed."
    ]
    assert en_para.skip_audit is True
    assert en_para.skip_reason == "english_section"

    # config.ignore_sections skips section and its subsections.
    assert by_text["Lampiran Kode"].skip_audit is True
    assert by_text["Lampiran Kode"].skip_reason == "ignored_section"
    assert (
        by_text["Lampiran ini berisi potongan skrip analisa mentah."].skip_audit is True
    )
    assert (
        by_text["Lampiran ini berisi potongan skrip analisa mentah."].skip_reason
        == "ignored_section"
    )
    assert by_text["Sub Lampiran"].skip_audit is True
    assert by_text["Rincian konfigurasi mentah."].skip_audit is True

    # Daftar Pustaka skipped as bibliography.
    assert by_text["Daftar Pustaka"].skip_audit is True
    assert by_text["Daftar Pustaka"].skip_reason == "bibliography"
    assert (
        by_text["Tanenbaum, A. S. (2021). Computer Networks. Pearson."].skip_audit
        is True
    )
    assert (
        by_text["Tanenbaum, A. S. (2021). Computer Networks. Pearson."].skip_reason
        == "bibliography"
    )


def test_apply_section_filters_bibliography_variants_and_resumes_after_section() -> (
    None
):
    md = (
        "# References\n"
        "\n"
        "Doe, J. (2023). Routing Systems.\n"
        "\n"
        "# Bab 2 Penutup\n"
        "\n"
        "Kesimpulan penelitian ditulis dalam bahasa Indonesia baku.\n"
        "\n"
        "## 3. Daftar Rujukan\n"
        "\n"
        "Badan Bahasa (2022). Ejaan yang Disempurnakan.\n"
        "\n"
        "## 4. Lampiran Evaluasi\n"
        "\n"
        "Ringkasan evaluasi kembali diaudit setelah subbab rujukan selesai.\n"
    )
    filtered = apply_section_filters(parse_markdown(md, "paper.md"), AuditConfig())
    by_text = {b.plain_text: b for b in filtered.blocks}

    assert by_text["Doe, J. (2023). Routing Systems."].skip_audit is True
    assert by_text["Doe, J. (2023). Routing Systems."].skip_reason == "bibliography"

    # Equal-level heading resumes auditing.
    assert (
        by_text["Kesimpulan penelitian ditulis dalam bahasa Indonesia baku."].skip_audit
        is False
    )

    # Numbered Daftar Rujukan skipped; next sibling heading resumes auditing.
    assert by_text["Badan Bahasa (2022). Ejaan yang Disempurnakan."].skip_audit is True
    assert (
        by_text["Badan Bahasa (2022). Ejaan yang Disempurnakan."].skip_reason
        == "bibliography"
    )
    assert (
        by_text[
            "Ringkasan evaluasi kembali diaudit setelah subbab rujukan selesai."
        ].skip_audit
        is False
    )


def test_apply_section_filters_tags_quote_blocks_and_double_quoted_spans() -> None:
    md = (
        "# Bab 1\n"
        "\n"
        "> Kutipan blok berisi kata analisa yang dipertahankan.\n"
        "\n"
        'Responden berkata "hasil analisa *throughput* sangat baik" pada survei.\n'
        "\n"
        'Teks biasa dengan `"kode"` dan kutipan \u201ckata analisa\u201d serta tanda " tunggal.\n'
    )
    filtered = apply_section_filters(parse_markdown(md, "kutipan.md"), AuditConfig())
    _assert_spans_aligned(filtered)

    quote_block = next(b for b in filtered.blocks if b.kind == "quote_block")
    assert quote_block.skip_audit is False
    assert all(s.quote is True for s in quote_block.spans)

    paras = [b for b in filtered.blocks if b.kind == "paragraph"]
    p1 = paras[0]
    assert p1.skip_audit is False
    before_span = p1.span_at(p1.plain_text.index("Responden"))
    assert before_span is not None and before_span.quote is False

    quoted_analisa = p1.span_at(p1.plain_text.index("analisa"))
    assert quoted_analisa is not None and quoted_analisa.quote is True

    quoted_italic = p1.span_at(p1.plain_text.index("throughput"))
    assert (
        quoted_italic is not None
        and quoted_italic.quote is True
        and quoted_italic.italic is True
    )

    after_span = p1.span_at(p1.plain_text.index("survei"))
    assert after_span is not None and after_span.quote is False

    # Quotes inside inline code are ignored; curly quotes are tagged; unmatched quote is not tagged.
    p2 = paras[1]
    code_span = p2.span_at(p2.plain_text.index('"kode"'))
    assert code_span is not None and code_span.code is True and code_span.quote is False
    curly_span = p2.span_at(p2.plain_text.index("kata analisa"))
    assert curly_span is not None and curly_span.quote is True
    trailing_span = p2.span_at(p2.plain_text.index("tunggal"))
    assert trailing_span is not None and trailing_span.quote is False


def test_english_dominant_heuristic_thresholds_and_disjoint_stopwords() -> None:
    assert ENGLISH_STOPWORDS.isdisjoint(INDONESIAN_STOPWORDS)

    # Fewer than 12 tokens -> never flagged.
    assert is_english_dominant("This is a short English sentence.") is False

    # Indonesian sentence with English IT terms -> not flagged.
    assert (
        is_english_dominant(
            "Pengujian throughput, latency, dan bandwidth pada router dilakukan "
            "dengan metode simulasi jaringan untuk melihat kinerja framework."
        )
        is False
    )

    # Clear English paragraph (>= 12 tokens, >= 0.35 EN stopwords, < 0.05 ID stopwords).
    assert (
        is_english_dominant(
            "This study evaluates the performance of routing protocols in a "
            "simulated network environment under varying traffic loads and "
            "measures the resulting throughput."
        )
        is True
    )


def test_markdown_edge_cases_escapes_multi_backticks_crlf_and_nested_styles() -> None:
    md = (
        "---\r\n"
        "title: Uji CRLF\r\n"
        "...\r\n"
        "\r\n"
        "# Bab 1\r\n"
        "\r\n"
        r"Gunakan \*bukan miring\* dan \_biasa\_ serta ``kode `analisa` ini`` "
        'dan [**_router_** utama](https://example.com/analisa "judul analisa").\r\n'
    )
    doc = parse_markdown(md, "crlf.md")
    _assert_spans_aligned(doc)

    assert len(doc.blocks) == 2
    assert doc.blocks[0].locator.line == 5
    p = doc.blocks[1]
    assert p.locator.line == 7
    assert "\r" not in p.plain_text
    assert "https://example.com/analisa" not in p.plain_text
    assert "judul analisa" not in p.plain_text

    escaped_span = p.span_at(p.plain_text.index("*bukan miring*"))
    assert escaped_span is not None and escaped_span.italic is False

    code_span = p.span_at(p.plain_text.index("kode `analisa` ini"))
    assert code_span is not None and code_span.code is True

    nested_span = p.span_at(p.plain_text.index("router"))
    assert (
        nested_span is not None
        and nested_span.italic is True
        and nested_span.bold is True
        and nested_span.link is True
    )


def test_typst_edge_cases_multiline_comments_raw_comments_and_inline_quote() -> None:
    typ = (
        "/*\n"
        " * baris komentar 1\n"
        " * baris komentar 2\n"
        " */\n"
        "= Abstract\n"
        "\n"
        "This paper discusses network automation.\n"
        "\n"
        "= Bab 1\n"
        "\n"
        "#quote[Kutipan singkat] dijelaskan oleh #emph[*penulis*].\n"
        "\n"
        "#quote(block: true)[Kutipan blok panjang berisi analisa.]\n"
        "\n"
        "```c\n"
        "// komentar di dalam blok raw\n"
        "/* blok komentar raw */\n"
        "int analisa = 1;\n"
        "```\n"
        "\n"
        "= Bibliography\n"
        "\n"
        "RFC 2328 OSPF Version 2.\n"
    )
    raw = parse_typst(typ, "edge.typ")
    filtered = apply_section_filters(raw, AuditConfig())
    _assert_spans_aligned(filtered)

    headings = [b for b in filtered.blocks if b.kind == "heading"]
    assert [h.locator.line for h in headings] == [5, 9, 21]

    # Inline #quote followed by prose keeps trailing text and marks both styles.
    p = next(b for b in filtered.blocks if b.kind == "paragraph" and not b.skip_audit)
    assert p.locator.line == 11
    q_span = p.span_at(p.plain_text.index("Kutipan singkat"))
    assert q_span is not None and q_span.quote is True
    both_span = p.span_at(p.plain_text.index("penulis"))
    assert both_span is not None and both_span.italic is True and both_span.bold is True

    # Standalone #quote block becomes quote_block with quote=True.
    qb = next(b for b in filtered.blocks if b.kind == "quote_block")
    assert qb.locator.line == 13
    assert qb.skip_audit is False
    assert all(s.quote is True for s in qb.spans)

    # Raw block preserves // and /* */ comments inside its code span and is skipped.
    cb = next(b for b in filtered.blocks if b.kind == "code_block")
    assert cb.locator.line == 15
    assert cb.skip_audit is True
    assert cb.skip_reason == "code_block"
    assert "// komentar di dalam blok raw" in cb.plain_text

    # Abstract and Bibliography sections are skipped.
    by_text = {b.plain_text: b for b in filtered.blocks}
    assert by_text["This paper discusses network automation."].skip_audit is True
    assert (
        by_text["This paper discusses network automation."].skip_reason
        == "english_section"
    )
    assert by_text["RFC 2328 OSPF Version 2."].skip_audit is True
    assert by_text["RFC 2328 OSPF Version 2."].skip_reason == "bibliography"


def test_apply_section_filters_code_only_block_and_numbered_ignored_section() -> None:
    md = (
        "# 5. Lampiran Kode\n"
        "\n"
        "Bagian ini diabaikan berdasarkan konfigurasi.\n"
        "\n"
        "# Bab 6 Penutup\n"
        "\n"
        "`analisa()`\n"
        "\n"
        "Paragraf penutup tetap diaudit.\n"
    )
    cfg = AuditConfig(ignore_sections=frozenset({"  Lampiran   Kode "}))
    filtered = apply_section_filters(parse_markdown(md, "cfg.md"), cfg)
    _assert_spans_aligned(filtered)

    by_text = {b.plain_text: b for b in filtered.blocks}
    assert by_text["5. Lampiran Kode"].skip_audit is True
    assert by_text["5. Lampiran Kode"].skip_reason == "ignored_section"
    assert by_text["Bagian ini diabaikan berdasarkan konfigurasi."].skip_audit is True
    assert by_text["analisa()"].skip_audit is True
    assert by_text["analisa()"].skip_reason == "code_block"
    assert by_text["Paragraf penutup tetap diaudit."].skip_audit is False


def test_typst_multiline_content_blocks_with_wrapped_quotes_do_not_swallow_prose() -> (
    None
):
    typ = (
        "#show heading: it => [\n"
        '  "Judul\n'
        '  bagian" #it]\n'
        "\n"
        "Paragraf pertama setelah show tetap diaudit.\n"
        "\n"
        "#quote[\n"
        '  Peneliti menegaskan "hasil pengukuran\n'
        '  jaringan stabil"]\n'
        "\n"
        "Paragraf kedua setelah quote tetap diaudit.\n"
        "\n"
        "#figure(\n"
        '  image("analisa.png"),\n'
        "  caption: [\n"
        '    Grafik "pengujian\n'
        '    kinerja"],\n'
        ")\n"
        "\n"
        "Paragraf ketiga setelah figure tetap diaudit.\n"
    )
    doc = parse_typst(typ, "wrapped_quotes.typ")
    _assert_spans_aligned(doc)

    paras = [b for b in doc.blocks if b.kind == "paragraph"]
    assert [p.plain_text for p in paras] == [
        "Paragraf pertama setelah show tetap diaudit.",
        "Paragraf kedua setelah quote tetap diaudit.",
        "Paragraf ketiga setelah figure tetap diaudit.",
    ]
    assert [p.locator.line for p in paras] == [5, 11, 20]

    quotes = [b for b in doc.blocks if b.kind == "quote_block"]
    assert len(quotes) == 1
    assert "hasil pengukuran" in quotes[0].plain_text

    captions = [b for b in doc.blocks if b.kind == "caption"]
    assert len(captions) == 1
    assert 'Grafik "pengujian kinerja"' == captions[0].plain_text


def test_markdown_inline_double_dollar_start_does_not_swallow_following_prose() -> None:
    md = (
        "# Bab 1\n"
        "\n"
        "$$a + b$$ adalah hasil pengujian.\n"
        "\n"
        "Paragraf di antara rumus tetap diaudit.\n"
        "\n"
        "$$\n"
        "c + d = e\n"
        "$$\n"
    )
    doc = apply_section_filters(parse_markdown(md, "math_inline.md"), AuditConfig())
    _assert_spans_aligned(doc)

    paras = [b for b in doc.blocks if b.kind == "paragraph"]
    assert len(paras) == 2

    p1 = paras[0]
    assert p1.locator.line == 3
    assert p1.skip_audit is False
    assert p1.plain_text == "a + b adalah hasil pengujian."
    math_span = p1.span_at(p1.plain_text.index("a + b"))
    assert math_span is not None and math_span.math is True
    prose_span = p1.span_at(p1.plain_text.index("adalah"))
    assert (
        prose_span is not None and prose_span.math is False and prose_span.code is False
    )

    p2 = paras[1]
    assert p2.locator.line == 5
    assert p2.skip_audit is False
    assert p2.plain_text == "Paragraf di antara rumus tetap diaudit."

    code_blocks = [b for b in doc.blocks if b.kind == "code_block"]
    assert len(code_blocks) == 1
    assert code_blocks[0].locator.line == 7
    assert code_blocks[0].skip_audit is True
    assert code_blocks[0].spans[0].math is True
    assert code_blocks[0].plain_text == "c + d = e"


def test_apply_section_filters_strips_dotless_numeric_subheading_prefixes() -> None:
    md = (
        "## 4.1 Daftar Pustaka\n"
        "\n"
        "Tanenbaum, A. S. (2021). Computer Networks.\n"
        "\n"
        "## 4.2 Evaluasi\n"
        "\n"
        "Paragraf evaluasi kembali diaudit.\n"
        "\n"
        "## 4.1 Lampiran Kode\n"
        "\n"
        "Skrip mentah analisa tidak diaudit.\n"
    )
    cfg = AuditConfig(ignore_sections=frozenset({"Lampiran Kode"}))
    filtered = apply_section_filters(parse_markdown(md, "subheadings.md"), cfg)
    by_text = {b.plain_text: b for b in filtered.blocks}

    assert by_text["4.1 Daftar Pustaka"].skip_audit is True
    assert by_text["4.1 Daftar Pustaka"].skip_reason == "bibliography"
    assert by_text["Tanenbaum, A. S. (2021). Computer Networks."].skip_audit is True
    assert (
        by_text["Tanenbaum, A. S. (2021). Computer Networks."].skip_reason
        == "bibliography"
    )
    assert by_text["4.2 Evaluasi"].skip_audit is False
    assert by_text["Paragraf evaluasi kembali diaudit."].skip_audit is False
    assert by_text["4.1 Lampiran Kode"].skip_audit is True
    assert by_text["4.1 Lampiran Kode"].skip_reason == "ignored_section"
    assert by_text["Skrip mentah analisa tidak diaudit."].skip_audit is True
    assert (
        by_text["Skrip mentah analisa tidak diaudit."].skip_reason == "ignored_section"
    )
