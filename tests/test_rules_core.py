# Purpose: Unit tests for Finding, RuleContext, and core deterministic audit rules (nonstandard words, punctuation, prepositions).
# Data & Logic Flow: Constructs synthetic IR Blocks, Markdown documents, and isolated SQLite repositories, executes NonstandardWordRule, PunctuationRule, and PrepositionRule, and asserts findings, severity levels, text/dict formatting, EYD V fallback URLs, and false-positive exclusions.
# Key Components: test_finding_formatting_and_eyd_fallback, test_nonstandard_word_rule_*, test_punctuation_rule_*, test_preposition_rule_*, test_core_rules_no_duplicate_on_joined_prepositions

from __future__ import annotations

import json
from pathlib import Path

from kaidah_id.audit import (
    Finding,
    NonstandardWordRule,
    PrepositionRule,
    PunctuationRule,
    Rule,
    RuleContext,
    apply_section_filters,
    build_rule_context,
)
from kaidah_id.config import AuditConfig
from kaidah_id.db.repository import KaidahRepository
from kaidah_id.parsers.ir import Block, Locator, Span
from kaidah_id.parsers.markdown_parser import parse_markdown


def _para(
    text: str,
    *,
    file_path: str = "report.md",
    line: int | None = 14,
    page: int | None = None,
    paragraph: int | None = None,
    skip_audit: bool = False,
    kind: str = "paragraph",
) -> Block:
    return Block(
        kind=kind,  # type: ignore[arg-type]
        locator=Locator(
            file_path=file_path,
            line=line,
            page=page,
            paragraph=paragraph,
        ),
        spans=(Span(text=text),),
        skip_audit=skip_audit,
    )


def test_finding_formatting_and_eyd_fallback(tmp_path: Path) -> None:
    finding = Finding(
        locator=Locator("report.md", line=14),
        category="nonstandard",
        rule_id="K-BAKU-01",
        eyd_rule_id="EYD-UNSUR-SERAPAN",
        eyd_url="https://ejaan.kemendikdasmen.go.id/eyd/unsur-serapan/",
        severity="error",
        problem='"analisa" tidak baku',
        suggestion='gunakan "analisis"',
        excerpt="Hasil analisa menunjukkan peningkatan.",
    )
    assert finding.to_text_line() == (
        'report.md:14 [nonstandard] K-BAKU-01 (error) "analisa" tidak baku '
        '-> gunakan "analisis" [EYD-UNSUR-SERAPAN]'
    )

    payload = finding.to_dict()
    serialized = json.dumps(payload)
    assert '"rule_id": "K-BAKU-01"' in serialized
    assert payload["locator"] == "report.md:14"
    assert payload["category"] == "nonstandard"
    assert payload["severity"] == "error"
    assert payload["eyd_rule_id"] == "EYD-UNSUR-SERAPAN"
    assert payload["eyd_url"].startswith("https://ejaan.kemendikdasmen.go.id/")

    # Built-in EYD V fallback URL works without DB sync.
    ctx_unsynced = RuleContext(config=AuditConfig())
    assert ctx_unsynced.resolve_eyd_url("EYD-KATA-DEPAN-1").startswith(
        "https://ejaan.kemendikdasmen.go.id/"
    )
    assert ctx_unsynced.resolve_eyd_url("EYD-TANDA-KOMA-2").startswith(
        "https://ejaan.kemendikdasmen.go.id/"
    )
    assert ctx_unsynced.resolve_eyd_url("EYD-UNSUR-SERAPAN").startswith(
        "https://ejaan.kemendikdasmen.go.id/"
    )

    # Synced DB anchor URL overrides built-in fallback.
    repo = KaidahRepository(tmp_path / "kaidah.db")
    repo.init_schema()
    repo.seed_defaults()
    repo.upsert_nonstandard("kustom", "baku", "entri kbbi langsung", "kbbi_live")
    repo.upsert_eyd_page(
        "eyd/penulisan-kata/kata-depan",
        "Penulisan Kata",
        "D. Kata Depan",
        "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/kata-depan/",
        "Kata depan ditulis terpisah.",
        "hash-depan",
        "2026-11-26T00:00:00Z",
    )
    custom_anchor = "https://ejaan.kemendikdasmen.go.id/eyd/penulisan-kata/kata-depan/#kata-depan-custom"
    repo.replace_eyd_rules(
        "eyd/penulisan-kata/kata-depan",
        [
            {
                "rule_id": "EYD-KATA-DEPAN-1",
                "chapter": "Penulisan Kata",
                "section": "D. Kata Depan",
                "clause_index": 1,
                "title": "1. Kata depan",
                "body_markdown": "Kata depan ditulis terpisah.",
                "examples": ["Di mana dia sekarang?"],
                "notes_markdown": "",
                "anchor_url": custom_anchor,
                "synced_at": "2026-11-26T00:00:00Z",
            }
        ],
    )
    repo.rebuild_fts()

    ctx_synced = build_rule_context(AuditConfig(), repo=repo)
    assert ctx_synced.resolve_eyd_url("EYD-KATA-DEPAN-1") == custom_anchor
    assert ctx_synced.nonstandard_map["kustom"]["standard"] == "baku"


