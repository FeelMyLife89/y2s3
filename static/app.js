const $ = (sel) => document.querySelector(sel);

let currentInfo = null;
let pollTimer = null;

/* ---------- утилиты ---------- */

const fmtSize = (bytes) => {
  if (!bytes) return "—";
  const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
  let i = 0, n = bytes;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${units[i]}`;
};

const fmtDuration = (sec) => {
  if (!sec) return "";
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
           : `${m}:${String(s).padStart(2, "0")}`;
};

const fmtSpeed = (bps) => (bps ? `${fmtSize(bps)}/с` : "");
const fmtEta = (sec) => (sec == null ? "" : `осталось ${fmtDuration(Math.round(sec)) || "менее минуты"}`);

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Ошибка ${res.status}`);
  return data;
}

/* ---------- статус S3 ---------- */

async function checkS3() {
  const badge = $("#s3-status");
  try {
    const { s3 } = await api("/api/health");
    if (s3.ok) {
      badge.textContent = `S3: ${s3.bucket} · ${s3.endpoint}`;
      badge.className = "badge ok";
    } else {
      badge.textContent = `S3 недоступен: ${s3.error}`;
      badge.className = "badge err";
    }
  } catch (e) {
    badge.textContent = `S3 недоступен: ${e.message}`;
    badge.className = "badge err";
  }
}

/* ---------- анализ ссылки ---------- */

$("#url-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#analyze-btn");
  const err = $("#url-error");
  err.classList.add("hidden");
  btn.disabled = true;
  btn.textContent = "Читаю…";
  try {
    currentInfo = await api("/api/info", {
      method: "POST",
      body: JSON.stringify({ url: $("#url").value.trim() }),
    });
    renderVideo(currentInfo);
    loadFolders();
  } catch (e2) {
    err.textContent = e2.message;
    err.classList.remove("hidden");
    $("#video-card").classList.add("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "Показать качества";
  }
});

function renderVideo(info) {
  $("#video-card").classList.remove("hidden");
  $("#thumb").src = info.thumbnail || "";
  $("#video-title").textContent = info.title;
  $("#video-sub").textContent = [info.uploader, fmtDuration(info.duration)].filter(Boolean).join(" · ");

  const select = $("#quality");
  select.innerHTML = "";
  info.qualities.forEach((q) => {
    const opt = document.createElement("option");
    const size = q.approx_size ? ` — ~${fmtSize(q.approx_size)}` : "";
    opt.value = q.id;
    opt.textContent = `${q.label}${size}`;
    select.append(opt);
  });
  // по умолчанию 1080p, если есть
  const preferred = info.qualities.find((q) => q.height === 1080) || info.qualities[0];
  select.value = preferred.id;
}

/* ---------- папки бакета ---------- */

async function loadFolders() {
  const select = $("#folder");
  const previous = select.value;
  try {
    const { folders } = await api("/api/folders");
    select.innerHTML = "";
    const root = document.createElement("option");
    root.value = "";
    root.textContent = "корень бакета";
    select.append(root);
    folders.forEach((f) => {
      const opt = document.createElement("option");
      opt.value = f;
      opt.textContent = f;
      select.append(opt);
    });
    if (previous) select.value = previous;
  } catch (e) {
    select.innerHTML = `<option value="">корень бакета</option>`;
  }
}

/* ---------- запуск скачивания ---------- */

$("#download-btn").addEventListener("click", async () => {
  if (!currentInfo) return;
  const btn = $("#download-btn");
  btn.disabled = true;
  try {
    const folder = $("#new-folder").value.trim() || $("#folder").value;
    await api("/api/download", {
      method: "POST",
      body: JSON.stringify({
        url: currentInfo.webpage_url,
        quality: $("#quality").value,
        folder,
        title: currentInfo.title,
      }),
    });
    $("#new-folder").value = "";
    refreshJobs();
  } catch (e) {
    alert(e.message);
  } finally {
    btn.disabled = false;
  }
});

/* ---------- задачи ---------- */

