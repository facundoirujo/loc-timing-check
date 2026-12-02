import csv
import hmac
import io
import json
import os
import tempfile
import time
import uuid

from flask import Flask, request, redirect, url_for, render_template, send_file, abort, jsonify, Response

from parser_lib.bilingual_parser import parse_file_full, ParseError
from parser_lib.duration import list_languages, compare_segment, LANG_PROFILES
from parser_lib.rtf_table_parser import patch_cells
from parser_lib import claude_helper, qa_rules, captions

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB uploads

JOBS_DIR = os.path.join(tempfile.gettempdir(), "loc_timing_check_jobs")
os.makedirs(JOBS_DIR, exist_ok=True)

# Shared-password gate for everyone using the deployed app (external
# linguists included). Off by default (e.g. local dev via `python
# app.py` without setting these) -- set APP_USERNAME/APP_PASSWORD as
# env vars (on Render: dashboard env vars, left sync:false like the
# Anthropic key) to require a login prompt for the whole app.
APP_USERNAME = os.environ.get("APP_USERNAME", "")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")


@app.before_request
def _require_auth():
    if not APP_PASSWORD:
        return  # no password configured -- auth disabled
    auth = request.authorization
    if not auth or not (
        hmac.compare_digest(auth.username or "", APP_USERNAME)
        and hmac.compare_digest(auth.password or "", APP_PASSWORD)
    ):
        return Response(
            "Authentication required.",
            401,
            {"WWW-Authenticate": 'Basic realm="Dub Timing Check"'},
        )


def _safe_id(job_id):
    return "".join(c for c in job_id if c.isalnum() or c == "-")


def _job_json_path(job_id):
    return os.path.join(JOBS_DIR, f"{_safe_id(job_id)}.json")


def _job_raw_path(job_id):
    return os.path.join(JOBS_DIR, f"{_safe_id(job_id)}.original_rtf")


def _load_job(job_id):
    path = _job_json_path(job_id)
    if not os.path.exists(path):
        abort(404)
    # _save_job() now writes atomically, so this shouldn't race -- but
    # keep one short retry as a safety net against any leftover/odd
    # filesystem behavior rather than hard-failing the request.
    for attempt in range(2):
        with open(path, encoding="utf-8") as f:
            raw = f.read()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            if attempt == 0:
                time.sleep(0.05)
                continue
            raise