def test_rules_satisfy_rule_protocol() -> None:
    assert isinstance(NonstandardWordRule(), Rule)
    assert isinstance(PunctuationRule(), Rule)
    assert isinstance(PrepositionRule(), Rule)


def test_nonstandard_word_rule_catches_seed_and_respects_exclusions() -> None:
    rule = NonstandardWordRule()
    ctx = RuleContext(
        config=AuditConfig(ignore_terms=frozenset({"ospf", "praktek_custom"}))
    )

    block = _para(
        "Analisa aktifitas jaringan menunjukkan resiko dalam praktek sehari-hari."
    )
    findings = rule.check(block, ctx)
    assert len(findings) == 4
    assert all(f.rule_id == "K-BAKU-01" for f in findings)
    assert all(f.category == "nonstandard" for f in findings)
    assert all(f.severity == "error" for f in findings)
    assert all(
        f.eyd_url.startswith("https://ejaan.kemendikdasmen.go.id/") for f in findings
    )

    joined = "\n".join(f.to_text_line() for f in findings)
    assert "analisis" in joined
    assert "aktivitas" in joined
    assert "risiko" in joined
    assert "praktik" in joined

    # Respects code, math, quote, URL-like link, while still checking prose link text.
    mixed_block = Block(
        kind="paragraph",
        locator=Locator("report.md", line=20),
        spans=(
            Span(text="Fungsi "),
            Span(text="analisa", code=True),
            Span(text=" dengan "),
            Span(text="resiko", math=True),
            Span(text=" dan kutipan "),
            Span(text="aktifitas", quote=True),
            Span(text=" di "),
            Span(text="https://example.com/analisa", link=True),
            Span(text=" serta "),
            Span(text="praktek lapangan", link=True),
            Span(text=" dan OSPF serta analisa_data."),
        ),
    )
    mixed_findings = rule.check(mixed_block, ctx)
    assert len(mixed_findings) == 1
    assert "praktek" in mixed_findings[0].problem
    assert "praktik" in mixed_findings[0].suggestion

    # Respects quote_block, block.skip_audit, config.ignore_terms, config.ignore_rules.
    assert rule.check(_para("Analisa data.", kind="quote_block"), ctx) == []
    assert rule.check(_para("Analisa data.", skip_audit=True), ctx) == []

    ignored_term_ctx = RuleContext(
        config=AuditConfig(ignore_terms=frozenset({"analisa"}))
    )
    assert rule.check(_para("Analisa data."), ignored_term_ctx) == []

    ignored_rule_ctx = RuleContext(
        config=AuditConfig(ignore_rules=frozenset({"K-BAKU-01"}))
    )
    assert rule.check(_para("Analisa data."), ignored_rule_ctx) == []


def test_nonstandard_word_rule_handles_hyphenated_and_standard_words() -> None:
    rule = NonstandardWordRule()
    ctx = RuleContext(config=AuditConfig())

    clean = _para("Analisis aktivitas risiko dan praktik sudah sesuai kaidah.")
    assert rule.check(clean, ctx) == []

    hyphen_block = _para("Pengujian air zam-zam serta analisa-analisa awal dilakukan.")
    findings = rule.check(hyphen_block, ctx)
    suggestions = [f.suggestion for f in findings]
    assert any("zamzam" in s for s in suggestions)
    assert any("analisis" in s for s in suggestions)


