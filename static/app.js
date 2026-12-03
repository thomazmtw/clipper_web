const form = document.querySelector("#clipperForm");
const length = document.querySelector("#length");
const lengthValue = document.querySelector("#lengthValue");
const captionSize = document.querySelector("#captionSize");
const captionMargin = document.querySelector("#captionMargin");
const captionColor = document.querySelector("#captionColor");
const captionStyle = document.querySelector('select[name="subtitleStyle"]');
const video = document.querySelector("#video");
const uploadLabel = document.querySelector("#uploadLabel");
const startButton = document.querySelector("#startButton");
const progressBar = document.querySelector("#progressBar");
const progressPercent = document.querySelector("#progressPercent");
const progressLabel = document.querySelector("#progressLabel");
const progressMessage = document.querySelector("#progressMessage");
const resultsCard = document.querySelector("#resultsCard");
const results = document.querySelector("#results");
const youtubePublishModal = document.querySelector("#youtubePublishModal");
const publishVideo = document.querySelector("#publishVideo");
const publishButton = document.querySelector("#publishToYoutube");
let selectedPublishClip = null;
let pendingPublish = false;
let pendingRetry = false;

length.addEventListener("input", () => lengthValue.textContent = `${length.value}s`);
function updateCaptionPreview() {
  document.querySelector("#captionSizeValue").textContent = captionSize.value;
  document.querySelector("#captionMarginValue").textContent = captionMargin.value;
  const caption = document.querySelector(".caption-preview");
  caption.style.display = captionStyle.value === "none" ? "none" : "block";
  caption.style.fontSize = `${Math.max(10, Number(captionSize.value) * 0.24)}px`;
  caption.style.bottom = `${Number(captionMargin.value) * 0.24}px`;
  caption.style.color = captionColor.value;
  caption.querySelector(".highlight").style.color = captionColor.value;
}
function setYoutubeHelpLink(url) {
  ["#youtubeSetupHelp", "#publishYoutubeSetupHelp"].forEach((selector) => {
    const link = document.querySelector(selector);
    link.hidden = !url;
    if (url) link.href = url;
    else link.removeAttribute("href");
  });
}
[captionSize, captionMargin, captionColor].forEach((input) => input.addEventListener("input", updateCaptionPreview));
captionStyle.addEventListener("change", updateCaptionPreview);
updateCaptionPreview();
video.addEventListener("change", () => {
  const file = video.files[0];
  uploadLabel.textContent = file ? file.name : "Drop a video here or browse";
  const preview = document.querySelector("#previewVideo");
  const phoneScreen = preview.closest(".phone-screen");
  if (file) {
    preview.src = URL.createObjectURL(file);
    phoneScreen.classList.add("has-video");
  } else {
    preview.removeAttribute("src");
    phoneScreen.classList.remove("has-video");
  }
});

