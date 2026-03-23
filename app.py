"""
app.py — PyRunner Flask backend
"""
import json
import logging
import os
import shutil
import sys
import threading
import uuid
import time
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, request, jsonify, send_file, render_template
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).parent
sys.path.insert(0, str(BASE_DIR))

from runner import get_docker_status, list_conda_envs, run_python_file
from pdf_gen import generate_pdf

RUNS_DIR = BASE_DIR / "runs"
RUNS_DIR.mkdir(parents=True, exist_ok=True)
STATE_PATH = RUNS_DIR / "queue_state.json"
MAX_STORED_TEXT = 200000
LOG_PATH = RUNS_DIR / "pyrunner.log"

app = Flask(__name__, template_folder=str(BASE_DIR / "templates"))
app.config["TEMPLATES_AUTO_RELOAD"] = True


def _setup_logging() -> None:
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    root = logging.getLogger()
    if root.handlers:
        return

    root.setLevel(logging.INFO)

    sh = logging.StreamHandler()
    sh.setFormatter(formatter)
    root.addHandler(sh)

    fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
    fh.setFormatter(formatter)
    root.addHandler(fh)


_setup_logging()
logger = logging.getLogger("pyrunner.app")


jobs: dict[str, dict] = {}
job_order: list[str] = []
jobs_lock = threading.RLock()
worker_wakeup = threading.Event()
boot_lock = threading.Lock()
bootstrapped = False


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _trim_text(value: str | None) -> str:
    s = str(value or "")
    if len(s) <= MAX_STORED_TEXT:
        return s
    return s[:MAX_STORED_TEXT] + "\n...[truncated]"


def _save_state() -> None:
    with jobs_lock:
        serial = {
            "job_order": job_order,
            "jobs": jobs,
        }
    tmp_path = STATE_PATH.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(serial, ensure_ascii=True), encoding="utf-8")
    tmp_path.replace(STATE_PATH)


def _load_state() -> None:
    if not STATE_PATH.exists():
        return
    try:
        raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return

    loaded_order = raw.get("job_order", []) if isinstance(raw, dict) else []
    loaded_jobs = raw.get("jobs", {}) if isinstance(raw, dict) else {}
    if not isinstance(loaded_order, list) or not isinstance(loaded_jobs, dict):
        return

    with jobs_lock:
        jobs.clear()
        job_order.clear()
        for job_id in loaded_order:
            job = loaded_jobs.get(job_id)
            if not isinstance(job, dict):
                continue
            status = job.get("status", "queued")
            if status == "running":
                status = "queued"
            job["status"] = status
            jobs[job_id] = job
            job_order.append(job_id)
    logger.info("Loaded queue state with %s jobs", len(job_order))


def _public_job(job: dict) -> dict:
    return {
        "job_id": job["job_id"],
        "status": job.get("status"),
        "file_path": job.get("file_path"),
        "filename": job.get("filename"),
        "env_name": job.get("env_name"),
        "timeout": job.get("timeout"),
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "return_code": job.get("return_code"),
        "duration": job.get("duration"),
        "stdout": job.get("stdout", ""),
        "stderr": job.get("stderr", ""),
        "images": job.get("images", []),
        "pdf_ready": job.get("pdf_ready", False),
        "pdf_name": job.get("pdf_name"),
        "pdf_error": job.get("pdf_error"),
        "error": job.get("error"),
    }


def _enqueue_job(file_path: str, env_name: str, timeout: int) -> dict:
    job_id = str(uuid.uuid4())[:8]
    job_dir = RUNS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    job = {
        "job_id": job_id,
        "status": "queued",
        "file_path": str(file_path),
        "filename": Path(file_path).name,
        "env_name": env_name or "",
        "timeout": timeout,
        "job_dir": str(job_dir),
        "created_at": _iso_now(),
        "started_at": None,
        "finished_at": None,
        "return_code": None,
        "duration": None,
        "stdout": "",
        "stderr": "",
        "images": [],
        "pdf_ready": False,
        "pdf_name": None,
        "pdf_error": None,
        "error": None,
    }

    with jobs_lock:
        jobs[job_id] = job
        job_order.append(job_id)
    logger.info("Enqueued job=%s file=%s env=%s timeout=%ss", job_id, file_path, env_name or "system", timeout)
    _save_state()
    worker_wakeup.set()
    return _public_job(job)


