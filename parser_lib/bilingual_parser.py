"""
Parses a memoQ-style bilingual review export (.rtf or .docx) into a
list of segments: {id, source, target, comment, status}.

Assumes the standard memoQ bilingual table layout:
    ID | Source | Target | Comment | Status
(one header row, one row per segment). If a given export has columns
in a different order, pass column index overrides to parse_file().

RTF files are converted to .docx via pandoc first, since pandoc's RTF
table handling is far more robust than a hand-rolled RTF parser.
"""
import os
import re
import subprocess
import tempfile
import uuid

from docx import Document


class ParseError(Exception):
    pass


_HEX_ESCAPE_RUN = re.compile(r"(?:\\'[0-9a-fA-F]{2})+")
_ANSICPG = re.compile(r"\\ansicpg(\d+)")


def _fix_rtf_codepage_escapes(rtf_path):
    """
    pandoc's RTF reader does not reliably honor \\ansicpgNNNN for
    non-1252 Windows codepages (e.g. 1250, used for Central European /
    Polish text), which silently corrupts accented characters. This
    rewrites every \\'XX hex-escaped byte run into codepage-agnostic
    \\uN? unicode escapes before handing the file to pandoc, decoding
    each run with the codepage the file itself declares.
    """
    raw = open(rtf_path, "rb").read()
    text = raw.decode("latin1")  # 1:1 byte-preserving, safe to regex over
    m = _ANSICPG.search(text)
    if not m:
        return rtf_path  # no declared codepage; let pandoc use its default

    codec = f"cp{m.group(1)}"

    def repl(match):
        hexes = re.findall(r"\\'([0-9a-fA-F]{2})", match.group(0))
        byts = bytes(int(h, 16) for h in hexes)
        try:
            chars = byts.decode(codec)
        except (LookupError, UnicodeDecodeError):
            return match.group(0)
        return "".join(f"\\u{ord(c)}?" for c in chars)

    fixed_text = _HEX_ESCAPE_RUN.sub(repl, text)
    fixed_path = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4().hex}.rtf")
    with open(fixed_path, "wb") as f:
        f.write(fixed_text.encode("latin1"))
    return fixed_path


def _rtf_to_docx(rtf_path):
    out_path = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4().hex}.docx")
    fixed_rtf_path = _fix_rtf_codepage_escapes(rtf_path)
    try:
        subprocess.run(
            ["pandoc", fixed_rtf_path, "-o", out_path],
            check=True,
            capture_output=True,
            timeout=60,
        )
    except subprocess.CalledProcessError as e:
        raise ParseError(
            f"pandoc failed to convert the RTF file: {e.stderr.decode(errors='ignore')}"
        )
    except FileNotFoundError:
        raise ParseError("pandoc is not installed on this server.")
    finally:
        if fixed_rtf_path != rtf_path and os.path.exists(fixed_rtf_path):
            os.remove(fixed_rtf_path)
    return out_path


_TAG_PLACEHOLDER = re.compile(r"[{\[]\d+[}\]]")


def _clean_segment_text(text):
    if not text:
        return text
    text = text.replace(" ", "\n")
    text = _TAG_PLACEHOLDER.sub("", text)
    text = text.replace("\\[", "[").replace("\\]", "]")
    return text.strip()


def _first_suitable_table(doc):
    for table in doc.tables:
        if len(table.columns) >= 3:
            return table
    raise ParseError("No table with at least 3 columns (ID / Source / Target) was found in the document.")


def parse_file(path, id_col=0, source_col=1, target_col=2, comment_col=3, status_col=4):
    """
    Returns a list of dicts: [{id, source, target, comment, status}, ...]
    skipping the header row and any fully-empty rows.
    """
    ext = os.path.splitext(path)[1].lower()
    docx_path = path
    cleanup = None

    if ext == ".rtf":
        docx_path = _rtf_to_docx(path)
        cleanup = docx_path
    elif ext not in (".docx",):
        raise ParseError(f"Unsupported file type: {ext}. Please upload a memoQ bilingual .rtf or .docx export.")

    try:
        doc = Document(docx_path)
        table = _first_suitable_table(doc)
        ncols = len(table.columns)

        def cell_text(row, idx):
            if idx is None or idx >= ncols:
                return ""
            return row.cells[idx].text.strip()

        segments = []
        rows = table.rows
        # Skip the first row (assumed header). memoQ bilingual exports
        # sometimes have a title row above the header too; detect the
        # real header by finding the first row where column 0 looks like
        # a short label (e.g. "ID") rather than a long filename/notice.
        start_idx = 0
        for i, row in enumerate(rows[:3]):
            first_cell = cell_text(row, id_col).lower()
            if first_cell in ("id", "segment", "seg", "#"):
                start_idx = i + 1
                break
        else:
            start_idx = 1  # fallback: assume row 0 is the header

        for row in rows[start_idx:]:
            source = _clean_segment_text(cell_text(row, source_col))
            target = _clean_segment_text(cell_text(row, target_col))
            if not source and not target:
                continue
            seg_id = cell_text(row, id_col) or str(len(segments) + 1)
            # memoQ IDs sometimes include a trailing GUID on a second line
            # (separated by \n or a U+2028 line separator); keep just the
            # leading number/token for display.
            seg_id = re.split(r"[\n ]", seg_id)[0].strip()
            segments.append(
                {
                    "id": seg_id,
                    "source": source,
                    "target": target,
                    "comment": _clean_segment_text(cell_text(row, comment_col)),
                    "status": cell_text(row, status_col),
                }
            )

        if not segments:
            raise ParseError("No segments were found. Check that the file is a memoQ bilingual export with the expected columns.")

        return segments
    finally:
        if cleanup and os.path.exists(cleanup):
            os.remove(cleanup)