async function loadStatus() {
  setYoutubeHelpLink("");
  try {
    const response = await fetch("/api/status");
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not load service status.");
    const ollama = document.querySelector("#ollamaStatus");
    const ffmpeg = document.querySelector("#ffmpegStatus");
    const gemini = document.querySelector("#geminiStatus");
    const youtube = document.querySelector("#youtubeStatus");
    const youtubeAccountStatus = document.querySelector("#youtubeAccountStatus");
    const youtubeAccountLabel = document.querySelector("#youtubeAccountLabel");
    ollama.textContent = data.ollama ? "Ollama online" : "Ollama offline";
    ollama.className = `status-dot ${data.ollama ? "online" : "warning"}`;
    ffmpeg.textContent = data.ffmpeg ? "FFmpeg ready" : "FFmpeg missing";
    ffmpeg.className = `status-dot ${data.ffmpeg ? "online" : "warning"}`;
    gemini.textContent = data.gemini ? "Gemini captions" : "Transcript captions";
    gemini.className = `status-dot ${data.gemini ? "online" : "warning"}`;
    youtube.textContent = data.youtube ? "YouTube connected" : "YouTube not connected";
    youtube.className = `status-dot ${data.youtube ? "online" : "warning"}`;
    youtubeAccountStatus.textContent = data.youtube ? "Connected" : "Not connected";
    youtubeAccountStatus.className = `status-dot ${data.youtube ? "online" : "warning"}`;
    youtubeAccountLabel.textContent = data.youtube ? "Ready to publish" : "Connect your channel to publish";
    document.querySelector("#connectYoutube").hidden = Boolean(data.youtube);
    document.querySelector("#connectYoutube").textContent = data.youtube ? "Connected to YouTube" : "Continue with Google";
    document.querySelector("#connectYoutube").disabled = Boolean(data.youtube);
    document.querySelector("#oauthSetup").hidden = Boolean(data.youtubeClientConfigured);
    if (data.youtube) {
      try {
        await loadYoutubeAccount();
        document.querySelector("#youtubeMessage").textContent = "Your YouTube channel is ready to publish.";
      } catch (error) {
        const apiDisabled = error.code === "youtube_api_disabled";
        youtube.textContent = apiDisabled ? "YouTube API disabled" : "YouTube channel unavailable";
        youtube.className = "status-dot warning";
        youtubeAccountStatus.textContent = apiDisabled ? "API disabled" : "Needs attention";
        youtubeAccountStatus.className = "status-dot warning";
        youtubeAccountLabel.textContent = apiDisabled ? "Enable YouTube Data API v3" : "Could not load your channel";
        document.querySelector("#youtubeAccount").hidden = true;
        document.querySelector("#connectYoutube").hidden = apiDisabled;
        document.querySelector("#connectYoutube").textContent = "Reconnect Google";
        document.querySelector("#connectYoutube").disabled = false;
        document.querySelector("#publishChannelName").textContent =
          apiDisabled ? "YouTube Data API disabled" : "YouTube channel unavailable";
        document.querySelector("#publishAccountHint").textContent = error.message;
        document.querySelector("#youtubeMessage").textContent = error.message;
        setYoutubeHelpLink(error.helpUrl);
      }
    } else {
      document.querySelector("#youtubeAccount").hidden = true;
      document.querySelector("#youtubeMessage").textContent = data.youtubeError
        || (data.youtubeClientConfigured
          ? "Connect a YouTube channel to publish generated Shorts."
          : "Set up a private OAuth client file to connect YouTube.");
      document.querySelector("#publishChannelName").textContent = "YouTube account not connected";
      document.querySelector("#publishAccountHint").textContent = data.youtubeError || "Connect with Google to publish.";
    }
  } catch (error) {
    const youtube = document.querySelector("#youtubeStatus");
    const youtubeAccountStatus = document.querySelector("#youtubeAccountStatus");
    youtube.textContent = "YouTube status unavailable";
    youtube.className = "status-dot warning";
    youtubeAccountStatus.textContent = "Status unavailable";
    youtubeAccountStatus.className = "status-dot warning";
    document.querySelector("#youtubeMessage").textContent = error.message;
  }
}

