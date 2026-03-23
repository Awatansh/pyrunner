"""
runner.py — Executes Python files in a chosen conda env,
auto-patches matplotlib, and collects output images.
"""
import os
import subprocess
import glob
import shutil
import sys
import logging
from pathlib import Path

# ---------------------------------------------------------------------------
# Shim injected at the TOP of every user script before execution.
# - Forces Agg backend (non-interactive) so no GUI windows pop up
# - Patches plt.show() to save the figure to disk instead
# - Registers an atexit hook that saves any figures the user never "showed"
# - Exposes PYRUNNER_OUTPUT_DIR so user code can savefig there explicitly
# ---------------------------------------------------------------------------
MATPLOTLIB_SHIM = r'''
import os as _os, sys as _sys, atexit as _atexit

_PYRUNNER_OUT = r"{output_dir}"
_os.environ["PYRUNNER_OUTPUT_DIR"] = _PYRUNNER_OUT
_os.makedirs(_PYRUNNER_OUT, exist_ok=True)

try:
    import matplotlib as _mpl
    _mpl.use("Agg")           # must be set BEFORE importing pyplot
    import matplotlib.pyplot as _plt

    _fig_counter = [0]

    def _save_figure(fig=None):
        _fig_counter[0] += 1
        _path = _os.path.join(_PYRUNNER_OUT, f"figure_{_fig_counter[0]:03d}.png")
        (fig or _plt).savefig(_path, bbox_inches="tight", dpi=150)
        print(f"[PyRunner] figure saved → {_path}", file=_sys.stderr)
        return _path

    # Patch show
    _original_show = _plt.show
    def _patched_show(*a, **kw):
        for fn in _plt.get_fignums():
            _save_figure(_plt.figure(fn))
        _plt.close("all")
    _plt.show = _patched_show

    # Also patch Figure.show on individual figure objects
    try:
        from matplotlib.figure import Figure as _Figure
        _orig_fig_show = _Figure.show
        def _fig_show_patch(self, *a, **kw):
            _save_figure(self)
        _Figure.show = _fig_show_patch
    except Exception:
        pass

    # atexit: grab anything never explicitly shown / saved
    def _atexit_save():
        figs = _plt.get_fignums()
        if figs:
            for fn in figs:
                _save_figure(_plt.figure(fn))
            _plt.close("all")
    _atexit.register(_atexit_save)

except ImportError:
    pass  # matplotlib not installed in this env — that's fine

# ===== USER CODE BEGINS =====
'''

BASE_DIR = Path(__file__).parent
DEFAULT_DOCKER_IMAGE = os.environ.get("PYRUNNER_DOCKER_IMAGE", "pyrunner-exec:latest")
RUNNER_LOG = logging.getLogger("pyrunner.runner")


def _find_conda():
    """Return full path to conda executable, or None."""
    # Try 'conda' on PATH first
    found = shutil.which("conda")
    if found:
        return found

    user_home = os.path.expanduser("~")

    # Common install locations
    for candidate in [
        # Windows
        os.path.join(user_home, "miniconda3", "Scripts", "conda.exe"),
        os.path.join(user_home, "anaconda3", "Scripts", "conda.exe"),
        os.path.join(user_home, "AppData", "Local", "miniconda3", "Scripts", "conda.exe"),
        os.path.join(user_home, "AppData", "Local", "anaconda3", "Scripts", "conda.exe"),
        r"C:\ProgramData\miniconda3\Scripts\conda.exe",
        r"C:\ProgramData\anaconda3\Scripts\conda.exe",
        # Unix-like
        os.path.expanduser("~/miniconda3/bin/conda"),
        os.path.expanduser("~/anaconda3/bin/conda"),
        "/opt/conda/bin/conda",
        "/usr/local/bin/conda",
    ]:
        if os.path.isfile(candidate):
            return candidate
    return None


def _discover_local_envs():
    """Best-effort discovery for envs when conda cli is not on PATH."""
    envs = []
    home = os.path.expanduser("~")
    env_roots = [
        os.path.join(home, ".conda", "envs"),
        os.path.join(home, "miniconda3", "envs"),
        os.path.join(home, "anaconda3", "envs"),
        r"C:\ProgramData\miniconda3\envs",
        r"C:\ProgramData\anaconda3\envs",
    ]
    seen = set()
    for root in env_roots:
        if not os.path.isdir(root):
            continue
        for name in os.listdir(root):
            env_path = os.path.join(root, name)
            if not os.path.isdir(env_path) or name in seen:
                continue
            seen.add(name)
            envs.append({"name": name, "path": env_path})
    return envs


