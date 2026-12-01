"""
A small, dependency-free RTF table reader/writer, purpose-built for
memoQ-style bilingual review exports (ID | Source | Target | Comment |
Status).

Why not just shell out to pandoc? We tried that first. Different pandoc
versions handle long RTF tables (and the comment/annotation markup memoQ
embeds in cells) differently -- on one machine a file parsed to all 18
segments, on another (newer pandoc) it silently returned a fragment with
only the last two rows. Rather than chase pandoc-version-specific table
splitting behavior, this reads the RTF directly: no external binary, no
version drift, same result everywhere.

This also supports round-tripping: patch_cells() can surgically replace
or append to specific cells' text in the ORIGINAL byte stream -- table
structure, segment IDs, fonts/formatting control words, and every other
cell are left byte-for-byte untouched, so a .docx-free re-export stays
something memoQ can reimport.

This is NOT a general RTF reader. It understands enough of the spec to
walk a table (\\trowd ... \\cell ... \\row) and recover each cell's plain
text, including:
  - codepage-aware \\'XX hex byte escapes (handles Polish/German/etc.)
  - \\uN unicode escapes with their \\ucN fallback-character skip count
  - nested groups, skipping non-standard destinations (\\*\\...), which is
    how memoQ's inline comments/annotations are represented -- so comment
    bubbles don't leak into cell text
  - \\par / \\line / \\tab as text-level breaks within a cell
Anything else (fonts, colors, languages, styles, revision marks) is
treated as a no-op control word.
"""
import re

_ANSICPG_RE = re.compile(rb"\\ansicpg(\d+)")

# Destinations whose content is never segment text, even without a
# leading \* marker (some RTF writers omit it for these).
_SKIP_DESTINATIONS = {
    "fonttbl", "colortbl", "stylesheet", "info", "generator", "pict",
    "header", "footer", "headerf", "footerf", "footnote", "listtable",
    "listoverridetable", "rsidtable", "latentstyles", "revtbl",
    "themedata", "colorschememapping", "datastore", "xmlnstbl",
    "listtext", "bkmkstart", "bkmkend", "shpinst", "nonshppict",
}

_CTRL_WORD_RE = re.compile(rb"([A-Za-z]+)(-?\d+)?[ ]?")


def _decode_hex_run(byte_val, codec):
    try:
        return bytes([byte_val]).decode(codec)
    except (LookupError, UnicodeDecodeError):
        return "?"


def _parse(raw_bytes):
    """
    Single-pass tokenizer shared by parse_rtf_table() and
    parse_rtf_table_with_spans(). Returns (rows, row_spans):
      rows: list of rows, each a list of cell plain-text strings.
      row_spans: parallel structure, each cell replaced with a
        (text_start_offset, end_offset) byte-offset pair into raw_bytes --
        text_start_offset is where this cell's first real content byte
        begins (control-word "preamble" before it, e.g. font/language
        declarations, is excluded and always preserved as-is on write);
        end_offset is the byte offset of the backslash that starts the
        \\cell control word closing this cell.
    """
    m = _ANSICPG_RE.search(raw_bytes)
    codec = f"cp{m.group(1).decode()}" if m else "cp1252"

    rows = []
    row_spans = []
    current_row = []
    current_row_spans = []
    cell_buf = []
    cell_text_start = [None]  # mutable cell to allow closure assignment

    skip_stack = [False]
    uc_skip_stack = [1]
    pending_skip_chars = [0]

    i = 0
    n = len(raw_bytes)

    def emit(ch, token_start):
        if not skip_stack[-1]:
            cell_buf.append(ch)
            if cell_text_start[0] is None:
                cell_text_start[0] = token_start

    def close_cell(end_offset):
        current_row.append("".join(cell_buf))
        ts = cell_text_start[0] if cell_text_start[0] is not None else end_offset
        current_row_spans.append((ts, end_offset))
        cell_buf.clear()
        cell_text_start[0] = None

    while i < n:
        b = raw_bytes[i]

        if b == 0x7B:  # '{'
            skip_stack.append(skip_stack[-1])
            uc_skip_stack.append(uc_skip_stack[-1])
            pending_skip_chars.append(0)
            i += 1
            continue

        if b == 0x7D:  # '}'
            if len(skip_stack) > 1:
                skip_stack.pop()
                uc_skip_stack.pop()
                pending_skip_chars.pop()
            i += 1
            continue

        if b == 0x5C:  # backslash: control word/symbol
            token_start = i
            i += 1
            if i >= n:
                break
            nxt = raw_bytes[i:i + 1]

            if nxt == b"*":
                skip_stack[-1] = True
                i += 1
                continue

            if nxt == b"'":
                hex_digits = raw_bytes[i + 1:i + 3]
                i += 3
                if pending_skip_chars[-1] > 0:
                    pending_skip_chars[-1] -= 1
                    continue
                try:
                    val = int(hex_digits, 16)
                except ValueError:
                    continue
                emit(_decode_hex_run(val, codec), token_start)
                continue

            if nxt in (b"\\", b"{", b"}"):
                i += 1
                if pending_skip_chars[-1] > 0:
                    pending_skip_chars[-1] -= 1
                else:
                    emit(nxt.decode("latin1"), token_start)
                continue

            if nxt in (b"\n", b"\r"):
                i += 1
                continue

            match = _CTRL_WORD_RE.match(raw_bytes, i)
            if not match:
                i += 1
                continue
            word = match.group(1).decode("ascii", errors="ignore")
            param = match.group(2)
            param_val = int(param) if param else None
            i = match.end()

            if word in _SKIP_DESTINATIONS:
                skip_stack[-1] = True
                continue

            if word == "u":
                code = param_val if param_val is not None else 0
                if code < 0:
                    code += 65536
                if pending_skip_chars[-1] == 0:
                    try:
                        emit(chr(code), token_start)
                    except ValueError:
                        pass
                pending_skip_chars[-1] = uc_skip_stack[-1]
                continue

            if word == "uc":
                uc_skip_stack[-1] = param_val if param_val is not None else 1
                continue

            if word in ("par", "line"):
                if pending_skip_chars[-1] > 0:
                    pending_skip_chars[-1] -= 1
                else:
                    emit("\n", token_start)
                continue

            if word == "tab":
                if pending_skip_chars[-1] > 0:
                    pending_skip_chars[-1] -= 1
                else:
                    emit("\t", token_start)
                continue

            if word == "cell":
                close_cell(token_start)
                continue

            if word == "row":
                if cell_buf or (cell_text_start[0] is not None):
                    close_cell(token_start)
                if current_row:
                    rows.append(current_row)
                    row_spans.append(current_row_spans)
                current_row = []
                current_row_spans = []
                continue

            continue

        if b in (0x0D, 0x0A):
            i += 1
            continue

        if pending_skip_chars[-1] > 0:
            pending_skip_chars[-1] -= 1
        else:
            emit(chr(b) if b < 0x80 else bytes([b]).decode(codec, errors="replace"), i)
        i += 1

    return rows, row_spans


