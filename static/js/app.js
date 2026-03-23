let queue = [];
let runs = [];
let activeJobId = null;
const sourceCache = {};

function initApp() {
  if (window.__pyrunnerInitDone) return;
  window.__pyrunnerInitDone = true;

  loadEnvs();

  const addBtn = document.getElementById("addBtn");
  const browseBtn = document.getElementById("browseBtn");
  const picker = document.getElementById("filePicker");
  const runBtn = document.getElementById("runBtn");
  const refreshJobsBtn = document.getElementById("refreshJobsBtn");
  const fileInput = document.getElementById("filePathInput");
  const fileList = document.getElementById("fileList");
  const runList = document.getElementById("runList");
  const imagesTab = document.getElementById("tab-images");
  const lightbox = document.getElementById("lightbox");

  if (addBtn) addBtn.addEventListener("click", addFile);
  if (browseBtn && picker) {
    browseBtn.addEventListener("click", () => picker.click());
    picker.addEventListener("change", () => {
      addPickedFiles(picker.files);
      picker.value = "";
    });
  }
  if (runBtn) runBtn.addEventListener("click", runAll);
  if (refreshJobsBtn) refreshJobsBtn.addEventListener("click", () => refreshJobs(true));

  if (fileInput) {
    fileInput.addEventListener("keydown", e => {
      if (e.key === "Enter") addFile();
    });
  }

  document.querySelectorAll(".tab").forEach(tab => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });

  if (fileList) {
    fileList.addEventListener("click", e => {
      const rm = e.target.closest(".rm");
      if (!rm) return;
      const idx = Number(rm.dataset.idx);
      if (!Number.isNaN(idx)) removeFile(idx);
    });
  }

  if (runList) {
    runList.addEventListener("click", e => {
      const del = e.target.closest(".job-del");
      if (del) {
        e.stopPropagation();
        const jobId = del.dataset.jobId;
        if (jobId) deleteFinishedJob(jobId);
        return;
      }

      const item = e.target.closest(".run-item");
      if (!item) return;
      const idx = Number(item.dataset.idx);
      if (!Number.isNaN(idx)) showRun(idx);
    });
  }

  if (imagesTab) {
    imagesTab.addEventListener("click", e => {
      const img = e.target.closest("img[data-lightbox-src]");
      if (!img) return;
      openLightbox(img.dataset.lightboxSrc);
    });
  }

  if (lightbox) lightbox.addEventListener("click", closeLightbox);

  renderQueue();
  refreshJobs();
}

if (document.readyState === "loading") {
  window.addEventListener("DOMContentLoaded", initApp);
} else {
  initApp();
}

function setStatus(text) {
  const outTab = document.getElementById("tab-output");
  if (!outTab) return;
  outTab.innerHTML = `<div style="color:var(--muted)">${esc(text || "")}</div>`;
}

function loadEnvs() {
  fetch("/api/envs").then(r => r.json()).then(data => {
    const sel = document.getElementById("envSelect");
    if (!sel) return;
    sel.innerHTML = "";
    let hasUniverse = false;
    (data.envs || []).forEach(env => {
      const name = typeof env === "string" ? env : env.name;
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      sel.appendChild(opt);
      if ((name || "").toLowerCase() === "universe") hasUniverse = true;
    });
    if (hasUniverse) sel.value = "universe";
  }).catch(() => {
    const sel = document.getElementById("envSelect");
    if (sel) sel.innerHTML = '<option value="">system Python</option>';
  });
}

function addPickedFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const env = (document.getElementById("envSelect") || {}).value || "";
  for (const file of fileList) {
    const name = (file.name || "").toLowerCase();
    if (!name.endsWith(".py")) continue;
    queue.push({ mode: "upload", file, path: file.name, env });
  }
  renderQueue();
}

function addFile() {
  const inp = document.getElementById("filePathInput");
  if (!inp) return;
  const path = inp.value.trim();
  if (!path) return;
  const env = (document.getElementById("envSelect") || {}).value || "";
  queue.push({ mode: "path", path, env });
  inp.value = "";
  renderQueue();
}

function removeFile(idx) {
  queue.splice(idx, 1);
  renderQueue();
}

