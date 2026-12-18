import { apiRequest, escapeHtml, fetchCurrentUser } from "/static/js/api.js";
import { t } from "/static/js/i18n.js";

const LOCALE_MAP = {
  en: "en-IN",
  kn: "kn-IN",
  hi: "hi-IN",
};

const MAX_RECORD_SECONDS = 30;
const MAX_AUDIO_UPLOAD_BYTES = 8 * 1024 * 1024;

let activeChatLang = "en";
let speechConfig = { provider: "groq", groq_configured: false, sarvam_configured: false };

// STT state
let isListening = false;
let activeRecognition = null;
let recCancelled = false;
let recFinalTranscript = "";
let recInterimTranscript = "";

let mediaRecorder = null;
let mediaStream = null;
let mediaChunks = [];
let mediaCancelled = false;
let recordTimerId = null;
let recordSeconds = 0;

// TTS state
let ttsState = "idle"; // "idle" | "loading" | "playing" | "paused"
let playbackToken = 0;
let activeAudio = null;
let activeBubble = null;
const ttsAudioCache = new Map();

// Clear modal state
let isClearingChat = false;

function getChatLang() {
  const selectEl = document.getElementById("chat-lang-select");
  const val = selectEl?.value || activeChatLang || "en";
  return LOCALE_MAP[val] ? val : "en";
}

function vt(key, params = {}) {
  return t(key, params, getChatLang());
}

function isGeminiActive() {
  return speechConfig?.provider === "gemini" && Boolean(speechConfig?.gemini_configured);
}

function isGroqActive() {
  return speechConfig?.provider === "groq" && Boolean(speechConfig?.groq_configured);
}

function isSarvamActive() {
  return speechConfig?.provider === "sarvam" && Boolean(speechConfig?.sarvam_configured);
}

function isEdgeActive() {
  return speechConfig?.provider === "edge";
}

function isCloudVoiceActive() {
  return isGroqActive() || isGeminiActive() || isSarvamActive() || isEdgeActive();
}

function mapSpeechErrorMessage(err, fallbackKey = "voice_failed") {
  const code = err?.payload?.detail?.code || "";
  const map = {
    groq_key_missing: "voice_err_groq_key_missing",
    groq_invalid_key: "voice_err_groq_invalid_key",
    groq_permission_denied: "voice_err_groq_permission_denied",
    groq_model_blocked_org: "voice_err_groq_model_blocked_org",
    groq_model_blocked_project: "voice_err_groq_model_blocked_project",
    groq_model_terms_required: "voice_err_groq_model_terms_required",
    groq_auth_failed: "voice_err_groq_auth_failed",
    groq_model_unavailable: "voice_err_groq_model_unavailable",
    groq_quota_exceeded: "voice_err_groq_quota_exceeded",
    groq_timeout: "voice_err_groq_timeout",
    groq_network_error: "voice_err_groq_network",
    groq_empty_transcription: "voice_err_empty_transcription",
    groq_empty_audio: "voice_err_audio_generation",
    groq_tts_unsupported: "voice_err_audio_generation",
    groq_provider_error: "voice_err_audio_generation",
    gemini_key_missing: "voice_err_gemini_key_missing",
    gemini_auth_failed: "voice_err_gemini_auth_failed",
    gemini_model_unavailable: "voice_err_gemini_model_unavailable",
    gemini_quota_exceeded: "voice_err_gemini_quota_exceeded",
    gemini_timeout: "voice_err_gemini_timeout",
    gemini_network_error: "voice_err_gemini_network",
    unsupported_audio_format: "voice_err_unsupported_audio",
    gemini_empty_transcription: "voice_err_empty_transcription",
    empty_audio: "voice_empty_recording",
    rate_limited: "voice_err_rate_limited",
    gemini_empty_audio: "voice_err_audio_generation",
    gemini_invalid_audio: "voice_err_audio_generation",
    gemini_provider_error: "voice_err_audio_generation",
  };
  if (code && map[code]) {
    return vt(map[code]);
  }
  if (err?.status === 429) return vt("voice_err_rate_limited");
  if (err?.status === 504) return vt("voice_err_gemini_timeout");
  return err?.message || vt(fallbackKey);
}

function setVoiceStatus(text, isError = false) {
  const statusEl = document.getElementById("voice-status");
  if (!statusEl) return;
  statusEl.textContent = text;
  statusEl.style.color = isError ? "var(--danger, #b42318)" : "";
}

