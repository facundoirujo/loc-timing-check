"""
Aligns a WebVTT caption file (source-language, timestamped) against parsed
bilingual segments, so locked segments can use the REAL spoken duration of
the source clip instead of a syllable-count estimate.

This only improves the source side of the ratio. The target (dubbed)
language still has no recorded audio to measure, so its duration stays
syllable-estimated until real target-language audio+captions exist too.

Alignment is a simple greedy text match, not a full forced-alignment
algorithm: cues are consumed in order and accumulated until they cover a
segment's text (checked via normalized similarity), then that span's
[first cue start, last cue end] becomes the segment's real duration. A
segment with no matching captions (e.g. a title/metadata row with no
spoken counterpart) is simply left unmatched and falls back to the
syllable estimate elsewhere in the app -- this is expected, not an error.
"""
import difflib
import re

_TIMESTAMP_RE = re.compile(
    r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})"
)


def _to_seconds(h, m, s, ms):
    h = int(h) if h else 0
    return h * 3600 + int(m) * 60 + int(s) + int(ms) / (10 ** len(ms))


def parse_vtt(text):
    """Returns a list of (start_seconds, end_seconds, cue_text), in order."""
    blocks = re.split(r"\n\s*\n", text.strip())
    cues = []
    for block in blocks:
        lines = [ln for ln in block.strip().split("\n") if ln.strip()]
        if not lines:
            continue
        # skip the WEBVTT header / NOTE blocks / a cue identifier line
        ts_line_idx = None
        for i, line in enumerate(lines[:2]):
            if _TIMESTAMP_RE.search(line):
                ts_line_idx = i
                break
        if ts_line_idx is None:
            continue
        m = _TIMESTAMP_RE.search(lines[ts_line_idx])
        start = _to_seconds(m.group(1), m.group(2), m.group(3), m.group(4))
        end = _to_seconds(m.group(5), m.group(6), m.group(7), m.group(8))
        cue_text = " ".join(lines[ts_line_idx + 1:]).strip()
        if cue_text:
            cues.append((start, end, cue_text))
    return cues


def _norm(s):
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def align_segments_to_cues(segments, cues, min_similarity=0.6):
    """
    segments: list of {id, source, ...} in order.
    Returns {segment_id: (start_seconds, end_seconds)} for segments whose
    source text could be matched to one or more consecutive cues.
    Segments with no confident match are simply absent from the result.
    """
    matches = {}
    cue_cursor = 0
    n_cues = len(cues)

    for seg in segments:
        target_norm = _norm(seg["source"])
        if not target_norm:
            continue

        acc = ""
        j = cue_cursor
        while j < n_cues and len(acc) < len(target_norm) + 15:
            acc += _norm(cues[j][2])
            j += 1
            if len(acc) >= len(target_norm) - 3:
                break

        if j == cue_cursor:
            continue

        similarity = difflib.SequenceMatcher(None, acc[: len(target_norm) + 10], target_norm).ratio()
        if similarity >= min_similarity:
            start = cues[cue_cursor][0]
            end = cues[j - 1][1]
            matches[seg["id"]] = (start, end)
            cue_cursor = j
        # else: no confident match -- leave cue_cursor where it was, so
        # this segment (e.g. a title/metadata row with no spoken audio)
        # is simply skipped and the next segment tries from the same cue.

    return matches
