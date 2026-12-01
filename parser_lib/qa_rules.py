"""
Runs a project-specific QA pass over translated segments: character-name
consistency / do-not-translate rules, gender agreement, wordplay/idiom
consistency across linked segments, punctuation conventions, register --
whatever the project's own style guide says. The style guide itself
(e.g. a dubbing project kit) is supplied per-upload, not hardcoded, since
every project has different characters and conventions.

Findings come back as short per-segment notes, meant to be written into
the memoQ export's Comment column (see rtf_table_parser.patch_cells).
"""
import html
import json
import os
import re
import sys
import traceback

_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")

_client = None
if _API_KEY:
    import anthropic
    _client = anthropic.Anthropic(api_key=_API_KEY)

_BATCH_SIZE = 10
_MAX_RULES_CHARS = 12000

_TAG_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


def extract_text(html_source):
    """Strips an HTML style guide down to plain text, for use as QA context."""
    text = _TAG_RE.sub(" ", html_source)
    text = _ANY_TAG_RE.sub("\n", text)
    text = html.unescape(text)
    text = _BLANK_LINES_RE.sub("\n\n", text)
    lines = [ln.strip() for ln in text.split("\n")]
    text = "\n".join(ln for ln in lines if ln)
    return text.strip()


_PROMPT_TEMPLATE = """You are a localization QA reviewer. Below is this project's style guide / \
rules (character names, gender agreement, do-not-translate terms, wordplay or idiom \
consistency across linked segments, punctuation conventions, register), followed by a \
batch of translated segments ({target_lang_name} target) from the SAME project.

Check each segment against the style guide. Flag only real, specific issues: a \
mistranslated or inconsistently-rendered character name, wrong grammatical gender for a \
named character, broken wordplay/idiom consistency with a linked segment, a punctuation \
convention violation, or a register mismatch. Do not invent issues that aren't grounded in \
the style guide text below, and do not comment on segments that are fine.

=== STYLE GUIDE ===
{rules_text}
=== END STYLE GUIDE ===

=== SEGMENTS (JSON) ===
{segments_json}
=== END SEGMENTS ===

Respond with ONLY a JSON array, one entry per segment that has an issue (omit segments \
that are fine): [{{"id": "<segment id>", "note": "<short, specific QA note, one sentence>"}}, ...]
If no segments have issues, respond with an empty JSON array: []
"""


def _call_batch(batch, rules_text, target_lang_name):
    segments_json = json.dumps(
        [{"id": s["id"], "source": s["source"], "target": s["target"]} for s in batch],
        ensure_ascii=False,
    )
    prompt = _PROMPT_TEMPLATE.format(
        target_lang_name=target_lang_name,
        rules_text=rules_text[:_MAX_RULES_CHARS],
        segments_json=segments_json,
    )
    resp = _client.messages.create(
        model=_MODEL,
        max_tokens=2048,
        messages=[{"role": "user", "content": prompt}],
    )
    # Don't assume content[0] is text -- find the first actual text block.
    text_block = next((b for b in resp.content if getattr(b, "type", None) == "text"), None)
    if text_block is None:
        return {}
    raw = text_block.text.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw
    try:
        findings = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(findings, list):
        return {}
    notes = {}
    for item in findings:
        if isinstance(item, dict) and item.get("id") and item.get("note"):
            notes[str(item["id"])] = str(item["note"])
    return notes


def check_segments(segments, rules_text, target_lang_name):
    """
    segments: list of {id, source, target, ...}
    Returns {segment_id: note} for segments with a flagged issue only.
    """
    if not _client or not rules_text:
        return {}

    notes = {}
    for start in range(0, len(segments), _BATCH_SIZE):
        batch = segments[start:start + _BATCH_SIZE]
        try:
            notes.update(_call_batch(batch, rules_text, target_lang_name))
        except Exception:
            print("qa_rules._call_batch failed:", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)
            continue
    return notes