function showTtsNotice(message) {
  const noticeEl = document.getElementById("voice-tts-notice");
  if (!noticeEl) return;
  if (!message) {
    noticeEl.textContent = "";
    noticeEl.classList.add("hidden");
    return;
  }
  noticeEl.textContent = message;
  noticeEl.classList.remove("hidden");
}

function showTranscript(text) {
  const box = document.getElementById("voice-transcript-box");
  const span = document.getElementById("voice-transcript-text");
  if (!box || !span) return;
  if (!text) {
    span.textContent = "";
    box.classList.add("hidden");
    return;
  }
  span.textContent = text;
  box.classList.remove("hidden");
}

function syncMicButtons() {
  const micBtn = document.getElementById("voice-mic-btn");
  const stopBtn = document.getElementById("voice-stop-btn");
  const cancelBtn = document.getElementById("voice-cancel-btn");
  if (micBtn) {
    micBtn.classList.toggle("is-listening", isListening);
    micBtn.setAttribute("aria-pressed", isListening ? "true" : "false");
    micBtn.disabled = isListening;
  }
  if (stopBtn) stopBtn.classList.toggle("hidden", !isListening);
  if (cancelBtn) cancelBtn.classList.toggle("hidden", !isListening);
}

function syncPlaybackButtons() {
  const pauseBtn = document.getElementById("voice-pause-btn");
  const resumeBtn = document.getElementById("voice-resume-btn");
  const stopSpeakBtn = document.getElementById("voice-stop-speak-btn");

  const isPlayingOrLoading = ttsState === "playing" || ttsState === "loading";
  const isPaused = ttsState === "paused";
  const isActive = isPlayingOrLoading || isPaused;

  if (pauseBtn) pauseBtn.classList.toggle("hidden", ttsState !== "playing");
  if (resumeBtn) resumeBtn.classList.toggle("hidden", !isPaused);
  if (stopSpeakBtn) stopSpeakBtn.classList.toggle("hidden", !isActive);

  document.querySelectorAll("#chat-history .voice-playback-actions").forEach((row) => {
    const isOwner = activeBubble && row.closest("[data-assistant-bubble]") === activeBubble;
    const pBtn = row.querySelector(".btn-msg-pause");
    const rBtn = row.querySelector(".btn-msg-resume");
    const sBtn = row.querySelector(".btn-msg-stop");
    if (pBtn) pBtn.classList.toggle("hidden", !(isOwner && ttsState === "playing"));
    if (rBtn) rBtn.classList.toggle("hidden", !(isOwner && ttsState === "paused"));
    if (sBtn) sBtn.classList.toggle("hidden", !(isOwner && isActive));
  });
}

function updateVoiceLabels() {
  const setText = (id, key) => {
    const el = document.getElementById(id);
    if (el) el.textContent = vt(key);
  };
  setText("voice-mic-label", "voice_mic_start");
  setText("voice-stop-btn", "voice_stop_listening");
  setText("voice-cancel-btn", "voice_cancel");
  setText("voice-pause-btn", "voice_pause");
  setText("voice-resume-btn", "voice_resume");
  setText("voice-stop-speak-btn", "voice_stop_speaking");
  setText("voice-speak-typed-label", "voice_speak_typed");
  setText("voice-transcript-label", "voice_transcript_label");
  setText("clear-chat-btn", "clear_chat_btn");
  setText("clear-modal-title", "clear_modal_title");
  setText("clear-modal-desc", "clear_modal_desc");
  setText("clear-modal-cancel", "btn_cancel");
  setText("clear-modal-confirm", "clear_modal_confirm");

  let privacyKey = "voice_privacy_note";
  if (speechConfig?.provider === "groq" && isGroqActive()) {
    privacyKey = "voice_groq_privacy_note";
  } else if (isGeminiActive()) {
    privacyKey = "voice_gemini_privacy_note";
  } else if (isSarvamActive()) {
    privacyKey = "voice_sarvam_privacy_note";
  }
  setText("voice-privacy-note", privacyKey);

  document.querySelectorAll("#chat-history .btn-listen-again").forEach((btn) => {
    btn.textContent = `🔊 ${vt("voice_listen_again")}`;
  });
  document.querySelectorAll("#chat-history .btn-msg-pause").forEach((btn) => {
    btn.textContent = vt("voice_pause");
  });
  document.querySelectorAll("#chat-history .btn-msg-resume").forEach((btn) => {
    btn.textContent = vt("voice_resume");
  });
  document.querySelectorAll("#chat-history .btn-msg-stop").forEach((btn) => {
    btn.textContent = vt("voice_stop_speaking");
  });

  if (!isListening && ttsState === "idle") {
    setVoiceStatus(vt("voice_tap_to_speak"));
  }
}