async function loadYoutubeAccount() {
  const response = await fetch("/api/youtube/account");
  const account = await response.json();
  if (!response.ok) {
    const error = new Error(account.error || "Could not load the YouTube channel.");
    error.helpUrl = account.helpUrl;
    error.code = account.code;
    throw error;
  }
  const accountRow = document.querySelector("#youtubeAccount");
  const avatar = document.querySelector("#youtubeAvatar");
  const publishAvatar = document.querySelector("#publishAvatar");
  accountRow.hidden = false;
  document.querySelector("#youtubeChannelName").textContent = account.channelName;
  document.querySelector("#publishChannelName").textContent = account.channelName;
  document.querySelector("#publishAccountHint").textContent = "Connected YouTube channel";
  if (account.thumbnailUrl) {
    avatar.src = account.thumbnailUrl;
    avatar.hidden = false;
    publishAvatar.src = account.thumbnailUrl;
    publishAvatar.hidden = false;
  } else {
    avatar.hidden = true;
    publishAvatar.hidden = true;
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!video.files.length && !document.querySelector("#source").value.trim()) {
    progressLabel.textContent = "Source required";
    progressMessage.textContent = "Choose a video or paste a YouTube URL.";
    return;
  }
  startButton.disabled = true;
  resultsCard.hidden = true;
  progressLabel.textContent = "Starting";
  progressPercent.textContent = "0%";
  progressBar.style.width = "0%";
  try {
    const response = await fetch("/api/jobs", { method: "POST", body: new FormData(form) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not start job");
    pollJob(data.jobId);
  } catch (error) {
    progressLabel.textContent = "Error";
    progressMessage.textContent = error.message;
    startButton.disabled = false;
  }
});

async function pollJob(jobId) {
  const timer = setInterval(async () => {
    const response = await fetch(`/api/jobs/${jobId}`);
    const job = await response.json();
    progressBar.style.width = `${job.progress}%`;
    progressPercent.textContent = `${job.progress}%`;
    progressMessage.textContent = job.message;
    progressLabel.textContent = job.status === "done"
      ? "Complete"
      : job.status === "error"
        ? "Error"
        : /generating ai captions/i.test(job.message || "")
          ? "Generating AI captions"
          : "Processing";
    if (job.status === "done" || job.status === "error") {
      clearInterval(timer);
      startButton.disabled = false;
      if (job.status === "done") renderResults(job.clips);
    }
  }, 1200);
}

function renderResults(clips) {
  results.innerHTML = clips.map((clip) => `
    <article class="result-item" data-index="${clips.indexOf(clip)}">
      <button class="result-thumb" type="button" data-preview="${clips.indexOf(clip)}" title="Preview ${escapeHtml(clip.title)}"><img src="${escapeHtml(clip.thumbnailUrl)}" alt=""><span>▶</span></button>
      <button class="result-copy" type="button" data-preview="${clips.indexOf(clip)}">
        <strong>${escapeHtml(clip.title)}</strong>
        <small>${clip.duration}s · Score ${clip.score}</small>
        <em>${escapeHtml(clip.caption)}</em>
        ${clip.metadataWarning ? `<small class="metadata-warning">${escapeHtml(clip.metadataWarning)}</small>` : ""}
      </button>
      <a href="${clip.url}?download=1" download title="Download clip">↓</a>
      <button class="publish-button" type="button" data-publish="${clips.indexOf(clip)}">Publish to YouTube</button>
    </article>
  `).join("");
  resultsCard.hidden = false;
  results.querySelectorAll("[data-preview]").forEach((button) => {
    button.addEventListener("click", () => openClipPreview(clips[Number(button.dataset.preview)]));
  });
  results.querySelectorAll("[data-publish]").forEach((button) => {
    button.addEventListener("click", () => openPublishDialog(clips[Number(button.dataset.publish)]));
  });
}

function openPublishDialog(clip) {
  selectedPublishClip = clip;
  document.querySelector("#publishClipTitle").value = clip.title;
  document.querySelector("#publishClipTitle").disabled = false;
  document.querySelector("#publishThumbnail").src = clip.thumbnailUrl || "";
  publishVideo.poster = clip.thumbnailUrl || "";
  publishVideo.src = clip.url;
  publishVideo.load();
  document.querySelector("#publishVisibility").value = "public";
  document.querySelector("#publishStatus").textContent = "Ready to publish.";
  document.querySelector("#publishWarning").hidden = true;
  document.querySelector("#publishProgress").hidden = true;
  document.querySelector("#retryPublish").hidden = true;
  document.querySelector("#youtubeVideoLink").hidden = true;
  publishButton.disabled = false;
  publishButton.textContent = "Publish to YouTube";
  youtubePublishModal.hidden = false;
  document.body.classList.add("modal-open");
  loadStatus();
  if (clip.publishId) pollPublishStatus(clip.publishId);
}

function closePublishDialog() {
  publishVideo.pause();
  publishVideo.removeAttribute("src");
  publishVideo.removeAttribute("poster");
  publishVideo.load();
  youtubePublishModal.hidden = true;
  document.body.classList.remove("modal-open");
}

function launchGoogleOAuth() {
  publishButton.disabled = false;
  publishButton.textContent = "Publish to YouTube";
  const popup = window.open("/youtube/connect", "youtubeOAuth", "popup,width=520,height=640");
  const message = youtubePublishModal.hidden
    ? document.querySelector("#youtubeMessage")
    : document.querySelector("#publishStatus");
  if (!popup) {
    pendingPublish = false;
    pendingRetry = false;
    publishButton.disabled = false;
    publishButton.textContent = "Publish to YouTube";
    message.textContent =
      "Google sign-in popup was blocked. Allow popups for this local app and try again.";
  } else {
    message.textContent =
      "Finish Google sign-in in the popup. Publishing will continue when you return.";
  }
}

async function startPublishing() {
  if (!selectedPublishClip) return;
  const titleField = document.querySelector("#publishClipTitle");
  const title = titleField.value.trim();
  if (!title) {
    document.querySelector("#publishStatus").textContent = "Enter a title before publishing.";
    titleField.focus();
    return;
  }
  if (title.length > 100) {
    document.querySelector("#publishStatus").textContent = "YouTube titles must be 100 characters or fewer.";
    titleField.focus();
    return;
  }
  publishButton.disabled = true;
  try {
    const statusResponse = await fetch("/api/status");
    const appStatus = await statusResponse.json();
    if (!statusResponse.ok) throw new Error(appStatus.error || "Could not check Google authentication.");
    if (!appStatus.youtube) {
      if (!appStatus.youtubeClientConfigured) {
        publishButton.disabled = false;
        document.querySelector("#publishStatus").textContent =
          appStatus.youtubeError || "Set up YouTube OAuth before connecting your channel.";
        return;
      }
      pendingPublish = true;
      pendingRetry = false;
      launchGoogleOAuth();
      return;
    }
    try {
      await loadYoutubeAccount();
    } catch (error) {
      if (error.code !== "youtube_api_disabled") throw error;
      document.querySelector("#publishStatus").textContent = error.message;
      setYoutubeHelpLink(error.helpUrl);
      publishButton.disabled = false;
      return;
    }

    selectedPublishClip.title = title;
    titleField.disabled = true;
    document.querySelector("#retryPublish").hidden = true;
    document.querySelector("#youtubeVideoLink").hidden = true;
    document.querySelector("#publishWarning").hidden = true;
    document.querySelector("#publishProgress").hidden = false;
    document.querySelector("#publishProgressBar").style.width = "0%";
    document.querySelector("#publishProgressPercent").textContent = "0%";
    document.querySelector("#publishStatus").textContent = "Preparing video...";
    const response = await fetch(`${selectedPublishClip.url}/publish`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title,
        visibility: document.querySelector("#publishVisibility").value,
      }),
    });
    const data = await response.json();
    if (response.status === 401) {
      pendingPublish = true;
      pendingRetry = false;
      titleField.disabled = false;
      launchGoogleOAuth();
      return;
    }
    if (!response.ok) throw new Error(data.error || "Could not start publishing.");
    selectedPublishClip.publishId = data.publishId;
    pollPublishStatus(data.publishId);
  } catch (error) {
    publishButton.disabled = false;
    titleField.disabled = false;
    document.querySelector("#publishStatus").textContent = error.message;
    document.querySelector("#retryPublish").hidden = false;
  }
}

