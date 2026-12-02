"""
Optional: asks Claude for shorter alternative translations of segments
flagged as running too long for a locked (fixed-duration) video shot.

If ANTHROPIC_API_KEY is not set, suggest_alternatives() returns an
empty list for every segment and the rest of the app still works —
flagging alone (no suggestions) is still useful on its own.
"""
import os
import json
import sys
import traceback

_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")

_client = None
if _API_KEY:
    import anthropic
    _client = anthropic.Anthropic(api_key=_API_KEY)


def is_available():
    return _client is not None


class SuggestionError(Exception):
    """Raised when the Claude API call fails -- never silently turned into a fake suggestion."""
    pass


_INSTRUCTIONS = """Propose {n} alternative {target_lang_name} translations of the CURRENT segment that:
- preserve the meaning and register of the source as closely as possible
- are noticeably shorter to speak (fewer syllables / more compact phrasing)
- still sound natural and idiomatic, not telegraphic or robotic
- stay consistent with the surrounding segments above/below: keep the same referring \
expressions (pronouns, repeated names/terms) rather than introducing a different word \
for something already established, and don't break a cross-sentence reference (e.g. \
an anaphoric "it"/"this" pointing back, or a term the next segment is about to refer \
back to) -- the surrounding segments are context only; do not rewrite them

Respond with ONLY a JSON array of {n} strings (the alternative translations for the \
CURRENT segment only), no other text.
"""


def _format_context_segment(source_text, target_text, source_lang_name, target_lang_name):
    return f"{source_lang_name}: {source_text}\n{target_lang_name}: {target_text}"


def suggest_alternatives(
    source_text, source_lang_name, target_text, target_lang_name, ratio, n=3,
    context_before=None, context_after=None,
):
    if not _client:
        return []

    parts = ["You are helping a localization team fix a dubbing/TTS timing problem.",
             "The CURRENT segment below has to be dubbed into " + target_lang_name + ", but the "
             "existing translation runs noticeably longer to speak than the source, and the video "
             "clip it's dubbed over has a fixed duration (a locked talking-head shot), so the dub "
             "cannot simply run long.", ""]

    if context_before:
        parts.append("=== PRECEDING SEGMENTS (context only -- do not rewrite these) ===")
        for s, t in context_before:
            parts.append(_format_context_segment(s, t, source_lang_name, target_lang_name))
            parts.append("")
        parts.append("=== END PRECEDING ===\n")

    parts.append("=== CURRENT SEGMENT (the one to shorten) ===")
    parts.append(f"{source_lang_name}: {source_text}")
    parts.append(
        f"{target_lang_name} (current translation, estimated {ratio}x the speaking "
        f"duration of the source): {target_text}"
    )
    parts.append("=== END CURRENT SEGMENT ===\n")

    if context_after:
        parts.append("=== FOLLOWING SEGMENTS (context only -- do not rewrite these) ===")
        for s, t in context_after:
            parts.append(_format_context_segment(s, t, source_lang_name, target_lang_name))
            parts.append("")
        parts.append("=== END FOLLOWING ===\n")

    parts.append(_INSTRUCTIONS.format(n=n, target_lang_name=target_lang_name))
    prompt = "\n".join(parts)
    try:
        resp = _client.messages.create(
            model=_MODEL,
            max_tokens=1024,
            messages=[{"role": "user", "content": prompt}],
        )
        # Don't assume content[0] is text -- a response can lead with a
        # thinking block or other non-text content depending on model/
        # settings. Find the first actual text block instead.
        text_block = next((b for b in resp.content if getattr(b, "type", None) == "text"), None)
        if text_block is None:
            raise SuggestionError(
                f"Claude's response had no text content (stop_reason={resp.stop_reason!r})."
            )
        raw = text_block.text.strip()
        # tolerate the model wrapping the array in a code fence
        if raw.startswith("```"):
            raw = raw.strip("`")
            raw = raw.split("\n", 1)[1] if "\n" in raw else raw
        alternatives = json.loads(raw)
        if isinstance(alternatives, list) and alternatives:
            return [str(a) for a in alternatives]
        raise SuggestionError("Claude returned an empty or unparseable response.")
    except SuggestionError:
        raise
    except Exception as e:
        # Never return the raw error as if it were a usable translation --
        # that would get written straight into the Target cell and saved.
        # Print the full traceback to stdout so it shows up in the Render
        # logs -- the UI only ever sees str(e), which is too short to debug.
        print("suggest_alternatives failed:", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        raise SuggestionError(str(e)) from e