def _process_job(job_id: str) -> None:
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return
        job["status"] = "running"
        job["started_at"] = _iso_now()
        job["error"] = None
        job["pdf_error"] = None
    _save_state()
    logger.info("Job started job=%s", job_id)

    t0 = time.time()
    result = {
        "stdout": "",
        "stderr": "",
        "return_code": -1,
        "images": [],
    }
    pdf_name = None
    pdf_ready = False
    pdf_error = None
    error = None

    try:
        file_path = job["file_path"]
        env_name = job["env_name"]
        timeout = int(job["timeout"])
        job_dir = job["job_dir"]

        result = run_python_file(
            file_path,
            env_name,
            job_dir,
            timeout,
            execution_mode="docker",
        )

        try:
            source_code = Path(file_path).read_text(encoding="utf-8", errors="replace")
        except Exception:
            source_code = "(could not read source)"

        pdf_name = Path(file_path).stem + f"_{job_id}.pdf"
        pdf_path = Path(job_dir) / pdf_name
        try:
            generate_pdf(
                filename=Path(file_path).name,
                source_code=source_code,
                stdout=result["stdout"],
                stderr=result["stderr"],
                images=result["images"],
                output_path=str(pdf_path),
            )
            pdf_ready = pdf_path.exists()
            if not pdf_ready:
                pdf_error = "PDF file was not created."
        except Exception as exc:
            pdf_ready = False
            pdf_name = None
            pdf_error = str(exc)
    except Exception as exc:
        error = str(exc)

    duration = round(time.time() - t0, 3)
    return_code = int(result.get("return_code", -1))
    status = "completed"
    if error or return_code != 0 or not pdf_ready:
        status = "failed"

    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return
        job.update(
            {
                "status": status,
                "finished_at": _iso_now(),
                "duration": duration,
                "return_code": return_code,
                "stdout": _trim_text(result.get("stdout", "")),
                "stderr": _trim_text(result.get("stderr", "")),
                "images": result.get("images", []),
                "pdf_ready": pdf_ready,
                "pdf_name": pdf_name if pdf_ready else None,
                "pdf_error": pdf_error,
                "error": error,
            }
        )
    _save_state()
    logger.info(
        "Job finished job=%s status=%s code=%s duration=%ss pdf_ready=%s",
        job_id,
        status,
        return_code,
        duration,
        pdf_ready,
    )
    if error:
        logger.error("Job error job=%s error=%s", job_id, error)
    if job.get("stderr"):
        logger.info("Job stderr job=%s: %s", job_id, job.get("stderr")[:500])


def _worker_loop() -> None:
    while True:
        job_id = None
        with jobs_lock:
            for jid in job_order:
                if jobs.get(jid, {}).get("status") == "queued":
                    job_id = jid
                    break

        if not job_id:
            worker_wakeup.clear()
            worker_wakeup.wait(timeout=1.0)
            continue

        _process_job(job_id)


def _start_worker() -> None:
    t = threading.Thread(target=_worker_loop, name="pyrunner-worker", daemon=True)
    t.start()
    logger.info("Background worker started")


def _ensure_bootstrap() -> None:
    global bootstrapped
    if bootstrapped:
        return
    with boot_lock:
        if bootstrapped:
            return
        _load_state()
        _start_worker()
        bootstrapped = True
        logger.info("Bootstrap complete")


@app.before_request
def _bootstrap_before_request():
    _ensure_bootstrap()


@app.after_request
def add_no_cache_headers(response):
    """Always serve fresh UI/api responses while debugging local changes."""
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.route("/")
def index():
    app_version = int(time.time())
    return render_template("index.html", app_version=app_version)


@app.route("/api/envs")
def api_envs():
    return jsonify({"envs": list_conda_envs()})


@app.route("/api/run", methods=["POST"])
def api_run():
    data      = request.get_json(force=True)
    file_path = data.get("file_path", "").strip()
    env_name  = data.get("env_name", "")
    try:
        timeout = int(data.get("timeout", 120))
    except (TypeError, ValueError):
        timeout = 120

    if not file_path:
        logger.warning("Rejected /api/run request: missing file path")
        return jsonify({"error": "No file path provided."}), 400
    if not os.path.isfile(file_path):
        logger.warning("Rejected /api/run request: file not found path=%s", file_path)
        return jsonify({"error": f"File not found: {file_path}"}), 400

    return jsonify(_enqueue_job(file_path, env_name, timeout))


