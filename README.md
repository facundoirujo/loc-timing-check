# Localization Timing Check

A small QA tool that flags translated segments likely to run too long to
speak when dubbed over a **locked** (fixed-duration) video shot — the
problem that causes a dub to sound rushed because the voice has to be
sped up to fit a clip that can't be stretched.

It does **not** analyze video or audio. It works from the bilingual
text export (memoQ `.rtf`/`.docx` review file) and estimates relative
speaking duration from syllable counts, which is enough to catch the
cases that actually bite in production: a translation that's
meaningfully longer than the source on a shot you can't re-cut or
re-stretch.

## How it works

1. **Upload** the memoQ bilingual export, pick the target language, and
   optionally attach: the English `.vtt` captions for the video (see
   below) and/or the project's style guide / dubbing kit (character
   names, gender agreement, wordplay, punctuation conventions) — upload
   a file or paste it in.
2. **Work in one live grid.** Every segment is shown with its live
   target/source duration ratio, recalculated client-side as you type —
   no page reloads. Tick "Locked?" for segments dubbed over
   fixed-duration footage (e.g. a talking head); unlocked (voiceover/
   B-roll) rows have slack and aren't flagged even if their ratio is high.
   A locked row over your threshold (default 10%) turns red.
3. **Edit or ask for a shorter version.** Edit any target directly, or
   click "Suggest shorter" on a flagged row to have Claude propose a
   transcreated alternative sized to the source's syllable budget —
   pre-filled into the box, still yours to adjust.
4. **Run a QA check** (if a style guide was provided) to flag character-
   name/gender/wordplay/punctuation issues against the project's own
   rules; notes show up per-row and get written into the memoQ Comment
   column on export.
5. **Export**: "Download modified RTF" produces the *same* memoQ
   bilingual export file with only your edited Target cells and the new
   Comment notes changed — everything else (table structure, segment
   IDs, formatting) is byte-identical to the original, so it reimports
   into memoQ cleanly. CSV export is also available.

## Source captions (`.vtt`)

If you have the English captions for the video, upload them alongside
the bilingual export. `parser_lib/captions.py` aligns caption cues
against segments by text similarity and, for every segment it can
match, uses the **real spoken duration** (end − start of the matched
cue span) as the source side of the ratio instead of the syllable
estimate — this can differ from the estimate by several seconds on an
individual segment, which matters on a tool whose whole point is
catching duration overruns. Segments with no spoken counterpart (a
title/metadata row, say) are simply left on the estimate — expected,
not an error. The grid marks each row "captions" or "est." so you can
see which basis it's using. This only improves the *source* side —
the target/dubbed language still has no recorded audio to measure, so
it stays syllable-estimated until you have real target-language audio
+ captions too.

## Important limitations (read before trusting the numbers)

- Duration is estimated from **syllable counts** using a simple
  vowel-group heuristic per language (`parser_lib/duration.py`), not
  from real speech or TTS output, **except where source captions let a
  segment use its real spoken duration instead (see above)**. Treat
  any estimate-based ratio as directional, not as literal seconds,
  until the per-language `speaking_rate` values in
  `parser_lib/lang_profiles.json` are calibrated against your own
  recorded audio.
- "Locked" vs. "flexible" is manual (you tick the rows) in this
  version. If you already produce an OST Excel with per-shot
  timestamps for Azure TTS sync, that's the natural next input to add
  — it would let the tool compare against the real shot duration
  instead of an estimate. Deliberately left out of v1 to keep scope
  small.
- Logographic-script languages (Chinese, Japanese kanji, Korean) use a
  cruder character-count fallback — treat those ratios as rougher
  still.
- **Round-trip RTF export only replaces Target and Comment cell text.**
  Any formatting that lived *inside* the old Target cell's text (e.g.
  mid-sentence font-fallback runs) is dropped along with the old text,
  since it described the old translation, not the new one. Everything
  outside those two columns — table structure, segment IDs, other
  cells — is untouched. This is currently only supported for `.rtf`
  uploads; `.docx` uploads can still be reviewed/edited in the grid and
  exported as CSV, just not re-exported as a modified document.
- The QA check is only as good as the style guide text you give it —
  it has no knowledge of a project's characters/rules beyond what's in
  that upload, and like any LLM-based check it can miss issues or flag
  false positives. Treat its notes as a first pass, not a final review.

## Running locally

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-...   # optional — enables AI-suggested alternatives
python app.py
# -> http://localhost:5000
```

No system dependencies required — `.rtf` parsing is done with a small
dependency-free reader (`parser_lib/rtf_table_parser.py`), not by
shelling out to pandoc. (An earlier version did use pandoc; it was
dropped after finding that different pandoc versions split long RTF
tables differently, which silently truncated the parsed segment list
on at least one machine. Reading the RTF directly removes that
version-fragility entirely.)

## Deploying to Render.com

`render.yaml` is included (Blueprint deploy) — plain `pip install`,
no system packages needed. Set `ANTHROPIC_API_KEY` in the Render
dashboard (left as `sync: false` in the blueprint so it's not
committed to the repo).

**Access control:** there's no per-user login, just a single shared
password for everyone using the app (external linguists included).
Set `APP_USERNAME` and `APP_PASSWORD` in the Render dashboard (also
`sync: false`) and the whole app requires that login via a standard
browser password prompt (HTTP Basic Auth) — no code changes needed.
Leave them unset for local dev (`python app.py`) and the app behaves
exactly as before, with no login prompt at all.

## Project layout

```
app.py                      Flask routes (upload → one live grid → export)
parser_lib/
  bilingual_parser.py       Parses memoQ .rtf/.docx bilingual exports into segments;
                            parse_file_full() also returns raw bytes + byte spans for round-trip export
  rtf_table_parser.py       Dependency-free RTF table reader/writer. parse_rtf_table_with_spans()
                            tracks per-cell byte offsets; patch_cells() does the surgical rewrite.
  duration.py               Syllable-based duration estimate + per-language profiles
  lang_profiles.json        Per-language vowel sets & speaking-rate constants (placeholders — calibrate over time)
  claude_helper.py          Optional Claude API call for shortened-translation suggestions
  qa_rules.py               Optional Claude-based QA pass against an uploaded project style guide
  captions.py               Aligns an optional source .vtt against segments for real spoken duration
templates/                  upload.html, grid.html
static/style.css
```

## Extending later (not in v1, on purpose)

- Per-shot real timestamps (OST Excel) instead of manual locked/flexible marking.
- Target-language captions/audio, to replace the estimate on the target side too (source side is covered — see above).
- Calibrating `speaking_rate` per language from real recorded audio durations.
- Persisting job history (currently flat JSON files in a temp dir — fine for single-session use, not for a shared team history).
