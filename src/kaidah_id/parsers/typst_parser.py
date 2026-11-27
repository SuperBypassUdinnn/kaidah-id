# Purpose: Line-preserving Typst (.typ) parser producing style-aware IR blocks and spans.
# Data & Logic Flow: Strips // and nested /* */ comments while preserving raw blocks and line numbers, skips #import/#set/#show/#let directives and layout calls, extracts headings, captions, lists, code/math blocks, and paragraphs, and lexes Typst inline formatting (_italic_, #emph, *bold*, #strong, raw, math, @citations, #link) into aligned Spans.
# Key Components: parse_typst, _strip_typst_comments, _parse_typst_inline

from __future__ import annotations

import re

from kaidah_id.parsers.ir import Block, Document, Locator, Span, align_spans

_DIRECTIVE_RE = re.compile(r"^[ \t]*#(import|set|show|let|include)\b")
_HEADING_RE = re.compile(r"^[ \t]*(=+)[ \t]+(.*)$")
_LIST_ITEM_RE = re.compile(r"^[ \t]*[-+][ \t]+(.*)$")
_RAW_FENCE_RE = re.compile(r"^[ \t]*(`{3,})(.*)$")
_TRAILING_LABEL_RE = re.compile(r"[ \t]*<[A-Za-z_][A-Za-z0-9_.:-]*>[ \t]*$")
_INLINE_LABEL_RE = re.compile(r"<([A-Za-z_][A-Za-z0-9_.:-]*)>")
_CITATION_RE = re.compile(r"@([A-Za-z_][A-Za-z0-9_.:-]*)")
_FUNC_CALL_RE = re.compile(r"#([A-Za-z_][A-Za-z0-9_.-]*)")
_BARE_URL_RE = re.compile(r"https?://[^\s<>\[\]()]+", re.IGNORECASE)
_URL_LIKE_RE = re.compile(r"^(?:https?://|ftp://|mailto:|www\.)", re.IGNORECASE)
_HEADING_LEVEL_ARG_RE = re.compile(r"\blevel\s*:\s*(\d+)")
_CAPTION_KEY_RE = re.compile(r"\bcaption\s*:\s*")

_SKIP_BLOCK_CALLS = frozenset(
    {
        "pagebreak",
        "colbreak",
        "linebreak",
        "outline",
        "bibliography",
        "v",
        "h",
        "place",
        "counter",
        "state",
        "context",
        "metadata",
        "numbering",
        "image",
        "line",
        "parbreak",
    }
)
_INLINE_WRAPPER_CALLS = frozenset(
    {
        "underline",
        "smallcaps",
        "text",
        "highlight",
        "box",
        "block",
        "align",
        "pad",
        "strike",
        "overline",
        "sub",
        "super",
        "footnote",
    }
)
_ESCAPABLE_CHARS = frozenset(r"\_*$#@[]()<>/~\"`")
_URL_TRAILING_PUNCT = ".,;:!?'\")]}"


def _find_closing_backticks(text: str, start: int, tick_len: int) -> int:
    """Find closing backtick run matching tick_len (or >= tick_len for fenced raw)."""
    i = start
    n = len(text)
    while i < n:
        if text[i] == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            run = j - i
            if (tick_len >= 3 and run >= tick_len) or (
                tick_len < 3 and run == tick_len
            ):
                return i
            i = j
            continue
        i += 1
    return -1


def _find_same_line_string_end(text: str, quote_idx: int) -> int:
    """Return index of matching closing '"' on the same line, or -1."""
    i = quote_idx + 1
    n = len(text)
    while i < n and text[i] != "\n":
        if text[i] == "\\" and i + 1 < n and text[i + 1] != "\n":
            i += 2
            continue
        if text[i] == '"':
            return i
        i += 1
    return -1