function renderQueue() {
  const container = document.getElementById("fileList");
  const runBtn = document.getElementById("runBtn");
  if (!container || !runBtn) return;

  runBtn.disabled = queue.length === 0;
  if (queue.length === 0) {
    container.innerHTML = '<div style="color:var(--muted);font-size:12px;margin-top:4px">No files added yet.</div>';
    return;
  }

  container.innerHTML = queue.map((f, i) => `
    <div class="file-item">
      <span class="fname" title="${esc(f.path)}">${esc(basename(f.path))}</span>
      <span class="fenv">${esc(f.mode === "upload" ? `upload · ${f.env || "system"}` : (f.env || "system"))}</span>
      <span class="rm" data-idx="${i}">&#10005;</span>
    </div>`).join("");
}

async function runAll() {
  if (!queue.length) return;
  const timeout = parseInt((document.getElementById("timeoutInput") || {}).value, 10) || 120;
  const runBtn = document.getElementById("runBtn");
  const progressBar = document.getElementById("progressBar");
  if (runBtn) runBtn.disabled = true;
  if (progressBar) progressBar.classList.add("active");

  const toSubmit = [...queue];
  queue = [];
  renderQueue();

  for (const f of toSubmit) {
    if (f.mode === "upload") {
      await submitUploadedFile(f.file, f.env, timeout);
    } else {
      await submitPathFile(f.path, f.env, timeout);
    }
  }

  await refreshJobs(true);
  if (runBtn) runBtn.disabled = false;
  if (progressBar) progressBar.classList.remove("active");
}

async function parseJsonSafe(resp) {
  try {
    return await resp.json();
  } catch (_) {
    return { error: `Server error (${resp.status})` };
  }
}

async function submitPathFile(filePath, envName, timeout) {
  try {
    const resp = await fetch("/api/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file_path: filePath, env_name: envName, timeout }),
    });
    const data = await parseJsonSafe(resp);
    if (data.error) setStatus(`Submit failed: ${data.error}`);
  } catch (e) {
    setStatus(`Submit failed: ${String(e)}`);
  }
}

async function submitUploadedFile(file, envName, timeout) {
  try {
    const formData = new FormData();
    formData.append("file", file);
    formData.append("env_name", envName || "");
    formData.append("timeout", String(timeout));
    const resp = await fetch("/api/run-upload", { method: "POST", body: formData });
    const data = await parseJsonSafe(resp);
    if (data.error) setStatus(`Submit failed: ${data.error}`);
  } catch (e) {
    setStatus(`Submit failed: ${String(e)}`);
  }
}

function normalizeStatus(rawStatus, returnCode) {
  if (rawStatus === "queued") return "queued";
  if (rawStatus === "running") return "running";
  if (rawStatus === "canceled") return "canceled";
  if (rawStatus === "completed") return "ok";
  if (rawStatus === "failed") return "err";
  return returnCode === 0 ? "ok" : "err";
}

async function refreshJobs(manual) {
  try {
    const resp = await fetch("/api/jobs", { cache: "no-store" });
    const data = await parseJsonSafe(resp);
    const items = Array.isArray(data.jobs) ? data.jobs : [];

    runs = items.map(j => ({
      job_id: j.job_id,
      filename: j.filename || basename(j.file_path || ""),
      filePath: j.file_path || "",
      rawStatus: j.status,
      status: normalizeStatus(j.status, j.return_code),
      stdout: j.stdout || "",
      stderr: j.stderr || "",
      images: Array.isArray(j.images) ? j.images : [],
      pdf_ready: !!j.pdf_ready,
      pdf_name: j.pdf_name || null,
      pdf_error: j.pdf_error || null,
      return_code: j.return_code,
      duration: j.duration,
    }));

    const queuedOrRunning = runs.filter(r => r.rawStatus === "queued" || r.rawStatus === "running").length;
    const queueCount = document.getElementById("queueCount");
    if (queueCount) queueCount.textContent = String(queuedOrRunning);

    if (!activeJobId && runs.length) activeJobId = runs[0].job_id;

    renderRunHistory();
    if (runs.length) {
      const idx = runs.findIndex(r => r.job_id === activeJobId);
      showRun(idx >= 0 ? idx : 0);
    } else if (manual) {
      setStatus("No jobs found.");
    }
  } catch (e) {
    if (manual) setStatus(`Refresh failed: ${String(e)}`);
  }
}