def _resolve_python_cmd(env_name: str, script_path: str):
    """Return a command list that runs script_path inside requested env."""
    env_name = (env_name or "").strip()
    conda = _find_conda()
    if conda and env_name and env_name not in ("system", "default"):
        # Keep capture enabled so stdout/stderr are returned to frontend.
        return [conda, "run", "-n", env_name, "python", script_path]

    if env_name and env_name not in ("system", "default"):
        home = os.path.expanduser("~")
        direct_candidates = [
            os.path.join(home, ".conda", "envs", env_name, "python.exe"),
            os.path.join(home, "miniconda3", "envs", env_name, "python.exe"),
            os.path.join(home, "anaconda3", "envs", env_name, "python.exe"),
            rf"C:\ProgramData\miniconda3\envs\{env_name}\python.exe",
            rf"C:\ProgramData\anaconda3\envs\{env_name}\python.exe",
            os.path.join(home, ".conda", "envs", env_name, "bin", "python"),
            os.path.join(home, "miniconda3", "envs", env_name, "bin", "python"),
            os.path.join(home, "anaconda3", "envs", env_name, "bin", "python"),
        ]
        for candidate in direct_candidates:
            if os.path.isfile(candidate):
                return [candidate, script_path]

    return [sys.executable, script_path]


def _docker_available() -> bool:
    return shutil.which("docker") is not None


def _docker_daemon_ready() -> tuple[bool, str]:
    try:
        check = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=12,
        )
        if check.returncode == 0:
            return True, ""
        msg = (check.stderr or check.stdout or "docker info failed").strip()
        return False, msg
    except Exception as exc:
        return False, str(exc)


def _ensure_docker_image(image: str) -> tuple[bool, str]:
    """Ensure execution image exists. Optionally auto-build from Dockerfile."""
    if not _docker_available():
        return False, "Docker CLI not found. Install Docker Desktop and ensure 'docker' is on PATH."

    ready, reason = _docker_daemon_ready()
    if not ready:
        return False, f"Docker daemon unavailable: {reason}"

    try:
        inspect = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if inspect.returncode == 0:
            return True, ""
    except Exception:
        pass

    auto_build = os.environ.get("PYRUNNER_DOCKER_AUTO_BUILD", "1") == "1"
    if not auto_build:
        return False, f"Docker image '{image}' not found. Build it first."

    dockerfile = BASE_DIR / "Dockerfile.runner"
    if not dockerfile.exists():
        return False, f"Dockerfile not found: {dockerfile}"

    build = subprocess.run(
        ["docker", "build", "-t", image, "-f", str(dockerfile), str(BASE_DIR)],
        capture_output=True,
        text=True,
        timeout=900,
    )
    if build.returncode != 0:
        msg = (build.stderr or build.stdout or "docker build failed").strip()
        return False, f"Could not build Docker image '{image}': {msg}"
    return True, ""


def get_docker_status(image: str | None = None) -> dict:
    image = image or DEFAULT_DOCKER_IMAGE
    cli_ok = _docker_available()
    if not cli_ok:
        return {
            "docker_cli": False,
            "docker_daemon": False,
            "image": image,
            "image_present": False,
            "reason": "Docker CLI not found",
        }

    daemon_ok, daemon_reason = _docker_daemon_ready()
    if not daemon_ok:
        return {
            "docker_cli": True,
            "docker_daemon": False,
            "image": image,
            "image_present": False,
            "reason": daemon_reason,
        }

    inspect = subprocess.run(
        ["docker", "image", "inspect", image],
        capture_output=True,
        text=True,
        timeout=15,
    )
    image_present = inspect.returncode == 0
    return {
        "docker_cli": True,
        "docker_daemon": True,
        "image": image,
        "image_present": image_present,
        "reason": "" if image_present else (inspect.stderr or inspect.stdout or "image not found").strip(),
    }


def list_conda_envs():
    """
    Returns a list of dicts: [{name, path}, …]
    Falls back to [{'name': 'base (conda not found)', 'path': ''}] on error.
    """
    conda = _find_conda()
    if not conda:
        discovered = _discover_local_envs()
        if discovered:
            return discovered
        return [{"name": "system", "path": "", "warning": "conda not found - will use current Python"}]

    try:
        result = subprocess.run(
            [conda, "env", "list", "--json"],
            capture_output=True, text=True, timeout=20
        )
        import json
        data = json.loads(result.stdout)
        envs = []
        for path in data.get("envs", []):
            name = os.path.basename(path)
            if name in ("miniconda3", "anaconda3", "miniforge3"):
                name = "base"
            envs.append({"name": name, "path": path})
        if not envs:
            envs = [{"name": "system", "path": ""}]
        return envs
    except Exception as e:
        return [{"name": "system", "path": "", "warning": str(e)}]