function cleanSpeechText(rawText) {
  return String(rawText || "")
    .replace(/\[([^\]]+)\]\(https?:\/\/\S+\)/g, "$1")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/[*_`#>|[\]\-]{1,}/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function splitSpeechChunks(text, maxLen = 220) {
  const cleaned = cleanSpeechText(text);
  if (!cleaned) return [];
  const sentences = cleaned.split(/(?<=[.!?।])\s+/);
  const chunks = [];
  let current = "";
  for (const sentence of sentences) {
    if (!sentence) continue;
    if (sentence.length > maxLen) {
      if (current) {
        chunks.push(current);
        current = "";
      }
      const words = sentence.split(/\s+/);
      let part = "";
      for (const word of words) {
        if ((part + " " + word).trim().length > maxLen) {
          if (part) chunks.push(part);
          part = word;
        } else {
          part = (part + " " + word).trim();
        }
      }
      if (part) chunks.push(part);
    } else if ((current + " " + sentence).trim().length > maxLen) {
      if (current) chunks.push(current);
      current = sentence;
    } else {
      current = (current + " " + sentence).trim();
    }
  }
  if (current) chunks.push(current);
  return chunks;
}

function getBrowserVoicesAsync() {
  return new Promise((resolve) => {
    if (!("speechSynthesis" in window)) {
      resolve([]);
      return;
    }
    const existing = window.speechSynthesis.getVoices() || [];
    if (existing.length > 0) {
      resolve(existing);
      return;
    }
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      window.speechSynthesis.removeEventListener("voiceschanged", onChanged);
      resolve(window.speechSynthesis.getVoices() || []);
    };
    const onChanged = () => finish();
    window.speechSynthesis.addEventListener("voiceschanged", onChanged);
    window.setTimeout(finish, 350);
  });
}

function pickBestVoice(voices, lang) {
  const targetLocale = (LOCALE_MAP[lang] || "en-IN").toLowerCase();
  const langPrefix = lang.toLowerCase();

  const exact = voices.find((v) => (v.lang || "").toLowerCase() === targetLocale);
  if (exact) return exact;

  const prefixMatch = voices.find(
    (v) => (v.lang || "").toLowerCase().startsWith(`${langPrefix}-`) || (v.lang || "").toLowerCase() === langPrefix
  );
  if (prefixMatch) return prefixMatch;

  const nameKeywords = {
    kn: ["kannada", "ಕನ್ನಡ"],
    hi: ["hindi", "हिंदी", "हिन्दी"],
    en: ["english", "india"],
  };
  const hints = nameKeywords[lang] || [];
  return voices.find((v) => hints.some((h) => (v.name || "").toLowerCase().includes(h))) || null;
}

function stopSpeaking(keepStatus = false) {
  playbackToken += 1;
  if (activeAudio) {
    try {
      activeAudio.onended = null;
      activeAudio.onerror = null;
      activeAudio.pause();
      activeAudio.currentTime = 0;
      activeAudio.src = "";
    } catch {
      // ignore cleanup errors
    }
    activeAudio = null;
  }
  if ("speechSynthesis" in window) {
    try {
      window.speechSynthesis.cancel();
    } catch {
      // ignore cleanup errors
    }
  }
  ttsState = "idle";
  activeBubble = null;
  syncPlaybackButtons();
  if (!keepStatus && !isListening) {
    setVoiceStatus(vt("voice_tap_to_speak"));
  }
}

function pauseSpeaking() {
  if (ttsState !== "playing") return;
  if (activeAudio) {
    activeAudio.pause();
    ttsState = "paused";
    syncPlaybackButtons();
    setVoiceStatus(vt("voice_paused"));
    return;
  }
  if ("speechSynthesis" in window && window.speechSynthesis.speaking) {
    window.speechSynthesis.pause();
    ttsState = "paused";
    syncPlaybackButtons();
    setVoiceStatus(vt("voice_paused"));
  }
}

function resumeSpeaking() {
  if (ttsState !== "paused") return;
  if (activeAudio) {
    activeAudio.play().then(
      () => {
        ttsState = "playing";
        syncPlaybackButtons();
        setVoiceStatus(vt("voice_speaking"));
      },
      () => {
        stopSpeaking(true);
        setVoiceStatus(vt("voice_err_playback_failed"), true);
      }
    );
    return;
  }
  if ("speechSynthesis" in window) {
    window.speechSynthesis.resume();
    ttsState = "playing";
    syncPlaybackButtons();
    setVoiceStatus(vt("voice_speaking"));
  }
}

async function playAudioChunksSequentially(dataUrls, token) {
  for (const dataUrl of dataUrls) {
    if (token !== playbackToken) return;
    await new Promise((resolve, reject) => {
      const audio = new Audio(dataUrl);
      activeAudio = audio;
      ttsState = "playing";
      syncPlaybackButtons();
      setVoiceStatus(vt("voice_speaking"));

      audio.onended = () => {
        if (activeAudio === audio) activeAudio = null;
        resolve();
      };
      audio.onerror = () => {
        if (activeAudio === audio) activeAudio = null;
        reject(new Error("audio_playback_failed"));
      };
      audio.play().catch((err) => {
        if (activeAudio === audio) activeAudio = null;
        reject(err);
      });
    });
  }
  if (token === playbackToken) {
    ttsState = "idle";
    activeBubble = null;
    syncPlaybackButtons();
    if (!isListening) setVoiceStatus(vt("voice_tap_to_speak"));
  }
}

async function speakWithBrowserTts(rawText, lang, token, keepExistingNotice = false) {
  if (!("speechSynthesis" in window)) {
    if (!keepExistingNotice) showTtsNotice(vt("voice_tts_unsupported"));
    ttsState = "idle";
    activeBubble = null;
    syncPlaybackButtons();
    return;
  }
  const voices = await getBrowserVoicesAsync();
  if (token !== playbackToken) return;

  const selectedVoice = pickBestVoice(voices, lang);
  if (!selectedVoice && (lang === "kn" || lang === "hi")) {
    if (!keepExistingNotice) showTtsNotice(vt("voice_tts_no_voice"));
    ttsState = "idle";
    activeBubble = null;
    syncPlaybackButtons();
    return;
  }

  const chunks = splitSpeechChunks(rawText, 220);
  if (!chunks.length) {
    ttsState = "idle";
    activeBubble = null;
    syncPlaybackButtons();
    return;
  }

  for (const chunk of chunks) {
    if (token !== playbackToken) return;
    await new Promise((resolve) => {
      const utter = new SpeechSynthesisUtterance(chunk);
      utter.lang = LOCALE_MAP[lang] || "en-IN";
      if (selectedVoice) utter.voice = selectedVoice;
      utter.rate = 0.96;

      utter.onstart = () => {
        if (token !== playbackToken) return;
        ttsState = "playing";
        syncPlaybackButtons();
        setVoiceStatus(vt("voice_speaking"));
      };
      utter.onend = () => resolve();
      utter.onerror = () => {
        if (token === playbackToken && !keepExistingNotice) {
          showTtsNotice(vt("voice_err_playback_failed"));
        }
        resolve();
      };
      window.speechSynthesis.speak(utter);
    });
  }

  if (token === playbackToken) {
    ttsState = "idle";
    activeBubble = null;
    syncPlaybackButtons();
    if (!isListening) setVoiceStatus(vt("voice_tap_to_speak"));
  }
}

async function speakReply(rawText, bubbleEl = null, preferBrowser = false) {
  const cleaned = cleanSpeechText(rawText);
  if (!cleaned) return;

  stopSpeaking(true);
  showTtsNotice("");
  const token = ++playbackToken;
  const lang = getChatLang();
  activeBubble = bubbleEl;

  if (preferBrowser && lang === "en") {
    await speakWithBrowserTts(cleaned, lang, token, false);
    return;
  }

  if (isCloudVoiceActive()) {
    const cacheKey = `${speechConfig.provider}:${lang}:${cleaned}`;
    try {
      let dataUrls = ttsAudioCache.get(cacheKey);
      if (!dataUrls) {
        ttsState = "loading";
        syncPlaybackButtons();
        setVoiceStatus(vt("voice_loading_audio"));

        const res = await apiRequest("/api/conversations/speech", {
          method: "POST",
          body: JSON.stringify({ text: cleaned, language: lang }),
        });
        if (token !== playbackToken) return;
        const chunks = Array.isArray(res?.audio_chunks) ? res.audio_chunks : [];
        const mimeType = res?.mime_type || "audio/wav";
        if (!chunks.length) {
          throw new Error("empty_audio_chunks");
        }
        dataUrls = chunks.map((b64) => `data:${mimeType};base64,${b64}`);
        ttsAudioCache.set(cacheKey, dataUrls);
      }
      await playAudioChunksSequentially(dataUrls, token);
      return;
    } catch (err) {
      if (token !== playbackToken) return;
      const errMsg = err?.message === "audio_playback_failed"
        ? vt("voice_err_playback_failed")
        : mapSpeechErrorMessage(err, "voice_err_audio_generation");
      showTtsNotice(errMsg);
      await speakWithBrowserTts(cleaned, lang, token, true);
      return;
    }
  }

  await speakWithBrowserTts(cleaned, lang, token, false);
}

function createBubbleElement(senderRole, text) {
  const wrapper = document.createElement("div");
  wrapper.style.padding = "0.65rem 0.85rem";
  wrapper.style.borderRadius = "8px";
  wrapper.style.maxWidth = "85%";
  wrapper.style.whiteSpace = "pre-wrap";

  if (senderRole === "farmer") {
    wrapper.style.alignSelf = "flex-end";
    wrapper.style.background = "#e6f4ea";
    wrapper.style.border = "1px solid #b7dfc2";
  } else {
    wrapper.style.alignSelf = "flex-start";
    wrapper.style.background = "#ffffff";
    wrapper.style.border = "1px solid #dce2da";
    wrapper.setAttribute("data-assistant-bubble", "1");
  }

  const textNode = document.createElement("div");
  textNode.innerHTML = escapeHtml(text || "");
  wrapper.appendChild(textNode);

  if (senderRole !== "farmer" && String(text || "").trim()) {
    const actionsRow = document.createElement("div");
    actionsRow.className = "voice-playback-actions";

    const listenBtn = document.createElement("button");
    listenBtn.type = "button";
    listenBtn.className = "btn btn-secondary btn-listen-again";
    listenBtn.textContent = `🔊 ${vt("voice_listen_again")}`;
    listenBtn.addEventListener("click", () => speakReply(text, wrapper));

    const pauseBtn = document.createElement("button");
    pauseBtn.type = "button";
    pauseBtn.className = "btn btn-secondary btn-listen-again btn-msg-pause hidden";
    pauseBtn.textContent = vt("voice_pause");
    pauseBtn.addEventListener("click", pauseSpeaking);

    const resumeBtn = document.createElement("button");
    resumeBtn.type = "button";
    resumeBtn.className = "btn btn-secondary btn-listen-again btn-msg-resume hidden";
    resumeBtn.textContent = vt("voice_resume");
    resumeBtn.addEventListener("click", resumeSpeaking);

    const stopBtn = document.createElement("button");
    stopBtn.type = "button";
    stopBtn.className = "btn btn-secondary btn-listen-again btn-msg-stop hidden";
    stopBtn.textContent = vt("voice_stop_speaking");
    stopBtn.addEventListener("click", () => stopSpeaking(false));

    actionsRow.append(listenBtn, pauseBtn, resumeBtn, stopBtn);
    wrapper.appendChild(actionsRow);
  }

  return wrapper;
}

function appendBubble(senderRole, text) {
  const historyEl = document.getElementById("chat-history");
  if (!historyEl) return null;
  const bubble = createBubbleElement(senderRole, text);
  historyEl.appendChild(bubble);
  historyEl.scrollTop = historyEl.scrollHeight;
  return bubble;
}

function renderMessages(messages) {
  const historyEl = document.getElementById("chat-history");
  if (!historyEl) return;
  historyEl.innerHTML = "";
  (messages || []).forEach((m) => {
    appendBubble(m.sender_role, m.message_text);
  });
}

async function sendMessage(text, fromVoice = false) {
  const input = document.getElementById("chat-input");
  const sendBtn = document.getElementById("chat-send-btn");
  const errEl = document.getElementById("assistant-error");
  const trimmed = (text || "").trim();
  if (!trimmed) return;

  if (errEl) errEl.classList.add("hidden");
  appendBubble("farmer", trimmed);
  if (input) input.value = "";
  if (sendBtn) sendBtn.disabled = true;
  setVoiceStatus(vt("voice_processing"));

  try {
    const res = await apiRequest("/api/conversations/message", {
      method: "POST",
      body: JSON.stringify({ message_text: trimmed }),
    });
    if (res.preferred_language) {
      activeChatLang = res.preferred_language;
      const selectEl = document.getElementById("chat-lang-select");
      if (selectEl) selectEl.value = res.preferred_language;
      updateVoiceLabels();
    }
    const assistantBubble = appendBubble("assistant", res.reply_text);
    const speakTypedEl = document.getElementById("voice-speak-typed");
    if (fromVoice || speakTypedEl?.checked) {
      await speakReply(
        res.reply_text,
        assistantBubble,
        res.metadata?.response_model === "local-fast-path",
      );
    } else {
      setVoiceStatus(vt("voice_tap_to_speak"));
    }
  } catch (err) {
    if (errEl) {
      errEl.textContent = err.message || "Failed to send message.";
      errEl.classList.remove("hidden");
    }
    setVoiceStatus(vt("voice_tap_to_speak"));
  } finally {
    if (sendBtn) sendBtn.disabled = false;
  }
}

function cleanupMediaRecorder() {
  if (recordTimerId) {
    window.clearInterval(recordTimerId);
    recordTimerId = null;
  }
  if (mediaStream) {
    mediaStream.getTracks().forEach((track) => track.stop());
    mediaStream = null;
  }
  mediaRecorder = null;
  mediaChunks = [];
}

function pickRecorderMimeType() {
  if (typeof window.MediaRecorder?.isTypeSupported !== "function") {
    return "";
  }
  const candidates = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/ogg;codecs=opus",
    "audio/ogg",
    "audio/mp4",
  ];
  return candidates.find((mime) => window.MediaRecorder.isTypeSupported(mime)) || "";
}

async function startMediaRecording() {
  if (!window.isSecureContext) {
    setVoiceStatus(vt("voice_insecure_context"), true);
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    setVoiceStatus(vt("voice_unsupported_stt"), true);
    return;
  }

  stopSpeaking(true);
  showTtsNotice("");
  showTranscript("");

  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (err) {
    const name = err?.name || "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError") {
      setVoiceStatus(vt("voice_perm_denied"), true);
    } else {
      setVoiceStatus(vt("voice_mic_unavailable"), true);
    }
    return;
  }

  const preferredMime = pickRecorderMimeType();
  mediaChunks = [];
  mediaCancelled = false;
  recordSeconds = 0;

  try {
    mediaRecorder = preferredMime
      ? new MediaRecorder(mediaStream, { mimeType: preferredMime })
      : new MediaRecorder(mediaStream);
  } catch {
    cleanupMediaRecorder();
    setVoiceStatus(vt("voice_err_unsupported_audio"), true);
    return;
  }

  mediaRecorder.ondataavailable = (event) => {
    if (event.data && event.data.size > 0) {
      mediaChunks.push(event.data);
    }
  };

  mediaRecorder.onstop = async () => {
    const wasCancelled = mediaCancelled;
    const rawMime = (mediaRecorder?.mimeType || preferredMime || "audio/webm").split(";")[0].trim();
    const blob = new Blob(mediaChunks, { type: rawMime || "audio/webm" });
    cleanupMediaRecorder();
    isListening = false;
    syncMicButtons();

    if (wasCancelled) {
      setVoiceStatus(vt("voice_cancelled"));
      return;
    }
    if (!blob.size) {
      setVoiceStatus(vt("voice_empty_recording"), true);
      return;
    }
    if (blob.size > (speechConfig?.max_audio_bytes || MAX_AUDIO_UPLOAD_BYTES)) {
      setVoiceStatus(vt("voice_err_unsupported_audio"), true);
      return;
    }

    setVoiceStatus(vt("voice_transcribing"));
    try {
      const lang = getChatLang();
      const result = await apiRequest(
        `/api/conversations/transcribe?language=${encodeURIComponent(lang)}`,
        {
          method: "POST",
          headers: { "Content-Type": rawMime || "audio/webm" },
          body: blob,
        }
      );
      const transcript = (result?.transcript || "").trim();
      if (!transcript) {
        setVoiceStatus(vt("voice_err_empty_transcription"), true);
        return;
      }
      showTranscript(transcript);
      await sendMessage(transcript, true);
    } catch (err) {
      setVoiceStatus(mapSpeechErrorMessage(err, "voice_failed"), true);
    }
  };

  mediaRecorder.start(250);
  isListening = true;
  syncMicButtons();
  setVoiceStatus(vt("voice_recording", { seconds: 0 }));

  recordTimerId = window.setInterval(() => {
    recordSeconds += 1;
    setVoiceStatus(vt("voice_recording", { seconds: recordSeconds }));
    if (recordSeconds >= MAX_RECORD_SECONDS && mediaRecorder && mediaRecorder.state === "recording") {
      mediaRecorder.stop();
    }
  }, 1000);
}

function getSpeechRecognitionCtor() {
  return window.SpeechRecognition || window.webkitSpeechRecognition || null;
}

function cleanupBrowserRecognition() {
  if (activeRecognition) {
    activeRecognition.onstart = null;
    activeRecognition.onaudiostart = null;
    activeRecognition.onspeechstart = null;
    activeRecognition.onresult = null;
    activeRecognition.onerror = null;
    activeRecognition.onend = null;
    activeRecognition = null;
  }
  isListening = false;
  syncMicButtons();
}

function startBrowserRecognition() {
  if (!window.isSecureContext) {
    setVoiceStatus(vt("voice_insecure_context"), true);
    return;
  }
  const Ctor = getSpeechRecognitionCtor();
  if (!Ctor) {
    setVoiceStatus(vt("voice_unsupported_stt"), true);
    return;
  }

  stopSpeaking(true);
  showTtsNotice("");
  showTranscript("");
  cleanupBrowserRecognition();

  const rec = new Ctor();
  activeRecognition = rec;
  recCancelled = false;
  recFinalTranscript = "";
  recInterimTranscript = "";

  rec.lang = LOCALE_MAP[getChatLang()] || "en-IN";
  rec.interimResults = true;
  rec.continuous = false;
  rec.maxAlternatives = 1;

  rec.onstart = () => {
    isListening = true;
    syncMicButtons();
    setVoiceStatus(vt("voice_listening"));
  };

  rec.onresult = (event) => {
    let interim = "";
    let finalChunk = "";
    for (let i = event.resultIndex; i < event.results.length; i += 1) {
      const res = event.results[i];
      const text = res[0]?.transcript || "";
      if (res.isFinal) {
        finalChunk += text + " ";
      } else {
        interim += text + " ";
      }
    }
    if (finalChunk) {
      recFinalTranscript = (recFinalTranscript + " " + finalChunk).trim();
    }
    recInterimTranscript = interim.trim();
    const preview = (recFinalTranscript + " " + recInterimTranscript).trim();
    if (preview) showTranscript(preview);
  };

  rec.onerror = (event) => {
    const code = event?.error || "";
    if (recCancelled || code === "aborted") {
      cleanupBrowserRecognition();
      setVoiceStatus(vt("voice_cancelled"));
      return;
    }
    cleanupBrowserRecognition();
    if (code === "not-allowed" || code === "service-not-allowed") {
      setVoiceStatus(vt("voice_perm_denied"), true);
    } else if (code === "audio-capture") {
      setVoiceStatus(vt("voice_mic_unavailable"), true);
    } else if (code === "no-speech") {
      setVoiceStatus(vt("voice_no_speech"), true);
    } else if (code === "network") {
      setVoiceStatus(vt("voice_network_error"), true);
    } else {
      setVoiceStatus(vt("voice_failed"), true);
    }
  };

  rec.onend = () => {
    const wasCancelled = recCancelled;
    const textToSend = recFinalTranscript.trim();
    cleanupBrowserRecognition();
    if (wasCancelled) {
      setVoiceStatus(vt("voice_cancelled"));
      return;
    }
    if (textToSend) {
      showTranscript(textToSend);
      sendMessage(textToSend, true);
    } else {
      setVoiceStatus(vt("voice_no_speech"), true);
    }
  };

  try {
    isListening = true;
    syncMicButtons();
    setVoiceStatus(vt("voice_listening"));
    rec.start();
  } catch {
    cleanupBrowserRecognition();
    setVoiceStatus(vt("voice_failed"), true);
  }
}

function startListening() {
  if (isListening) return;
  if (speechConfig?.provider === "groq") {
    if (!speechConfig.groq_configured) {
      if (getSpeechRecognitionCtor()) {
        startBrowserRecognition();
        return;
      }
      setVoiceStatus(vt("voice_err_groq_key_missing"), true);
      return;
    }
    startMediaRecording();
    return;
  }
  if (speechConfig?.provider === "gemini") {
    if (!speechConfig.gemini_configured) {
      setVoiceStatus(vt("voice_err_gemini_key_missing"), true);
      return;
    }
    startMediaRecording();
    return;
  }
  if (speechConfig?.provider === "sarvam") {
    if (!speechConfig.sarvam_configured) {
      setVoiceStatus(vt("voice_err_gemini_key_missing"), true);
      return;
    }
    startMediaRecording();
    return;
  }
  startBrowserRecognition();
}

function stopListening() {
  if (!isListening) return;
  if (mediaRecorder && mediaRecorder.state === "recording") {
    mediaCancelled = false;
    mediaRecorder.stop();
    return;
  }
  if (activeRecognition) {
    recCancelled = false;
    activeRecognition.stop();
  }
}

function cancelListening() {
  if (!isListening) return;
  if (mediaRecorder && mediaRecorder.state === "recording") {
    mediaCancelled = true;
    mediaRecorder.stop();
    return;
  }
  if (activeRecognition) {
    recCancelled = true;
    activeRecognition.abort();
  }
}

function openClearChatModal() {
  const modal = document.getElementById("clear-chat-modal");
  if (!modal) return;
  updateVoiceLabels();
  modal.classList.remove("hidden");
  document.getElementById("clear-modal-cancel")?.focus();
}

function closeClearChatModal() {
  if (isClearingChat) return;
  const modal = document.getElementById("clear-chat-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  document.getElementById("clear-chat-btn")?.focus();
}

async function confirmClearChat() {
  if (isClearingChat) return;
  const errEl = document.getElementById("assistant-error");
  const confirmBtn = document.getElementById("clear-modal-confirm");
  const cancelBtn = document.getElementById("clear-modal-cancel");

  if (errEl) errEl.classList.add("hidden");
  isClearingChat = true;
  if (confirmBtn) confirmBtn.disabled = true;
  if (cancelBtn) cancelBtn.disabled = true;

  stopSpeaking(true);
  if (isListening) cancelListening();

  try {
    await apiRequest("/api/conversations/history", { method: "DELETE" });
    ttsAudioCache.clear();
    renderMessages([]);
    showTranscript("");
    showTtsNotice("");
    setVoiceStatus(vt("clear_chat_done"));
    isClearingChat = false;
    closeClearChatModal();
  } catch {
    isClearingChat = false;
    closeClearChatModal();
    setVoiceStatus(vt("clear_chat_error"), true);
  } finally {
    if (confirmBtn) confirmBtn.disabled = false;
    if (cancelBtn) cancelBtn.disabled = false;
  }
}

async function initAssistantPage() {
  const loadingEl = document.getElementById("assistant-loading");
  const errorEl = document.getElementById("assistant-error");
  const contentEl = document.getElementById("assistant-content");

  try {
    const user = await fetchCurrentUser();
    if (!user || user.role !== "farmer") {
      window.location.href = "/login";
      return;
    }

    const [history, cfg] = await Promise.all([
      apiRequest("/api/conversations/history"),
      apiRequest("/api/conversations/speech-config").catch(() => ({
        provider: "groq",
        groq_configured: false,
        gemini_configured: false,
        sarvam_configured: false,
      })),
    ]);

    speechConfig = cfg || { provider: "groq", groq_configured: false, gemini_configured: false, sarvam_configured: false };
    activeChatLang = history.preferred_language || "en";
    const selectEl = document.getElementById("chat-lang-select");
    if (selectEl) {
      selectEl.value = activeChatLang;
    }

    updateVoiceLabels();
    renderMessages(history.messages || []);
    loadingEl?.classList.add("hidden");
    contentEl?.classList.remove("hidden");
  } catch (err) {
    loadingEl?.classList.add("hidden");
    if (errorEl) {
      errorEl.textContent = err.message || "Unable to load assistant.";
      errorEl.classList.remove("hidden");
    }
  }

  document.getElementById("chat-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("chat-input");
    await sendMessage(input?.value || "", false);
  });

  document.querySelectorAll(".chat-quick-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await sendMessage(btn.getAttribute("data-msg") || "", false);
    });
  });

  document.getElementById("chat-lang-select")?.addEventListener("change", async (e) => {
    const lang = e.target.value;
    activeChatLang = lang;
    stopSpeaking(true);
    updateVoiceLabels();
    try {
      await apiRequest("/api/conversations/language", {
        method: "PATCH",
        body: JSON.stringify({ language: lang }),
      });
    } catch {
      // ignore transient language update failure
    }
  });

  document.getElementById("voice-mic-btn")?.addEventListener("click", startListening);
  document.getElementById("voice-stop-btn")?.addEventListener("click", stopListening);
  document.getElementById("voice-cancel-btn")?.addEventListener("click", cancelListening);
  document.getElementById("voice-pause-btn")?.addEventListener("click", pauseSpeaking);
  document.getElementById("voice-resume-btn")?.addEventListener("click", resumeSpeaking);
  document.getElementById("voice-stop-speak-btn")?.addEventListener("click", () => stopSpeaking(false));

  document.getElementById("clear-chat-btn")?.addEventListener("click", openClearChatModal);
  document.getElementById("clear-modal-cancel")?.addEventListener("click", closeClearChatModal);
  document.getElementById("clear-modal-confirm")?.addEventListener("click", confirmClearChat);
  document.getElementById("clear-chat-modal")?.addEventListener("click", (e) => {
    if (e.target?.id === "clear-chat-modal") closeClearChatModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      const modal = document.getElementById("clear-chat-modal");
      if (modal && !modal.classList.contains("hidden")) {
        closeClearChatModal();
      }
    }
  });

  window.addEventListener("pagehide", () => {
    stopSpeaking(true);
    if (isListening) cancelListening();
  });
}

window.addEventListener("DOMContentLoaded", initAssistantPage);
