"""Pure formatting/parsing helpers used by the Shai desktop GUI."""
from __future__ import annotations
import json
import re

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_SGR_RE = re.compile(r"\x1b\[([0-9;]*)m")
_FENCE_RE = re.compile(r"(?m)^[ \t]*```([^\n`]*)\r?\n(.*?)^[ \t]*```[ \t]*\r?$", re.DOTALL)
_MD_INLINE_RE = re.compile(r"(`[^`\n]+`|\*\*[^*\n]+?\*\*|__[^_\n]+?__|\*[^*\n]+?\*|(?<!\w)_[^_\n]+?_(?!\w)|\[[^\]\n]+\]\([^\)\n]+\))")
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
ANSI_FG_COLORS = {30:"#585b70",31:"#f38ba8",32:"#a6e3a1",33:"#f9e2af",34:"#89b4fa",35:"#cba6f7",36:"#89dceb",37:"#cdd6f4",90:"#6c7086",91:"#f38ba8",92:"#a6e3a1",93:"#f9e2af",94:"#89b4fa",95:"#f5c2e7",96:"#94e2d5",97:"#ffffff"}
ANSI_BG_COLORS = {40:"#11111b",41:"#452432",42:"#243b2c",43:"#423a26",44:"#24314a",45:"#3b2c4a",46:"#243d45",47:"#45475a"}

def _parse_table_row(line: str) -> list[str]:
    raw = line.strip()
    if raw.startswith("|"):
        raw = raw[1:]
    if raw.endswith("|"):
        raw = raw[:-1]
    return [cell.strip() for cell in raw.split("|")]


def split_markdown_tables(text: str) -> list[tuple]:
    """Split markdown prose into ('text', str) and ('table', headers, rows) segments."""
    lines = text.splitlines(keepends=True)
    parts: list[tuple] = []
    text_buf: list[str] = []
    i = 0
    while i < len(lines):
        if (
            i + 1 < len(lines)
            and "|" in lines[i]
            and _MD_TABLE_SEP_RE.match(lines[i + 1])
        ):
            headers = _parse_table_row(lines[i])
            if headers:
                if text_buf:
                    parts.append(("text", "".join(text_buf)))
                    text_buf = []
                i += 2
                rows: list[list[str]] = []
                while i < len(lines) and "|" in lines[i] and lines[i].strip():
                    row = _parse_table_row(lines[i])
                    if len(row) < len(headers):
                        row.extend([""] * (len(headers) - len(row)))
                    elif len(row) > len(headers):
                        row = row[: len(headers)]
                    rows.append(row)
                    i += 1
                parts.append(("table", headers, rows))
                continue
        text_buf.append(lines[i])
        i += 1
    if text_buf:
        parts.append(("text", "".join(text_buf)))
    return parts


