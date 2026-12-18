let voiceRecognition = null;
let voiceModeKind = null;
let voiceRecognitionRestartTimer = null;
let voiceSilenceTimer = null;
let voiceCooldownTimer = null;
let voiceCooldownUntil = 0;

let isAssistantSpeaking = false;
let isRecognitionActive = false;
let speechGenerationId = 0;
let pendingFinalTranscript = '';
let pendingInterimTranscript = '';
let lastSpokenText = '';
let lastSpokenEndedAt = 0;

const VOICE_SILENCE_MS = 1600;
const VOICE_ECHO_COOLDOWN_MS = 700;
const VOICE_REALTIME_COOLDOWN_MS = 550;
const VOICE_ECHO_FILTER_WINDOW_MS = 4500;

let activeTtsAudio = null;
let pttSpaceHeld = false;

const OPENAI_TTS_VOICES = ['ash', 'alloy', 'coral', 'echo', 'fable', 'nova', 'onyx', 'sage', 'shimmer'];
const VOICE_PREFS_KEY = 'engiprep_voice_prefs';

function loadVoicePrefs() {
  try {
    const raw = localStorage.getItem(VOICE_PREFS_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function saveVoicePrefs(partial) {
  try {
    const merged = { ...loadVoicePrefs(), ...partial };
    localStorage.setItem(VOICE_PREFS_KEY, JSON.stringify(merged));
  } catch {}
}

function setVoiceConfigNotice(msg) {
  const el = document.getElementById('voice-config-notice');
  if (!el) return;
  if (!msg) {
    el.textContent = '';
    el.style.display = 'none';
    return;
  }
  el.textContent = msg;
  el.style.display = 'block';
}

function getSelectedVoiceLang() {
  return document.getElementById('voice-lang-select')?.value || 'en';
}

function getSpeechRecognitionLang() {
  const lang = getSelectedVoiceLang();
  if (lang === 'hi') return 'hi-IN';
  if (lang === 'hinglish') return 'en-IN';
  return 'en-US';
}

function isPttEnabled() {
  return !!document.getElementById('voice-ptt-toggle')?.checked;
}

function getSelectedTtsEngine() {
  return document.getElementById('voice-tts-select')?.value || 'browser';
}

function getSelectedVoiceName() {
  return document.getElementById('voice-name-select')?.value || '';
}

function populateVoiceNameDropdown() {
  const select = document.getElementById('voice-name-select');
  if (!select) return;
  const prefs = loadVoicePrefs();
  const engine = getSelectedTtsEngine();
  select.innerHTML = '';

  if (engine === 'openai') {
    OPENAI_TTS_VOICES.forEach(v => {
      const opt = document.createElement('option');
      opt.value = v;
      opt.textContent = v.charAt(0).toUpperCase() + v.slice(1);
      select.appendChild(opt);
    });
    select.value = OPENAI_TTS_VOICES.includes(prefs.openaiVoice) ? prefs.openaiVoice : 'ash';
    if (!shouldUseOpenAIRealtimeVoice()) {
      setVoiceConfigNotice('OpenAI TTS needs an OpenAI API key in AI Provider Settings (using Browser TTS fallback).');
    } else {
      setVoiceConfigNotice('');
    }
    return;
  }

  const synth = window.speechSynthesis;
  const voices = synth ? (synth.getVoices() || []) : [];
  if (!voices.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = 'Default browser voice';
    select.appendChild(opt);
    return;
  }

  // Put English/Indian/Hindi voices first for convenience
  const sorted = [...voices].sort((a, b) => {
    const score = (v) => (/^hi(-|_|$)/i.test(v.lang) ? 0 : /^en-IN/i.test(v.lang) ? 1 : /^en(-|_|$)/i.test(v.lang) ? 2 : 3);
    return score(a) - score(b) || a.name.localeCompare(b.name);
  });

  const autoOpt = document.createElement('option');
  autoOpt.value = '';
  autoOpt.textContent = 'Auto (best match)';
  select.appendChild(autoOpt);

  sorted.forEach(v => {
    const opt = document.createElement('option');
    opt.value = v.name;
    opt.textContent = `${v.name} (${v.lang})`;
    select.appendChild(opt);
  });

  if (prefs.browserVoice && sorted.some(v => v.name === prefs.browserVoice)) {
    select.value = prefs.browserVoice;
  } else {
    select.value = '';
  }

  const selectedLang = getSelectedVoiceLang();
  if (selectedLang === 'hi' && !voices.some(v => /^hi(-|_|$)/i.test(v.lang))) {
    setVoiceConfigNotice('No Hindi voice installed on this system — pick a voice or switch to OpenAI TTS.');
  } else {
    setVoiceConfigNotice('');
  }
}

function onVoiceTtsEngineChange() {
  saveVoicePrefs({ engine: getSelectedTtsEngine() });
  populateVoiceNameDropdown();
}

function onVoiceNameChange() {
  const name = getSelectedVoiceName();
  if (getSelectedTtsEngine() === 'openai') {
    saveVoicePrefs({ openaiVoice: name });
  } else {
    saveVoicePrefs({ browserVoice: name });
  }
}

function previewSelectedVoice() {
  const lang = getSelectedVoiceLang();
  const sample = lang === 'hi'
    ? 'Namaste! Chaliye aapka coding interview start karte hain.'
    : lang === 'hinglish'
      ? 'Hey! Chaliye coding interview start karte hain, pehle approach batao.'
      : 'Hi, thanks for joining! Walk me through your approach when you are ready.';
  speakVoiceText(sample, { isPreview: true });
}

function onVoiceConfigChange() {
  saveVoicePrefs({ lang: getSelectedVoiceLang() });
  populateVoiceNameDropdown();
  if (voiceRecognition) {
    voiceRecognition.lang = getSpeechRecognitionLang();
    if (isRecognitionActive && !isAssistantSpeaking && !micMuted) {
      abortVoiceRecognition();
      queueVoiceRecognitionRestart(200);
    }
  }
}

if (typeof document !== 'undefined') {
  document.addEventListener('DOMContentLoaded', () => {
    const prefs = loadVoicePrefs();
    const langSel = document.getElementById('voice-lang-select');
    const ttsSel = document.getElementById('voice-tts-select');
    if (langSel && prefs.lang) langSel.value = prefs.lang;
    if (ttsSel && prefs.engine) ttsSel.value = prefs.engine;
    populateVoiceNameDropdown();
    if (window.speechSynthesis && 'onvoiceschanged' in window.speechSynthesis) {
      window.speechSynthesis.onvoiceschanged = () => populateVoiceNameDropdown();
    }
  });
}

function onVoicePttToggle() {
  if (voiceModeKind !== 'generic') return;
  if (isPttEnabled()) {
    abortVoiceRecognition();
    clearPendingTranscript();
    setVoiceStatus('listening', 'Push-to-Talk ON — hold Space to speak');
  } else if (!micMuted && !isAssistantSpeaking) {
    setVoiceStatus('listening', 'Listening — speak naturally...');
    queueVoiceRecognitionRestart(150);
  }
}

document.addEventListener('keydown', (e) => {
  if (e.code !== 'Space' || e.repeat || voiceModeKind !== 'generic' || !isPttEnabled()) return;
  const tag = (document.activeElement?.tagName || '').toLowerCase();
  if (tag === 'input' || tag === 'textarea' || tag === 'select' || document.activeElement?.closest('.CodeMirror')) return;
  e.preventDefault();
  if (isAssistantSpeaking) interruptAssistant();
  pttSpaceHeld = true;
  micMuted = false;
  updateMicButton();
  setVoiceStatus('listening', 'Recording (release Space to send)...');
  queueVoiceRecognitionRestart(20);
});

document.addEventListener('keyup', (e) => {
  if (e.code !== 'Space' || !pttSpaceHeld) return;
  pttSpaceHeld = false;
  if (voiceModeKind !== 'generic' || !isPttEnabled()) return;
  e.preventDefault();
  setTimeout(() => {
    flushPendingVoiceTurn();
    abortVoiceRecognition();
    setVoiceStatus('listening', 'Push-to-Talk ON — hold Space to speak');
  }, 220);
});

function isSpeechPlaybackActive() {
  return isAssistantSpeaking || !!(window.speechSynthesis && window.speechSynthesis.speaking);
}

function setLiveTranscript(text) {
  const el = document.getElementById('voice-live-transcript');
  if (!el) return;
  const cleaned = String(text || '').trim();
  if (!cleaned) {
    el.textContent = '';
    el.style.display = 'none';
    return;
  }
  el.textContent = cleaned;
  el.style.display = 'block';
}

function updateTurnActionButton() {
  const btn = document.getElementById('voice-turn-btn');
  if (!btn) return;
  if (isAssistantSpeaking) {
    btn.textContent = 'Interrupt';
    btn.style.display = 'inline-flex';
  } else if (voiceModeKind === 'generic' && (pendingFinalTranscript.trim() || pendingInterimTranscript.trim())) {
    btn.textContent = 'Send Turn';
    btn.style.display = 'inline-flex';
  } else {
    btn.style.display = 'none';
  }
}

function setRealtimeMicEnabled(enabled) {
  if (!voiceStream) return;
  const allow = Boolean(enabled && !micMuted && !isAssistantSpeaking);
  voiceStream.getAudioTracks().forEach(t => { t.enabled = allow; });
}

function releaseVoiceStream() {
  if (voiceStream) {
    voiceStream.getTracks().forEach(t => t.stop());
    voiceStream = null;
  }
}

function normalizeEchoText(text) {
  return String(text || '')
    .toLowerCase()
    .replace(/[^a-z0-9\s]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function isLikelySelfEcho(transcript) {
  if (!lastSpokenText) return false;
  if (Date.now() - lastSpokenEndedAt > VOICE_ECHO_FILTER_WINDOW_MS && !isAssistantSpeaking) {
    return false;
  }
  const heard = normalizeEchoText(transcript);
  const spoken = normalizeEchoText(lastSpokenText);
  if (!heard || !spoken) return false;
  if (heard.length >= 12 && spoken.includes(heard)) return true;

  const heardWords = heard.split(' ').filter(w => w.length > 2);
  if (heardWords.length < 3) return false;
  const spokenSet = new Set(spoken.split(' ').filter(w => w.length > 2));
  const overlap = heardWords.filter(w => spokenSet.has(w)).length;
  return (overlap / heardWords.length) >= 0.65;
}

function pickBestEnglishVoice() {
  const synth = window.speechSynthesis;
  if (!synth) return null;
  const voices = synth.getVoices() || [];
  if (!voices.length) return null;

  // Respect explicit user voice selection first!
  const chosenName = getSelectedVoiceName();
  if (chosenName) {
    const exact = voices.find(v => v.name === chosenName);
    if (exact) return exact;
  }

  const selectedLang = getSelectedVoiceLang();
  if (selectedLang === 'hi') {
    const hiVoice = voices.find(v => /^hi(-|_|$)/i.test(v.lang));
    if (hiVoice) return hiVoice;
  }
  if (selectedLang === 'hinglish') {
    const inVoice = voices.find(v => /^en-IN/i.test(v.lang)) || voices.find(v => /^hi-IN/i.test(v.lang));
    if (inVoice) return inVoice;
  }

  const preferredPatterns = [
    /natural|neural/i,
    /enhanced|premium/i,
    /samantha|daniel|karen|moira|tessa|serena/i,
    /google us english|google uk english/i,
    /microsoft (aria|guy|jenny|ryan)/i,
  ];

  const englishVoices = voices.filter(v => /^en(-|_|$)/i.test(v.lang));
  const pool = englishVoices.length ? englishVoices : voices;

  for (const pattern of preferredPatterns) {
    const match = pool.find(v => pattern.test(v.name));
    if (match) return match;
  }
  return pool.find(v => v.default) || pool[0];
}

function splitIntoSpeechChunks(text, maxLen = 190) {
  const sentences = text
    .split(/(?<=[.!?])\s+/)
    .map(s => s.trim())
    .filter(Boolean);

  if (!sentences.length) return [text];

  const chunks = [];
  let current = '';
  for (const sentence of sentences) {
    if (!current) {
      current = sentence;
    } else if ((current.length + 1 + sentence.length) <= maxLen) {
      current += ' ' + sentence;
    } else {
      chunks.push(current);
      current = sentence;
    }
  }
  if (current) chunks.push(current);
  return chunks;
}

function cancelPendingSilenceTurn() {
  clearTimeout(voiceSilenceTimer);
  voiceSilenceTimer = null;
}

function clearPendingTranscript() {
  pendingFinalTranscript = '';
  pendingInterimTranscript = '';
  cancelPendingSilenceTurn();
  setLiveTranscript('');
  updateTurnActionButton();
}

function abortVoiceRecognition() {
  clearTimeout(voiceRecognitionRestartTimer);
  voiceRecognitionRestartTimer = null;
  cancelPendingSilenceTurn();
  if (!voiceRecognition) return;
  try {
    voiceRecognition.abort();
  } catch (e) {
    try { voiceRecognition.stop(); } catch (_) {}
  }
  isRecognitionActive = false;
}

function stopAssistantSpeech() {
  speechGenerationId += 1;
  isAssistantSpeaking = false;
  if (activeTtsAudio) {
    try { activeTtsAudio.pause(); activeTtsAudio.src = ''; } catch (e) {}
    activeTtsAudio = null;
  }
  if (window.speechSynthesis) {
    try { window.speechSynthesis.cancel(); } catch (e) {}
  }
  updateTurnActionButton();
}

function interruptAssistant() {
  if (voiceModeKind === 'realtime') {
    isAssistantSpeaking = false;
    clearTimeout(voiceCooldownTimer);
    if (voiceDc && voiceDc.readyState === 'open') {
      try { voiceDc.send(JSON.stringify({ type: 'response.cancel' })); } catch (e) {}
    }
    setRealtimeMicEnabled(!micMuted);
    setVoiceStatus(micMuted ? 'muted' : 'listening', micMuted ? 'Muted' : 'Listening...');
    updateTurnActionButton();
    return;
  }

  stopAssistantSpeech();
  voiceCooldownUntil = Date.now() + 250;
  updateTurnActionButton();
  if (!micMuted) {
    setVoiceStatus('listening', 'Listening...');
    queueVoiceRecognitionRestart(260);
  }
}

function handleVoiceTurnAction() {
  if (isAssistantSpeaking) {
    interruptAssistant();
    return;
  }
  if (voiceModeKind === 'generic') {
    flushPendingVoiceTurn();
  }
}

async function startVoiceSession(focus) {
  setVoiceStatus('Requesting microphone...');
  voiceTranscriptMessages = [];
  currentAssistantTranscriptEl = null;
  currentAssistantTranscript = '';
  lastSpokenText = '';
  lastSpokenEndedAt = 0;
  voiceCooldownUntil = 0;
  isAssistantSpeaking = false;
  clearPendingTranscript();

  try {
    voiceStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
  } catch (e) {
    setVoiceStatus('muted', 'Mic denied');
    appendMessage('assistant', 'Could not access your microphone. Please allow mic access and try again, or use text mode.');
    return;
  }

  // Warm up browser voice list early for natural TTS selection
  if (window.speechSynthesis) {
    window.speechSynthesis.getVoices();
  }

  micMuted = false;
  updateMicButton();
  updateTurnActionButton();

  if (shouldUseOpenAIRealtimeVoice()) {
    await startOpenAIRealtimeVoice(focus);
    return;
  }

  // In browser voice mode, Web Speech manages its own mic capture — release raw stream
  // to avoid holding a duplicate open mic track.
  releaseVoiceStream();
  await startGenericVoiceSession();
}

function shouldUseOpenAIRealtimeVoice() {
  if (typeof loadProviderSettings !== 'function') return false;
  const settings = loadProviderSettings();
  const baseUrl = (settings?.base_url || '').trim().replace(/\/+$/, '').toLowerCase();
  const apiKey = (settings?.api_key || '').trim();
  return baseUrl === 'https://api.openai.com/v1' && !!apiKey;
}

async function startOpenAIRealtimeVoice(focus) {
  voiceModeKind = 'realtime';
  setVoiceStatus('processing', 'Connecting...');

  voicePc = new RTCPeerConnection();

  voiceAudioEl = document.createElement('audio');
  voiceAudioEl.autoplay = true;
  voicePc.ontrack = (e) => {
    voiceAudioEl.srcObject = e.streams[0];
  };

  voicePc.addTrack(voiceStream.getTracks()[0]);

  voiceDc = voicePc.createDataChannel('oai-events');
  voiceDc.addEventListener('open', onDataChannelOpen);
  voiceDc.addEventListener('message', onDataChannelMessage);

  voicePc.oniceconnectionstatechange = () => {
    if (voicePc.iceConnectionState === 'disconnected' || voicePc.iceConnectionState === 'failed') {
      setVoiceStatus('muted', 'Disconnected');
    }
  };

  const offer = await voicePc.createOffer();
  await voicePc.setLocalDescription(offer);

  try {
    const sdpResp = await fetch(`/api/realtime/session?focus=${encodeURIComponent(focus)}`, {
      method: 'POST',
      body: offer.sdp,
      headers: { 'Content-Type': 'application/sdp' },
    });

    if (!sdpResp.ok) {
      const err = await readVoiceErrorResponse(sdpResp);
      setVoiceStatus('muted', 'Connection failed');
      appendMessage('assistant', err);
      cleanupVoice();
      return;
    }

    const answerSdp = await sdpResp.text();
    await voicePc.setRemoteDescription({ type: 'answer', sdp: answerSdp });
  } catch (e) {
    setVoiceStatus('muted', 'Connection error');
    appendMessage('assistant', `Connection error: ${e.message}`);
    cleanupVoice();
  }
}

async function startGenericVoiceSession() {
  voiceModeKind = 'generic';
  appendVoiceTranscriptBanner('Voice interview mode (echo-guarded · mic auto-pauses while interviewer speaks)');

  const RecognitionCtor = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (RecognitionCtor) {
    voiceRecognition = new RecognitionCtor();
    voiceRecognition.lang = getSpeechRecognitionLang();
    voiceRecognition.interimResults = true;
    voiceRecognition.continuous = true;

    voiceRecognition.onstart = () => {
      isRecognitionActive = true;
      if (micMuted || isStreaming || isSpeechPlaybackActive() || Date.now() < voiceCooldownUntil) {
        abortVoiceRecognition();
        return;
      }
      setVoiceStatus('listening', 'Listening — speak naturally...');
    };

    voiceRecognition.onresult = (event) => {
      // Strictly ignore anything picked up while muted, streaming, speaking, or in cooldown
      if (micMuted || isStreaming || isSpeechPlaybackActive() || Date.now() < voiceCooldownUntil) {
        clearPendingTranscript();
        abortVoiceRecognition();
        return;
      }

      let finalPiece = '';
      let interimPiece = '';
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const result = event.results[i];
        const text = (result[0]?.transcript || '').trim();
        if (!text) continue;
        if (result.isFinal) {
          finalPiece += (finalPiece ? ' ' : '') + text;
        } else {
          interimPiece += (interimPiece ? ' ' : '') + text;
        }
      }

      if (finalPiece) {
        if (isLikelySelfEcho(finalPiece)) {
          return;
        }
        pendingFinalTranscript = [pendingFinalTranscript, finalPiece].filter(Boolean).join(' ').trim();
      }
      pendingInterimTranscript = interimPiece;

      const preview = [pendingFinalTranscript, pendingInterimTranscript].filter(Boolean).join(' ').trim();
      if (!preview) return;

      if (!pendingFinalTranscript && isLikelySelfEcho(preview)) {
        return;
      }

      setLiveTranscript(`Hearing: "${preview}"`);
      updateTurnActionButton();

      cancelPendingSilenceTurn();
      if (!isPttEnabled()) {
        voiceSilenceTimer = setTimeout(() => {
          flushPendingVoiceTurn();
        }, VOICE_SILENCE_MS);
      }
    };

    voiceRecognition.onerror = (event) => {
      isRecognitionActive = false;
      if (event.error === 'not-allowed' || event.error === 'service-not-allowed') {
        setVoiceStatus('muted', 'Mic blocked');
        appendMessage('assistant', 'Browser speech recognition is blocked. Allow microphone and speech access, then try voice mode again.');
        return;
      }
      if (event.error === 'no-speech' || event.error === 'aborted') {
        return;
      }
      setVoiceStatus('processing', 'Listening paused...');
    };

    voiceRecognition.onend = () => {
      isRecognitionActive = false;
      if (
        voiceModeKind === 'generic'
        && !micMuted
        && !isStreaming
        && !isSpeechPlaybackActive()
      ) {
        const delay = Math.max(350, voiceCooldownUntil - Date.now());
        queueVoiceRecognitionRestart(delay);
      }
    };
  } else {
    appendMessage('assistant', 'This browser does not support speech recognition. Voice output can still speak replies, but microphone input needs Chrome or Edge.');
  }

  // Present the opening question first; mic opens ONLY after interviewer finishes speaking
  setVoiceStatus('processing', 'Interviewer joining...');
  await streamInterviewStartForGenericVoice();
}

function flushPendingVoiceTurn() {
  cancelPendingSilenceTurn();
  const transcript = [pendingFinalTranscript, pendingInterimTranscript].filter(Boolean).join(' ').trim();
  clearPendingTranscript();
  if (!transcript || micMuted || isStreaming || isSpeechPlaybackActive()) return;
  if (isLikelySelfEcho(transcript)) return;

  abortVoiceRecognition();
  sendGenericVoiceMessage(transcript);
}

function appendVoiceTranscriptBanner(label) {
  const container = document.getElementById('chat-messages');
  if (!container || container.querySelector('.transcript-banner')) return;
  const banner = document.createElement('div');
  banner.className = 'transcript-banner';
  banner.textContent = label;
  container.appendChild(banner);
}

function queueVoiceRecognitionRestart(delay = 350) {
  if (voiceModeKind !== 'generic' || micMuted || !voiceRecognition) return;
  if (isPttEnabled() && !pttSpaceHeld) return;
  if (isStreaming || isSpeechPlaybackActive()) return;
  clearTimeout(voiceRecognitionRestartTimer);
  const effectiveDelay = Math.max(delay, voiceCooldownUntil - Date.now(), 0);
  voiceRecognitionRestartTimer = setTimeout(() => {
    voiceRecognitionRestartTimer = null;
    if (
      voiceModeKind !== 'generic'
      || micMuted
      || !voiceRecognition
      || isStreaming
      || isSpeechPlaybackActive()
      || isRecognitionActive
    ) {
      return;
    }
    try {
      voiceRecognition.start();
    } catch (e) {}
  }, effectiveDelay);
}

async function streamInterviewStartForGenericVoice() {
  abortVoiceRecognition();
  stopAssistantSpeech();
  isStreaming = true;
  let willSpeak = false;
  const msgEl = appendStreamingMessage();
  try {
    const res = await fetch(`/api/sessions/${currentSessionId}/start`, { method: 'POST' });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      updateStreamingMessage(msgEl, `Error: ${errData.error || `Server error ${res.status}`}`);
      return;
    }

    let hadError = false;
    const fullContent = await readSSEStream(res, {
      onContent: (full) => {
        if (!hadError) updateStreamingMessage(msgEl, full);
      },
      onError: (err) => {
        hadError = true;
        updateStreamingMessage(msgEl, `Error: ${err}`);
      },
    });
    if (!hadError) {
      if (fullContent) {
        finalizeStreamingMessage(msgEl, fullContent);
        willSpeak = true;
        speakVoiceText(fullContent);
      } else {
        updateStreamingMessage(msgEl, 'Error: AI provider returned an empty response. Check AI Provider Settings.');
      }
    }
  } catch (e) {
    updateStreamingMessage(msgEl, `Connection error: ${e.message}`);
  } finally {
    isStreaming = false;
    // Do NOT restart mic while interviewer is speaking — speakVoiceText's onend handles it
    if (!willSpeak && !micMuted && !isSpeechPlaybackActive()) {
      queueVoiceRecognitionRestart(400);
    }
  }
}

async function sendGenericVoiceMessage(text, extra = {}, options = {}) {
  if (isStreaming || !currentSessionId) return;

  // Hard stop mic BEFORE calling backend so nothing leaks during response/playback
  abortVoiceRecognition();
  stopAssistantSpeech();
  clearPendingTranscript();

  const displayText = options.displayText || text;
  appendMessage('user', displayText);

  isStreaming = true;
  let willSpeak = false;
  const msgEl = appendStreamingMessage();
  setVoiceStatus('processing', 'Interviewer thinking...');

  try {
    const payload = { message: text, language: currentLanguage, voice_lang: getSelectedVoiceLang(), ...extra };
    const res = await fetch(`/api/sessions/${currentSessionId}/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });

    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      updateStreamingMessage(msgEl, `Error: ${errData.error || `Server error ${res.status}`}`);
      return;
    }

    let hadError = false;
    const fullContent = await readSSEStream(res, {
      onContent: (full) => {
        if (!hadError) updateStreamingMessage(msgEl, full);
      },
      onTestResults: (results) => renderTestResults(results, msgEl),
      onError: (err) => {
        hadError = true;
        updateStreamingMessage(msgEl, `Error: ${err}`);
      },
    });

    if (!hadError) {
      if (fullContent.trim()) {
        finalizeStreamingMessage(msgEl, fullContent);
        // Note: backend /chat already persists both user & assistant turns — no duplicate transcript POST
        willSpeak = true;
        speakVoiceText(fullContent);
      } else {
        updateStreamingMessage(msgEl, 'Error: AI provider returned an empty response. Check AI Provider Settings.');
      }
    }
  } catch (e) {
    updateStreamingMessage(msgEl, `Connection error: ${e.message}`);
  } finally {
    isStreaming = false;
    if (!willSpeak && !micMuted && !isSpeechPlaybackActive()) {
      queueVoiceRecognitionRestart(400);
    }
  }
}

function speakVoiceText(text, options = {}) {
  const synth = window.speechSynthesis;
  const speakable = stripSpeechMarkup(text);
  if (!synth || !speakable) {
    isAssistantSpeaking = false;
    updateTurnActionButton();
    if (!micMuted && !options.isPreview) queueVoiceRecognitionRestart(400);
    return;
  }

  // Always kill recognition FIRST so the mic never hears a single syllable of playback
  abortVoiceRecognition();
  clearPendingTranscript();

  const myGen = ++speechGenerationId;
  isAssistantSpeaking = true;
  lastSpokenText = speakable;
  updateTurnActionButton();
  setVoiceStatus('speaking', 'Interviewer speaking (mic paused)...');

  try { synth.cancel(); } catch (e) {}

  const finishSpeaking = () => {
    if (myGen !== speechGenerationId) return;
    isAssistantSpeaking = false;
    lastSpokenEndedAt = Date.now();
    voiceCooldownUntil = Date.now() + VOICE_ECHO_COOLDOWN_MS;
    updateTurnActionButton();
    if (!micMuted && voiceModeKind === 'generic') {
      if (isPttEnabled()) {
        setVoiceStatus('listening', 'Push-to-Talk ON — hold Space to speak');
      } else {
        setVoiceStatus('processing', 'Listening soon...');
        queueVoiceRecognitionRestart(VOICE_ECHO_COOLDOWN_MS);
      }
    } else if (micMuted) {
      setVoiceStatus('muted', 'Muted');
    }
  };

  if (getSelectedTtsEngine() === 'openai') {
    const selectedOpenAIVoice = getSelectedVoiceName() || 'ash';
    fetch('/api/voice/tts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: speakable, voice: selectedOpenAIVoice }),
    }).then(async (res) => {
      if (myGen !== speechGenerationId) return;
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        setVoiceConfigNotice(`OpenAI TTS unavailable: ${errData.error || 'fallback to Browser TTS'}`);
        throw new Error('OpenAI TTS unavailable');
      }
      setVoiceConfigNotice('');
      const blob = await res.blob();
      if (myGen !== speechGenerationId) return;
      const url = URL.createObjectURL(blob);
      activeTtsAudio = new Audio(url);
      activeTtsAudio.onended = () => { URL.revokeObjectURL(url); activeTtsAudio = null; finishSpeaking(); };
      activeTtsAudio.onerror = () => { URL.revokeObjectURL(url); activeTtsAudio = null; finishSpeaking(); };
      await activeTtsAudio.play();
    }).catch(() => {
      if (myGen !== speechGenerationId) return;
      // Seamless fallback to browser speechSynthesis
      speakBrowserChunks(myGen, speakable, synth, finishSpeaking);
    });
    return;
  }

  speakBrowserChunks(myGen, speakable, synth, finishSpeaking);
}

function speakBrowserChunks(myGen, speakable, synth, finishSpeaking) {
  const chunks = splitIntoSpeechChunks(speakable);
  const selectedVoice = pickBestEnglishVoice();
  let chunkIndex = 0;

  const speakNextChunk = () => {
    if (myGen !== speechGenerationId) return;
    if (chunkIndex >= chunks.length) {
      finishSpeaking();
      return;
    }

    const utterance = new SpeechSynthesisUtterance(chunks[chunkIndex]);
    chunkIndex += 1;
    if (selectedVoice) utterance.voice = selectedVoice;
    utterance.rate = 1.02;
    utterance.pitch = 1.0;

    utterance.onstart = () => {
      if (myGen !== speechGenerationId) return;
      isAssistantSpeaking = true;
      setVoiceStatus('speaking', 'Interviewer speaking (mic paused)...');
      updateTurnActionButton();
    };
    utterance.onend = () => {
      if (myGen !== speechGenerationId) return;
      speakNextChunk();
    };
    utterance.onerror = () => {
      if (myGen !== speechGenerationId) return;
      finishSpeaking();
    };
    synth.speak(utterance);
  };

  speakNextChunk();
}

function stripSpeechMarkup(text) {
  return String(text || '')
    .replace(/```[\s\S]*?```/g, ' I have shared the code in the transcript. ')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/\[CODE\]/g, '')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/\*([^*]+)\*/g, '$1')
    .replace(/^[#>*\-\d.]+\s+/gm, '')
    .replace(/[#>*_\[\]]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

async function readVoiceErrorResponse(response) {
  try {
    const payload = await response.json();
    if (payload?.error && payload?.details?.error?.message) {
      return `Voice mode failed: ${payload.details.error.message}`;
    }
    if (payload?.error) {
      return `Voice mode failed: ${payload.error}`;
    }
  } catch (e) {}

  try {
    const raw = await response.text();
    return `Voice mode failed: ${raw}`;
  } catch (e) {
    return `Voice mode failed with server error ${response.status}.`;
  }
}

function onDataChannelOpen() {
  setVoiceStatus('listening', 'Connected');

  const banner = document.createElement('div');
  banner.className = 'transcript-banner';
  banner.textContent = 'Live transcript — voice mode (echo-guarded)';
  document.getElementById('chat-messages').appendChild(banner);

  const kickoff = "Hi, I'm ready for the interview. Let's get started.";
  appendMessage('user', kickoff);

  // Mute outgoing mic while interviewer delivers opening greeting
  isAssistantSpeaking = true;
  setRealtimeMicEnabled(false);
  updateTurnActionButton();

  const event = {
    type: 'conversation.item.create',
    item: {
      type: 'message',
      role: 'user',
      content: [{
        type: 'input_text',
        text: kickoff
      }]
    }
  };
  voiceDc.send(JSON.stringify(event));
  voiceDc.send(JSON.stringify({ type: 'response.create' }));
}

function onDataChannelMessage(e) {
  let event;
  try {
    event = JSON.parse(e.data);
  } catch {
    return;
  }

  if (!['response.output_audio.delta', 'response.audio.delta', 'input_audio_buffer.append'].includes(event.type)) {
    console.log('[realtime]', event.type, event);
  }

  switch (event.type) {
    case 'response.output_audio_transcript.delta':
    case 'response.audio_transcript.delta':
      clearTimeout(voiceCooldownTimer);
      isAssistantSpeaking = true;
      setRealtimeMicEnabled(false);
      handleAssistantTranscriptDelta(event.delta);
      setVoiceStatus('speaking', 'Interviewer speaking (mic paused)...');
      updateTurnActionButton();
      break;

    case 'response.output_audio_transcript.done':
    case 'response.audio_transcript.done':
      finalizeAssistantTranscript(event.transcript);
      break;

    case 'response.output_text.delta':
    case 'response.text.delta':
      clearTimeout(voiceCooldownTimer);
      isAssistantSpeaking = true;
      setRealtimeMicEnabled(false);
      handleAssistantTranscriptDelta(event.delta);
      setVoiceStatus('speaking', 'Interviewer speaking (mic paused)...');
      updateTurnActionButton();
      break;

    case 'response.output_text.done':
    case 'response.text.done':
      finalizeAssistantTranscript(event.text);
      break;

    case 'response.done':
      if (currentAssistantTranscriptEl && event.response?.output) {
        for (const item of event.response.output) {
          if (item.content) {
            for (const part of item.content) {
              if (part.transcript) {
                finalizeAssistantTranscript(part.transcript);
              } else if (part.text) {
                finalizeAssistantTranscript(part.text);
              }
            }
          }
        }
      }
      if (currentAssistantTranscriptEl) {
        finalizeAssistantTranscript(currentAssistantTranscript);
      }
      clearTimeout(voiceCooldownTimer);
      lastSpokenEndedAt = Date.now();
      voiceCooldownTimer = setTimeout(() => {
        isAssistantSpeaking = false;
        setRealtimeMicEnabled(!micMuted);
        updateTurnActionButton();
        if (!micMuted) {
          setVoiceStatus('listening', 'Listening — speak naturally...');
        }
      }, VOICE_REALTIME_COOLDOWN_MS);
      break;

    case 'conversation.item.input_audio_transcription.completed':
      if (event.transcript && event.transcript.trim()) {
        const t = event.transcript.trim();
        if (!isLikelySelfEcho(t)) {
          appendMessage('user', t);
          voiceTranscriptMessages.push({ role: 'user', content: t });
          saveTranscriptToServer();
        }
      }
      break;

    case 'conversation.item.input_audio_transcription.delta':
      break;

    case 'input_audio_buffer.speech_started':
      if (!isAssistantSpeaking && !micMuted) {
        setVoiceStatus('listening', 'Listening...');
      }
      break;

    case 'input_audio_buffer.speech_stopped':
      if (!isAssistantSpeaking) {
        setVoiceStatus('processing', 'Thinking...');
      }
      break;

    case 'error':
      console.error('Realtime error:', event.error);
      isAssistantSpeaking = false;
      setRealtimeMicEnabled(!micMuted);
      updateTurnActionButton();
      appendMessage('assistant', `Error: ${event.error?.message || JSON.stringify(event.error)}`);
      break;
  }
}

function handleAssistantTranscriptDelta(delta) {
  if (!currentAssistantTranscriptEl) {
    currentAssistantTranscriptEl = appendStreamingMessage();
    currentAssistantTranscript = '';
  }
  currentAssistantTranscript += delta;
  updateStreamingMessage(currentAssistantTranscriptEl, currentAssistantTranscript);
}

function finalizeAssistantTranscript(fullTranscript) {
  const text = fullTranscript || currentAssistantTranscript;
  if (currentAssistantTranscriptEl) {
    finalizeStreamingMessage(currentAssistantTranscriptEl, text);
  }
  if (text.trim()) {
    lastSpokenText = text.trim();
    voiceTranscriptMessages.push({ role: 'assistant', content: text.trim() });
    saveTranscriptToServer();
  }
  currentAssistantTranscriptEl = null;
  currentAssistantTranscript = '';
}

async function saveTranscriptToServer() {
  if (voiceModeKind !== 'realtime' || !currentSessionId || voiceTranscriptMessages.length === 0) return;
  const toSave = [...voiceTranscriptMessages];
  voiceTranscriptMessages = [];
  try {
    await fetch(`/api/sessions/${currentSessionId}/transcript`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ messages: toSave }),
    });
  } catch (e) {
    voiceTranscriptMessages = toSave.concat(voiceTranscriptMessages);
  }
}

function submitCodeVoice() {
  const code = editor.getValue().trim();
  if (!code || code === '# Write your solution here') {
    alert('Write some code in the editor first.');
    return;
  }

  const displayText = `Here's my solution:\n\n\`\`\`${currentLanguage}\n${code}\n\`\`\``;

  if (voiceModeKind === 'realtime') {
    appendMessage('user', displayText);
    if (!voiceDc || voiceDc.readyState !== 'open') {
      alert('Voice session not connected.');
      return;
    }

    isAssistantSpeaking = true;
    setRealtimeMicEnabled(false);
    updateTurnActionButton();

    const event = {
      type: 'conversation.item.create',
      item: {
        type: 'message',
        role: 'user',
        content: [{
          type: 'input_text',
          text: `Here's my code solution:\n\n${code}\n\nPlease review it concisely conceptually without reading code aloud.`
        }]
      }
    };
    voiceDc.send(JSON.stringify(event));
    voiceDc.send(JSON.stringify({ type: 'response.create' }));

    voiceTranscriptMessages.push({
      role: 'user',
      content: `[CODE]\n${code}`
    });
    saveTranscriptToServer();
    return;
  }

  sendGenericVoiceMessage(
    "Here's my code solution. Please review it briefly like a live voice interviewer.",
    {
      code,
      language: currentLanguage,
    },
    {
      displayText,
    }
  );
}

function toggleMic() {
  if (!voiceStream && voiceModeKind !== 'generic') return;

  // Clicking mic while interviewer is speaking interrupts and opens the mic cleanly
  if (isAssistantSpeaking) {
    micMuted = false;
    updateMicButton();
    interruptAssistant();
    return;
  }

  micMuted = !micMuted;
  if (voiceModeKind === 'realtime') {
    setRealtimeMicEnabled(!micMuted);
  } else if (voiceModeKind === 'generic') {
    if (micMuted) {
      abortVoiceRecognition();
      clearPendingTranscript();
      stopAssistantSpeech();
    } else {
      queueVoiceRecognitionRestart(150);
    }
  }
  updateMicButton();
  setVoiceStatus(
    micMuted ? 'muted' : 'listening',
    micMuted ? 'Muted' : 'Listening — speak naturally...'
  );
}

function updateMicButton() {
  const btn = document.getElementById('mic-btn');
  const label = document.getElementById('mic-label');
  if (!btn) return;
  if (micMuted) {
    btn.classList.add('muted');
    btn.classList.remove('active');
    if (label) label.textContent = 'Tap to unmute';
  } else {
    btn.classList.remove('muted');
    btn.classList.add('active');
    if (label) label.textContent = isAssistantSpeaking ? 'Tap to interrupt' : 'Tap to mute';
  }
}

function setVoiceStatus(stateOrText, text) {
  const el = document.getElementById('voice-status');
  if (!el) return;
  if (text) {
    el.textContent = text;
    el.className = 'voice-status ' + stateOrText;
  } else {
    el.textContent = stateOrText;
    el.className = 'voice-status';
  }
  updateMicButton();
}

function endVoiceSession() {
  saveTranscriptToServer();
  cleanupVoice();
  document.getElementById('text-input-area').style.display = '';
  document.getElementById('voice-controls').style.display = 'none';
  appendMessage('assistant', 'Voice session ended. You can continue the conversation by typing.');
}

function cleanupVoice() {
  clearTimeout(voiceRecognitionRestartTimer);
  clearTimeout(voiceCooldownTimer);
  voiceRecognitionRestartTimer = null;
  voiceCooldownTimer = null;
  cancelPendingSilenceTurn();
  stopAssistantSpeech();
  voiceModeKind = null;
  isRecognitionActive = false;
  voiceCooldownUntil = 0;
  clearPendingTranscript();

  if (voiceRecognition) {
    voiceRecognition.onstart = null;
    voiceRecognition.onresult = null;
    voiceRecognition.onerror = null;
    voiceRecognition.onend = null;
    try { voiceRecognition.abort(); } catch {}
    voiceRecognition = null;
  }
  if (voiceDc) {
    try { voiceDc.close(); } catch {}
    voiceDc = null;
  }
  if (voicePc) {
    try { voicePc.close(); } catch {}
    voicePc = null;
  }
  releaseVoiceStream();
  if (voiceAudioEl) {
    voiceAudioEl.srcObject = null;
    voiceAudioEl = null;
  }
  currentAssistantTranscriptEl = null;
  currentAssistantTranscript = '';
  updateTurnActionButton();
}