def _strip_typst_comments(text: str) -> str:
    """Strip // and nested /* */ comments while preserving raw spans and newline count."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]

        # Backslash escape
        if ch == "\\" and i + 1 < n and text[i + 1] != "\n":
            out.append(text[i : i + 2])
            i += 2
            continue

        # Raw code spans/blocks: preserve verbatim
        if ch == "`":
            j = i
            while j < n and text[j] == "`":
                j += 1
            tick_len = j - i
            close_pos = _find_closing_backticks(text, j, tick_len)
            if close_pos != -1:
                end_pos = close_pos
                while end_pos < n and text[end_pos] == "`":
                    end_pos += 1
                out.append(text[i:end_pos])
                i = end_pos
                continue
            out.append(text[i:j])
            i = j
            continue

        # Same-line quoted string: protect // and /* inside strings
        if ch == '"':
            close_q = _find_same_line_string_end(text, i)
            if close_q != -1:
                out.append(text[i : close_q + 1])
                i = close_q + 1
                continue
            out.append(ch)
            i += 1
            continue

        # Nested block comment /* ... */
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if text[i] == "\n":
                    out.append("\n")
                    i += 1
                elif text[i] == "/" and i + 1 < n and text[i + 1] == "*":
                    depth += 1
                    i += 2
                elif text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            continue

        # Line comment // ... (exclude URL schemes such as https://)
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            prev_ch = text[i - 1] if i > 0 else ""
            if prev_ch != ":":
                i += 2
                while i < n and text[i] != "\n":
                    i += 1
                continue

        out.append(ch)
        i += 1

    return "".join(out)


def _update_delim_depths(
    line: str, paren: int, bracket: int, brace: int
) -> tuple[int, int, int]:
    """Advance delimiter nesting depths across one Typst code line."""
    i = 0
    n = len(line)
    in_string = False
    while i < n:
        ch = line[i]
        if in_string:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == '"' and bracket == 0:
            in_string = True
        elif ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        elif ch == "{":
            brace += 1
        elif ch == "}":
            brace = max(0, brace - 1)
        i += 1
    return paren, bracket, brace


def _consume_balanced_lines(lines: list[str], start_idx: int) -> int:
    """Consume a single- or multi-line Typst directive/call until delimiters balance."""
    paren = 0
    bracket = 0
    brace = 0
    idx = start_idx
    total = len(lines)
    while idx < total:
        line = lines[idx]
        paren, bracket, brace = _update_delim_depths(line, paren, bracket, brace)
        idx += 1
        stripped = line.rstrip()
        continues = stripped.endswith(("=", "=>", ":", ","))
        if paren == 0 and bracket == 0 and brace == 0 and not continues:
            break
    return idx


def _find_balanced_group(text: str, open_idx: int, open_ch: str, close_ch: str) -> int:
    """Find the matching close_ch for open_ch at open_idx, respecting strings and escapes."""
    depth = 0
    i = open_idx
    n = len(text)
    in_string = False
    while i < n:
        ch = text[i]
        if in_string:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == '"' and open_ch != "[":
            in_string = True
            i += 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _extract_first_string_literal(arg_text: str) -> str | None:
    """Extract the first double-quoted string literal from a Typst argument list."""
    start = arg_text.find('"')
    if start == -1:
        return None
    out: list[str] = []
    i = start + 1
    n = len(arg_text)
    while i < n:
        ch = arg_text[i]
        if ch == "\\" and i + 1 < n:
            out.append(arg_text[i + 1])
            i += 2
            continue
        if ch == '"':
            return "".join(out)
        out.append(ch)
        i += 1
    return None


def _find_closing_typst_delim(text: str, start: int, delim: str) -> int:
    """Find matching single-character Typst delimiter (_ or *), skipping raw and math."""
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
        if ch == "$":
            close_math = text.find("$", i + 1)
            if close_math != -1:
                i = close_math + 1
                continue
        if ch == delim:
            prev_ch = text[i - 1] if i > 0 else ""
            next_ch = text[i + 1] if i + 1 < n else ""
            if not prev_ch.isspace():
                if delim == "_" and next_ch.isalnum():
                    i += 1
                    continue
                return i
        i += 1
    return -1


def _parse_typst_inline(
    text: str,
    *,
    italic: bool = False,
    bold: bool = False,
    link: bool = False,
    quote: bool = False,
) -> list[Span]:
    """Lex Typst inline markup into style-tagged Spans."""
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
        if ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt in _ESCAPABLE_CHARS:
                buf.append(nxt)
                i += 2
                continue
            if nxt.isspace():
                buf.append(" ")
                i += 2
                continue

        # 2. Inline raw code (`...`)
        if ch == "`":
            tick_end = i
            while tick_end < n and text[tick_end] == "`":
                tick_end += 1
            tick_len = tick_end - i
            close_pos = _find_closing_backticks(text, tick_end, tick_len)
            if close_pos != -1:
                flush()
                code_body = text[tick_end:close_pos]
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

        # 3. Inline math ($...$)
        if ch == "$":
            j = i + 1
            end_math = -1
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == "$":
                    end_math = j
                    break
                j += 1
            if end_math != -1:
                inner_math = text[i + 1 : end_math].strip()
                flush()
                if inner_math:
                    spans.append(
                        Span(
                            text=inner_math,
                            italic=italic,
                            bold=bold,
                            math=True,
                            link=link,
                            quote=quote,
                        )
                    )
                i = end_math + 1
                continue

        # 4. Typst function calls (#emph[...], #strong[...], #link(...)[...], etc.)
        if ch == "#":
            call_match = _FUNC_CALL_RE.match(text, i)
            if call_match:
                func_name = call_match.group(1)
                pos = call_match.end()
                arg_text: str | None = None
                content_text: str | None = None

                if pos < n and text[pos] == "(":
                    paren_end = _find_balanced_group(text, pos, "(", ")")
                    if paren_end != -1:
                        arg_text = text[pos + 1 : paren_end]
                        pos = paren_end + 1
                if pos < n and text[pos] == "[":
                    bracket_end = _find_balanced_group(text, pos, "[", "]")
                    if bracket_end != -1:
                        content_text = text[pos + 1 : bracket_end]
                        pos = bracket_end + 1

                if func_name == "emph":
                    flush()
                    inner = (
                        content_text
                        if content_text is not None
                        else (_extract_first_string_literal(arg_text or "") or "")
                    )
                    if inner:
                        spans.extend(
                            _parse_typst_inline(
                                inner,
                                italic=True,
                                bold=bold,
                                link=link,
                                quote=quote,
                            )
                        )
                    i = pos
                    continue

                if func_name == "strong":
                    flush()
                    inner = (
                        content_text
                        if content_text is not None
                        else (_extract_first_string_literal(arg_text or "") or "")
                    )
                    if inner:
                        spans.extend(
                            _parse_typst_inline(
                                inner,
                                italic=italic,
                                bold=True,
                                link=link,
                                quote=quote,
                            )
                        )
                    i = pos
                    continue

                if func_name == "quote":
                    flush()
                    inner = (
                        content_text
                        if content_text is not None
                        else (_extract_first_string_literal(arg_text or "") or "")
                    )
                    if inner:
                        spans.extend(
                            _parse_typst_inline(
                                inner,
                                italic=italic,
                                bold=bold,
                                link=link,
                                quote=True,
                            )
                        )
                    i = pos
                    continue

                if func_name == "link":
                    flush()
                    if content_text is not None:
                        if _URL_LIKE_RE.match(content_text.strip()):
                            spans.append(
                                Span(
                                    text=content_text.strip(),
                                    italic=italic,
                                    bold=bold,
                                    code=True,
                                    link=True,
                                    quote=quote,
                                )
                            )
                        else:
                            spans.extend(
                                _parse_typst_inline(
                                    content_text,
                                    italic=italic,
                                    bold=bold,
                                    link=True,
                                    quote=quote,
                                )
                            )
                    elif arg_text is not None:
                        url_str = _extract_first_string_literal(arg_text)
                        if url_str:
                            spans.append(
                                Span(
                                    text=url_str,
                                    italic=italic,
                                    bold=bold,
                                    code=True,
                                    link=True,
                                    quote=quote,
                                )
                            )
                    i = pos
                    continue

                if func_name == "raw":
                    flush()
                    raw_val = (
                        content_text
                        if content_text is not None
                        else (_extract_first_string_literal(arg_text or "") or "")
                    )
                    if raw_val:
                        spans.append(
                            Span(
                                text=raw_val,
                                italic=italic,
                                bold=bold,
                                code=True,
                                link=link,
                                quote=quote,
                            )
                        )
                    i = pos
                    continue

                if func_name in {"cite", "ref"}:
                    flush()
                    token = text[i:pos]
                    spans.append(
                        Span(
                            text=token,
                            italic=italic,
                            bold=bold,
                            code=True,
                            link=link,
                            quote=quote,
                        )
                    )
                    i = pos
                    continue

                if func_name in _INLINE_WRAPPER_CALLS and content_text is not None:
                    flush()
                    spans.extend(
                        _parse_typst_inline(
                            content_text,
                            italic=italic,
                            bold=bold,
                            link=link,
                            quote=quote,
                        )
                    )
                    i = pos
                    continue

                if func_name in _SKIP_BLOCK_CALLS:
                    i = pos
                    continue

                if content_text is not None:
                    flush()
                    spans.extend(
                        _parse_typst_inline(
                            content_text,
                            italic=italic,
                            bold=bold,
                            link=link,
                            quote=quote,
                        )
                    )
                    i = pos
                    continue

                # Unrecognized inline code expression (e.g. #sym.arrow or #var)
                flush()
                spans.append(
                    Span(
                        text=text[i:pos],
                        italic=italic,
                        bold=bold,
                        code=True,
                        link=link,
                        quote=quote,
                    )
                )
                i = pos
                continue

        # 5. Typst @citation / @reference token
        if ch == "@" and (i == 0 or not text[i - 1].isalnum()):
            cite_match = _CITATION_RE.match(text, i)
            if cite_match:
                raw_cite = cite_match.group(0).rstrip(".:")
                if len(raw_cite) > 1:
                    flush()
                    spans.append(
                        Span(
                            text=raw_cite,
                            italic=italic,
                            bold=bold,
                            code=True,
                            link=link,
                            quote=quote,
                        )
                    )
                    i += len(raw_cite)
                    continue

        # 6. Inline Typst <label>
        if ch == "<":
            label_match = _INLINE_LABEL_RE.match(text, i)
            if label_match:
                i = label_match.end()
                continue

        # 7. Bare URL
        if ch in {"h", "H"} and (i == 0 or text[i - 1] in " \t([\"'"):
            url_match = _BARE_URL_RE.match(text, i)
            if url_match:
                trimmed = url_match.group(0).rstrip(_URL_TRAILING_PUNCT)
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

        # 8. Typst emphasis (_italic_) and strong (*bold*)
        if ch in {"_", "*"}:
            prev_ch = text[i - 1] if i > 0 else ""
            next_ch = text[i + 1] if i + 1 < n else ""
            can_open = bool(next_ch) and not next_ch.isspace()
            if ch == "_" and prev_ch.isalnum():
                can_open = False
            if can_open:
                close_pos = _find_closing_typst_delim(text, i + 1, ch)
                if close_pos != -1 and close_pos > i + 1:
                    flush()
                    inner = text[i + 1 : close_pos]
                    spans.extend(
                        _parse_typst_inline(
                            inner,
                            italic=italic or ch == "_",
                            bold=bold or ch == "*",
                            link=link,
                            quote=quote,
                        )
                    )
                    i = close_pos + 1
                    continue

        buf.append(ch)
        i += 1

    flush()
    return spans


def _build_inline_spans(text: str) -> tuple[Span, ...]:
    """Parse Typst inline text and return merged, offset-aligned Spans."""
    return align_spans(_parse_typst_inline(text), merge_adjacent=True)


def _standalone_call_name(line: str) -> str | None:
    """Return the function name if a line begins with a standalone block-level #call."""
    stripped = line.lstrip()
    if not stripped.startswith("#"):
        return None
    match = _FUNC_CALL_RE.match(stripped)
    if not match:
        return None
    name = match.group(1)
    if name not in _SKIP_BLOCK_CALLS and name not in {"figure", "heading", "quote"}:
        return None

    pos = match.end()
    n = len(stripped)
    if pos < n and stripped[pos] == "(":
        paren_end = _find_balanced_group(stripped, pos, "(", ")")
        if paren_end == -1:
            return name  # Multi-line call
        pos = paren_end + 1
    if pos < n and stripped[pos] == "[":
        bracket_end = _find_balanced_group(stripped, pos, "[", "]")
        if bracket_end == -1:
            return name  # Multi-line call
        pos = bracket_end + 1
    trailing = _TRAILING_LABEL_RE.sub("", stripped[pos:]).strip()
    if trailing:
        return None
    return name


