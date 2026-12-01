"""
A small, dependency-free RTF table reader, purpose-built for memoQ-style
bilingual review exports (ID | Source | Target | Comment | Status).

Why not just shell out to pandoc? We tried that first. Different pandoc
versions handle long RTF tables (and the comment/annotation markup memoQ
embeds in cells) differently -- on one machine a file parsed to all 18
segments, on another (newer pandoc) it silently returned a fragment with
only the last two rows. Rather than chase pandoc-version-specific table
splitting behavior, this reads the RTF directly: no external binary, no
version drift, same result everywhere.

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


def parse_rtf_table(raw_bytes):
    """
    Returns a list of rows, each a list of cell plain-text strings, for
    every \\trowd ... \\row block found in the document (across however
    many underlying \\trowd groups the writer emitted -- multiple are
    merged into one continuous stream of rows, which is what makes this
    robust to a table being split across pages/sections).
    """
    m = _ANSICPG_RE.search(raw_bytes)
    codec = f"cp{m.group(1).decode()}" if m else "cp1252"

    rows = []
    current_row = []
    cell_buf = []

    # stack of booleans: are we inside a "skip" (non-text) destination?
    skip_stack = [False]
    # pending unicode-fallback characters to swallow, per current \ucN
    uc_skip_stack = [1]
    pending_skip_chars = [0]

    i = 0
    n = len(raw_bytes)

    def emit(ch):
        if not skip_stack[-1]:
            cell_buf.append(ch)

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
            i += 1
            if i >= n:
                break
            nxt = raw_bytes[i:i + 1]

            if nxt == b"*":
                # non-standard destination: the control word right after
                # determines what it is, but per RTF convention we skip
                # the whole group's content unconditionally.
                skip_stack[-1] = True
                i += 1
                continue

            if nxt == b"'":
                # hex-escaped byte, e.g. \'e6
                hex_digits = raw_bytes[i + 1:i + 3]
                i += 3
                if pending_skip_chars[-1] > 0:
                    pending_skip_chars[-1] -= 1
                    continue
                try:
                    val = int(hex_digits, 16)
                except ValueError:
                    continue
                emit(_decode_hex_run(val, codec))
                continue

            if nxt in (b"\\", b"{", b"}"):
                i += 1
                if pending_skip_chars[-1] > 0:
                    pending_skip_chars[-1] -= 1
                else:
                    emit(nxt.decode("latin1"))
                continue

            if nxt in (b"\n", b"\r"):
                i += 1
                continue

            # control word: letters, optional signed numeric param, optional single trailing space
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
                        emit(chr(code))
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
                    emit("\n")
                continue

            if word == "tab":
                if pending_skip_chars[-1] > 0:
                    pending_skip_chars[-1] -= 1
                else:
                    emit("\t")
                continue

            if word == "cell":
                current_row.append("".join(cell_buf))
                cell_buf = []
                continue

            if word == "row":
                if cell_buf:
                    current_row.append("".join(cell_buf))
                    cell_buf = []
                if current_row:
                    rows.append(current_row)
                current_row = []
                continue

            # every other control word: ignore (formatting/metadata)
            continue

        if b in (0x0D, 0x0A):  # raw CR/LF in source, not meaningful
            i += 1
            continue

        # plain literal character
        if pending_skip_chars[-1] > 0:
            pending_skip_chars[-1] -= 1
        else:
            emit(chr(b) if b < 0x80 else bytes([b]).decode(codec, errors="replace"))
        i += 1

    return rows