function updatePublishStatus(status) {
  const labels = {
    preparing: "Preparing video",
    captions: "Generating AI captions",
    uploading: `Uploading video (${status.progress || 0}%)`,
    processing: "Processing video",
    done: "Publishing completed",
  };
  document.querySelector("#publishStatus").textContent = status.message || labels[status.stage] || "Preparing video...";
  document.querySelector("#publishProgress").hidden = false;
  document.querySelector("#publishProgressBar").style.width = `${status.progress || 0}%`;
  document.querySelector("#publishProgressPercent").textContent = `${status.progress || 0}%`;
  const warning = document.querySelector("#publishWarning");
  warning.textContent = status.warning || "";
  warning.hidden = !status.warning;
  if (status.stage === "uploading") {
    document.querySelector("#publishProgressPercent").textContent = `${status.progress || 0}%`;
  }
  if (status.url) {
    const link = document.querySelector("#youtubeVideoLink");
    link.href = status.url;
    link.hidden = false;
  }
  if (status.videoId) {
    document.querySelector("#publishClipTitle").disabled = true;
  }
}

async function pollPublishStatus(publishId) {
  try {
    if (!selectedPublishClip || selectedPublishClip.publishId !== publishId) return;
    const response = await fetch(`/api/youtube/publish/${publishId}`);
    const status = await response.json();
    if (!response.ok) throw new Error(status.error || "Could not read upload status.");
    if (!selectedPublishClip || selectedPublishClip.publishId !== publishId) return;
    updatePublishStatus(status);
    if (status.status === "done") {
      publishButton.disabled = true;
      document.querySelector("#publishClipTitle").disabled = true;
      publishButton.textContent = "Published to YouTube";
      document.querySelector("#retryPublish").hidden = true;
      return;
    }
    if (status.status === "error" || status.status === "processing_timeout") {
      publishButton.disabled = false;
      document.querySelector("#publishClipTitle").disabled = false;
      publishButton.textContent = "Publish to YouTube";
      document.querySelector("#retryPublish").textContent =
        status.videoId ? "Check processing again" : "Retry upload";
      document.querySelector("#retryPublish").hidden = false;
      return;
    }
    setTimeout(() => pollPublishStatus(publishId), 1000);
  } catch (error) {
    publishButton.disabled = false;
    document.querySelector("#publishStatus").textContent = error.message;
    document.querySelector("#retryPublish").hidden = false;
  }
}