def _is_typst_block_starter(line: str) -> bool:
    """Return True if line starts a distinct Typst block construct."""
    stripped = line.strip()
    if not stripped:
        return True
    if _DIRECTIVE_RE.match(line):
        return True
    if _HEADING_RE.match(line):
        return True
    if _LIST_ITEM_RE.match(line):
        return True
    if _RAW_FENCE_RE.match(line):
        return True
    if stripped == "$" or (
        stripped.startswith("$") and stripped.endswith("$") and len(stripped) >= 3
    ):
        return True
    if _standalone_call_name(line) is not None:
        return True
    return False


def _extract_figure_caption(
    chunk: str,
    start_line: int,
) -> tuple[str, int] | None:
    """Extract caption content and its 1-based line number from a #figure(...) call."""
    cap_match = _CAPTION_KEY_RE.search(chunk)
    if not cap_match:
        return None
    pos = cap_match.end()
    caption_line = start_line + chunk[:pos].count("\n")
    if pos < len(chunk) and chunk[pos] == "[":
        close_pos = _find_balanced_group(chunk, pos, "[", "]")
        if close_pos != -1:
            return chunk[pos + 1 : close_pos].strip(), caption_line
    if pos < len(chunk) and chunk[pos] == '"':
        literal = _extract_first_string_literal(chunk[pos:])
        if literal is not None:
            return literal.strip(), caption_line
    return None


