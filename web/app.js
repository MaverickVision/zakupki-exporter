const form = document.querySelector("#jobForm");
const jobsNode = document.querySelector("#jobs");
const jobsCountNode = document.querySelector("#jobsCount");
const formStatus = document.querySelector("#formStatus");
const refreshButton = document.querySelector("#refreshButton");
const helpButton = document.querySelector("#helpButton");
const helpDialog = document.querySelector("#helpDialog");
const helpClose = document.querySelector("#helpClose");
const liveActivityBadge = document.querySelector("#liveActivityBadge");
const liveActivityText = document.querySelector("#liveActivityText");
const outputDirInput = form.querySelector("input[name='output_dir']");
const skipSeenInput = form.querySelector("input[name='skip_seen']");

let pollTimer = null;
let liveTicker = null;
let lastJobs = [];
let hadActiveJob = false;
const openDetailsIds = new Set();
const logsScrollState = new Map();

outputDirInput.value = localStorage.getItem("zakupki.outputDir") || "";
skipSeenInput.checked = localStorage.getItem("zakupki.skipSeen") !== "false";

function isActiveStatus(status) {
  return status === "running" || status === "waiting_retry";
}

function formatDuration(totalSeconds) {
  const sec = Math.max(0, Math.floor(totalSeconds));
  const hours = Math.floor(sec / 3600);
  const minutes = Math.floor((sec % 3600) / 60);
  const seconds = sec % 60;
  if (hours > 0) return `${hours} ч ${minutes} мин`;
  if (minutes > 0) return `${minutes} мин ${seconds} сек`;
  return `${seconds} сек`;
}

function formatAgo(timestampSeconds) {
  if (!timestampSeconds) return "";
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - timestampSeconds));
  if (diff <= 1) return "только что";
  return `${formatDuration(diff)} назад`;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = new FormData(form);
  const stages = [...form.querySelectorAll("input[name='stage']:checked")].map((input) => input.value);
  const outputDir = String(data.get("output_dir") || "").trim();
  const skipSeen = data.get("skip_seen") === "on";
  const payload = {
    search_mode: data.get("search_mode"),
    keywords: data.get("keywords"),
    customer: data.get("customer"),
    supplier: data.get("supplier"),
    max_results: data.get("max_results"),
    retries: data.get("retries"),
    output_dir: outputDir,
    skip_seen: skipSeen,
    include_fz44: data.get("include_fz44") === "on",
    include_fz223: data.get("include_fz223") === "on",
    stages,
  };
  localStorage.setItem("zakupki.outputDir", outputDir);
  localStorage.setItem("zakupki.skipSeen", String(skipSeen));

  formStatus.textContent = "Запуск...";
  try {
    const response = await fetch("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok) throw new Error((await response.json()).error || `HTTP ${response.status}`);
    formStatus.textContent = "Задача создана";
    await loadJobs();
    schedulePolling();
  } catch (error) {
    formStatus.textContent = `Ошибка запуска: ${error.message}`;
  }
});

refreshButton.addEventListener("click", async () => { await loadJobs(); await showProgress(); });

helpButton.addEventListener("click", () => {
  if (!helpDialog.open) helpDialog.showModal();
});
helpClose.addEventListener("click", () => helpDialog.close());

// Progressive fallback for browsers without native dialog closedby="any"
if (!("closedBy" in HTMLDialogElement.prototype)) {
  const outside = (event, dialog) => {
    const rect = dialog.getBoundingClientRect();
    return event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom;
  };
  for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
    let pressedOutside = false;
    dialog.addEventListener("pointerdown", (event) => { pressedOutside = outside(event, dialog); });
    dialog.addEventListener("pointerup", (event) => {
      if (pressedOutside && outside(event, dialog)) dialog.close();
    });
  }
}

// Preserve open/closed state of <details> across periodic job list refreshes
jobsNode.addEventListener("toggle", (event) => {
  const details = event.target;
  if (!(details instanceof HTMLDetailsElement)) return;
  const jobId = details.dataset.jobId;
  if (!jobId) return;
  if (details.open) openDetailsIds.add(jobId);
  else openDetailsIds.delete(jobId);
}, true);

jobsNode.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const { action, id } = button.dataset;
  if (action === "resume") {
    const response = await fetch(`/api/jobs/${id}`);
    const job = await response.json();
    applySettings({...job.filters, search_mode: job.status === "no_work" ? "continue" : (job.filters.search_mode === "retry_errors" ? "retry_errors" : "continue")});
    form.requestSubmit();
    return;
  }
  const endpoint = `/api/jobs/${id}/${action === "cancel" ? "cancel" : "open-output"}`;
  button.disabled = true;
  try {
    await fetch(endpoint, { method: "POST" });
    await loadJobs();
  } finally {
    button.disabled = false;
  }
});