def test_punctuation_rule_spacing_contrastive_comma_and_pair_comma() -> None:
    rule = PunctuationRule()
    ctx = RuleContext(config=AuditConfig())

    # K-TANDA-01: space before punctuation and double spaces.
    spacing_block = _para(
        "Hasil , ini . Apakah  sudah benar ? Ya ! Pertama ; kedua : tiga."
    )
    spacing_findings = [
        f for f in rule.check(spacing_block, ctx) if f.rule_id == "K-TANDA-01"
    ]
    assert len(spacing_findings) == 7
    assert all(f.severity == "error" for f in spacing_findings)
    assert all(f.category == "punctuation" for f in spacing_findings)
    assert all(
        f.eyd_url.startswith("https://ejaan.kemendikdasmen.go.id/")
        for f in spacing_findings
    )

    # Valid ellipses, dotfiles/extensions, and code/math spacing must NOT trigger K-TANDA-01.
    safe_spacing = Block(
        kind="paragraph",
        locator=Locator("report.md", line=5),
        spans=(
            Span(
                text="Satu, dua, ... tiga! Berkas .toml dan ekstensi .md dengan nilai .5 serta "
            ),
            Span(text="foo , bar", code=True),
            Span(text=" dan "),
            Span(text="a  +  b", math=True),
            Span(text="."),
        ),
    )
    assert rule.check(safe_spacing, ctx) == []

    # K-KOMA-01: missing comma before tetapi / melainkan / sedangkan.
    missing_comma_1 = _para("Jaringan cepat tetapi tidak stabil.")
    f1 = rule.check(missing_comma_1, ctx)
    assert len(f1) == 1
    assert f1[0].rule_id == "K-KOMA-01"
    assert f1[0].severity == "error"
    assert "tetapi" in f1[0].problem

    missing_comma_2 = _para(
        "Masalah ini bukan kegagalan perangkat melainkan kesalahan konfigurasi "
        "sedangkan pencatatan tetap berjalan."
    )
    f2 = [f for f in rule.check(missing_comma_2, ctx) if f.rule_id == "K-KOMA-01"]
    assert len(f2) == 2
    assert "melainkan" in f2[0].problem
    assert "sedangkan" in f2[1].problem

    # Valid contrastive commas and sentence starts / akan tetapi pass.
    valid_contrastive = _para(
        "Jaringan cepat, tetapi tidak stabil. Tetapi, pengujian tetap berjalan. "
        "Akan tetapi, hasil akhir memuaskan. Ini bukan salah sistem, melainkan input; "
        "sedangkan log tetap aman."
    )
    assert rule.check(valid_contrastive, ctx) == []

    # K-KOMA-02: stray comma in two-item pairs vs serial/Oxford lists.
    bad_pair = _para(
        "Pengujian mencakup throughput, dan latensi. Nilai tinggi, atau rendah."
    )
    pair_findings = [f for f in rule.check(bad_pair, ctx) if f.rule_id == "K-KOMA-02"]
    assert len(pair_findings) == 2
    assert all(f.severity == "error" for f in pair_findings)

    # First sentence has comma, second sentence is a simple two-item pair -> MUST catch second sentence.
    multi_sentence = _para("Pertama, sistem dijalankan. Hasilnya cepat, dan stabil.")
    multi_findings = [
        f for f in rule.check(multi_sentence, ctx) if f.rule_id == "K-KOMA-02"
    ]
    assert len(multi_findings) == 1

    # Serial/Oxford lists must NEVER false-positive.
    valid_lists = _para(
        "Buku, majalah, dan jurnal dibaca. Telepon seluler, komputer, atau internet "
        "digunakan. Versi 1.0, 2.0, dan 3.0 dirilis bersama Andi, Budi, dkk., dan Citra."
    )
    assert rule.check(valid_lists, ctx) == []

    # Respects block.skip_audit, direct quote spans, quote_blocks, and per-rule ignore_rules.
    assert rule.check(_para("hasil , ini .", skip_audit=True), ctx) == []
    quoted_inline = Block(
        kind="paragraph",
        locator=Locator(file_path="doc.md", line=11),
        spans=(
            Span(text="Ia berkata ", start_offset=0, end_offset=11),
            Span(
                text='"hasil , ini tetapi gagal, dan berhenti"',
                quote=True,
                start_offset=11,
                end_offset=51,
            ),
            Span(text=" kemarin.", start_offset=51, end_offset=60),
        ),
    )
    assert rule.check(quoted_inline, ctx) == []
    quote_block = Block(
        kind="quote_block",
        locator=Locator(file_path="doc.md", line=12),
        spans=(
            Span(
                text="Jaringan cepat tetapi tidak stabil , dan lambat.",
                start_offset=0,
                end_offset=48,
            ),
        ),
    )
    assert rule.check(quote_block, ctx) == []
    ignore_koma1 = RuleContext(
        config=AuditConfig(ignore_rules=frozenset({"K-KOMA-01"}))
    )
    assert rule.check(_para("Jaringan cepat tetapi tidak stabil."), ignore_koma1) == []