def parse_typst(text: str, file_path: str) -> Document:
    """Parse Typst (.typ) content into a line-preserving style-aware Document."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _strip_typst_comments(normalized)
    lines = cleaned.split("\n")
    total_lines = len(lines)

    blocks: list[Block] = []
    current_section = ""
    idx = 0

    while idx < total_lines:
        raw_line = lines[idx]
        stripped = raw_line.strip()
        line_no = idx + 1

        if not stripped:
            idx += 1
            continue

        # Directives (#import, #set, #show, #let, #include)
        if _DIRECTIVE_RE.match(raw_line):
            idx = _consume_balanced_lines(lines, idx)
            continue

        # Raw code block (```lang ... ```)
        raw_match = _RAW_FENCE_RE.match(raw_line)
        if raw_match:
            fence = raw_match.group(1)
            fence_len = len(fence)
            rest = raw_match.group(2)
            # Single-line fenced raw block: ```lang code```
            close_same = _find_closing_backticks(rest, 0, fence_len)
            if close_same != -1 and not rest[close_same + fence_len :].strip():
                body = rest[:close_same].strip()
                blocks.append(
                    Block(
                        kind="code_block",
                        locator=Locator(file_path=file_path, line=line_no),
                        spans=(Span(text=body, code=True),) if body else (),
                        section_title=current_section,
                        skip_audit=True,
                        skip_reason="code_block",
                    )
                )
                idx += 1
                continue

            code_lines: list[str] = []
            idx += 1
            while idx < total_lines:
                candidate = lines[idx].strip()
                if len(candidate) >= fence_len and all(ch == "`" for ch in candidate):
                    idx += 1
                    break
                code_lines.append(lines[idx])
                idx += 1
            body = "\n".join(code_lines)
            blocks.append(
                Block(
                    kind="code_block",
                    locator=Locator(file_path=file_path, line=line_no),
                    spans=(Span(text=body, code=True),) if body else (),
                    section_title=current_section,
                    skip_audit=True,
                    skip_reason="code_block",
                )
            )
            continue

        # Standalone display math block ($ ... $)
        if stripped == "$" or (
            stripped.startswith("$")
            and stripped.endswith("$")
            and len(stripped) >= 3
            and "$" not in stripped[1:-1]
        ):
            if len(stripped) >= 3 and stripped.endswith("$"):
                math_body = stripped[1:-1].strip()
                blocks.append(
                    Block(
                        kind="code_block",
                        locator=Locator(file_path=file_path, line=line_no),
                        spans=(Span(text=math_body, math=True),) if math_body else (),
                        section_title=current_section,
                        skip_audit=True,
                        skip_reason="code_block",
                    )
                )
                idx += 1
                continue

            math_lines: list[str] = []
            scan = idx + 1
            found_close = False
            while scan < total_lines:
                cand = lines[scan].strip()
                if cand.endswith("$"):
                    prefix = cand[:-1].strip()
                    if prefix:
                        math_lines.append(prefix)
                    found_close = True
                    scan += 1
                    break
                math_lines.append(lines[scan])
                scan += 1
            if found_close:
                math_body = "\n".join(math_lines).strip()
                blocks.append(
                    Block(
                        kind="code_block",
                        locator=Locator(file_path=file_path, line=line_no),
                        spans=(Span(text=math_body, math=True),) if math_body else (),
                        section_title=current_section,
                        skip_audit=True,
                        skip_reason="code_block",
                    )
                )
                idx = scan
                continue

        # Standalone #call blocks (#figure, #heading, #quote, layout helpers)
        call_name = _standalone_call_name(raw_line)
        if call_name is not None:
            end_idx = _consume_balanced_lines(lines, idx)
            chunk = "\n".join(lines[idx:end_idx])
            if call_name == "figure":
                cap = _extract_figure_caption(chunk, line_no)
                if cap is not None:
                    cap_text, cap_line = cap
                    spans = _build_inline_spans(" ".join(cap_text.split()))
                    if spans:
                        blocks.append(
                            Block(
                                kind="caption",
                                locator=Locator(file_path=file_path, line=cap_line),
                                spans=spans,
                                section_title=current_section,
                            )
                        )
            elif call_name == "heading":
                level_match = _HEADING_LEVEL_ARG_RE.search(chunk)
                level = int(level_match.group(1)) if level_match else 1
                open_b = chunk.find("[")
                if open_b != -1:
                    close_b = _find_balanced_group(chunk, open_b, "[", "]")
                    if close_b != -1:
                        title = " ".join(chunk[open_b + 1 : close_b].split())
                        spans = _build_inline_spans(title)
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
            elif call_name == "quote":
                open_b = chunk.find("[")
                if open_b != -1:
                    close_b = _find_balanced_group(chunk, open_b, "[", "]")
                    if close_b != -1:
                        body = " ".join(chunk[open_b + 1 : close_b].split())
                        spans = _build_inline_spans(body)
                        if spans:
                            blocks.append(
                                Block(
                                    kind="quote_block",
                                    locator=Locator(file_path=file_path, line=line_no),
                                    spans=spans,
                                    section_title=current_section,
                                )
                            )
            idx = end_idx
            continue

        # Typst heading (= Heading)
        heading_match = _HEADING_RE.match(raw_line)
        if heading_match:
            level = len(heading_match.group(1))
            raw_title = _TRAILING_LABEL_RE.sub("", heading_match.group(2)).strip()
            spans = _build_inline_spans(raw_title)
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

        # Typst list item (- item or + item)
        list_match = _LIST_ITEM_RE.match(raw_line)
        if list_match:
            item_lines = [list_match.group(1).strip()]
            idx += 1
            while idx < total_lines:
                next_line = lines[idx]
                if not next_line.strip() or _is_typst_block_starter(next_line):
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

        # Paragraph
        para_lines = [stripped.rstrip("\\").strip()]
        idx += 1
        while idx < total_lines and not _is_typst_block_starter(lines[idx]):
            para_lines.append(lines[idx].strip().rstrip("\\").strip())
            idx += 1
        joined = " ".join(part for part in para_lines if part)
        spans = _build_inline_spans(joined)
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
        format_name="typst",
        blocks=tuple(blocks),
    )
