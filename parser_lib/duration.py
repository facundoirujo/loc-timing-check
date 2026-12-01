"""
Estimates how long a line of text takes to speak, for the purpose of
flagging source/target duration mismatches in dubbed video segments.

This is intentionally a simple, transparent heuristic (vowel-group
syllable counting), NOT a phonetic or TTS-accurate model. Treat its
output as a *relative* ratio between source and target, not an
absolute duration in seconds, until the per-language `speaking_rate`
values in lang_profiles.json have been calibrated against real
recorded audio for that language pair.
"""
import json
import re
import os

_PROFILES_PATH = os.path.join(os.path.dirname(__file__), "lang_profiles.json")

with open(_PROFILES_PATH, encoding="utf-8") as f:
    LANG_PROFILES = json.load(f)


def list_languages():
    """Return [(code, name), ...] sorted by name, for populating a dropdown."""
    return sorted(
        ((code, p["name"]) for code, p in LANG_PROFILES.items()),
        key=lambda x: x[1],
    )


def _word_tokens(text):
    return re.findall(r"[^\W\d_]+", text, flags=re.UNICODE)


def _count_syllables_vowel_groups(word, vowel_chars):
    word = word.lower()
    if not vowel_chars:
        return max(len(word), 1)
    pattern = f"[{re.escape(vowel_chars)}]+"
    groups = re.findall(pattern, word)
    return max(len(groups), 1)


def estimate_duration_seconds(text, lang_code):
    """
    Returns (duration_seconds, unit_count, unit_label) for the given text
    in the given language code (must be a key in lang_profiles.json).
    """
    profile = LANG_PROFILES.get(lang_code)
    if profile is None:
        raise ValueError(f"Unknown language code: {lang_code}")

    rate = profile.get("speaking_rate", 4.0)
    mode = profile.get("mode", "syllables")

    if mode == "char_count":
        # No reliable syllable model available (e.g. logographic scripts) -
        # fall back to character count, rate is chars/sec.
        units = len(re.sub(r"\s", "", text))
        label = "characters"
    else:
        words = _word_tokens(text)
        vowels = profile.get("vowels", "aeiou")
        units = sum(_count_syllables_vowel_groups(w, vowels) for w in words)
        label = "syllables"

    units = max(units, 1)
    duration = units / rate if rate else 0.0
    return duration, units, label


def compare_segment(source_text, source_lang, target_text, target_lang):
    """
    Returns a dict with duration estimates for both sides and the
    target/source ratio (>1.0 means the target is estimated to run
    longer than the source).
    """
    src_dur, src_units, src_label = estimate_duration_seconds(source_text, source_lang)
    tgt_dur, tgt_units, tgt_label = estimate_duration_seconds(target_text, target_lang)
    ratio = (tgt_dur / src_dur) if src_dur else None
    return {
        "source_duration": round(src_dur, 2),
        "source_units": src_units,
        "source_unit_label": src_label,
        "target_duration": round(tgt_dur, 2),
        "target_units": tgt_units,
        "target_unit_label": tgt_label,
        "ratio": round(ratio, 3) if ratio is not None else None,
    }