function captureLogsScroll() {
  for (const pre of jobsNode.querySelectorAll("pre.logs[data-job-id]")) {
    const jobId = pre.dataset.jobId;
    const atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 16;
    logsScrollState.set(jobId, { atBottom, scrollTop: pre.scrollTop });
  }
}

function restoreLogsScroll() {
  for (const pre of jobsNode.querySelectorAll("pre.logs[data-job-id]")) {
    const saved = logsScrollState.get(pre.dataset.jobId);
    if (!saved || saved.atBottom) {
      pre.scrollTop = pre.scrollHeight;
    } else {
      pre.scrollTop = saved.scrollTop;
    }
  }
}

async function loadJobs() {
  const response = await fetch("/api/jobs");
  const data = await response.json();
  const jobs = data.jobs || [];
  const hasActive = jobs.some((job) => isActiveStatus(job.status));
  lastJobs = jobs;
  renderJobs(jobs);
  updateTopbarLiveBadge(jobs);
  if (hadActiveJob && !hasActive) {
    showProgress();
  }
  hadActiveJob = hasActive;
}

function updateTopbarLiveBadge(jobs) {
  const active = jobs.find((job) => isActiveStatus(job.status));
  if (!active) {
    liveActivityBadge.hidden = true;
    return;
  }
  liveActivityBadge.hidden = false;
  const processed = active.entries_count || 0;
  const target = active.target_count || active.filters?.max_results || 0;
  const label = active.status === "waiting_retry" ? "Ожидание повтора" : "Идёт выгрузка";
  liveActivityText.textContent = target ? `${label}: ${processed}/${target}` : `${label}…`;
}

function renderJobs(jobs) {
  jobsCountNode.textContent = jobs.length;
  if (!jobs.length) {
    jobsNode.innerHTML = '<div class="empty">Задач пока нет. Заполните фильтры и запустите выгрузку.</div>';
    return;
  }
  const latestByDir = new Set();
  const latestJobIds = new Set();
  for (const job of jobs) {
    const key = job.export_dir || job.id;
    if (!latestByDir.has(key)) {
      latestByDir.add(key);
      latestJobIds.add(job.id);
    }
  }
  captureLogsScroll();
  jobsNode.innerHTML = jobs.map((job) => renderJob(job, latestJobIds.has(job.id))).join("");
  restoreLogsScroll();
  updateLiveTimers();
}

function renderLivePanel(job) {
  const now = Date.now() / 1000;
  const elapsed = formatDuration(now - (job.created_at || now));
  const ago = formatAgo(job.updated_at || job.created_at || now);
  const step = job.current_step || (job.logs && job.logs.length ? job.logs[job.logs.length - 1] : "Подготовка…");
  const processed = job.entries_count || 0;
  const target = job.target_count || job.filters?.max_results || 0;
  const determinate = processed > 0 && target > 0;
  const progressAttr = determinate ? `value="${Math.min(processed, target)}" max="${target}"` : "";
  const progressLabel = determinate
    ? `Обработано ${processed} из ${target}`
    : (job.status === "waiting_retry" ? "Ожидание…" : "Поиск закупок…");
  const queryInfo = job.queries_total > 1
    ? `Запрос ${(job.current_query_index || 0) + 1} из ${job.queries_total} · страница ${job.current_page || 1}`
    : `Страница ${job.current_page || 1}`;
  const retryText = job.status === "waiting_retry" && job.next_retry_at
    ? ` · повтор через ${formatDuration(Math.max(0, job.next_retry_at - now))}`
    : "";
  return `
    <div class="job-live">
      <div class="job-live-top">
        <div class="job-live-step">Сейчас: ${escapeHtml(step)}</div>
        <div class="job-live-timers" data-live-timers="${escapeHtml(job.id)}">
          идёт ${escapeHtml(elapsed)} · активность: ${escapeHtml(ago)}${escapeHtml(retryText)}
        </div>
      </div>
      <div class="job-progress-row">
        <progress class="job-progress" ${progressAttr} aria-label="Прогресс выгрузки"></progress>
        <span class="job-progress-label">${escapeHtml(queryInfo)} · ${escapeHtml(progressLabel)}</span>
      </div>
    </div>
  `;
}

function updateLiveTimers() {
  const now = Date.now() / 1000;
  for (const job of lastJobs) {
    if (!isActiveStatus(job.status)) continue;
    const node = jobsNode.querySelector(`[data-live-timers="${CSS.escape(job.id)}"]`);
    if (!node) continue;
    const elapsed = formatDuration(now - (job.created_at || now));
    const ago = formatAgo(job.updated_at || job.created_at || now);
    const retryText = job.status === "waiting_retry" && job.next_retry_at
      ? ` · повтор через ${formatDuration(Math.max(0, job.next_retry_at - now))}`
      : "";
    node.textContent = `идёт ${elapsed} · активность: ${ago}${retryText}`;
  }
}