def _save_job(job_id, data):
    # Write atomically: a reader (another request's _load_job, running
    # concurrently) must never be able to observe a half-written or
    # truncated file. Write to a temp file in the same directory, then
    # rename over the real path -- os.replace() is atomic on both
    # Windows and POSIX, so a concurrent read always sees either the
    # old complete file or the new one, never a partial/empty one.
    final_path = _job_json_path(job_id)
    fd, tmp_path = tempfile.mkstemp(dir=JOBS_DIR, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        # On Windows, os.replace() can transiently raise PermissionError
        # ([WinError 5] Access is denied) if another thread has
        # final_path open for reading at this exact instant (a
        # concurrent _load_job call) -- not a real permissions problem,
        # just a brief file-handle conflict that doesn't happen on
        # POSIX. Retry briefly rather than failing the request.
        last_err = None
        for _attempt in range(20):
            try:
                os.replace(tmp_path, final_path)
                last_err = None
                break
            except PermissionError as e:
                last_err = e
                time.sleep(0.05)
        if last_err is not None:
            raise last_err
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _timing_info(seg, target_lang):
    """
    Returns {ratio, source_duration, target_duration, source_basis}.

    source_basis is "captions" when the segment has a real duration
    derived from an aligned VTT cue span (ground truth from the actual
    video), or "estimate" when it falls back to the syllable-count
    heuristic (e.g. no captions were uploaded, or this segment has no
    spoken counterpart -- a title/metadata row).

    Some segments (e.g. a talking head that starts speaking a couple of
    seconds into a locked clip, "UN-style") don't get the full source
    duration as their budget -- the target audio has to start after the
    lead-in and still finish within the same clip. Subtracting lead_in
    from the available source duration before taking the ratio reflects
    that tighter window. lead_in is in seconds; 0 (the default) leaves
    the ratio unchanged.
    """
    cmp = compare_segment(seg["source"], "en", seg["target"], target_lang)
    real_dur = seg.get("real_source_duration")
    if real_dur is not None:
        src_dur = real_dur
        source_basis = "captions"
    else:
        src_dur = cmp["source_duration"]
        source_basis = "estimate"

    lead_in = seg.get("lead_in", 0.0) or 0
    effective_src = max(src_dur - lead_in, 0.01)
    ratio = round(cmp["target_duration"] / effective_src, 3) if effective_src else None
    return {
        "ratio": ratio,
        "source_duration": round(src_dur, 2),
        "target_duration": cmp["target_duration"],
        "source_basis": source_basis,
    }


@app.route("/", methods=["GET"])
def upload_form():
    return render_template("upload.html", languages=list_languages())


@app.route("/upload", methods=["POST"])
def upload():
    file = request.files.get("bilingual_file")
    target_lang = request.form.get("target_lang")
    threshold = request.form.get("threshold", "1.10")
    rules_file = request.files.get("rules_file")
    rules_text = request.form.get("rules_text", "").strip()
    captions_file = request.files.get("captions_file")

    if not file or file.filename == "":
        return render_template("upload.html", languages=list_languages(), error="Please choose a file.")
    if target_lang not in LANG_PROFILES:
        return render_template("upload.html", languages=list_languages(), error="Please choose a valid target language.")
    try:
        threshold = float(threshold)
    except ValueError:
        threshold = 1.10

    if rules_file and rules_file.filename:
        raw = rules_file.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin1", errors="replace")
        rules_text = qa_rules.extract_text(text) if rules_file.filename.lower().endswith((".html", ".htm")) else text

    ext = os.path.splitext(file.filename)[1].lower()
    tmp_path = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4().hex}{ext}")
    file.save(tmp_path)

    try:
        parsed = parse_file_full(tmp_path)
    except ParseError as e:
        return render_template("upload.html", languages=list_languages(), error=str(e))
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    job_id = uuid.uuid4().hex

    if parsed["raw_bytes"] is not None:
        with open(_job_raw_path(job_id), "wb") as f:
            f.write(parsed["raw_bytes"])

    caption_matches = {}
    caption_match_count = 0
    if captions_file and captions_file.filename:
        raw = captions_file.read()
        try:
            vtt_text = raw.decode("utf-8")
        except UnicodeDecodeError:
            vtt_text = raw.decode("latin1", errors="replace")
        cues = captions.parse_vtt(vtt_text)
        caption_matches = captions.align_segments_to_cues(parsed["segments"], cues)
        caption_match_count = len(caption_matches)

    segments = []
    for seg in parsed["segments"]:
        real_duration = None
        if seg["id"] in caption_matches:
            start, end = caption_matches[seg["id"]]
            real_duration = round(end - start, 3)
        segments.append(
            {
                "id": seg["id"],
                "source": seg["source"],
                "original_target": seg["target"],
                "target": seg["target"],  # editable, starts as original
                "comment": seg["comment"],
                "locked": False,
                "suggested": False,
                "lead_in": 0.0,
                "real_source_duration": real_duration,
            }
        )

    job = {
        "job_id": job_id,
        "filename": file.filename,
        "ext": parsed["ext"],
        "source_lang": "en",
        "target_lang": target_lang,
        "threshold": threshold,
        "segments": segments,
        "row_spans": parsed["row_spans"],
        "source_row_indices": parsed["source_row_indices"],
        "target_col": parsed["target_col"],
        "comment_col": parsed["comment_col"],
        "rules_text": rules_text,
        "qa_checked": False,
        "caption_match_count": caption_match_count,
    }
    _save_job(job_id, job)
    return redirect(url_for("grid", job_id=job_id))


@app.route("/grid/<job_id>", methods=["GET"])
def grid(job_id):
    job = _load_job(job_id)
    source_profile = LANG_PROFILES["en"]
    target_profile = LANG_PROFILES[job["target_lang"]]
    for seg in job["segments"]:
        info = _timing_info(seg, job["target_lang"])
        seg["_ratio"] = info["ratio"]
        seg["_source_basis"] = info["source_basis"]
    return render_template(
        "grid.html",
        job=job,
        source_profile=source_profile,
        target_profile=target_profile,
        claude_available=claude_helper.is_available(),
        has_rules=bool(job.get("rules_text")),
    )


@app.route("/grid/<job_id>/set_threshold", methods=["POST"])
def set_threshold(job_id):
    job = _load_job(job_id)
    data = request.get_json(force=True)
    try:
        threshold = float(data.get("threshold"))
    except (TypeError, ValueError):
        return jsonify({"error": "Threshold must be a number."}), 400
    if threshold <= 0:
        return jsonify({"error": "Threshold must be greater than zero."}), 400
    job["threshold"] = threshold
    _save_job(job_id, job)
    return jsonify({"ok": True, "threshold": threshold})


@app.route("/grid/<job_id>/save", methods=["POST"])
def save_segment(job_id):
    job = _load_job(job_id)
    data = request.get_json(force=True)
    seg_id = str(data.get("id"))
    for seg in job["segments"]:
        if seg["id"] == seg_id:
            if "target" in data:
                seg["target"] = data["target"]
            if "locked" in data:
                seg["locked"] = bool(data["locked"])
            if "lead_in" in data:
                try:
                    seg["lead_in"] = max(float(data["lead_in"]), 0.0)
                except (TypeError, ValueError):
                    pass
            break
    else:
        abort(404)
    _save_job(job_id, job)
    return jsonify({"ok": True})