async function deleteFinishedJob(jobId) {
  try {
    const resp = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" });
    const data = await parseJsonSafe(resp);
    if (!resp.ok || data.error) {
      setStatus(`Delete failed: ${data.error || `HTTP ${resp.status}`}`);
      return;
    }

    if (activeJobId === jobId) {
      activeJobId = null;
      const outTab = document.getElementById("tab-output");
      const srcTab = document.getElementById("tab-source");
      const imgTab = document.getElementById("tab-images");
      const pdfTab = document.getElementById("tab-pdf");
      if (outTab) outTab.innerHTML = '<div style="color:var(--muted)">Job removed.</div>';
      if (srcTab) srcTab.innerHTML = '<div class="empty-state"><div class="icon">&#128196;</div><p>Select a run to see source</p></div>';
      if (imgTab) imgTab.innerHTML = '<div class="empty-state"><div class="icon">&#128202;</div><p>Select a run to see figures</p></div>';
      if (pdfTab) pdfTab.innerHTML = '<div class="empty-state"><div class="icon">&#128209;</div><p>Select a run to see PDF</p></div>';
    }

    await refreshJobs(true);
  } catch (e) {
    setStatus(`Delete failed: ${String(e)}`);
  }
}

function showRun(idx) {
  if (idx < 0 || idx >= runs.length) return;
  activeJobId = runs[idx].job_id;

  document.querySelectorAll(".run-item").forEach((el, i) =>
    el.classList.toggle("active", i === idx));
  const run = runs[idx];
  if (!run) return;

  const outTab = document.getElementById("tab-output");
  if (!outTab) return;

  if (run.status === "running" || run.status === "queued") {
    outTab.innerHTML = `<div style="color:var(--yellow);display:flex;gap:10px;align-items:center">
      <span style="animation:pulse .8s infinite">&#9881;</span> ${esc(run.rawStatus || "running")} ${esc(run.filename)}...</div>`;
  } else {
    const sc = run.return_code === 0 ? "var(--green)" : "var(--red)";
    const infoHtml = `<div class="run-info-row">
      <div class="info-chip"><span class="chip-label">file</span><span style="font-family:monospace">${esc(run.filename)}</span></div>
      <div class="info-chip"><span class="chip-label">exit</span><span style="color:${sc};font-weight:700">${run.return_code}</span></div>
      ${run.duration ? `<div class="info-chip"><span class="chip-label">time</span>${run.duration}s</div>` : ""}
      <div class="info-chip"><span class="chip-label">figures</span>${(run.images || []).length}</div>
    </div>`;
    const so = `<div class="output-block ob-out">
      <div class="obh out">&#9679; STDOUT</div>
      <pre>${run.stdout ? esc(run.stdout) : '<span style="color:var(--muted)">(no output)</span>'}</pre>
    </div>`;
    const se = run.stderr ? `<div class="output-block ob-err">
      <div class="obh err">&#9679; STDERR</div>
      <pre>${esc(run.stderr)}</pre>
    </div>` : "";
    outTab.innerHTML = infoHtml + so + se;
  }

  const badgeOutput = document.getElementById("badge-output");
  if (badgeOutput) badgeOutput.textContent = String(run.stdout ? run.stdout.split("\n").length : 0);

  const imgTab = document.getElementById("tab-images");
  const imgCount = (run.images || []).length;
  const badgeImages = document.getElementById("badge-images");
  if (badgeImages) badgeImages.textContent = String(imgCount);
  if (imgTab) {
    if (!imgCount) {
      imgTab.innerHTML = `<div class="empty-state"><div class="icon">&#128202;</div><p>No figures captured</p></div>`;
    } else {
      imgTab.innerHTML = `<div class="img-grid">${(run.images || []).map((p, i) => `
        <div class="img-card">
          <img src="/api/image?path=${encodeURIComponent(p)}" alt="fig ${i + 1}"
               data-lightbox-src="/api/image?path=${encodeURIComponent(p)}" loading="lazy" />
          <div class="img-label">${esc(basename(p))}</div>
        </div>`).join("")}</div>`;
    }
  }

  const srcTab = document.getElementById("tab-source");
  if (srcTab && run.filePath) {
    if (sourceCache[run.filePath]) {
      srcTab.innerHTML = `<div class="output-block ob-src">
        <div class="obh src">&#8863; ${esc(basename(run.filePath))}</div>
        <pre>${esc(sourceCache[run.filePath])}</pre>
      </div>`;
    } else {
      fetch("/api/source?path=" + encodeURIComponent(run.filePath))
        .then(r => r.json())
        .then(d => {
          if (!d.source) return;
          sourceCache[run.filePath] = d.source;
          srcTab.innerHTML = `<div class="output-block ob-src">
            <div class="obh src">&#8863; ${esc(basename(run.filePath))}</div>
            <pre>${esc(d.source)}</pre>
          </div>`;
        }).catch(() => {});
    }
  }

  const pdfTab = document.getElementById("tab-pdf");
  if (!pdfTab) return;
  if (run.pdf_ready && run.job_id && run.pdf_name) {
    pdfTab.innerHTML = `<div style="display:flex;flex-direction:column;gap:14px;align-items:flex-start">
      <div class="info-chip"><span class="chip-label">report for</span><span style="font-family:monospace">${esc(run.filename)}</span></div>
      <a class="btn-dl" href="/api/download/${run.job_id}/${encodeURIComponent(run.pdf_name)}" download="${run.pdf_name}">
        &#11015; Download PDF Report
      </a>
      <div style="color:var(--muted);font-size:12px">Contains: source code &middot; terminal output &middot; ${(run.images || []).length} figure(s)</div>
    </div>`;
  } else if (run.status === "running" || run.status === "queued") {
    pdfTab.innerHTML = `<div class="empty-state"><div class="icon">&#8987;</div><p>${esc(run.rawStatus || "running")}...</p></div>`;
  } else {
    pdfTab.innerHTML = `<div class="empty-state"><div class="icon">&#9888;</div><p>PDF not available</p>
      ${run.pdf_error ? `<p style="font-size:12px;color:var(--stderr-fg)">${esc(run.pdf_error)}</p>` : ""}
    </div>`;
  }
}