function renderJob(job, isLatestForTopic = true) {
  const running = isActiveStatus(job.status);
  const waiting = job.status === "waiting_retry";
  const done = !!job.export_dir;
  const isOpen = openDetailsIds.has(job.id);
  const logs = escapeHtml((job.logs || []).slice(-30).join("\n"));
  const queryMeta = job.queries_total > 1 ? ` · запрос ${(job.current_query_index || 0) + 1}/${job.queries_total}` : "";
  const isCont = !!job.is_continuation;
  const plus = isCont ? "+" : "";
  const runSummary = isCont
    ? `за этот запуск: ${plus}${job.exported_count || 0} новых, ошибок ${job.error_count || 0}`
    : `успешно ${job.exported_count || 0} · ошибок ${job.error_count || 0}`;
  const topicTotalPart = job.topic_total ? ` · всего в папке: ${job.topic_total}` : "";
  const contBadge = isCont
    ? `<span class="continuation-badge">Продолжение${job.previous_total ? ` · ранее в папке: ${job.previous_total}` : ""}</span>`
    : "";
  const paths = [
    job.workbook_path ? `<div><strong>Excel:</strong> ${escapeHtml(job.workbook_path)}</div>` : "",
    job.export_dir ? `<div><strong>Папка:</strong> ${escapeHtml(job.export_dir)}</div>` : "",
    job.notice ? `<div class="job-notice"><strong>Итог:</strong> ${escapeHtml(job.notice)}</div>` : "",
    job.error ? `<div class="job-error"><strong>Ошибка:</strong> ${escapeHtml(job.error)}</div>` : "",
  ].join("");
  const classes = ["job", running ? "is-active" : "", waiting ? "is-waiting" : ""].filter(Boolean).join(" ");
  return `
    <article class="${classes}">
      <div class="job-header">
        <div>
          <div class="job-title-row">
            <span class="job-title">Задача ${escapeHtml(job.id)}</span>
            ${contBadge}
          </div>
          <div class="job-meta">
            <span class="status ${escapeHtml(job.status)}">
              ${running ? '<span class="pulse-dot" aria-hidden="true"></span>' : ""}
              ${statusText(job.status)}
            </span>
            <span>· ${runSummary}${topicTotalPart} · пропущено ${job.skipped_count || 0}${queryMeta} · страница ${job.current_page || 1}</span>
          </div>
        </div>
        <div class="job-actions">
          ${running ? `<button class="small-button" data-action="cancel" data-id="${job.id}" type="button">Остановить</button>` : ""}
          ${done ? `<button class="small-button" data-action="open-output" data-id="${job.id}" type="button">Открыть папку</button>` : ""}
        </div>
      </div>
      ${running ? renderLivePanel(job) : ""}
      ${paths ? `<div class="paths">${paths}</div>` : ""}
      ${!running && job.next_retry_at ? `<p class="hint">Следующая попытка: ${new Date(job.next_retry_at * 1000).toLocaleString()}</p>` : ""}
      ${job.can_resume && !running && isLatestForTopic ? `<button class="ghost-button resume-button" type="button" data-action="resume" data-id="${job.id}">Продолжить</button>` : ""}
      ${logs ? `<details data-job-id="${escapeHtml(job.id)}"${isOpen ? " open" : ""}><summary>Подробности (${(job.logs || []).length})</summary><pre class="logs" data-job-id="${escapeHtml(job.id)}">${logs}</pre></details>` : ""}
    </article>
  `;
}