function jobRow(job) {
  const done = job.status === "done";
  const cls = ["job", job.status].join(" ");
  const total = job.status === "uploading" ? job.size : job.total_bytes;
  const current = job.status === "uploading" ? job.uploaded_bytes : job.downloaded_bytes;
  const details = [];
  if (total) details.push(`${fmtSize(current)} из ${fmtSize(total)}`);
  if (job.speed) details.push(fmtSpeed(job.speed));
  if (job.eta && !done) details.push(fmtEta(job.eta));
  if (job.key) details.push(job.key);
  if (job.error) details.push(job.error);

  const cancel = ["queued", "downloading", "merging", "uploading"].includes(job.status)
    ? `<button class="ghost" data-cancel="${job.id}">Отменить</button>` : "";

  return `
    <div class="${cls}">
      <div class="job-head">
        <span class="job-title">${escapeHtml(job.title || job.url)}</span>
        <span class="job-state">${escapeHtml(job.stage_text)} ${job.progress ? job.progress + "%" : ""}</span>
      </div>
      <div class="bar"><i style="width:${done ? 100 : job.progress}%"></i></div>
      <div class="job-foot"><span>${escapeHtml(details.join(" · "))}</span>${cancel}</div>
    </div>`;
}

function escapeHtml(str) {
  return String(str ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function refreshJobs() {
  try {
    const { jobs } = await api("/api/jobs");
    const box = $("#jobs");
    box.innerHTML = jobs.length ? jobs.map(jobRow).join("") : `<p class="muted">Пока пусто.</p>`;
    box.querySelectorAll("[data-cancel]").forEach((btn) => {
      btn.addEventListener("click", () =>
        api(`/api/jobs/${btn.dataset.cancel}/cancel`, { method: "POST" }).then(refreshJobs));
    });
    const active = jobs.some((j) => ["queued", "downloading", "merging", "uploading"].includes(j.status));
    clearTimeout(pollTimer);
    pollTimer = setTimeout(refreshJobs, active ? 1000 : 5000);
  } catch {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(refreshJobs, 5000);
  }
}

/* ---------- библиотека ---------- */

let libPrefix = "";

async function loadLibrary(prefix = "") {
  libPrefix = prefix;
  const box = $("#lib-content");
  $("#lib-path").textContent = prefix ? `/${prefix}` : "/";
  box.innerHTML = `<p class="muted">Загружаю…</p>`;
  try {
    const data = await api(`/api/library?prefix=${encodeURIComponent(prefix)}`);
    const parts = [];

    if (prefix) {
      const up = prefix.replace(/[^/]+\/$/, "");
      parts.push(`<ul class="listing"><li><a href="#" data-folder="${up}">⬅︎ наверх</a></li></ul>`);
    }
    if (data.folders.length) {
      parts.push(`<ul class="listing">${data.folders.map((f) => `
        <li><a href="#" data-folder="${escapeHtml(f)}" class="name">📁 ${escapeHtml(f.slice(prefix.length))}</a></li>`).join("")}</ul>`);
    }
    if (data.videos.length) {
      parts.push(`<ul class="listing">${data.videos.map((v) => `
        <li>
          <span class="name">🎬 ${escapeHtml(v.name)}</span>
          <span class="muted">${fmtSize(v.size)}</span>
          <a href="#" data-key="${escapeHtml(v.key)}">ссылка</a>
        </li>`).join("")}</ul>`);
    }
    if (!data.folders.length && !data.videos.length) {
      parts.push(`<p class="muted">В этой папке пусто.</p>`);
    }
    box.innerHTML = parts.join("");

    box.querySelectorAll("[data-folder]").forEach((a) =>
      a.addEventListener("click", (e) => { e.preventDefault(); loadLibrary(a.dataset.folder); }));
    box.querySelectorAll("[data-key]").forEach((a) =>
      a.addEventListener("click", async (e) => {
        e.preventDefault();
        const { url } = await api(`/api/link?key=${encodeURIComponent(a.dataset.key)}`);
        window.open(url, "_blank", "noopener");
      }));
  } catch (e) {
    box.innerHTML = `<p class="error">${escapeHtml(e.message)}</p>`;
  }
}

$("#lib-root").addEventListener("click", () => loadLibrary(""));
$("#lib-refresh").addEventListener("click", () => loadLibrary(libPrefix));

/* ---------- вкладки ---------- */

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
    $("#tab-download").classList.toggle("hidden", tab.dataset.tab !== "download");
    $("#tab-library").classList.toggle("hidden", tab.dataset.tab !== "library");
    if (tab.dataset.tab === "library") loadLibrary(libPrefix);
  });
});

checkS3();
loadFolders();
refreshJobs();