async function retryPublish() {
  if (!selectedPublishClip) return;
  if (!selectedPublishClip.publishId) {
    startPublishing().catch((error) => {
      document.querySelector("#publishStatus").textContent = error.message;
    });
    return;
  }
  try {
    const titleField = document.querySelector("#publishClipTitle");
    const title = titleField.value.trim();
    if (!title) {
      document.querySelector("#publishStatus").textContent = "Enter a title before publishing.";
      titleField.focus();
      return;
    }
    if (title.length > 100) {
      document.querySelector("#publishStatus").textContent = "YouTube titles must be 100 characters or fewer.";
      titleField.focus();
      return;
    }
    selectedPublishClip.title = title;
    const response = await fetch(`/api/youtube/publish/${selectedPublishClip.publishId}/retry`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    });
    const data = await response.json();
    if (response.status === 401) {
      pendingPublish = false;
      pendingRetry = true;
      launchGoogleOAuth();
      return;
    }
    if (!response.ok) throw new Error(data.error || "Could not retry publishing.");
    document.querySelector("#retryPublish").hidden = true;
    publishButton.disabled = true;
    titleField.disabled = true;
    pollPublishStatus(data.publishId);
  } catch (error) {
    document.querySelector("#publishClipTitle").disabled = false;
    document.querySelector("#publishStatus").textContent = error.message;
  }
}

