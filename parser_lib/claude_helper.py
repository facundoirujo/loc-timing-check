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


_PROMPT_TEMPLATE = """You are helping a localization team fix a dubbing/TTS timing problem.
The source line below has to be dubbed into {target_lang_name}, but the existing
translation runs noticeably longer to speak than the source, and the video clip
it's dubbed over has a fixed duration (a locked talking-head shot), so the
dub cannot simply run long.

Source ({source_lang_name}): {source_text}
Current translation ({target_lang_name}), estimated {ratio}x the speaking duration of the source: {target_text}

Propose {n} alternative {target_lang_name} translations that:
- preserve the meaning and register of the source as closely as possible
- are noticeably shorter to speak (fewer syllables / more compact phrasing)
- still sound natural and idiomatic, not telegraphic or robotic

Respond with ONLY a JSON array of {n} strings (the alternative translations), no other text.
"""


def suggest_alternatives(source_text, source_lang_name, target_text, target_lang_name, ratio, n=3):
    if not _client:
        return []

    prompt = _PROMPT_TEMPLATE.format(
        source_lang_name=source_lang_name,
        target_lang_name=target_lang_name,
        source_text=source_text,
        target_text=target_text,
        ratio=ratio,
        n=n,
    )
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
