# Purpose: Deterministic preposition audit rules (K-DI-01 definite joined prepositions, K-DI-02 ambiguous separated passive verbs).
# Data & Logic Flow: Masks code, math, URL-like links, and direct-quote spans, then scans prose tokens for definite joined di-/ke- prepositions (error) and separated di + transitive verb candidates (ambiguous), emitting position-ordered Findings referencing EYD-KATA-DEPAN-1.
# Key Components: DEFINITE_JOINED_PREPOSITIONS, PASSIVE_VERB_CANDIDATES, PrepositionRule

from __future__ import annotations

import re

from kaidah_id.audit.findings import Finding
from kaidah_id.audit.rules.base import (
    RuleContext,
    make_excerpt,
    mask_non_prose_spans,
)
from kaidah_id.parsers.ir import Block

EYD_PREPOSITION_RULE_ID = "EYD-KATA-DEPAN-1"

DEFINITE_JOINED_PREPOSITIONS: dict[str, str] = {
    "dimana": "di mana",
    "disini": "di sini",
    "disitu": "di situ",
    "disana": "di sana",
    "diatas": "di atas",
    "dibawah": "di bawah",
    "didalam": "di dalam",
    "diluar": "di luar",
    "didepan": "di depan",
    "dibelakang": "di belakang",
    "disamping": "di samping",
    "diantara": "di antara",
    "disekitar": "di sekitar",
    "kesini": "ke sini",
    "kesitu": "ke situ",
    "kesana": "ke sana",
    "keatas": "ke atas",
    "kebawah": "ke bawah",
    "kedalam": "ke dalam",
    "kemana": "ke mana",
}