def run_python_file(
    py_path: str,
    env_name: str,
    job_dir: str,
    timeout: int = 120,
    execution_mode: str = "docker",
    docker_image: str | None = None,
) -> dict:
    """
    Run *py_path* inside the given conda environment.
    Returns:
      {stdout, stderr, return_code, images: [abs_paths…]}
    """
    images_dir = os.path.join(job_dir, "images")
    os.makedirs(images_dir, exist_ok=True)
    RUNNER_LOG.info(
        "run_python_file start file=%s env=%s mode=%s timeout=%ss",
        py_path,
        env_name or "system",
        execution_mode,
        timeout,
    )

    # ---- Read & patch source ------------------------------------------------
    with open(py_path, "r", encoding="utf-8", errors="replace") as fh:
        original = fh.read()

    if execution_mode == "docker":
        shim_out = "/work/images"
    else:
        shim_out = images_dir.replace("\\", "/")

    shim = MATPLOTLIB_SHIM.replace("{output_dir}", shim_out)
    patched_code = shim + original

    patched_path = os.path.join(job_dir, "_patched_" + os.path.basename(py_path))
    with open(patched_path, "w", encoding="utf-8") as fh:
        fh.write(patched_code)

    # ---- Build command -------------------------------------------------------
    script_dir = os.path.dirname(py_path) or os.getcwd()
    image = docker_image or DEFAULT_DOCKER_IMAGE

    # Snapshot existing files in source directory so we only return newly created outputs.
    image_exts = ("*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.svg")
    existing_in_src = set()
    for ext in image_exts:
        existing_in_src.update(glob.glob(os.path.join(script_dir, ext)))

    if execution_mode == "docker":
        ok, reason = _ensure_docker_image(image)
        if not ok:
            RUNNER_LOG.error("Docker preflight failed image=%s reason=%s", image, reason)
            return {
                "stdout": "",
                "stderr": reason,
                "return_code": -1,
                "images": [],
            }

        work_mount = Path(job_dir).resolve().as_posix()
        src_mount = Path(script_dir).resolve().as_posix()
        cmd = [
            "docker", "run", "--rm",
            "-v", f"{work_mount}:/work",
            "-v", f"{src_mount}:/src",
            "-w", "/src",
            "--network", "none",
            "-e", "MPLBACKEND=Agg",
            image,
            "python", f"/work/{os.path.basename(patched_path)}",
        ]
    else:
        cmd = _resolve_python_cmd(env_name, patched_path)

    # ---- Execute -------------------------------------------------------------
    try:
        RUNNER_LOG.info("Executing command: %s", " ".join(cmd))
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=script_dir,
            env={**os.environ, "MPLBACKEND": "Agg"},
        )
        stdout      = proc.stdout  or ""
        stderr_raw  = proc.stderr  or ""
        return_code = proc.returncode
    except subprocess.TimeoutExpired:
        stdout      = ""
        stderr_raw  = f"[PyRunner] Script timed out after {timeout} seconds."
        return_code = -1
        RUNNER_LOG.warning("Script timed out file=%s timeout=%ss", py_path, timeout)
    except FileNotFoundError as e:
        stdout      = ""
        stderr_raw  = f"[PyRunner] Could not launch process: {e}"
        return_code = -1
        RUNNER_LOG.error("Failed to launch process file=%s error=%s", py_path, e)

    # Strip internal PyRunner diagnostic lines from stderr shown to the user
    stderr_clean = "\n".join(
        ln for ln in stderr_raw.splitlines()
        if not ln.startswith("[PyRunner]")
    )

    # ---- Collect images ------------------------------------------------------
    images = []

    # 1. Figures saved by the shim (images_dir)
    for ext in image_exts:
        images.extend(glob.glob(os.path.join(images_dir, ext)))

    # 2. Any NEW images the script saved into its working directory
    for ext in image_exts:
        for img in glob.glob(os.path.join(script_dir, ext)):
            if img not in images and img not in existing_in_src:
                images.append(img)

    # 3. Any images dropped directly in job_dir by previous logic
    for ext in image_exts:
        for img in glob.glob(os.path.join(job_dir, ext)):
            if img not in images and "_patched_" not in img:
                images.append(img)

    images = sorted(set(images))

    RUNNER_LOG.info(
        "run_python_file end file=%s return_code=%s images=%s",
        py_path,
        return_code,
        len(images),
    )

    return {
        "stdout":      stdout,
        "stderr":      stderr_clean,
        "return_code": return_code,
        "images":      images,
    }
