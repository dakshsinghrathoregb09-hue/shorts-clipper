/* Shorts Clipper page logic: submit a link, poll the job, show progress and clips. */

const form = document.getElementById("clip-form");
const urlInput = document.getElementById("url");
const submitBtn = document.getElementById("submit-btn");
const formError = document.getElementById("form-error");

const progressPanel = document.getElementById("progress-panel");
const progressTitle = document.getElementById("progress-title");
const progressPercent = document.getElementById("progress-percent");
const bar = document.getElementById("bar");
const barFill = document.getElementById("bar-fill");
const progressMessage = document.getElementById("progress-message");
const stepItems = Array.from(document.querySelectorAll("#steps li"));

const results = document.getElementById("results");
const resultsSub = document.getElementById("results-sub");
const cards = document.getElementById("cards");

const STAGES = ["download", "transcribe", "pick", "render"];
let pollTimer = null;
let lastCardsSignature = "";
let currentJobId = null;

class LoginRequired extends Error {}

// A 401 means the session expired or the cookie is missing: go to the login page.
function checkLogin(response) {
  if (response.status === 401) {
    window.location.replace("/login");
    throw new LoginRequired("Please log in again.");
  }
  return response;
}

function showError(message) {
  if (!message) {
    formError.hidden = true;
    formError.textContent = "";
    return;
  }
  formError.textContent = message;
  formError.hidden = false;
}

function setBusy(busy) {
  submitBtn.disabled = busy;
  submitBtn.textContent = busy ? "Working..." : "Make clips";
}

function stopPolling() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function formatTime(totalSeconds) {
  const seconds = Math.max(0, Math.round(totalSeconds));
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function resetProgress() {
  progressTitle.textContent = "Working on your video";
  progressPercent.textContent = "0%";
  barFill.style.width = "0%";
  bar.setAttribute("aria-valuenow", "0");
  progressMessage.textContent = "Waiting to start";
  stepItems.forEach((item) => {
    item.classList.remove("active", "done", "error");
  });
  progressPanel.hidden = false;
}

function updateSteps(stage, status) {
  const activeIndex = STAGES.indexOf(stage);
  stepItems.forEach((item, index) => {
    const itemStage = item.dataset.stage;
    item.classList.remove("active", "done", "error");
    if (status === "done") {
      item.classList.add("done");
    } else if (status === "error") {
      if (itemStage === stage) item.classList.add("error");
      else if (STAGES.indexOf(itemStage) < activeIndex) item.classList.add("done");
    } else {
      if (STAGES.indexOf(itemStage) < activeIndex) item.classList.add("done");
      else if (itemStage === stage) item.classList.add("active");
    }
  });
}

function renderProgress(job) {
  const progress = Math.max(0, Math.min(100, Math.round(job.progress || 0)));
  progressPercent.textContent = `${progress}%`;
  barFill.style.width = `${progress}%`;
  bar.setAttribute("aria-valuenow", String(progress));
  progressMessage.textContent = job.error ? job.error : job.message || "";

  if (job.status === "error") {
    progressTitle.textContent = "Something went wrong";
    progressMessage.textContent = job.error || "The job could not finish.";
    updateSteps(job.stage, "error");
  } else if (job.status === "done") {
    progressTitle.textContent = "Finished";
    updateSteps("done", "done");
  } else {
    progressTitle.textContent = job.video_title ? job.video_title : "Working on your video";
    updateSteps(job.stage, "running");
  }
}

function clipCard(clip) {
  const card = document.createElement("article");
  card.className = "card";

  const preview = document.createElement("div");
  preview.className = "preview";

  if (clip.status === "done") {
    const video = document.createElement("video");
    video.src = `${clip.video_url}?v=${encodeURIComponent(clip.first_line || "")}`;
    video.controls = true;
    video.playsInline = true;
    video.preload = "metadata";
    preview.appendChild(video);
  } else {
    const placeholder = document.createElement("div");
    placeholder.className = "placeholder";
    if (clip.status === "error") {
      placeholder.textContent = "This clip could not be rendered.";
    } else {
      const spinner = document.createElement("div");
      spinner.className = "spinner";
      placeholder.appendChild(spinner);
      const label = document.createElement("span");
      label.textContent = "Rendering clip...";
      placeholder.appendChild(label);
    }
    preview.appendChild(placeholder);
  }

  const body = document.createElement("div");
  body.className = "card-body";

  const meta = document.createElement("div");
  meta.className = "card-meta";
  const badge = document.createElement("span");
  badge.className = "badge";
  badge.textContent = `Clip ${clip.index}`;
  meta.appendChild(badge);
  const startText = document.createElement("span");
  startText.textContent = `Starts at ${formatTime(clip.start)}`;
  meta.appendChild(startText);
  const dot = document.createElement("span");
  dot.textContent = "·";
  meta.appendChild(dot);
  const lengthText = document.createElement("span");
  lengthText.textContent = `${clip.duration.toFixed(1)} s`;
  meta.appendChild(lengthText);
  body.appendChild(meta);

  const firstLine = document.createElement("p");
  firstLine.className = "first-line";
  firstLine.textContent = clip.first_line ? `“${clip.first_line}”` : "";
  body.appendChild(firstLine);

  if (clip.status === "done") {
    const link = document.createElement("a");
    link.className = "download";
    link.href = clip.download_url;
    link.setAttribute("download", `short_${String(clip.index).padStart(2, "0")}.mp4`);
    link.textContent = "Download MP4";
    body.appendChild(link);
  }

  card.appendChild(preview);
  card.appendChild(body);
  return card;
}

function renderClips(job) {
  const clips = job.clips || [];
  if (!clips.length) {
    results.hidden = true;
    return;
  }
  results.hidden = false;

  const signature = JSON.stringify(clips.map((c) => [c.id, c.status, c.first_line, c.start, c.duration]));
  if (signature !== lastCardsSignature) {
    lastCardsSignature = signature;
    cards.replaceChildren(...clips.map(clipCard));
  }

  const done = clips.filter((c) => c.status === "done").length;
  const parts = [];
  if (job.video_title) parts.push(job.video_title);
  if (job.transcript_source) parts.push(`Captions from ${job.transcript_source}`);
  parts.push(done === clips.length ? `${done} clips ready` : `${done} of ${clips.length} clips ready`);
  resultsSub.textContent = parts.join(" · ");
}

function renderJob(job) {
  renderProgress(job);
  renderClips(job);
}

async function pollJob(jobId) {
  try {
    const response = checkLogin(await fetch(`/api/jobs/${jobId}`, { cache: "no-store" }));
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "The job could not be found. Start a new one.");
    }
    renderJob(data);
    if (data.status === "done" || data.status === "error") {
      setBusy(false);
      return;
    }
  } catch (error) {
    setBusy(false);
    if (error instanceof LoginRequired) return;
    showError(error.message);
    return;
  }
  pollTimer = setTimeout(() => pollJob(jobId), 900);
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = urlInput.value.trim();
  if (!url) {
    showError("Paste a YouTube link first.");
    return;
  }

  showError("");
  stopPolling();
  setBusy(true);
  currentJobId = null;
  lastCardsSignature = "";
  results.hidden = true;
  cards.replaceChildren();
  resetProgress();

  try {
    const response = checkLogin(await fetch("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    }));
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.detail || "Could not start the job. Check the link and try again.");
    }
    currentJobId = data.job_id;
    pollJob(data.job_id);
  } catch (error) {
    setBusy(false);
    if (error instanceof LoginRequired) return;
    showError(error.message);
    progressPanel.hidden = true;
  }
});

urlInput.addEventListener("input", () => showError(""));