def test_preposition_rule_definite_errors_and_ambiguous_candidates() -> None:
    rule = PrepositionRule()
    ctx = RuleContext(config=AuditConfig())

    # K-DI-01: definite wrong joined prepositions -> error.
    bad_joined = _para(
        "Dimana data disimpan? Data ada disini, disitu, dan disana. "
        "Letaknya diatas, dibawah, didalam, diluar, didepan, dibelakang, "
        "disamping, diantara, dan disekitar node. Lalu kesini, kesitu, kesana, "
        "keatas, kebawah, kedalam, dan kemana."
    )
    joined_findings = rule.check(bad_joined, ctx)
    assert len(joined_findings) == 20
    assert all(f.rule_id == "K-DI-01" for f in joined_findings)
    assert all(f.category == "preposition" for f in joined_findings)
    assert all(f.severity == "error" for f in joined_findings)
    assert all(
        f.eyd_url.startswith("https://ejaan.kemendikdasmen.go.id/")
        for f in joined_findings
    )

    # Valid separated prepositions, places/nouns, and joined passive verbs pass cleanly.
    valid_preps = _para(
        "Data berada di atas meja, di dalam sistem, di luar jaringan, di rumah, "
        "di sekolah, di kantor, di server, di bawah standar, di Indonesia, dan di mana saja. "
        "Konfigurasi sudah diubah, dibuat, digunakan, dilakukan, dikirim, disimpan, "
        "ditampilkan, diuji, diproses, dan dikonfigurasi."
    )
    assert rule.check(valid_preps, ctx) == []

    # K-DI-02: separated passive-verb candidates -> ambiguous, NEVER error.
    ambig_block = _para(
        "Di ubah menjadi format baru lalu di buat, di gunakan, di lakukan, "
        "di kirim, di simpan, di tampilkan, di uji, di proses, dan di konfigurasi."
    )
    ambig_findings = rule.check(ambig_block, ctx)
    assert len(ambig_findings) == 10
    assert all(f.rule_id == "K-DI-02" for f in ambig_findings)
    assert all(f.category == "preposition" for f in ambig_findings)
    assert all(f.severity == "ambiguous" for f in ambig_findings)
    assert any("diubah" in f.suggestion.lower() for f in ambig_findings)

    # Proper nouns, code, math, quote, ignore_terms, ignore_rules are respected.
    ignored_block = Block(
        kind="paragraph",
        locator=Locator("report.md", line=30),
        spans=(
            Span(text="Berkas di "),
            Span(text="ubah", code=True),
            Span(text=" dan "),
            Span(text="dimana", quote=True),
            Span(text=" serta di Jakarta dan DI Yogyakarta dan di akhir bab."),
        ),
    )
    assert rule.check(ignored_block, ctx) == []

    # Per-rule ignore_rules isolates K-DI-01 vs K-DI-02 cleanly.
    mixed_di = _para("Data dimana dapat di ubah.")
    only_di_02_ctx = RuleContext(
        config=AuditConfig(ignore_rules=frozenset({"K-DI-01"}))
    )
    assert [f.rule_id for f in rule.check(mixed_di, only_di_02_ctx)] == ["K-DI-02"]

    only_di_01_ctx = RuleContext(
        config=AuditConfig(ignore_rules=frozenset({"K-DI-02"}))
    )
    assert [f.rule_id for f in rule.check(mixed_di, only_di_01_ctx)] == ["K-DI-01"]

    ignored_phrase_ctx = RuleContext(
        config=AuditConfig(ignore_terms=frozenset({"dimana", "di ubah"}))
    )
    assert rule.check(mixed_di, ignored_phrase_ctx) == []


def test_core_rules_no_duplicate_on_joined_prepositions_in_markdown() -> None:
    md = (
        "# Bab 1 Pengujian\n\n"
        "Data analisa tersimpan dimana dan disini serta diatas meja.\n\n"
        "```python\n"
        "analisa = dimana\n"
        "```\n\n"
        '> Informan menulis "analisa disini sangat baik".\n'
    )
    doc = apply_section_filters(parse_markdown(md, "laporan.md"), AuditConfig())
    ctx = RuleContext(config=AuditConfig())
    rules: list[Rule] = [NonstandardWordRule(), PunctuationRule(), PrepositionRule()]

    findings: list[Finding] = []
    for block in doc.blocks:
        for rule in rules:
            findings.extend(rule.check(block, ctx))

    # Paragraph line 3 has: analisa (K-BAKU-01), dimana (K-DI-01), disini (K-DI-01), diatas (K-DI-01).
    # Code block and quote block produce zero findings; zero duplicate findings on dimana/disini/diatas.
    assert len(findings) == 4
    rule_ids_by_problem = [(f.rule_id, f.problem) for f in findings]
    assert sum(1 for rid, prob in rule_ids_by_problem if "dimana" in prob) == 1
    assert sum(1 for rid, prob in rule_ids_by_problem if "disini" in prob) == 1
    assert sum(1 for rid, prob in rule_ids_by_problem if "diatas" in prob) == 1
    assert [f.rule_id for f in findings].count("K-BAKU-01") == 1
    assert [f.rule_id for f in findings].count("K-DI-01") == 3