def parse_markdown_inline(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """Split a line of markdown into (text, extra_tags) spans."""
    if not text:
        return []
    spans: list[tuple[str, tuple[str, ...]]] = []
    pos = 0
    for match in _MD_INLINE_RE.finditer(text):
        start, end = match.span()
        if start > pos:
            spans.append((text[pos:start], ()))
        token = match.group(0)
        if token.startswith("`") and token.endswith("`") and len(token) >= 2:
            spans.append((token[1:-1], ("md_code",)))
        elif (token.startswith("**") and token.endswith("**")) or (
            token.startswith("__") and token.endswith("__")
        ):
            inner = token[2:-2]
            if "`" in inner:
                for sub_txt, sub_tags in parse_markdown_inline(inner):
                    spans.append((sub_txt, ("md_bold", *sub_tags)))
            else:
                spans.append((inner, ("md_bold",)))
        elif (token.startswith("*") and token.endswith("*")) or (
            token.startswith("_") and token.endswith("_")
        ):
            spans.append((token[1:-1], ("md_italic",)))
        elif token.startswith("[") and "](" in token and token.endswith(")"):
            label = token[1 : token.index("](")]
            spans.append((label, ("md_link",)))
        else:
            spans.append((token, ()))
        pos = end
    if pos < len(text):
        spans.append((text[pos:], ()))
    return spans


def strip_ansi(text: str) -> str:
    """Remove ANSI terminal escape sequences from captured output."""
    return _ANSI_RE.sub("", text)


def format_tool_label_for_ui(tool_label: str) -> str:
    """Format 'tool_name (json_args)' into readable key=value parameters."""
    if " (" not in tool_label or not tool_label.endswith(")"):
        return tool_label
    name, rest = tool_label.split(" (", 1)
    raw_detail = rest[:-1].strip()
    if not raw_detail.startswith("{"):
        return tool_label
    try:
        parsed = json.loads(raw_detail)
    except (ValueError, TypeError):
        return tool_label
    if not isinstance(parsed, dict):
        return tool_label
    if not parsed:
        return name

    priority = ("path", "file", "command", "query", "pattern", "message", "offset", "limit")
    ordered_keys = [k for k in priority if k in parsed] + [
        k for k in parsed if k not in priority
    ]
    parts: list[str] = []
    for key in ordered_keys:
        val = parsed[key]
        if isinstance(val, str):
            text_val = val.replace("\n", "\\n")
            if len(text_val) > 80:
                text_val = text_val[:77] + "..."
            parts.append(f"{key}={text_val}")
        elif isinstance(val, (list, dict)):
            rendered = json.dumps(val, ensure_ascii=False)
            if len(rendered) > 60:
                rendered = rendered[:57] + "..."
            parts.append(f"{key}={rendered}")
        else:
            parts.append(f"{key}={val}")
    return f"{name} ({', '.join(parts)})"


def strip_non_sgr_ansi(text: str) -> str:
    """Remove non-SGR ANSI control sequences while preserving color SGR codes."""
    def _replace(match: re.Match) -> str:
        seq = match.group(0)
        return seq if seq.endswith("m") else ""

    return _ANSI_RE.sub(_replace, text)


def parse_ansi_segments(
    text: str,
    state: dict | None = None,
) -> tuple[list[tuple[str, dict]], dict]:
    """Split text into (chunk, style_dict) segments from POSIX/ANSI SGR codes."""
    current = dict(state) if state else {
        "fg": None,
        "bg": None,
        "bold": False,
        "dim": False,
        "underline": False,
    }
    segments: list[tuple[str, dict]] = []
    pos = 0

    for match in _ANSI_SGR_RE.finditer(text):
        start, end = match.span()
        if start > pos:
            segments.append((text[pos:start], dict(current)))
        raw_codes = match.group(1)
        codes = [int(c) for c in raw_codes.split(";") if c.isdigit()] if raw_codes else [0]
        for code in codes:
            if code == 0:
                current = {"fg": None, "bg": None, "bold": False, "dim": False, "underline": False}
            elif code == 1:
                current["bold"] = True
            elif code == 2:
                current["dim"] = True
            elif code == 4:
                current["underline"] = True
            elif code == 22:
                current["bold"] = False
                current["dim"] = False
            elif code == 24:
                current["underline"] = False
            elif code == 39:
                current["fg"] = None
            elif code == 49:
                current["bg"] = None
            elif code in ANSI_FG_COLORS:
                current["fg"] = code
            elif code in ANSI_BG_COLORS:
                current["bg"] = code
        pos = end

    if pos < len(text):
        segments.append((text[pos:], dict(current)))

    return segments, current


def _split_diff_blocks(text: str) -> list[tuple]:
    """Extract unified diff blocks from plain text into ('text', str) / ('code', 'diff', lines)."""
    lines = text.splitlines(keepends=True)
    parts: list[tuple] = []
    plain_buf: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        is_diff_start = line.startswith("diff --git ") or (
            line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")
        )
        if not is_diff_start:
            plain_buf.append(line)
            i += 1
            continue

        if plain_buf:
            parts.append(("text", "".join(plain_buf)))
            plain_buf.clear()

        diff_lines = [line.rstrip("\r\n")]
        i += 1
        while i < len(lines):
            nxt = lines[i]
            if nxt.startswith("diff --git "):
                break
            if nxt in ("\n", "\r\n") or nxt.startswith((
                "+++ ", "--- ", "@@ ", "+", "-", " ", "\\",
                "index ", "new file ", "deleted file ", "old mode ", "new mode ",
                "rename from ", "rename to ", "similarity index ",
            )):
                diff_lines.append(nxt.rstrip("\r\n"))
                i += 1
            else:
                break
        while diff_lines and not diff_lines[-1]:
            diff_lines.pop()
        parts.append(("code", "diff", diff_lines))

    if plain_buf:
        parts.append(("text", "".join(plain_buf)))
    return parts


def split_markdown_code_blocks(text: str) -> list[tuple]:
    """Split text into ('text', str) and ('code', lang, list[str]) segments."""
    # Extract unified diffs first so backticks inside diff hunks don't split the diff.
    if "diff --git " in text or ("\n--- " in text and "\n+++ " in text) or text.startswith("--- "):
        diff_split = _split_diff_blocks(text)
    else:
        diff_split = [("text", text)]

    final_parts: list[tuple] = []
    for part in diff_split:
        if part[0] != "text":
            final_parts.append(part)
            continue
        chunk = part[1]
        if "```" not in chunk:
            final_parts.append(("text", chunk))
            continue
        pos = 0
        for match in _FENCE_RE.finditer(chunk):
            start, end = match.span()
            if start > pos:
                final_parts.append(("text", chunk[pos:start]))
            lang = match.group(1).strip()
            lines = match.group(2).splitlines()
            final_parts.append(("code", lang, lines))
            pos = end
        if pos < len(chunk):
            final_parts.append(("text", chunk[pos:]))
    return final_parts
