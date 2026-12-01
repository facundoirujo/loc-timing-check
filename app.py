import csv
import io
import json
import os
import tempfile
import uuid

from flask import Flask, request, redirect, url_for, render_template, send_file, abort

from parser_lib.bilingual_parser import parse_file, ParseError
from parser_lib.duration import list_languages, compare_segment, LANG_PROFILES
from parser_lib import claude_helper

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB uploads

JOBS_DIR = os.path.join(tempfile.gettempdir(), "loc_timing_check_jobs")
os.makedirs(JOBS_DIR, exist_ok=True)


def _job_path(job_id):
    safe = "".join(c for c in job_id if c.isalnum() or c == "-")
    return os.path.join(JOBS_DIR, f"{safe}.json")


def _load_job(job_id):
    path = _job_path(job_id)
    if not os.path.exists(path):
        abort(404)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _save_job(job_id, data):
    with open(_job_path(job_id), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


@app.route("/", methods=["GET"])
def upload_form():
    return render_template("upload.html", languages=list_languages())


@app.route("/upload", methods=["POST"])
def upload():
    file = request.files.get("bilingual_file")
    target_lang = request.form.get("target_lang")
    threshold = request.form.get("threshold", "1.10")

    if not file or file.filename == "":
        return render_template("upload.html", languages=list_languages(), error="Please choose a file.")
    if target_lang not in LANG_PROFILES:
        return render_template("upload.html", languages=list_languages(), error="Please choose a valid target language.")
    try:
        threshold = float(threshold)
    except ValueError:
        threshold = 1.10

    ext = os.path.splitext(file.filename)[1].lower()
    tmp_path = os.path.join(tempfile.gettempdir(), f"{uuid.uuid4().hex}{ext}")
    file.save(tmp_path)

    try:
        segments = parse_file(tmp_path)
    except ParseError as e:
        return render_template("upload.html", languages=list_languages(), error=str(e))
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

    job_id = uuid.uuid4().hex
    job = {
        "job_id": job_id,
        "source_lang": "en",
        "target_lang": target_lang,
        "threshold": threshold,
        "segments": segments,
        "locked_ids": [],
        "results": None,
    }
    _save_job(job_id, job)
    return redirect(url_for("review", job_id=job_id))


@app.route("/review/<job_id>", methods=["GET"])
def review(job_id):
    job = _load_job(job_id)
    return render_template("review.html", job=job)


@app.route("/review/<job_id>", methods=["POST"])
def review_submit(job_id):
    job = _load_job(job_id)
    locked_ids = request.form.getlist("locked")
    job["locked_ids"] = locked_ids
    _save_job(job_id, job)
    return redirect(url_for("analyze", job_id=job_id))


@app.route("/analyze/<job_id>", methods=["GET"])
def analyze(job_id):
    job = _load_job(job_id)
    source_lang = job["source_lang"]
    target_lang = job["target_lang"]
    threshold = job["threshold"]
    locked_ids = set(job["locked_ids"])
    source_lang_name = LANG_PROFILES[source_lang]["name"]
    target_lang_name = LANG_PROFILES[target_lang]["name"]

    results = []
    for seg in job["segments"]:
        is_locked = seg["id"] in locked_ids
        cmp = compare_segment(seg["source"], source_lang, seg["target"], target_lang)
        flagged = bool(is_locked and cmp["ratio"] is not None and cmp["ratio"] > threshold)
        suggestions = []
        if flagged and claude_helper.is_available():
            suggestions = claude_helper.suggest_alternatives(
                seg["source"], source_lang_name, seg["target"], target_lang_name, cmp["ratio"]
            )
        results.append(
            {
                "id": seg["id"],
                "source": seg["source"],
                "target": seg["target"],
                "locked": is_locked,
                "flagged": flagged,
                "ratio": cmp["ratio"],
                "suggestions": suggestions,
            }
        )

    job["results"] = results
    _save_job(job_id, job)
    return redirect(url_for("results", job_id=job_id))


@app.route("/results/<job_id>", methods=["GET"])
def results(job_id):
    job = _load_job(job_id)
    if job["results"] is None:
        return redirect(url_for("review", job_id=job_id))
    flagged_count = sum(1 for r in job["results"] if r["flagged"])
    return render_template(
        "results.html",
        job=job,
        flagged_count=flagged_count,
        claude_available=claude_helper.is_available(),
    )


@app.route("/export/<job_id>.csv", methods=["GET"])
def export_csv(job_id):
    job = _load_job(job_id)
    if job["results"] is None:
        abort(404)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "Source", "Target", "Locked", "Flagged", "Duration Ratio", "Suggested Alternatives"])
    for r in job["results"]:
        writer.writerow(
            [
                r["id"],
                r["source"],
                r["target"],
                "yes" if r["locked"] else "",
                "yes" if r["flagged"] else "",
                r["ratio"],
                " | ".join(r["suggestions"]),
            ]
        )
    buf.seek(0)
    mem = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
    return send_file(
        mem,
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"timing_check_{job_id[:8]}.csv",
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
