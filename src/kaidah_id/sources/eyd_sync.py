# Purpose: EYD Edisi V sitemap crawler, MkDocs Material HTML-to-Markdown clause parser, atomic SQLite sync, diff report writer, and notifier.
# Data & Logic Flow: Fetches sitemap.xml, rewrites legacy kemdikbud hosts to kemendikdasmen, parses each <article> preserving *italic* and **bold** formatting into stable EYD-<SECTION>-<N> clauses, applies changes and FTS5 rebuild in one transaction, writes Markdown diff reports, and dispatches desktop notifications only on change or error.
# Key Components: SyncResult, normalize_eyd_url, parse_eyd_sitemap, parse_eyd_page_html, sync_eyd

from __future__ import annotations

import difflib
import hashlib
import re
import shutil
import sqlite3
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup, NavigableString, Tag

from kaidah_id.db.repository import KaidahRepository
from kaidah_id.sources.http_client import RateLimitedClient, UpstreamNetworkError

EYD_CANONICAL_HOST = "ejaan.kemendikdasmen.go.id"
EYD_LEGACY_HOSTS: frozenset[str] = frozenset({"ejaan.kemdikbud.go.id"})
EYD_SITEMAP_URL = f"https://{EYD_CANONICAL_HOST}/sitemap.xml"

_CLAUSE_HEADING_TAGS = frozenset({"h2", "h3", "h4"})
_CONTAINER_TAGS = frozenset({"div", "section"})
_CLAUSE_NUM_RE = re.compile(r"^(\d+)\.\s*")
_NON_ALNUM_RE = re.compile(r"[^A-Za-z0-9]+")
_WHITESPACE_RE = re.compile(r"[ \t\r\n]+")


@dataclass(frozen=True)
class SyncResult:
    """Outcome summary returned by an EYD V synchronization run."""

    status: Literal["ok", "unchanged", "error"]
    pages_checked: int
    pages_added: int
    pages_changed: int
    pages_removed: int
    rules_count: int
    report_path: Path | None
    started_at: str
    finished_at: str
    added_slugs: tuple[str, ...] = ()
    changed_slugs: tuple[str, ...] = ()
    removed_slugs: tuple[str, ...] = ()
    error_message: str | None = None


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _utc_today_str() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def normalize_eyd_url(raw_url: str) -> str:
    """Rewrite retired EYD V kemdikbud hosts to https://ejaan.kemendikdasmen.go.id."""
    cleaned = raw_url.strip()
    parts = urlsplit(cleaned)
    host = (parts.hostname or "").lower()
    if host in EYD_LEGACY_HOSTS or host == EYD_CANONICAL_HOST:
        return urlunsplit(
            ("https", EYD_CANONICAL_HOST, parts.path, parts.query, parts.fragment)
        )
    return cleaned


def parse_eyd_sitemap(xml_text: str) -> list[str]:
    """Extract and host-normalize all EYD V page URLs from a sitemap.xml document."""
    root = ET.fromstring(xml_text)
    urls: list[str] = []
    seen: set[str] = set()
    for elem in root.iter():
        if elem.tag == "loc" or elem.tag.endswith("}loc"):
            raw = (elem.text or "").strip()
            if not raw:
                continue
            normalized = normalize_eyd_url(raw)
            host = (urlsplit(normalized).hostname or "").lower()
            if host != EYD_CANONICAL_HOST:
                continue
            if normalized not in seen:
                seen.add(normalized)
                urls.append(normalized)
    return urls


def _slug_from_url(url: str) -> str:
    path = urlsplit(url).path.strip("/")
    return path if path else "index"


def _chapter_from_slug(slug: str, fallback_title: str) -> str:
    parts = [part for part in slug.strip("/").split("/") if part]
    if len(parts) >= 2 and parts[0].lower() == "eyd":
        return parts[1].replace("-", " ").title()
    if slug == "index":
        return "Umum"
    return fallback_title or "Umum"