@app.route("/api/run-upload", methods=["POST"])
def api_run_upload():
    if "file" not in request.files:
        logger.warning("Rejected /api/run-upload request: no file part")
        return jsonify({"error": "No uploaded file provided."}), 400

    uploaded = request.files["file"]
    if not uploaded or not uploaded.filename:
        logger.warning("Rejected /api/run-upload request: empty filename")
        return jsonify({"error": "Uploaded file is empty."}), 400

    original_name = secure_filename(uploaded.filename)
    if not original_name.lower().endswith(".py"):
        logger.warning("Rejected /api/run-upload request: non-python file name=%s", original_name)
        return jsonify({"error": "Only .py files are supported."}), 400

    env_name = request.form.get("env_name", "")
    try:
        timeout = int(request.form.get("timeout", "120"))
    except (TypeError, ValueError):
        timeout = 120

    upload_job = str(uuid.uuid4())[:8]
    upload_dir = RUNS_DIR / upload_job / "upload"
    upload_dir.mkdir(parents=True, exist_ok=True)
    saved_path = upload_dir / original_name
    uploaded.save(str(saved_path))

    return jsonify(_enqueue_job(str(saved_path), env_name, timeout))


@app.route("/api/jobs")
def api_jobs():
    with jobs_lock:
        payload = [_public_job(jobs[jid]) for jid in reversed(job_order) if jid in jobs]
    return jsonify({"jobs": payload})


@app.route("/api/jobs/<job_id>")
def api_job(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return jsonify({"error": "Job not found"}), 404
        payload = _public_job(job)
    return jsonify(payload)


@app.route("/api/jobs/<job_id>/cancel", methods=["POST"])
def api_job_cancel(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return jsonify({"error": "Job not found"}), 404
        if job.get("status") != "queued":
            return jsonify({"error": "Only queued jobs can be canceled."}), 400
        job["status"] = "canceled"
        job["finished_at"] = _iso_now()
    logger.info("Canceled queued job=%s", job_id)
    _save_state()
    return jsonify(_public_job(job))


@app.route("/api/jobs/<job_id>", methods=["DELETE"])
def api_job_delete(job_id):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return jsonify({"error": "Job not found"}), 404

        status = job.get("status")
        if status in ("queued", "running"):
            return jsonify({"error": "Only finished jobs can be removed."}), 400

        job_dir = job.get("job_dir")
        jobs.pop(job_id, None)
        if job_id in job_order:
            job_order.remove(job_id)

    if job_dir:
        try:
            shutil.rmtree(job_dir, ignore_errors=True)
        except Exception:
            pass

    logger.info("Deleted finished job=%s", job_id)
    _save_state()
    return jsonify({"ok": True, "job_id": job_id})


@app.route("/api/system/status")
def api_system_status():
    status = get_docker_status()
    return jsonify(status)


@app.route("/api/download/<job_id>/<pdf_name>")
def api_download(job_id, pdf_name):
    # Sanitise
    if ".." in job_id or ".." in pdf_name:
        return jsonify({"error": "Bad path"}), 400
    pdf_path = RUNS_DIR / job_id / pdf_name
    if not pdf_path.exists():
        return jsonify({"error": "PDF not found"}), 404
    return send_file(str(pdf_path), as_attachment=True,
                     download_name=pdf_name, mimetype="application/pdf")


@app.route("/api/source")
def api_source():
    file_path = request.args.get("path", "").strip()
    if not file_path:
        return jsonify({"error": "No path provided"}), 400
    if not os.path.isfile(file_path):
        return jsonify({"error": f"File not found: {file_path}"}), 404

    try:
        source = Path(file_path).read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return jsonify({"error": f"Could not read file: {exc}"}), 500

    return jsonify({"source": source})


@app.route("/api/image")
def api_image():
    image_path = request.args.get("path", "").strip()
    if not image_path:
        return jsonify({"error": "No path provided"}), 400
    if not os.path.isfile(image_path):
        return jsonify({"error": f"Image not found: {image_path}"}), 404

    try:
        return send_file(str(image_path))
    except Exception as exc:
        return jsonify({"error": f"Could not open image: {exc}"}), 500


@app.route("/api/dev/stamp")
def api_dev_stamp_compat():
    """Compatibility route for stale browser tabs from older frontend builds."""
    return jsonify({"stamp": 0, "deprecated": True})


if __name__ == "__main__":
    dev_mode = os.environ.get("PYRUNNER_DEV", "0") == "1"
    port = int(os.environ.get("PORT", "5000"))

    _ensure_bootstrap()

    logger.info("PyRunner starting at http://127.0.0.1:%s (dev=%s)", port, dev_mode)
    app.run(
        debug=dev_mode,
        use_reloader=dev_mode,
        port=port,
        host="0.0.0.0",
    )
