# Purpose: Line-preserving Markdown and plain-text parser producing style-aware IR blocks and spans.
# Data & Logic Flow: Normalizes newlines, skips YAML frontmatter and HTML comments, segments fenced code, display math, headings, blockquotes, lists, tables, and paragraphs while recording 1-based line locators, and lexes inline formatting, code, math, and links into aligned Spans.
# Key Components: parse_markdown, _parse_md_inline

from __future__ import annotations

import re

from kaidah_id.parsers.ir import Block, Document, Locator, Span, align_spans

_ATX_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_TRAILING_HASHES_RE = re.compile(r"[ \t]+#+$")
_SETEXT_UNDERLINE_RE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_THEMATIC_BREAK_RE = re.compile(
    r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$"
)
_REF_LINK_DEF_RE = re.compile(r"^ {0,3}\[[^\]]+\]:[ \t]*\S+")
_BLOCKQUOTE_RE = re.compile(r"^ {0,3}>[ \t]?(.*)$")
_LIST_ITEM_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+(.*)$")
_TABLE_SEP_RE = re.compile(
    r"^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)*\|?[ \t]*$"
)
_YAML_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+[ \t]*:")
_URL_LIKE_RE = re.compile(r"^(?:https?://|ftp://|mailto:|www\.)", re.IGNORECASE)
_BARE_URL_RE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
_AUTOLINK_RE = re.compile(r"<((?:https?://|ftp://|mailto:)[^>\s]+)>", re.IGNORECASE)
_HTML_INLINE_TAG_RE = re.compile(
    r"<(em|i|strong|b|code|a)(?:\s[^>]*)?>(.*?)</\1>",
    re.IGNORECASE | re.DOTALL,
)
_ESCAPABLE_CHARS = frozenset(r"\`*_{}[]()#+-.!$|<>~")
_URL_TRAILING_PUNCT = ".,;:!?'\")]}"


def _consume_yaml_frontmatter(lines: list[str]) -> int:
    """Return the starting line index after valid YAML frontmatter, or 0 if absent."""
    if not lines or lines[0].strip() != "---":
        return 0
    for idx in range(1, len(lines)):
        marker = lines[idx].strip()
        if marker in {"---", "..."}:
            interior = lines[1:idx]
            if not interior:
                return idx + 1
            if any(_YAML_KEY_RE.match(line) for line in interior):
                return idx + 1
            return 0
    return 0


def _is_fence_open(line: str) -> tuple[str, int] | None:
    """Return (fence_char, fence_len) if line opens a fenced code block."""
    match = _FENCE_OPEN_RE.match(line)
    if not match:
        return None
    fence = match.group(1)
    info = match.group(2)
    if fence[0] == "`" and "`" in info:
        return None
    return fence[0], len(fence)


def _is_fence_close(line: str, fence_char: str, fence_len: int) -> bool:
    """Return True if line closes an open fenced code block."""
    stripped = line.lstrip(" ")
    leading_spaces = len(line) - len(stripped)
    if leading_spaces > 3:
        return False
    core = stripped.rstrip(" \t")
    return len(core) >= fence_len and all(ch == fence_char for ch in core)


def _is_table_header(lines: list[str], idx: int) -> bool:
    """Return True if lines[idx] and lines[idx + 1] form a GFM pipe table header."""
    if idx + 1 >= len(lines):
        return False
    header = lines[idx]
    separator = lines[idx + 1]
    if "|" not in header or "|" not in separator:
        return False
    return bool(_TABLE_SEP_RE.match(separator))