def _rule_id_prefix(slug: str) -> str:
    parts = [part for part in slug.strip("/").split("/") if part]
    tail = parts[-1] if parts else "index"
    normalized_tail = _NON_ALNUM_RE.sub("-", tail.upper()).strip("-")
    return f"EYD-{normalized_tail or 'INDEX'}"


def _strip_article_chrome(article: Tag) -> None:
    for selector in (
        "a.headerlink",
        "a.md-content__button",
        "script",
        "style",
        "nav",
        "button",
        "svg",
    ):
        for tag in article.select(selector):
            tag.decompose()


def _wrap_inline_marker(raw_text: str, marker: str) -> str:
    if not raw_text.strip():
        return ""
    leading = " " if raw_text[0].isspace() else ""
    trailing = " " if raw_text[-1].isspace() else ""
    return f"{leading}{marker}{raw_text.strip()}{marker}{trailing}"


def _render_inline(node: Tag | NavigableString) -> str:
    if isinstance(node, NavigableString):
        return _WHITESPACE_RE.sub(" ", str(node))

    name = (node.name or "").lower()
    if name == "br":
        return "\n"

    inner = "".join(_render_inline(child) for child in node.children)
    if name in ("em", "i"):
        return _wrap_inline_marker(inner, "*")
    if name in ("strong", "b"):
        return _wrap_inline_marker(inner, "**")
    if name == "code":
        return _wrap_inline_marker(inner, "`")
    return inner