# Curated transitive verb stems and derived passive forms intentionally excluding
# locative/noun homographs (e.g., atas, dalam, rumah, kantor, server, jalan, awal, akhir).
PASSIVE_VERB_CANDIDATES: frozenset[str] = frozenset(
    {
        "abaikan",
        "adili",
        "adakan",
        "ajar",
        "ajari",
        "ajarkan",
        "akses",
        "aktifkan",
        "akhiri",
        "akui",
        "alirkan",
        "alokasikan",
        "amankan",
        "amati",
        "ambil",
        "ambilkan",
        "analisis",
        "anggap",
        "angkat",
        "arahkan",
        "atasi",
        "atur",
        "audit",
        "autentikasi",
        "awali",
        "awasi",
        "baca",
        "bacakan",
        "bagi",
        "bagikan",
        "bahas",
        "balas",
        "bandingkan",
        "bangun",
        "bangunkan",
        "bantah",
        "bantu",
        "batalkan",
        "bawa",
        "bawakan",
        "bayar",
        "bebaskan",
        "beli",
        "beri",
        "berikan",
        "beritahu",
        "beritahukan",
        "berlakukan",
        "bersihkan",
        "biarkan",
        "bimbing",
        "bina",
        "buat",
        "buatkan",
        "buka",
        "buktikan",
        "butuhkan",
        "cabut",
        "capai",
        "catat",
        "catatkan",
        "cegah",
        "cek",
        "cetak",
        "ciptakan",
        "cuci",
        "dapatkan",
        "definisikan",
        "dekripsi",
        "dengar",
        "desain",
        "deteksi",
        "dirikan",
        "distribusikan",
        "dokumentasikan",
        "dorong",
        "dukung",
        "edit",
        "eksekusi",
        "ekspor",
        "ekstrak",
        "enkripsi",
        "estimasi",
        "evaluasi",
        "gabungkan",
        "gandakan",
        "ganti",
        "gantikan",
        "geser",
        "gunakan",
        "hancurkan",
        "harapkan",
        "hasilkan",
        "hentikan",
        "hidupkan",
        "hilangkan",
        "hindari",
        "hitung",
        "hitungkan",
        "hubungi",
        "hubungkan",
        "hukum",
        "identifikasi",
        "ikuti",
        "implementasikan",
        "impor",
        "ingatkan",
        "inisialisasi",
        "inisialisasikan",
        "instal",
        "instalasi",
        "integrasikan",
        "isi",
        "isikan",
        "izinkan",
        "jadikan",
        "jaga",
        "jalani",
        "jalankan",
        "jawab",
        "jelaskan",
        "jemur",
        "jual",
        "jumlahkan",
        "kabarkan",
        "kaji",
        "kalibrasi",
        "kalikan",
        "kehendaki",
        "kelola",
        "keluarkan",
        "kembalikan",
        "kembangkan",
        "kendalikan",
        "kerjakan",
        "ketahui",
        "ketik",
        "kirim",
        "kirimkan",
        "kirimi",
        "klasifikasi",
        "klik",
        "kompilasi",
        "kompres",
        "konfigurasi",
        "konfigurasikan",
        "kontrol",
        "konversi",
        "konversikan",
        "koreksi",
        "kumpulkan",
        "kunjungi",
        "kurangi",
        "kurangkan",
        "laksanakan",
        "lakukan",
        "langgar",
        "lanjutkan",
        "laporkan",
        "larang",
        "latih",
        "lempar",
        "lepaskan",
        "letakkan",
        "lihat",
        "lindungi",
        "lunasi",
        "lupakan",
        "mainkan",
        "makan",
        "manfaatkan",
        "manipulasi",
        "masak",
        "masukkan",
        "matikan",
        "migrasi",
        "minta",
        "minum",
        "modifikasi",
        "mohon",
        "muat",
        "muatkan",
        "mulai",
        "musnahkan",
        "nonaktifkan",
        "normalisasi",
        "nyalakan",
        "nyatakan",
        "obati",
        "observasi",
        "optimalkan",
        "optimalisasi",
        "otorisasi",
        "pahami",
        "pakai",
        "panggil",
        "pantau",
        "pasang",
        "pasangkan",
        "pastikan",
        "patuhi",
        "pelajari",
        "pelihara",
        "perbaharui",
        "perbaiki",
        "perbanyak",
        "perbarui",
        "percepat",
        "pergunakan",
        "perhatikan",
        "perhitungkan",
        "periksa",
        "peringatkan",
        "perjelas",
        "perkenalkan",
        "perkuat",
        "perlakukan",
        "perlambat",
        "perlukan",
        "perluas",
        "peroleh",
        "persempit",
        "pertahankan",
        "pertimbangkan",
        "perintahkan",
        "pilih",
        "pilihkan",
        "pindahkan",
        "pinjam",
        "pinjamkan",
        "pisahkan",
        "potong",
        "prediksi",
        "produksi",
        "proses",
        "publikasikan",
        "putar",
        "putuskan",
        "raih",
        "rancang",
        "rapikan",
        "rasakan",
        "ratakan",
        "rawat",
        "registrasi",
        "rekam",
        "rekomendasikan",
        "replikasi",
        "restorasi",
        "revisi",
        "rusak",
        "sahkan",
        "salin",
        "sambungkan",
        "sampaikan",
        "sangkal",
        "sapu",
        "sarankan",
        "saring",
        "sebarkan",
        "sebut",
        "sebutkan",
        "sediakan",
        "segmentasi",
        "seleksi",
        "selesaikan",
        "selamatkan",
        "selenggarakan",
        "sembuhkan",
        "serahkan",
        "sertakan",
        "sesuaikan",
        "setujui",
        "sewa",
        "simak",
        "simpan",
        "simpankan",
        "simpulkan",
        "simulasikan",
        "sinkronisasi",
        "sinkronisasikan",
        "susun",
        "tagih",
        "tahan",
        "tambahkan",
        "tambahi",
        "tampilkan",
        "tanam",
        "tandai",
        "tangani",
        "tanggapi",
        "tangkap",
        "tanya",
        "tanyakan",
        "tarik",
        "tekan",
        "teliti",
        "tempatkan",
        "tempel",
        "tempuh",
        "temui",
        "temukan",
        "tentukan",
        "terapkan",
        "terima",
        "teruskan",
        "tetapkan",
        "tingkatkan",
        "tolak",
        "tonton",
        "transformasikan",
        "tukar",
        "tulis",
        "tuliskan",
        "tunda",
        "tunjukkan",
        "tuntut",
        "turunkan",
        "tutup",
        "ubah",
        "ubahkan",
        "uji",
        "ujikan",
        "ukur",
        "ulangi",
        "umumkan",
        "undang",
        "unduh",
        "unggah",
        "urutkan",
        "validasi",
        "verifikasi",
        "visualisasikan",
    }
)