def _split_table_row(line: str) -> list[str]:
    """Split a Markdown pipe-table row into cell strings, respecting code and escapes."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith(r"\|"):
        stripped = stripped[:-1]

    cells: list[str] = []
    buf: list[str] = []
    i = 0
    in_code = False
    n = len(stripped)
    while i < n:
        ch = stripped[i]
        if ch == "\\" and i + 1 < n and stripped[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "`":
            in_code = not in_code
            buf.append(ch)
            i += 1
            continue
        if ch == "|" and not in_code:
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _is_single_line_display_math(stripped: str) -> bool:
    """Return True if stripped is a standalone single-line $$...$$ display math block."""
    return (
        stripped.startswith("$$")
        and len(stripped) >= 4
        and stripped.endswith("$$")
        and "$$" not in stripped[2:-2]
    )


def _is_multiline_display_math_open(stripped: str) -> bool:
    """Return True if stripped opens a multi-line $$ display math block."""
    return stripped.startswith("$$") and "$$" not in stripped[2:]


def _is_block_starter(lines: list[str], idx: int) -> bool:
    """Return True if lines[idx] begins a distinct block-level Markdown construct."""
    line = lines[idx]
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.startswith("<!--"):
        return True
    if _is_fence_open(line) is not None:
        return True
    if _is_single_line_display_math(stripped) or _is_multiline_display_math_open(
        stripped
    ):
        return True
    if _ATX_HEADING_RE.match(line):
        return True
    if _THEMATIC_BREAK_RE.match(line):
        return True
    if _REF_LINK_DEF_RE.match(line):
        return True
    if _BLOCKQUOTE_RE.match(line):
        return True
    if _LIST_ITEM_RE.match(line):
        return True
    if _is_table_header(lines, idx):
        return True
    return False


def _find_matching_bracket(text: str, open_idx: int) -> int:
    """Return index of the ']' matching '[' at open_idx, respecting inline code."""
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            tick_end = i
            while tick_end < n and text[tick_end] == "`":
                tick_end += 1
            tick_len = tick_end - i
            close_pos = _find_closing_backticks(text, tick_end, tick_len)
            if close_pos != -1:
                i = close_pos + tick_len
                continue
            i = tick_end
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _find_matching_paren(text: str, open_idx: int) -> int:
    """Return index of the ')' matching '(' at open_idx for Markdown link targets."""
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _find_closing_backticks(text: str, start: int, tick_len: int) -> int:
    """Find the first exact-length backtick run at or after start."""
    i = start
    n = len(text)
    while i < n:
        if text[i] == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            if j - i == tick_len:
                return i
            i = j
            continue
        i += 1
    return -1


def _find_closing_inline_math(text: str, start: int) -> int:
    """Find closing single '$' for inline math, rejecting currency patterns."""
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "$":
            if i + 1 < n and text[i + 1] == "$":
                i += 2
                continue
            prev_ch = text[i - 1]
            next_ch = text[i + 1] if i + 1 < n else ""
            if not prev_ch.isspace() and not next_ch.isdigit():
                return i
        i += 1
    return -1


def _find_closing_delim(text: str, start: int, delim: str) -> int:
    """Find a matching emphasis delimiter run, skipping code and escapes.

    Multi-character openers may close with a longer run. The returned position
    points at the final delimiter-length slice, leaving any leading delimiters
    available to a nested span.
    """
    dlen = len(delim)
    dchar = delim[0]
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            tick_end = i
            while tick_end < n and text[tick_end] == "`":
                tick_end += 1
            close_tick = _find_closing_backticks(text, tick_end, tick_end - i)
            if close_tick != -1:
                i = close_tick + (tick_end - i)
                continue
            i = tick_end
            continue
        if ch == dchar:
            run_end = i
            while run_end < n and text[run_end] == dchar:
                run_end += 1
            run_len = run_end - i
            prev_ch = text[i - 1] if i > 0 else ""
            next_ch = text[run_end] if run_end < n else ""
            can_close = run_len == dlen or (dlen > 1 and run_len > dlen)
            if can_close and not prev_ch.isspace():
                if dchar == "_" and next_ch.isalnum():
                    i = run_end
                    continue
                return i + (run_len - dlen)
            i = run_end
            continue
        i += 1
    return -1


def _parse_md_inline(
    text: str,
    *,
    italic: bool = False,
    bold: bool = False,
    link: bool = False,
    quote: bool = False,
) -> list[Span]:
    """Lex Markdown inline syntax into style-tagged Spans."""
    spans: list[Span] = []
    buf: list[str] = []
    i = 0
    n = len(text)

    def flush() -> None:
        if buf:
            spans.append(
                Span(
                    text="".join(buf),
                    italic=italic,
                    bold=bold,
                    link=link,
                    quote=quote,
                )
            )
            buf.clear()

    while i < n:
        ch = text[i]

        # 1. Backslash escape
        if ch == "\\" and i + 1 < n and text[i + 1] in _ESCAPABLE_CHARS:
            buf.append(text[i + 1])
            i += 2
            continue

        # 2. Inline HTML comment
        if ch == "<" and text.startswith("<!--", i):
            end_comment = text.find("-->", i + 4)
            if end_comment != -1:
                next_pos = end_comment + 3
                if (
                    buf
                    and buf[-1].endswith(" ")
                    and next_pos < n
                    and text[next_pos] == " "
                ):
                    next_pos += 1
                i = next_pos
                continue

        # 3. Inline code span (`...`)
        if ch == "`":
            tick_end = i
            while tick_end < n and text[tick_end] == "`":
                tick_end += 1
            tick_len = tick_end - i
            close_pos = _find_closing_backticks(text, tick_end, tick_len)
            if close_pos != -1:
                flush()
                code_body = text[tick_end:close_pos]
                if (
                    len(code_body) >= 2
                    and code_body.startswith(" ")
                    and code_body.endswith(" ")
                    and code_body.strip()
                ):
                    code_body = code_body[1:-1]
                spans.append(
                    Span(
                        text=code_body,
                        italic=italic,
                        bold=bold,
                        code=True,
                        link=link,
                        quote=quote,
                    )
                )
                i = close_pos + tick_len
                continue
            buf.append(text[i:tick_end])
            i = tick_end
            continue

        # 4. Inline math ($$...$$ or $...$)
        if ch == "$":
            if text.startswith("$$", i):
                end_math = text.find("$$", i + 2)
                if end_math != -1 and text[i + 2 : end_math].strip():
                    flush()
                    spans.append(
                        Span(
                            text=text[i + 2 : end_math].strip(),
                            italic=italic,
                            bold=bold,
                            math=True,
                            link=link,
                            quote=quote,
                        )
                    )
                    i = end_math + 2
                    continue
            elif i + 1 < n and not text[i + 1].isspace():
                end_math = _find_closing_inline_math(text, i + 1)
                if end_math != -1 and text[i + 1 : end_math]:
                    flush()
                    spans.append(
                        Span(
                            text=text[i + 1 : end_math],
                            italic=italic,
                            bold=bold,
                            math=True,
                            link=link,
                            quote=quote,
                        )
                    )
                    i = end_math + 1
                    continue

        # 5. Autolink (<https://...>) and inline HTML formatting tags
        if ch == "<":
            auto_match = _AUTOLINK_RE.match(text, i)
            if auto_match:
                flush()
                spans.append(
                    Span(
                        text=auto_match.group(1),
                        italic=italic,
                        bold=bold,
                        code=True,
                        link=True,
                        quote=quote,
                    )
                )
                i = auto_match.end()
                continue

            tag_match = _HTML_INLINE_TAG_RE.match(text, i)
            if tag_match:
                tag_name = tag_match.group(1).lower()
                inner = tag_match.group(2)
                flush()
                if tag_name == "code":
                    spans.append(
                        Span(
                            text=inner,
                            italic=italic,
                            bold=bold,
                            code=True,
                            link=link,
                            quote=quote,
                        )
                    )
                elif tag_name in {"em", "i"}:
                    spans.extend(
                        _parse_md_inline(
                            inner,
                            italic=True,
                            bold=bold,
                            link=link,
                            quote=quote,
                        )
                    )
                elif tag_name in {"strong", "b"}:
                    spans.extend(
                        _parse_md_inline(
                            inner,
                            italic=italic,
                            bold=True,
                            link=link,
                            quote=quote,
                        )
                    )
                elif tag_name == "a":
                    if _URL_LIKE_RE.match(inner.strip()):
                        spans.append(
                            Span(
                                text=inner.strip(),
                                italic=italic,
                                bold=bold,
                                code=True,
                                link=True,
                                quote=quote,
                            )
                        )
                    else:
                        spans.extend(
                            _parse_md_inline(
                                inner,
                                italic=italic,
                                bold=bold,
                                link=True,
                                quote=quote,
                            )
                        )
                i = tag_match.end()
                continue

        # 6. Images ![alt](url) and Links [text](url) / [text][ref]
        if (ch == "!" and i + 1 < n and text[i + 1] == "[") or ch == "[":
            is_image = ch == "!"
            bracket_start = i + 1 if is_image else i
            bracket_end = _find_matching_bracket(text, bracket_start)
            if bracket_end != -1:
                label = text[bracket_start + 1 : bracket_end]
                after = bracket_end + 1
                consumed_end = -1
                if after < n and text[after] == "(":
                    paren_end = _find_matching_paren(text, after)
                    if paren_end != -1:
                        consumed_end = paren_end + 1
                elif after < n and text[after] == "[":
                    ref_end = text.find("]", after + 1)
                    if ref_end != -1:
                        consumed_end = ref_end + 1
                if consumed_end != -1:
                    flush()
                    if is_image:
                        if label:
                            spans.extend(
                                _parse_md_inline(
                                    label,
                                    italic=italic,
                                    bold=bold,
                                    link=link,
                                    quote=quote,
                                )
                            )
                    elif _URL_LIKE_RE.match(label.strip()):
                        spans.append(
                            Span(
                                text=label.strip(),
                                italic=italic,
                                bold=bold,
                                code=True,
                                link=True,
                                quote=quote,
                            )
                        )
                    else:
                        spans.extend(
                            _parse_md_inline(
                                label,
                                italic=italic,
                                bold=bold,
                                link=True,
                                quote=quote,
                            )
                        )
                    i = consumed_end
                    continue

        # 7. Bare URL in prose
        if ch in {"h", "H"} and (i == 0 or text[i - 1] in " \t([\"'"):
            url_match = _BARE_URL_RE.match(text, i)
            if url_match:
                raw_url = url_match.group(0)
                trimmed = raw_url.rstrip(_URL_TRAILING_PUNCT)
                if trimmed:
                    flush()
                    spans.append(
                        Span(
                            text=trimmed,
                            italic=italic,
                            bold=bold,
                            code=True,
                            link=True,
                            quote=quote,
                        )
                    )
                    i += len(trimmed)
                    continue

        # 8. Emphasis / Bold delimiters (*, **, ***, _, __, ___)
        if ch in {"*", "_"}:
            run_end = i
            while run_end < n and text[run_end] == ch:
                run_end += 1
            run_len = run_end - i
            if run_len <= 3:
                prev_ch = text[i - 1] if i > 0 else ""
                next_ch = text[run_end] if run_end < n else ""
                can_open = bool(next_ch) and not next_ch.isspace()
                if ch == "_" and prev_ch.isalnum():
                    can_open = False
                if can_open:
                    delim = ch * run_len
                    close_pos = _find_closing_delim(text, run_end, delim)
                    if close_pos != -1 and close_pos > run_end:
                        flush()
                        inner = text[run_end:close_pos]
                        spans.extend(
                            _parse_md_inline(
                                inner,
                                italic=italic or run_len in {1, 3},
                                bold=bold or run_len in {2, 3},
                                link=link,
                                quote=quote,
                            )
                        )
                        i = close_pos + run_len
                        continue
            buf.append(text[i:run_end])
            i = run_end
            continue

        buf.append(ch)
        i += 1

    flush()
    return spans


def _build_inline_spans(text: str) -> tuple[Span, ...]:
    """Parse Markdown inline text and return merged, offset-aligned Spans."""
    return align_spans(_parse_md_inline(text), merge_adjacent=True)


def parse_markdown(
    text: str,
    file_path: str,
    *,
    format_name: str = "markdown",
) -> Document:
    """Parse Markdown or plain-text content into a line-preserving style-aware Document."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    total_lines = len(lines)

    idx = _consume_yaml_frontmatter(lines)
    blocks: list[Block] = []
    current_section = ""

    while idx < total_lines:
        raw_line = lines[idx]
        stripped = raw_line.strip()
        line_no = idx + 1

        if not stripped:
            idx += 1
            continue

        # Block-level HTML comment
        if stripped.startswith("<!--"):
            end_pos = raw_line.find("-->")
            if end_pos != -1:
                remainder = raw_line[end_pos + 3 :].strip()
                idx += 1
                if remainder:
                    spans = _build_inline_spans(remainder)
                    if spans:
                        blocks.append(
                            Block(
                                kind="paragraph",
                                locator=Locator(file_path=file_path, line=line_no),
                                spans=spans,
                                section_title=current_section,
                            )
                        )
                continue
            idx += 1
            while idx < total_lines and "-->" not in lines[idx]:
                idx += 1
            if idx < total_lines:
                idx += 1
            continue

        # Fenced code block (``` or ~~~)
        fence = _is_fence_open(raw_line)
        if fence is not None:
            fence_char, fence_len = fence
            code_lines: list[str] = []
            idx += 1
            while idx < total_lines and not _is_fence_close(
                lines[idx], fence_char, fence_len
            ):
                code_lines.append(lines[idx])
                idx += 1
            if idx < total_lines:
                idx += 1
            body = "\n".join(code_lines)
            code_spans = (Span(text=body, code=True),) if body else ()
            blocks.append(
                Block(
                    kind="code_block",
                    locator=Locator(file_path=file_path, line=line_no),
                    spans=code_spans,
                    section_title=current_section,
                    skip_audit=True,
                    skip_reason="code_block",
                )
            )
            continue

        # Display math block ($$ ... $$)
        if _is_single_line_display_math(stripped):
            math_body = stripped[2:-2].strip()
            math_spans = (Span(text=math_body, math=True),) if math_body else ()
            blocks.append(
                Block(
                    kind="code_block",
                    locator=Locator(file_path=file_path, line=line_no),
                    spans=math_spans,
                    section_title=current_section,
                    skip_audit=True,
                    skip_reason="code_block",
                )
            )
            idx += 1
            continue

        if _is_multiline_display_math_open(stripped):
            scan = idx + 1
            math_lines: list[str] = []
            if len(stripped) > 2:
                math_lines.append(stripped[2:].strip())
            found_close = False
            while scan < total_lines:
                candidate = lines[scan].strip()
                if candidate.endswith("$$"):
                    prefix = candidate[:-2].strip()
                    if prefix:
                        math_lines.append(prefix)
                    found_close = True
                    scan += 1
                    break
                math_lines.append(lines[scan])
                scan += 1
            if found_close:
                math_body = "\n".join(math_lines).strip()
                math_spans = (Span(text=math_body, math=True),) if math_body else ()
                blocks.append(
                    Block(
                        kind="code_block",
                        locator=Locator(file_path=file_path, line=line_no),
                        spans=math_spans,
                        section_title=current_section,
                        skip_audit=True,
                        skip_reason="code_block",
                    )
                )
                idx = scan
                continue

        # ATX Heading
        heading_match = _ATX_HEADING_RE.match(raw_line)
        if heading_match:
            level = len(heading_match.group(1))
            raw_title = (heading_match.group(2) or "").strip()
            clean_title = _TRAILING_HASHES_RE.sub("", raw_title).strip()
            spans = _build_inline_spans(clean_title)
            heading_plain = "".join(s.text for s in spans).strip()
            current_section = heading_plain
            blocks.append(
                Block(
                    kind="heading",
                    locator=Locator(file_path=file_path, line=line_no),
                    spans=spans,
                    heading_level=level,
                    section_title=heading_plain,
                )
            )
            idx += 1
            continue

        # Thematic break or reference link definition
        if _THEMATIC_BREAK_RE.match(raw_line) or _REF_LINK_DEF_RE.match(raw_line):
            idx += 1
            continue

        # Blockquote
        quote_match = _BLOCKQUOTE_RE.match(raw_line)
        if quote_match:
            quote_lines: list[str] = []
            quote_start_line = line_no
            while idx < total_lines:
                qm = _BLOCKQUOTE_RE.match(lines[idx])
                if not qm:
                    break
                inner = qm.group(1).strip()
                if not inner:
                    if quote_lines:
                        spans = _build_inline_spans(" ".join(quote_lines))
                        if spans:
                            blocks.append(
                                Block(
                                    kind="quote_block",
                                    locator=Locator(
                                        file_path=file_path, line=quote_start_line
                                    ),
                                    spans=spans,
                                    section_title=current_section,
                                )
                            )
                        quote_lines = []
                    idx += 1
                    quote_start_line = idx + 1
                    continue
                if not quote_lines:
                    quote_start_line = idx + 1
                quote_lines.append(inner)
                idx += 1
            if quote_lines:
                spans = _build_inline_spans(" ".join(quote_lines))
                if spans:
                    blocks.append(
                        Block(
                            kind="quote_block",
                            locator=Locator(file_path=file_path, line=quote_start_line),
                            spans=spans,
                            section_title=current_section,
                        )
                    )
            continue

        # List item
        list_match = _LIST_ITEM_RE.match(raw_line)
        if list_match:
            item_lines = [list_match.group(1).strip()]
            idx += 1
            while idx < total_lines:
                next_line = lines[idx]
                if not next_line.strip() or _is_block_starter(lines, idx):
                    break
                if next_line.startswith((" ", "\t")):
                    item_lines.append(next_line.strip())
                    idx += 1
                    continue
                break
            spans = _build_inline_spans(" ".join(item_lines))
            if spans:
                blocks.append(
                    Block(
                        kind="list_item",
                        locator=Locator(file_path=file_path, line=line_no),
                        spans=spans,
                        section_title=current_section,
                    )
                )
            continue

        # GFM Pipe Table
        if _is_table_header(lines, idx):
            for cell in _split_table_row(raw_line):
                if not cell:
                    continue
                spans = _build_inline_spans(cell)
                if spans:
                    blocks.append(
                        Block(
                            kind="table_cell",
                            locator=Locator(file_path=file_path, line=line_no),
                            spans=spans,
                            section_title=current_section,
                        )
                    )
            idx += 2  # Skip separator row
            while idx < total_lines:
                row_line = lines[idx]
                if not row_line.strip() or "|" not in row_line:
                    break
                if _is_fence_open(row_line) is not None or _ATX_HEADING_RE.match(
                    row_line
                ):
                    break
                row_line_no = idx + 1
                for cell in _split_table_row(row_line):
                    if not cell:
                        continue
                    spans = _build_inline_spans(cell)
                    if spans:
                        blocks.append(
                            Block(
                                kind="table_cell",
                                locator=Locator(file_path=file_path, line=row_line_no),
                                spans=spans,
                                section_title=current_section,
                            )
                        )
                idx += 1
            continue

        # Setext heading (single prose line followed by === or ---)
        if idx + 1 < total_lines and _SETEXT_UNDERLINE_RE.match(lines[idx + 1]):
            underline_char = lines[idx + 1].strip()[0]
            level = 1 if underline_char == "=" else 2
            spans = _build_inline_spans(stripped)
            heading_plain = "".join(s.text for s in spans).strip()
            current_section = heading_plain
            blocks.append(
                Block(
                    kind="heading",
                    locator=Locator(file_path=file_path, line=line_no),
                    spans=spans,
                    heading_level=level,
                    section_title=heading_plain,
                )
            )
            idx += 2
            continue

        # Paragraph
        para_lines = [stripped]
        idx += 1
        while idx < total_lines and not _is_block_starter(lines, idx):
            para_lines.append(lines[idx].strip())
            idx += 1
        spans = _build_inline_spans(" ".join(para_lines))
        if spans:
            blocks.append(
                Block(
                    kind="paragraph",
                    locator=Locator(file_path=file_path, line=line_no),
                    spans=spans,
                    section_title=current_section,
                )
            )

    return Document(
        file_path=file_path,
        format_name=format_name,
        blocks=tuple(blocks),
    )
