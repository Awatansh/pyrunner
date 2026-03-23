# PyRunner

Run Python scripts through a backend queue and execute them inside Docker,
then export a readable PDF report with:

- syntax-highlighted source code
- terminal output (stdout/stderr)
- captured figure outputs

## Quick Start

```bash
pip install -r requirements.txt
docker build -t pyrunner-exec:latest -f Dockerfile.runner .
python app.py
# open http://127.0.0.1:5000
```

The Docker image installs packages from `requirements.docker.txt` (synced from your
`universe` env with Linux-safe filtering). Build once, then runs reuse the same image.
Packages are not re-downloaded on every job run.

## Use universe env for API server

```bash
conda activate universe
python app.py
```

The API server runs in your current Python environment.
Submitted files run in Docker image `pyrunner-exec:latest`.

## Production mode

```bash
PYRUNNER_DEV=0 python app.py
```

Optional environment variables:

- `PYRUNNER_DOCKER_IMAGE` (default: `pyrunner-exec:latest`)
- `PYRUNNER_DOCKER_AUTO_BUILD` (default: `1`)

## Refresh Docker dependencies from universe

If you add packages to `universe`, regenerate `requirements.docker.txt` and rebuild once:

```bash
conda run -p C:\Users\awatansh\.conda\envs\universe python -m pip freeze > requirements.docker.txt
docker build -t pyrunner-exec:latest -f Dockerfile.runner .
```

## How it works

1. Add local Python files (path or upload) in the UI and submit.
2. Backend stores jobs in a persistent queue (`runs/queue_state.json`).
3. Worker pulls jobs and runs patched scripts inside Docker.
4. Stdout, stderr, and figure files are collected per job.
5. PDF is generated: Source Code -> Terminal Output -> Figures.
6. Browser polls job statuses from backend (`/api/jobs`). Refresh does not lose queue state.

## Image capture modes

- Auto-patch: plt.show() silently redirected (no code changes needed)
- Manual: plt.savefig() calls also captured
- Custom: save to os.environ["PYRUNNER_OUTPUT_DIR"]

## Project Structure

pyrunner/
├── app.py Flask server + persistent queue API
├── runner.py Execution engine + Docker runner + matplotlib shim
├── Dockerfile.runner Docker execution image
├── pdf_gen.py PDF report generator
├── requirements.txt
├── templates/index.html
└── runs/ Job data + queue state

## Notes

- Queue is maintained in backend and survives browser reloads.
- Worker is process-local; run one app instance for single-worker behavior.
- Timeout is configurable per submitted job.