_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]+(?:-[A-Za-z]+)*)(?![A-Za-z0-9_])")
_SEPARATED_DI_RE = re.compile(
    r"(?<![A-Za-z0-9_])([Dd]i)[ \t\u00a0]+([a-z]+)(?![A-Za-z0-9_])"
)


class PrepositionRule:
    """Audit rule for Indonesian di-/ke- prepositions (K-DI-01) and ambiguous passive verbs (K-DI-02)."""

    rule_ids: tuple[str, ...] = ("K-DI-01", "K-DI-02")

    def check(self, block: Block, ctx: RuleContext) -> list[Finding]:
        """Scan a parsed Block for definite joined prepositions and separated di + verb candidates."""
        if block.skip_audit:
            return []

        check_k_di_01 = not ctx.is_rule_ignored("K-DI-01")
        check_k_di_02 = not ctx.is_rule_ignored("K-DI-02")
        if not check_k_di_01 and not check_k_di_02:
            return []

        masked = mask_non_prose_spans(block, mask_quotes=True)
        raw_text = block.plain_text
        eyd_url = ctx.resolve_eyd_url(EYD_PREPOSITION_RULE_ID)
        ordered_findings: list[tuple[int, Finding]] = []

        if check_k_di_01:
            for match in _TOKEN_RE.finditer(masked):
                start, end = match.span()
                raw_token = raw_text[start:end]
                token_lower = raw_token.lower()

                if ctx.is_term_ignored(token_lower):
                    continue

                suggestion_target: str | None = DEFINITE_JOINED_PREPOSITIONS.get(
                    token_lower
                )
                if suggestion_target is None and "-" in token_lower:
                    parts = token_lower.split("-")
                    if (
                        len(parts) == 2
                        and parts[0] in {"dimana", "kemana"}
                        and parts[1] == "mana"
                    ):
                        if ctx.is_term_ignored(parts[0]):
                            continue
                        prefix = "di mana" if parts[0] == "dimana" else "ke mana"
                        suggestion_target = f"{prefix}-mana"

                if suggestion_target is None:
                    continue

                ordered_findings.append(
                    (
                        start,
                        Finding(
                            locator=block.locator,
                            category="preposition",
                            rule_id="K-DI-01",
                            eyd_rule_id=EYD_PREPOSITION_RULE_ID,
                            eyd_url=eyd_url,
                            severity="error",
                            problem=f'kata depan "{raw_token}" ditulis serangkai',
                            suggestion=f'gunakan "{suggestion_target}"',
                            excerpt=make_excerpt(raw_text, start, end),
                        ),
                    )
                )

        if check_k_di_02:
            for match in _SEPARATED_DI_RE.finditer(masked):
                start, end = match.span()
                di_part = raw_text[match.start(1) : match.end(1)]
                stem = raw_text[match.start(2) : match.end(2)]
                phrase = raw_text[start:end]

                normalized_phrase = " ".join(phrase.split())
                if stem not in PASSIVE_VERB_CANDIDATES:
                    continue
                if ctx.is_term_ignored(normalized_phrase) or ctx.is_term_ignored(stem):
                    continue

                joined_form = f"{di_part}{stem}"
                ordered_findings.append(
                    (
                        start,
                        Finding(
                            locator=block.locator,
                            category="preposition",
                            rule_id="K-DI-02",
                            eyd_rule_id=EYD_PREPOSITION_RULE_ID,
                            eyd_url=eyd_url,
                            severity="ambiguous",
                            problem=f'"{phrase}" kemungkinan imbuhan pasif',
                            suggestion=(
                                f'verifikasi konteks; jika verba pasif tulis "{joined_form}"'
                            ),
                            excerpt=make_excerpt(raw_text, start, end),
                        ),
                    )
                )

        ordered_findings.sort(key=lambda item: item[0])
        return [finding for _, finding in ordered_findings]
