"""
Parses a memoQ-style bilingual review export (.rtf or .docx) into a
list of segments: {id, source, target, comment, status}.

Assumes the standard memoQ bilingual table layout:
    ID | Source | Target | Comment | Status
(one header row, one row per segment). If a given export has columns
in a different order, pass column index overrides to parse_file().

.rtf files are read directly with rtf_table_parser (no external tools,
no version drift). .docx files are read with python-docx, which is a
well-specified format and doesn't have the same fragility.
"""
import os
import re

from docx import Document

from .rtf_table_parser import parse_rtf_table_with_spans


class ParseError(Exception):
    pass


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


def _rows_from_docx(path):
    doc = Document(path)
    table = _first_suitable_table(doc)
    return [[cell.text for cell in row.cells] for row in table.rows]


def _segments_from_rows(rows, id_col, source_col, target_col, comment_col, status_col):
    ncols = max((len(r) for r in rows), default=0)
    if ncols < 3:
        raise ParseError(f"Expected at least 3 columns (ID / Source / Target), found {ncols}.")

    def cell(row, idx):
        if idx is None or idx >= len(row):
            return ""
        return (row[idx] or "").strip()

    # Detect the header row (memoQ bilingual exports sometimes have a
    # title row above the real header too) by looking for a short
    # "ID"-like label in the first few rows.
    start_idx = 1
    for i, row in enumerate(rows[:3]):
        first_cell = cell(row, id_col).split("\n")[0].strip().lower()
        if first_cell in ("id", "segment", "seg", "#"):
            start_idx = i + 1
            break

    segments = []
    source_row_indices = []
    for row_idx, row in enumerate(rows[start_idx:], start=start_idx):
        source = _clean_segment_text(cell(row, source_col))
        target = _clean_segment_text(cell(row, target_col))
        if not source and not target:
            continue
        seg_id = cell(row, id_col) or str(len(segments) + 1)
        seg_id = re.split(r"[\n ]", seg_id)[0].strip()
        segments.append(
            {
                "id": seg_id,
                "source": source,
                "target": target,
                "comment": _clean_segment_text(cell(row, comment_col)),
                "status": cell(row, status_col),
            }
        )
        source_row_indices.append(row_idx)

    if not segments:
        raise ParseError("No segments were found. Check that the file is a memoQ bilingual export with the expected columns.")
    return segments, source_row_indices


def parse_file(path, id_col=0, source_col=1, target_col=2, comment_col=3, status_col=4):
    """
    Returns a list of dicts: [{id, source, target, comment, status}, ...]
    skipping the header row and any fully-empty rows.
    """
    result = parse_file_full(path, id_col, source_col, target_col, comment_col, status_col)
    return result["segments"]


def parse_file_full(path, id_col=0, source_col=1, target_col=2, comment_col=3, status_col=4):
    """
    Returns a dict:
      segments: [{id, source, target, comment, status}, ...]
      ext: ".rtf" or ".docx"
      raw_bytes: original file bytes (.rtf only; None for .docx)
      row_spans: per-row, per-column (text_start, end) byte offsets (.rtf only; None for .docx)
      source_row_indices: segments[i] came from rows[source_row_indices[i]] (.rtf only; None for .docx)
      target_col / comment_col: the column indices used, so callers can build patch_cells() edits
    """
    ext = os.path.splitext(path)[1].lower()
    raw_bytes = None
    row_spans = None
    source_row_indices = None

    if ext == ".rtf":
        with open(path, "rb") as f:
            raw_bytes = f.read()
        rows, row_spans = parse_rtf_table_with_spans(raw_bytes)
        if not rows:
            raise ParseError("No table rows were found in this RTF file. Is it a memoQ bilingual export?")
        segments, source_row_indices = _segments_from_rows(
            rows, id_col, source_col, target_col, comment_col, status_col
        )
    elif ext == ".docx":
        rows = _rows_from_docx(path)
        segments, _ = _segments_from_rows(rows, id_col, source_col, target_col, comment_col, status_col)
    else:
        raise ParseError(f"Unsupported file type: {ext}. Please upload a memoQ bilingual .rtf or .docx export.")

    return {
        "segments": segments,
        "ext": ext,
        "raw_bytes": raw_bytes,
        "row_spans": row_spans,
        "source_row_indices": source_row_indices,
        "target_col": target_col,
        "comment_col": comment_col,
    }