publishButton.addEventListener("click", () => {
  startPublishing().catch((error) => {
    document.querySelector("#publishStatus").textContent = error.message;
  });
});
document.querySelector("#retryPublish").addEventListener("click", retryPublish);
document.querySelector("#connectYoutube").addEventListener("click", launchGoogleOAuth);
document.querySelector("#youtubePublishClose").addEventListener("click", closePublishDialog);
document.querySelector("#youtubePublishBackdrop").addEventListener("click", closePublishDialog);
window.addEventListener("message", (event) => {
  if (event.origin !== location.origin || !event.data) return;
  if (event.data.type === "youtube-oauth-error") {
    pendingPublish = false;
    pendingRetry = false;
    const message = youtubePublishModal.hidden
      ? document.querySelector("#youtubeMessage")
      : document.querySelector("#publishStatus");
    message.textContent = event.data.message;
    return;
  }
  if (event.data.type !== "youtube-connected") return;
  loadStatus();
  if (pendingPublish && selectedPublishClip) {
    pendingPublish = false;
    startPublishing().catch((error) => {
      document.querySelector("#publishStatus").textContent = error.message;
    });
  } else if (pendingRetry && selectedPublishClip) {
    pendingRetry = false;
    retryPublish();
  }
});

document.querySelector("#saveYoutubeSettings").addEventListener("click", async () => {
  const message = document.querySelector("#youtubeMessage");
  const data = new FormData();
  data.set("clientId", document.querySelector("#youtubeClientId").value.trim());
  data.set("clientSecret", document.querySelector("#youtubeClientSecret").value.trim());
  try {
    const response = await fetch("/api/youtube/settings", { method: "POST", body: data });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not save credentials");
    document.querySelector("#redirectUri").textContent = result.redirectUri;
    message.textContent = "Credentials saved locally. Now connect your YouTube account.";
    document.querySelector("#youtubeClientSecret").value = "";
    await loadStatus();
  } catch (error) {
    message.textContent = error.message;
  }
});

const youtubeResult = new URLSearchParams(location.search).get("youtube");
if (youtubeResult === "connected") {
  document.querySelector("#youtubeMessage").textContent =
    "YouTube connected. Choose a clip to publish.";
  if (window.opener) {
    window.opener.postMessage({ type: "youtube-connected" }, location.origin);
    window.close();
  }
} else if (youtubeResult === "missing-client") {
  document.querySelector("#youtubeMessage").textContent =
    "Add your private OAuth client file in local app data before connecting.";
} else if (youtubeResult && youtubeResult.startsWith("oauth-error:")) {
  const errorMessage = `Google sign-in failed: ${youtubeResult.slice("oauth-error:".length)}`;
  document.querySelector("#youtubeMessage").textContent = errorMessage;
  if (window.opener) {
    window.opener.postMessage({ type: "youtube-oauth-error", message: errorMessage }, location.origin);
    window.close();
  }
}

function escapeHtml(value) {
  const element = document.createElement("div");
  element.textContent = value || "";
  return element.innerHTML;
}

function openClipPreview(clip) {
  const modal = document.querySelector("#clipModal");
  const modalVideo = document.querySelector("#modalVideo");
  modalVideo.src = clip.url;
  document.querySelector("#modalTitle").textContent = clip.title;
  document.querySelector("#modalCaption").textContent = clip.caption;
  document.querySelector("#modalScore").textContent = `${clip.score}/100`;
  document.querySelector("#modalDownload").href = `${clip.url}?download=1`;
  document.querySelector("#modalDownload").download = clip.name;
  modal.hidden = false;
  document.body.classList.add("modal-open");
  modalVideo.play().catch(() => {});
}

function closeClipPreview() {
  const modal = document.querySelector("#clipModal");
  const modalVideo = document.querySelector("#modalVideo");
  modalVideo.pause();
  modalVideo.removeAttribute("src");
  modalVideo.load();
  modal.hidden = true;
  document.body.classList.remove("modal-open");
}

document.querySelector("#modalClose").addEventListener("click", closeClipPreview);
document.querySelector("#modalBackdrop").addEventListener("click", closeClipPreview);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closeClipPreview();
    closePublishDialog();
  }
});

window.addEventListener("focus", loadStatus);
loadStatus();