def parse_rtf_table(raw_bytes):
    """Returns just the plain-text rows (list of list of str)."""
    rows, _ = _parse(raw_bytes)
    return rows


def parse_rtf_table_with_spans(raw_bytes):
    """
    Returns (rows, row_spans) -- see _parse()'s docstring for the shape
    of row_spans. Use this when you intend to patch cells back into the
    original file with patch_cells().
    """
    return _parse(raw_bytes)


def _encode_rtf_text(text):
    """
    Encodes a plain Python string as RTF content bytes, wrapped in its
    own group so any local state (here, \\uc1) doesn't leak into
    whatever follows in the document. Uses \\uN unicode escapes for any
    non-ASCII character -- codepage-independent, so this is safe
    regardless of the document's declared \\ansicpg.
    """
    pieces = ["{\\uc1 "]
    for ch in text:
        if ch == "\\":
            pieces.append("\\\\")
        elif ch == "{":
            pieces.append("\\{")
        elif ch == "}":
            pieces.append("\\}")
        elif ch == "\n":
            pieces.append("\\par ")
        else:
            cp = ord(ch)
            if cp < 128:
                pieces.append(ch)
            else:
                val = cp if cp < 32768 else cp - 65536
                pieces.append(f"\\u{val}?")
    pieces.append("}")
    return "".join(pieces).encode("latin1")


def patch_cells(raw_bytes, row_spans, edits):
    """
    Surgically edits specific cells in the original RTF byte stream.

    row_spans: as returned by parse_rtf_table_with_spans().
    edits: {(row_idx, col_idx): ("replace" | "append", text)}
      - "replace": the cell's existing content (from its first real
        character onward -- any font/language preamble before that is
        kept) is dropped and replaced with `text`.
      - "append": the cell's existing content is kept as-is, and `text`
        is added after it (separated by " | " if the cell already had
        content).

    Returns the new document as bytes. Every byte outside the edited
    cells' spans is copied through unchanged -- table structure, row/
    column definitions, other cells, and anything after the table are
    untouched.
    """
    ordered = sorted(
        edits.keys(),
        key=lambda rc: row_spans[rc[0]][rc[1]][0],
    )
    pieces = []
    cursor = 0
    for (r, c) in ordered:
        text_start, end = row_spans[r][c]
        mode, text = edits[(r, c)]
        if text_start < cursor:
            raise ValueError(f"Overlapping or out-of-order edit at row {r}, col {c}")
        pieces.append(raw_bytes[cursor:text_start])
        if mode == "replace":
            pieces.append(_encode_rtf_text(text or ""))
        elif mode == "append":
            existing = raw_bytes[text_start:end]
            pieces.append(existing)
            if text:
                sep = " | " if existing.strip() else ""
                pieces.append(_encode_rtf_text(sep + text))
        else:
            raise ValueError(f"Unknown edit mode: {mode!r}")
        cursor = end
    pieces.append(raw_bytes[cursor:])
    return b"".join(pieces)