function statusText(status) {
  return {
    waiting_retry: "ожидание повторной попытки",
    paused: "приостановлено",
    done_with_errors: "завершено с ошибками",
    no_work: "нечего повторять",
    running: "выполняется",
    done: "готово",
    error: "ошибка",
    cancelled: "остановлено",
  }[status] || status;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function schedulePolling() {
  if (!pollTimer) pollTimer = setInterval(loadJobs, 1500);
  if (!liveTicker) liveTicker = setInterval(updateLiveTimers, 1000);
}

async function api(url, payload) {
  const response = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Ошибка запроса");
  return data;
}
function applySettings(settings) {
  for (const [key, value] of Object.entries(settings)) {
    if (key === "stages") {
      form.querySelectorAll("[name=stage]").forEach(el => el.checked = value.includes(el.value));
    } else {
      const el = form.elements.namedItem(key);
      if (el) { if (el.type === "checkbox") el.checked = value; else el.value = value; }
    }
  }
}
function settingsPayload() {
  const values = Object.fromEntries(new FormData(form));
  for (const key of ["include_fz44", "include_fz223", "skip_seen"]) values[key] = form.elements[key].checked;
  values.stages = [...form.querySelectorAll("[name=stage]:checked")].map(el => el.value);
  return values;
}
let settingsTimer;
async function showProgress() {
  try {
    const state = await api("/api/search-state", settingsPayload());
    const retryOption = form.querySelector('option[value="retry_errors"]');
    retryOption.disabled = state.errors === 0;
    if (state.errors === 0 && form.elements.search_mode.value === "retry_errors") {
      form.elements.search_mode.value = "continue";
      formStatus.textContent = "Нет ошибок закупок для повтора. Выбран режим продолжения поиска.";
    }
    document.querySelector("#outputPreview").textContent = "Папка темы: " + state.topic_dir + " · повторные запуски дополняют эту папку и общий отчёт";
    if (state.exhausted && form.elements.search_mode.value === "continue") form.elements.search_mode.value = "restart";
    const queryPart = state.queries_total > 1 ? `запрос ${(state.query_index || 0) + 1} из ${state.queries_total}, ` : "";
    document.querySelector("#searchProgress").textContent = state.exhausted
      ? "Закупки по заданным фильтрам закончились (обход завершён). Выбран режим «Начать с начала»; уже выгруженные закупки будут пропущены при установленной галочке."
      : `Продолжение: ${queryPart}страница ${state.page}, сохранено закупок к обработке: ${state.pending}, ошибок: ${state.errors}`;
  } catch (error) { formStatus.textContent = error.message; }
}
form.addEventListener("input", () => {
  clearTimeout(settingsTimer);
  settingsTimer = setTimeout(async () => {
    try { await api("/api/settings", settingsPayload()); await showProgress(); }
    catch (error) { formStatus.textContent = error.message; }
  }, 400);
});
const folderDialog = document.querySelector("#folderDialog");
const folderPath = document.querySelector("#folderPath");
const folderList = document.querySelector("#folderList");
const folderError = document.querySelector("#folderError");
const folderChoose = document.querySelector("#folderChoose");
let currentFolder = "";
let parentFolder = "";
let folderRequest = 0;
async function browseFolder(path) {
  const request = ++folderRequest;
  folderChoose.disabled = true;
  folderError.textContent = "Загрузка папок…";
  try {
    const data = await api("/api/list-folders", {path});
    if (request !== folderRequest) return;
    currentFolder = data.path;
    parentFolder = data.parent;
    folderPath.value = currentFolder;
    document.querySelector("#folderUp").disabled = parentFolder === currentFolder;
    const drives = document.querySelector("#folderDrive");
    drives.replaceChildren(new Option("Выберите диск", ""));
    for (const drive of data.drives) drives.add(new Option(drive, drive));
    folderList.replaceChildren();
    for (const entry of data.folders) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "📁 " + entry.name;
      button.addEventListener("click", () => browseFolder(entry.path));
      folderList.append(button);
    }
    if (!data.folders.length) folderList.textContent = "В этой папке нет подпапок";
    folderError.textContent = "";
    folderChoose.disabled = false;
  } catch (error) {
    if (request !== folderRequest) return;
    folderError.textContent = error.message;
  }
}
document.querySelector("#pickFolder").addEventListener("click", () => {
  folderDialog.showModal();
  browseFolder(outputDirInput.value);
});
document.querySelector("#folderUp").addEventListener("click", () => browseFolder(parentFolder));
document.querySelector("#folderDrive").addEventListener("change", event => {
  if (event.target.value) browseFolder(event.target.value);
});
document.querySelector("#folderPathForm").addEventListener("submit", event => {
  event.preventDefault();
  browseFolder(folderPath.value);
});
document.querySelector("#folderCancel").addEventListener("click", () => folderDialog.close());
folderDialog.addEventListener("close", () => { ++folderRequest; });
folderChoose.addEventListener("click", async () => {
  folderChoose.disabled = true;
  try {
    const selected = await api("/api/select-folder", {path: currentFolder});
    outputDirInput.value = selected.path;
    await api("/api/settings", settingsPayload());
    folderDialog.close();
    formStatus.textContent = "Папка выбрана";
    await showProgress();
  } catch (error) { folderError.textContent = error.message; }
  finally { folderChoose.disabled = false; }
});
async function initialize() {
  try { applySettings(await (await fetch("/api/settings")).json()); await showProgress(); await loadJobs(); schedulePolling(); }
  catch (error) { formStatus.textContent = error.message; }
}
initialize();