function renderRunHistory() {
  const c = document.getElementById("runList");
  if (!c) return;
  if (!runs.length) {
    c.innerHTML = '<div style="color:var(--muted);font-size:12px">No runs yet.</div>';
    return;
  }
  c.innerHTML = runs.map((r, i) => `
    <div class="run-item${r.job_id === activeJobId ? " active" : ""}" data-idx="${i}">
      <div class="run-item-header">
        <span class="sdot ${r.status === "queued" || r.status === "running" ? "running" : r.status === "ok" ? "ok" : "err"}"></span>
        <span class="fbadge">${esc(r.filename)}</span>
        ${r.pdf_ready ? '<span title="PDF ready" style="font-size:11px">&#128209;</span>' : ""}
        ${(r.rawStatus === "completed" || r.rawStatus === "failed" || r.rawStatus === "canceled")
          ? `<button class="btn-mini job-del" data-job-id="${esc(r.job_id)}" title="Remove from history" type="button">Remove</button>`
          : ""}
      </div>
      <div class="run-meta">${r.duration ? `${r.duration}s &middot; exit ${r.return_code}` : (r.rawStatus || "pending")}</div>
    </div>`).join("");
}

function switchTab(name) {
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".tab-content").forEach(t => t.classList.toggle("active", t.id === "tab-" + name));
}

function openLightbox(src) {
  const img = document.getElementById("lightboxImg");
  const box = document.getElementById("lightbox");
  if (!img || !box) return;
  img.src = src;
  box.classList.add("open");
}

function closeLightbox() {
  const box = document.getElementById("lightbox");
  if (box) box.classList.remove("open");
}

document.addEventListener("keydown", e => {
  if (e.key === "Escape") closeLightbox();
});

function basename(p) { return (p || "").split(/[\\/]/).pop() || p; }
function esc(s) {
  return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