def _clean_markdown_line(text: str) -> str:
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _render_table(table: Tag) -> str:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [
            _clean_markdown_line(_render_inline(cell)).replace("|", "\\|")
            for cell in tr.find_all(["th", "td"], recursive=False)
        ]
        if cells:
            rows.append(cells)
    if not rows:
        return ""

    col_count = max(len(row) for row in rows)
    padded = [row + [""] * (col_count - len(row)) for row in rows]
    header = padded[0]
    separator = ["---"] * col_count
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(separator) + " |",
    ]
    for row in padded[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _render_list_items(list_tag: Tag) -> list[str]:
    items: list[str] = []
    for li in list_tag.find_all("li", recursive=False):
        text = _clean_markdown_line(_render_inline(li))
        if text:
            items.append(text)
    return items


def _is_admonition(tag: Tag) -> bool:
    classes = tag.get("class") or []
    return tag.name == "div" and "admonition" in classes


def _parse_admonition(div: Tag) -> tuple[Literal["example", "note"], list[str], str]:
    classes = {c.lower() for c in (div.get("class") or [])}
    title_el = div.find("p", class_="admonition-title", recursive=False)
    admonition_title = (
        _clean_markdown_line(_render_inline(title_el)) if title_el else ""
    )
    is_example = "example" in classes or admonition_title.lower().startswith(
        ("misalnya", "contoh")
    )

    items: list[str] = []
    parts: list[str] = []
    for child in div.children:
        if not isinstance(child, Tag):
            continue
        if child is title_el:
            continue
        cname = child.name.lower()
        if cname in ("ul", "ol"):
            list_items = _render_list_items(child)
            items.extend(list_items)
            parts.extend(f"- {item}" for item in list_items)
        elif cname == "table":
            rendered = _render_table(child)
            if rendered:
                items.append(rendered)
                parts.append(rendered)
        elif cname == "p":
            text = _clean_markdown_line(_render_inline(child))
            if text:
                items.append(text)
                parts.append(text)
        else:
            text = _clean_markdown_line(_render_inline(child))
            if text:
                items.append(text)
                parts.append(text)

    if is_example:
        return ("example", items, "\n".join(parts))

    prefix = f"**{admonition_title}:** " if admonition_title else ""
    if parts:
        note_body = "\n\n".join(parts)
        return ("note", items, f"{prefix}{note_body}")
    return ("note", [], "")


def _iter_article_blocks(root: Tag) -> list[Tag]:
    blocks: list[Tag] = []
    for child in root.children:
        if not isinstance(child, Tag):
            continue
        if child.name in _CONTAINER_TAGS and not _is_admonition(child):
            blocks.extend(_iter_article_blocks(child))
        else:
            blocks.append(child)
    return blocks


def _append_block_to_clause(block: Tag, clause: dict[str, Any]) -> None:
    if _is_admonition(block):
        kind, items, md = _parse_admonition(block)
        if kind == "example":
            clause["examples"].extend(items)
        elif md:
            clause["notes_parts"].append(md)
        return

    name = block.name.lower()
    if name == "p":
        text = _clean_markdown_line(_render_inline(block))
        if text:
            clause["body_parts"].append(text)
    elif name in ("ul", "ol"):
        items = _render_list_items(block)
        if items:
            clause["body_parts"].append("\n".join(f"- {item}" for item in items))
    elif name == "table":
        rendered = _render_table(block)
        if rendered:
            clause["body_parts"].append(rendered)
    elif name == "blockquote":
        text = _clean_markdown_line(_render_inline(block))
        if text:
            quoted = "\n".join(f"> {line}" for line in text.splitlines())
            clause["body_parts"].append(quoted)
    else:
        text = _clean_markdown_line(_render_inline(block))
        if text:
            clause["body_parts"].append(text)


def _finalize_clause(
    raw_clause: dict[str, Any],
    *,
    slug: str,
    chapter: str,
    page_title: str,
    prefix: str,
    base_url: str,
    synced_at: str,
) -> dict[str, Any]:
    clause_index = int(raw_clause["clause_index"])
    clause_title = str(raw_clause["title"])
    body_parts: list[str] = raw_clause["body_parts"]
    body_markdown = "\n\n".join(body_parts).strip() or clause_title
    notes_markdown = "\n\n".join(raw_clause["notes_parts"]).strip()
    heading_id = raw_clause.get("heading_id")
    anchor_url = f"{base_url}#{heading_id}" if heading_id else base_url
    return {
        "rule_id": f"{prefix}-{clause_index}",
        "page_slug": slug,
        "chapter": chapter,
        "section": page_title,
        "clause_index": clause_index,
        "title": clause_title,
        "body_markdown": body_markdown,
        "examples": list(raw_clause["examples"]),
        "notes_markdown": notes_markdown,
        "anchor_url": anchor_url,
        "synced_at": synced_at,
    }


def _render_page_markdown(page_title: str, rules: list[dict[str, Any]]) -> str:
    sections = [f"# {page_title}"]
    for rule in rules:
        if rule["clause_index"] > 0:
            sections.append(f"## {rule['title']}")
        if rule["body_markdown"] and rule["body_markdown"] != rule["title"]:
            sections.append(rule["body_markdown"])
        elif rule["clause_index"] == 0 and rule["body_markdown"]:
            sections.append(rule["body_markdown"])
        if rule["examples"]:
            ex_lines = "\n".join(f"- {ex}" for ex in rule["examples"])
            sections.append(f"### Misalnya\n\n{ex_lines}")
        if rule["notes_markdown"]:
            sections.append(f"### Catatan\n\n{rule['notes_markdown']}")
    return "\n\n".join(sections).strip() + "\n"


def parse_eyd_page_html(
    slug: str,
    source_url: str,
    html: str,
    synced_at: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Parse an EYD V HTML page into a normalized page record and granular rule clauses."""
    clean_slug = slug.strip("/") or "index"
    normalized_url = normalize_eyd_url(source_url)
    url_parts = urlsplit(normalized_url)
    base_url = urlunsplit(
        (url_parts.scheme, url_parts.netloc, url_parts.path, url_parts.query, "")
    )

    soup = BeautifulSoup(html, "html.parser")
    article = soup.find("article") or soup.find("main") or soup.body or soup
    _strip_article_chrome(article)

    h1 = article.find("h1")
    if h1 is not None:
        page_title = _clean_markdown_line(_render_inline(h1))
    elif soup.title and soup.title.string:
        page_title = soup.title.string.split(" - ")[0].strip()
    else:
        page_title = clean_slug.split("/")[-1].replace("-", " ").title()

    chapter = _chapter_from_slug(clean_slug, page_title)
    prefix = _rule_id_prefix(clean_slug)

    intro_clause: dict[str, Any] = {
        "clause_index": 0,
        "title": page_title,
        "heading_id": h1.get("id") if h1 is not None else None,
        "body_parts": [],
        "examples": [],
        "notes_parts": [],
    }
    clauses: list[dict[str, Any]] = []
    current_clause: dict[str, Any] | None = None
    used_indices: set[int] = {0}
    next_index = 1

    for block in _iter_article_blocks(article):
        if block is h1 or block.name == "h1":
            continue
        if block.name in _CLAUSE_HEADING_TAGS:
            heading_text = _clean_markdown_line(_render_inline(block))
            if not heading_text:
                continue
            match = _CLAUSE_NUM_RE.match(heading_text)
            candidate_idx = int(match.group(1)) if match else next_index
            while candidate_idx in used_indices or candidate_idx <= 0:
                candidate_idx = next_index
                next_index += 1
            used_indices.add(candidate_idx)
            next_index = max(next_index, candidate_idx + 1)

            current_clause = {
                "clause_index": candidate_idx,
                "title": heading_text,
                "heading_id": block.get("id"),
                "body_parts": [],
                "examples": [],
                "notes_parts": [],
            }
            clauses.append(current_clause)
        else:
            target = current_clause if current_clause is not None else intro_clause
            _append_block_to_clause(block, target)

    final_rules: list[dict[str, Any]] = []
    has_intro_content = bool(
        intro_clause["body_parts"]
        or intro_clause["examples"]
        or intro_clause["notes_parts"]
    )
    if has_intro_content or not clauses:
        final_rules.append(
            _finalize_clause(
                intro_clause,
                slug=clean_slug,
                chapter=chapter,
                page_title=page_title,
                prefix=prefix,
                base_url=base_url,
                synced_at=synced_at,
            )
        )

    for raw_clause in clauses:
        final_rules.append(
            _finalize_clause(
                raw_clause,
                slug=clean_slug,
                chapter=chapter,
                page_title=page_title,
                prefix=prefix,
                base_url=base_url,
                synced_at=synced_at,
            )
        )

    content_markdown = _render_page_markdown(page_title, final_rules)
    content_hash = hashlib.sha256(content_markdown.encode("utf-8")).hexdigest()
    page_record: dict[str, Any] = {
        "slug": clean_slug,
        "chapter": chapter,
        "title": page_title,
        "source_url": normalized_url,
        "content_markdown": content_markdown,
        "content_hash": content_hash,
        "synced_at": synced_at,
    }
    return page_record, final_rules


def _build_diff_report(
    *,
    report_date: str,
    started_at: str,
    finished_at: str,
    pages_checked: int,
    added_pages: list[tuple[dict[str, Any], int]],
    changed_diffs: list[tuple[dict[str, Any], str]],
    removed_pages: list[dict[str, Any]],
) -> str:
    lines = [
        f"# EYD V Sync Report ({report_date})",
        "",
        "- **Status:** ok",
        f"- **Started (UTC):** `{started_at}`",
        f"- **Finished (UTC):** `{finished_at}`",
        f"- **Pages checked:** {pages_checked}",
        f"- **Pages added:** {len(added_pages)}",
        f"- **Pages changed:** {len(changed_diffs)}",
        f"- **Pages removed:** {len(removed_pages)}",
        "",
    ]

    if added_pages:
        lines.append("## Added Pages")
        lines.append("")
        for page, rule_count in added_pages:
            lines.append(
                f"- `{page['slug']}` — {page['title']} ({rule_count} rules) — {page['source_url']}"
            )
        lines.append("")

    if changed_diffs:
        lines.append("## Changed Pages")
        lines.append("")
        for page, diff_text in changed_diffs:
            lines.append(f"### `{page['slug']}` — {page['title']}")
            lines.append("")
            lines.append(f"Source: {page['source_url']}")
            lines.append("")
            lines.append("```diff")
            lines.append(diff_text.rstrip("\n"))
            lines.append("```")
            lines.append("")

    if removed_pages:
        lines.append("## Removed Pages")
        lines.append("")
        for page in removed_pages:
            lines.append(f"- `{page['slug']}` — {page['title']} ({page['source_url']})")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _build_error_report(
    *,
    report_date: str,
    started_at: str,
    finished_at: str,
    pages_checked: int,
    error_message: str,
) -> str:
    lines = [
        f"# EYD V Sync Report ({report_date})",
        "",
        "- **Status:** error",
        f"- **Started (UTC):** `{started_at}`",
        f"- **Finished (UTC):** `{finished_at}`",
        f"- **Pages checked before failure:** {pages_checked}",
        "",
        "## Error",
        "",
        f"```text\n{error_message}\n```",
        "",
    ]
    return "\n".join(lines)


def _default_notify_send(title: str, body: str) -> None:
    notify_bin = shutil.which("notify-send")
    if not notify_bin:
        return
    subprocess.run(
        [notify_bin, title, body],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )


def _dispatch_notification(
    notify: bool,
    notifier: Callable[[str, str], None] | None,
    title: str,
    body: str,
) -> None:
    if not notify:
        return
    target = notifier if notifier is not None else _default_notify_send
    target(title, body)


def sync_eyd(
    repo: KaidahRepository,
    client: RateLimitedClient,
    reports_dir: Path,
    force: bool = False,
    notify: bool = False,
    notifier: Callable[[str, str], None] | None = None,
    sitemap_url: str = EYD_SITEMAP_URL,
) -> SyncResult:
    """Synchronize all EYD V pages from Badan Bahasa into SQLite atomically with diff reporting."""
    started_at = _utc_now_iso()
    report_date = _utc_today_str()
    pages_checked = 0
    try:
        repo.init_schema()
        existing_by_slug = {page["slug"]: page for page in repo.list_eyd_pages()}

        sitemap_resp = client.get(sitemap_url)
        if sitemap_resp.status_code != 200:
            raise UpstreamNetworkError(
                url=sitemap_url,
                status_code=sitemap_resp.status_code,
                message=f"Failed to fetch EYD sitemap: HTTP {sitemap_resp.status_code}",
            )

        urls = parse_eyd_sitemap(sitemap_resp.text)
        if not urls:
            raise ValueError("EYD V sitemap contained no valid page URLs")

        upserts: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        added_pages: list[tuple[dict[str, Any], int]] = []
        changed_diffs: list[tuple[dict[str, Any], str]] = []
        fetched_slugs: set[str] = set()

        for url in urls:
            resp = client.get(url)
            if resp.status_code != 200:
                raise UpstreamNetworkError(
                    url=url,
                    status_code=resp.status_code,
                    message=f"Failed to fetch EYD page {url}: HTTP {resp.status_code}",
                )
            pages_checked += 1
            slug = _slug_from_url(url)
            fetched_slugs.add(slug)
            page, rules = parse_eyd_page_html(slug, url, resp.text, started_at)

            existing = existing_by_slug.get(slug)
            if existing is None:
                added_pages.append((page, len(rules)))
                upserts.append((page, rules))
            elif existing["content_hash"] != page["content_hash"]:
                diff_lines = difflib.unified_diff(
                    existing["content_markdown"].splitlines(keepends=True),
                    page["content_markdown"].splitlines(keepends=True),
                    fromfile=f"a/{slug}.md",
                    tofile=f"b/{slug}.md",
                )
                changed_diffs.append((page, "".join(diff_lines)))
                upserts.append((page, rules))
            elif force:
                upserts.append((page, rules))

        removed_slugs = sorted(set(existing_by_slug.keys()) - fetched_slugs)
        removed_pages = [existing_by_slug[slug] for slug in removed_slugs]

        if upserts or removed_slugs:
            repo.apply_eyd_sync(upserts, removed_slugs)

        finished_at = _utc_now_iso()
        has_changes = bool(added_pages or changed_diffs or removed_pages)
        status: Literal["ok", "unchanged"] = "ok" if has_changes else "unchanged"

        report_path: Path | None = None
        if has_changes:
            reports_dir.mkdir(parents=True, exist_ok=True)
            report_path = reports_dir / f"{report_date}-sync.md"
            report_path.write_text(
                _build_diff_report(
                    report_date=report_date,
                    started_at=started_at,
                    finished_at=finished_at,
                    pages_checked=pages_checked,
                    added_pages=added_pages,
                    changed_diffs=changed_diffs,
                    removed_pages=removed_pages,
                ),
                encoding="utf-8",
            )

        rules_count = int(repo.get_status()["eyd_rules_count"])
        repo.record_sync_run(
            {
                "started_at": started_at,
                "finished_at": finished_at,
                "status": status,
                "pages_checked": pages_checked,
                "pages_added": len(added_pages),
                "pages_changed": len(changed_diffs),
                "pages_removed": len(removed_pages),
                "report_path": str(report_path) if report_path is not None else None,
                "error_message": None,
            }
        )

        if has_changes:
            _dispatch_notification(
                notify,
                notifier,
                "kaidah-id: EYD V updated",
                (
                    f"Added {len(added_pages)}, changed {len(changed_diffs)}, "
                    f"removed {len(removed_pages)} pages. Report: {report_path}"
                ),
            )

        return SyncResult(
            status=status,
            pages_checked=pages_checked,
            pages_added=len(added_pages),
            pages_changed=len(changed_diffs),
            pages_removed=len(removed_pages),
            rules_count=rules_count,
            report_path=report_path,
            started_at=started_at,
            finished_at=finished_at,
            added_slugs=tuple(page["slug"] for page, _ in added_pages),
            changed_slugs=tuple(page["slug"] for page, _ in changed_diffs),
            removed_slugs=tuple(removed_slugs),
            error_message=None,
        )
    except Exception as exc:
        finished_at = _utc_now_iso()
        error_message = str(exc) or type(exc).__name__
        report_path = None
        try:
            reports_dir.mkdir(parents=True, exist_ok=True)
            report_path = reports_dir / f"{report_date}-sync.md"
            report_path.write_text(
                _build_error_report(
                    report_date=report_date,
                    started_at=started_at,
                    finished_at=finished_at,
                    pages_checked=pages_checked,
                    error_message=error_message,
                ),
                encoding="utf-8",
            )
        except OSError:
            report_path = None

        rules_count = 0
        try:
            repo.record_sync_run(
                {
                    "started_at": started_at,
                    "finished_at": finished_at,
                    "status": "error",
                    "pages_checked": pages_checked,
                    "pages_added": 0,
                    "pages_changed": 0,
                    "pages_removed": 0,
                    "report_path": str(report_path)
                    if report_path is not None
                    else None,
                    "error_message": error_message,
                }
            )
            rules_count = int(repo.get_status()["eyd_rules_count"])
        except sqlite3.Error:
            rules_count = 0

        report_hint = f" (Report: {report_path})" if report_path is not None else ""
        _dispatch_notification(
            notify,
            notifier,
            "kaidah-id: EYD V sync failed",
            f"{error_message}{report_hint}",
        )
        return SyncResult(
            status="error",
            pages_checked=pages_checked,
            pages_added=0,
            pages_changed=0,
            pages_removed=0,
            rules_count=rules_count,
            report_path=report_path,
            started_at=started_at,
            finished_at=finished_at,
            error_message=error_message,
        )