# How many neighboring segments (each side) to show Claude as context when
# shortening one segment -- enough to resolve most anaphora/cataphora and
# repeated-term consistency without ballooning the prompt.
_CONTEXT_BEFORE = 3
_CONTEXT_AFTER = 2


@app.route("/grid/<job_id>/suggest", methods=["POST"])
def suggest(job_id):
    job = _load_job(job_id)
    data = request.get_json(force=True)
    seg_id = str(data.get("id"))
    segments = job["segments"]
    idx = next((i for i, s in enumerate(segments) if s["id"] == seg_id), None)
    if idx is None:
        abort(404)
    seg = segments[idx]

    if not claude_helper.is_available():
        return jsonify({"error": "ANTHROPIC_API_KEY is not configured on this server."}), 400

    source_lang_name = LANG_PROFILES["en"]["name"]
    target_lang_name = LANG_PROFILES[job["target_lang"]]["name"]
    ratio = _timing_info(seg, job["target_lang"])["ratio"]
    context_before = [
        (s["source"], s["target"]) for s in segments[max(idx - _CONTEXT_BEFORE, 0):idx]
    ]
    context_after = [
        (s["source"], s["target"]) for s in segments[idx + 1:idx + 1 + _CONTEXT_AFTER]
    ]
    try:
        suggestions = claude_helper.suggest_alternatives(
            seg["source"], source_lang_name, seg["target"], target_lang_name, ratio, n=1,
            context_before=context_before, context_after=context_after,
        )
    except claude_helper.SuggestionError as e:
        # Important: do NOT touch seg["target"] or save the job here -- a
        # failed call must never overwrite the translator's existing text.
        return jsonify({"error": f"Suggestion request failed: {e}"}), 502

    seg["target"] = suggestions[0]
    seg["suggested"] = True
    _save_job(job_id, job)
    return jsonify({"suggestion": suggestions[0]})


@app.route("/grid/<job_id>/qa_check", methods=["POST"])
def qa_check(job_id):
    job = _load_job(job_id)
    if not job.get("rules_text"):
        return jsonify({"error": "No project style guide / rules were provided for this upload."}), 400
    if not claude_helper.is_available():
        return jsonify({"error": "ANTHROPIC_API_KEY is not configured on this server."}), 400

    target_lang_name = LANG_PROFILES[job["target_lang"]]["name"]
    notes_by_id = qa_rules.check_segments(job["segments"], job["rules_text"], target_lang_name)

    for seg in job["segments"]:
        note = notes_by_id.get(seg["id"])
        if note:
            seg["qa_note"] = note

    job["qa_checked"] = True
    _save_job(job_id, job)
    return jsonify({"notes": notes_by_id})


@app.route("/grid/<job_id>/export.csv", methods=["GET"])
def export_csv(job_id):
    job = _load_job(job_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "Source", "Target", "Locked", "Lead-in (s)", "Ratio", "Duration basis", "QA note"])
    for seg in job["segments"]:
        info = _timing_info(seg, job["target_lang"])
        writer.writerow(
            [
                seg["id"],
                seg["source"],
                seg["target"],
                "yes" if seg["locked"] else "",
                seg.get("lead_in", 0.0) or "",
                info["ratio"],
                info["source_basis"],
                seg.get("qa_note", ""),
            ]
        )
    buf.seek(0)
    mem = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
    return send_file(mem, mimetype="text/csv", as_attachment=True, download_name=f"timing_check_{job_id[:8]}.csv")


@app.route("/grid/<job_id>/export.rtf", methods=["GET"])
def export_rtf(job_id):
    job = _load_job(job_id)
    if job["ext"] != ".rtf":
        abort(400, "Round-trip export is only available for .rtf uploads.")

    raw_path = _job_raw_path(job_id)
    if not os.path.exists(raw_path):
        abort(404)
    with open(raw_path, "rb") as f:
        raw_bytes = f.read()

    row_spans = job["row_spans"]
    source_row_indices = job["source_row_indices"]
    target_col = job["target_col"]
    comment_col = job["comment_col"]

    edits = {}
    for seg, row_idx in zip(job["segments"], source_row_indices):
        if seg["target"] != seg["original_target"]:
            edits[(row_idx, target_col)] = ("replace", seg["target"])
        qa_note = seg.get("qa_note")
        if qa_note:
            edits[(row_idx, comment_col)] = ("append", qa_note)

    if not edits:
        patched = raw_bytes
    else:
        patched = patch_cells(raw_bytes, row_spans, edits)

    mem = io.BytesIO(patched)
    base = os.path.splitext(job.get("filename") or "export")[0]
    return send_file(
        mem,
        mimetype="application/rtf",
        as_attachment=True,
        download_name=f"{base}_edited.rtf",
    )


if __name__ == "__main__":
    # threaded=True so a slow in-flight Claude call (AI suggestion / QA
    # check) doesn't block other requests (e.g. autosave on a different
    # row) behind it in the dev server's request queue.
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True, threaded=True)
