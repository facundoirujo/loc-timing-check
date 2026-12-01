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

1. **Upload** the memoQ bilingual export and pick the target language.
2. **Mark locked segments** — tick (or range-select) the rows that are
   dubbed over fixed-duration footage (e.g. a talking head). Leave
   voiceover/B-roll rows unticked; those have slack and don't need
   flagging.
3. **Review results** — every locked segment estimated to run longer
   than your threshold (default: 10%) is flagged. If `ANTHROPIC_API_KEY`
   is set, flagged segments also get 2–3 AI-suggested shorter
   alternatives to hand to the translator.
4. **Export** the review table as CSV.

## Important limitations (read before trusting the numbers)

- Duration is estimated from **syllable counts** using a simple
  vowel-group heuristic per language (`parser_lib/duration.py`), not
  from real speech or TTS output. Treat the ratio between source and
  target as directional, not as literal seconds, until the per-language
  `speaking_rate` values in `parser_lib/lang_profiles.json` are
  calibrated against your own recorded audio.
- "Locked" vs. "flexible" is manual (you tick the rows) in this
  version. If you already produce an OST Excel with per-shot
  timestamps for Azure TTS sync, that's the natural next input to add
  — it would let the tool compare against the real shot duration
  instead of an estimate. Deliberately left out of v1 to keep scope
  small.
- Logographic-script languages (Chinese, Japanese kanji, Korean) use a
  cruder character-count fallback — treat those ratios as rougher
  still.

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

## Project layout

```
app.py                      Flask routes (upload → review → analyze → results)
parser_lib/
  bilingual_parser.py       Parses memoQ .rtf/.docx bilingual exports into segments
  duration.py               Syllable-based duration estimate + per-language profiles
  lang_profiles.json        Per-language vowel sets & speaking-rate constants (placeholders — calibrate over time)
  claude_helper.py          Optional Claude API call for shortened-translation suggestions
templates/                  upload.html, review.html, results.html
static/style.css
```

## Extending later (not in v1, on purpose)

- Per-shot real timestamps (OST Excel) instead of manual locked/flexible marking.
- Calibrating `speaking_rate` per language from real recorded audio durations.
- Persisting job history (currently flat JSON files in a temp dir — fine for single-session use, not for a shared team history).
