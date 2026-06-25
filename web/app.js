const form = document.querySelector("#jobForm");
const jobsNode = document.querySelector("#jobs");
const jobsCountNode = document.querySelector("#jobsCount");
const formStatus = document.querySelector("#formStatus");
const refreshButton = document.querySelector("#refreshButton");
const outputDirInput = form.querySelector("input[name='output_dir']");
const skipSeenInput = form.querySelector("input[name='skip_seen']");

let pollTimer = null;

outputDirInput.value = localStorage.getItem("zakupki.outputDir") || "";
skipSeenInput.checked = localStorage.getItem("zakupki.skipSeen") !== "false";

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = new FormData(form);
  const stages = [...form.querySelectorAll("input[name='stage']:checked")].map((input) => input.value);
  const outputDir = String(data.get("output_dir") || "").trim();
  const skipSeen = data.get("skip_seen") === "on";
  const payload = {
    keywords: data.get("keywords"),
    customer: data.get("customer"),
    supplier: data.get("supplier"),
    max_results: data.get("max_results"),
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
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    form.reset();
    form.querySelector("input[name='include_fz44']").checked = true;
    form.querySelector("input[name='include_fz223']").checked = true;
    form.querySelector("input[value='af']").checked = true;
    form.querySelector("input[value='pc']").checked = true;
    form.querySelector("input[name='max_results']").value = 30;
    outputDirInput.value = outputDir;
    skipSeenInput.checked = skipSeen;
    formStatus.textContent = "Задача создана";
    await loadJobs();
    schedulePolling();
  } catch (error) {
    formStatus.textContent = `Ошибка запуска: ${error.message}`;
  }
});

refreshButton.addEventListener("click", loadJobs);

jobsNode.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const { action, id } = button.dataset;
  const endpoint = `/api/jobs/${id}/${action === "cancel" ? "cancel" : "open-output"}`;
  button.disabled = true;
  try {
    await fetch(endpoint, { method: "POST" });
    await loadJobs();
  } finally {
    button.disabled = false;
  }
});

async function loadJobs() {
  const response = await fetch("/api/jobs");
  const data = await response.json();
  renderJobs(data.jobs || []);
}

function renderJobs(jobs) {
  jobsCountNode.textContent = jobs.length;
  if (!jobs.length) {
    jobsNode.innerHTML = '<div class="empty">Задач пока нет. Заполните фильтры и запустите выгрузку.</div>';
    return;
  }
  jobsNode.innerHTML = jobs.map(renderJob).join("");
}

function renderJob(job) {
  const running = job.status === "running";
  const done = job.status === "done";
  const logs = escapeHtml((job.logs || []).slice(-12).join("\n"));
  const paths = [
    job.workbook_path ? `<div><strong>Excel:</strong> ${escapeHtml(job.workbook_path)}</div>` : "",
    job.export_dir ? `<div><strong>Папка:</strong> ${escapeHtml(job.export_dir)}</div>` : "",
    job.error ? `<div><strong>Ошибка:</strong> ${escapeHtml(job.error)}</div>` : "",
  ].join("");
  return `
    <article class="job">
      <div class="job-header">
        <div>
          <div class="job-title">Задача ${escapeHtml(job.id)}</div>
          <div class="job-meta">
            <span class="status ${escapeHtml(job.status)}">${statusText(job.status)}</span>
            · найдено ${job.entries_count || 0}
          </div>
        </div>
        <div class="job-actions">
          ${running ? `<button class="small-button" data-action="cancel" data-id="${job.id}" type="button">Остановить</button>` : ""}
          ${done ? `<button class="small-button" data-action="open-output" data-id="${job.id}" type="button">Открыть папку</button>` : ""}
        </div>
      </div>
      ${paths ? `<div class="paths">${paths}</div>` : ""}
      ${logs ? `<pre class="logs">${logs}</pre>` : ""}
    </article>
  `;
}

function statusText(status) {
  return {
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
  if (pollTimer) return;
  pollTimer = setInterval(loadJobs, 1500);
}

loadJobs();
schedulePolling();
