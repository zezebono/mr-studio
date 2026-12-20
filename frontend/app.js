// AI Studio Karaoke · Dual-Track Synchronized Web Audio Player

function detectClientDevice() {
  const ua = navigator.userAgent || "";
  const isIPhone = /iPhone/i.test(ua);
  const isIPad = /iPad/i.test(ua) || (/Macintosh/i.test(ua) && navigator.maxTouchPoints > 1);
  const isAndroid = /Android/i.test(ua);
  const isMac = /Macintosh|Mac OS X/i.test(ua) && !isIPad;
  const isWin = /Windows/i.test(ua);
  const isLocalhost = ["localhost", "127.0.0.1"].includes(window.location.hostname);
  const isMobile = isIPhone || isIPad || isAndroid;

  let prefix = "device";
  let label = "기타 기기";
  if (isIPhone) {
    prefix = "iphone";
    label = "iPhone";
  } else if (isIPad) {
    prefix = "ipad";
    label = "iPad";
  } else if (isAndroid) {
    prefix = "android";
    label = "Android";
  } else if (isMac && isLocalhost) {
    prefix = "mac-mini-desk";
    label = "Mac (로컬)";
  } else if (isMac) {
    prefix = "mac";
    label = "Mac";
  } else if (isWin) {
    prefix = "windows";
    label = "Windows";
  }

  let key = localStorage.getItem("karaoke_device_profile_id");
  if (!key) {
    // Mac mini local browser reuses "mac-mini-desk" cleanly; other clients get a unique persistent ID
    key = prefix === "mac-mini-desk"
      ? "mac-mini-desk"
      : `${prefix}-${Math.random().toString(36).slice(2, 6)}`;
    try {
      localStorage.setItem("karaoke_device_profile_id", key);
    } catch (_) {}
  }
  return { key, label, isMobile };
}

const CLIENT_DEVICE = detectClientDevice();

const MIC_FX_STORAGE_KEY = CLIENT_DEVICE.isMobile ? "karaoke_mic_fx_mobile_v1" : "karaoke_mic_fx_v5";
const DEFAULT_MIC_FX = CLIENT_DEVICE.isMobile
  ? { micGain: 185, gate: 18, reverb: 26, echo: 8, presence: 0 }
  : { micGain: 120, gate: 25, reverb: 28, echo: 10, presence: 4 };

const state = {
  system: null,
  authMode: "none",
  user: null,
  libraryScope: "all",
  songs: [],
  activeSongId: null,
  currentPitch: 0,
  pitchEngine: "signalsmith",
  isPlaying: false,
  isLoadingAudio: false,
  isLoadingVocals: false,
  isSeeking: false,
  duration: 0,
  pauseOffset: 0,
  startCtxTime: 0,
  loopA: null,
  loopB: null,
  vocalVolume: 0.0,
  mrVolume: 1.0,
  mrLeveler: localStorage.getItem("karaoke_mr_leveler") !== "off",
  micActive: false,
  micAfs: localStorage.getItem("karaoke_mic_afs") !== "off",
  micWetOnly: localStorage.getItem("karaoke_mic_wet_only") === "on",
  micNs: localStorage.getItem("karaoke_mic_ns_v2") === "on",
  micAec: (() => {
    const saved = localStorage.getItem("karaoke_mic_aec_v2");
    if (saved === "on") return true;
    if (saved === "off") return false;
    // iPhone/mobile defaults Apple hardware AEC ON so built-in speaker can sing loud without howling!
    return CLIENT_DEVICE.isMobile;
  })(),
  micDeviceId: localStorage.getItem("karaoke_mic_device_id") || "default",
  micDeviceLabel: localStorage.getItem("karaoke_mic_device_label") || "",
  micGateOpen: false,
  micHwClip: false,
  micFx: (() => {
    try {
      const saved = JSON.parse(localStorage.getItem(MIC_FX_STORAGE_KEY) || "null");
      if (saved) return { ...DEFAULT_MIC_FX, ...saved };
    } catch (_) {}
    return { ...DEFAULT_MIC_FX };
  })(),
  lyrics: null,
  lyricsOffset: 0.0,
  readingMode: localStorage.getItem("karaoke_reading_mode") || "romaji",
  lyricsViewMode: localStorage.getItem("karaoke_lyrics_view") || "scroll",
  lyricsSize: localStorage.getItem("karaoke_lyrics_size") || "lg",
  activeLyricIdx: -1,
  lyricsLineEls: [],
  lyricsLineMeta: [],
  pollTimer: null,
  settingsTimer: null,
  offsetTimer: null,
  loadToken: 0,
};

// Web Audio Engine (sample-accurate MR + Vocals sync, full iOS Safari GainNode support)
const audio = {
  ctx: null,
  mrComp: null,
  mrMakeup: null,
  mrGain: null,
  vocalGain: null,
  analyser: null,
  mrSource: null,
  vocalSource: null,
  mrBuffer: null,
  vocalBuffer: null,
  // Live Microphone DSP Chain (0ms lookahead!)
  micStream: null,
  micSource: null,
  micHpf: null,
  micHpf2: null,
  micMudCut: null,
  micLpf: null,
  micTweeterGuard: null,
  micAfsFixedFilters: [],
  micAfsLiveFilters: [],
  micAfsAnalyser: null,
  micPresence: null,
  micAir: null,
  micGateNode: null,
  micFallbackPreamp: null,
  micFallbackShaper: null,
  micDryGain: null,
  micFxHpf: null,
  micReverbSend: null,
  micConvolver: null,
  micEchoSend: null,
  micEchoDelay: null,
  micEchoLp: null,
  micEchoFeedback: null,
  micMasterGain: null,
  micMeterAnalyser: null,
  micDiagNode: null,
  micDiagMute: null,
  micWorkletLoaded: false,
  // LRU cache of decoded AudioBuffer pairs keyed by `${songId}:${pitch}`
  cache: new Map(),
};

const QUICK_PITCHES = [-6, -5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6];

// DOM elements
const $ = (id) => document.getElementById(id);
const els = {
  deviceBadge: $("deviceBadge"),
  userBadge: $("userBadge"),
  logoutBtn: $("logoutBtn"),
  networkBtn: $("networkBtn"),
  networkModal: $("networkModal"),
  networkBackdrop: $("networkBackdrop"),
  networkCloseBtn: $("networkCloseBtn"),
  networkUrlList: $("networkUrlList"),
  pinLockOverlay: $("pinLockOverlay"),
  pinLockForm: $("pinLockForm"),
  pinInput: $("pinInput"),
  pinErrorText: $("pinErrorText"),
  pinSubmitBtn: $("pinSubmitBtn"),
  authAccountCard: $("authAccountCard"),
  accountLoginForm: $("accountLoginForm"),
  loginUsername: $("loginUsername"),
  loginPassword: $("loginPassword"),
  loginErrorText: $("loginErrorText"),
  loginSubmitBtn: $("loginSubmitBtn"),
  accountRegisterForm: $("accountRegisterForm"),
  regInviteCode: $("regInviteCode"),
  regUsername: $("regUsername"),
  regDisplayName: $("regDisplayName"),
  regPassword: $("regPassword"),
  regErrorText: $("regErrorText"),
  registerSubmitBtn: $("registerSubmitBtn"),
  modelSelect: $("modelSelect"),
  urlForm: $("urlForm"),
  urlInput: $("urlInput"),
  urlSubmitBtn: $("urlSubmitBtn"),
  dropZone: $("dropZone"),
  fileInput: $("fileInput"),
  songCount: $("songCount"),
  libraryScopeTabs: $("libraryScopeTabs"),
  songList: $("songList"),
  playerEmpty: $("playerEmpty"),
  playerActive: $("playerActive"),
  playerCover: $("playerCover"),
  playerCoverFallback: $("playerCoverFallback"),
  playerModelBadge: $("playerModelBadge"),
  playerPitchStatus: $("playerPitchStatus"),
  playerTitle: $("playerTitle"),
  playerArtist: $("playerArtist"),
  visualizerCanvas: $("visualizerCanvas"),
  audioLoadingOverlay: $("audioLoadingOverlay"),
  audioLoadingText: $("audioLoadingText"),
  lyricsBadge: $("lyricsBadge"),
  lyricsMatchMeta: $("lyricsMatchMeta"),
  lyricsOffsetControls: $("lyricsOffsetControls"),
  lyricsOffsetReset: $("lyricsOffsetReset"),
  lyricsSizeBtn: $("lyricsSizeBtn"),
  lyricsModeBtn: $("lyricsModeBtn"),
  lyricsReadingBtn: $("lyricsReadingBtn"),
  lyricsAlignBtn: $("lyricsAlignBtn"),
  lyricsReidentifyBtn: $("lyricsReidentifyBtn"),
  lyricsEditBtn: $("lyricsEditBtn"),
  lyricsAdvBtn: $("lyricsAdvBtn"),
  lyricsAdvDrawer: $("lyricsAdvDrawer"),
  pitchAdvBtn: $("pitchAdvBtn"),
  pitchAdvDrawer: $("pitchAdvDrawer"),
  mixerAdvBtn: $("mixerAdvBtn"),
  mixerAdvDrawer: $("mixerAdvDrawer"),
  micAdvBtn: $("micAdvBtn"),
  micAdvDrawer: $("micAdvDrawer"),
  karaokeCountdown: $("karaokeCountdown"),
  countdownLabel: $("countdownLabel"),
  countdownNextPreview: $("countdownNextPreview"),
  lyricsViewport: $("lyricsViewport"),
  lyricsModal: $("lyricsModal"),
  lyricsBackdrop: $("lyricsBackdrop"),
  lyricsCloseBtn: $("lyricsCloseBtn"),
  lyricsSearchForm: $("lyricsSearchForm"),
  lyricsSearchInput: $("lyricsSearchInput"),
  lyricsSearchBtn: $("lyricsSearchBtn"),
  lyricsSearchResults: $("lyricsSearchResults"),
  lyricsWebSearchLink: $("lyricsWebSearchLink"),
  lyricsManualInput: $("lyricsManualInput"),
  lyricsManualSaveBtn: $("lyricsManualSaveBtn"),
  currentTime: $("currentTime"),
  totalTime: $("totalTime"),
  seekSlider: $("seekSlider"),
  loopRegion: $("loopRegion"),
  loopBtn: $("loopBtn"),
  back10Btn: $("back10Btn"),
  fwd10Btn: $("fwd10Btn"),
  playPauseBtn: $("playPauseBtn"),
  playIcon: $("playIcon"),
  pauseIcon: $("pauseIcon"),
  restartBtn: $("restartBtn"),
  pitchBigReadout: $("pitchBigReadout"),
  pitchEngineSub: $("pitchEngineSub"),
  pitchEngineSelect: $("pitchEngineSelect"),
  drumPreserveBadge: $("drumPreserveBadge"),
  extractDrumsBtn: $("extractDrumsBtn"),
  pitchDownBtn: $("pitchDownBtn"),
  pitchResetBtn: $("pitchResetBtn"),
  pitchUpBtn: $("pitchUpBtn"),
  pitchPills: $("pitchPills"),
  vocalSlider: $("vocalSlider"),
  vocalValue: $("vocalValue"),
  mrSlider: $("mrSlider"),
  mrLevelerBtn: $("mrLevelerBtn"),
  mrValue: $("mrValue"),
  micStatusPill: $("micStatusPill"),
  micLatencyPill: $("micLatencyPill"),
  micDeviceSelect: $("micDeviceSelect"),
  micAfsBtn: $("micAfsBtn"),
  micAfsCalBtn: $("micAfsCalBtn"),
  micDiagBtn: $("micDiagBtn"),
  micWetOnlyBtn: $("micWetOnlyBtn"),
  micNsBtn: $("micNsBtn"),
  micAecBtn: $("micAecBtn"),
  micToggleBtn: $("micToggleBtn"),
  micMeterFill: $("micMeterFill"),
  micGateLed: $("micGateLed"),
  micAfsResetBtn: $("micAfsResetBtn"),
  knobValMicGain: $("knobValMicGain"),
  knobValGate: $("knobValGate"),
  knobValReverb: $("knobValReverb"),
  knobValEcho: $("knobValEcho"),
  knobValPresence: $("knobValPresence"),
  toastContainer: $("toastContainer"),
};

// ---------------- Utility ----------------

function showToast(message, isError = false) {
  const el = document.createElement("div");
  el.className = `toast${isError ? " error" : ""}`;
  el.textContent = message;
  els.toastContainer.appendChild(el);
  setTimeout(() => el.remove(), 3400);
}

function formatTime(sec) {
  if (!Number.isFinite(sec) || sec < 0) return "0:00";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

function getDisplayTrackInfo(song, lyr = null) {
  const title =
    lyr?.recognized_title ||
    song?.recognized_title ||
    lyr?.matched_title ||
    song?.title ||
    "제목 없음";
  const artist =
    lyr?.recognized_artist ||
    song?.recognized_artist ||
    lyr?.matched_artist ||
    song?.artist ||
    "아티스트";
  return { title, artist };
}

function updatePlayerTrackHeader(song, lyr = null) {
  if (!song) return;
  const info = getDisplayTrackInfo(song, lyr);
  els.playerTitle.textContent = info.title;
  els.playerArtist.textContent = info.artist;
  els.playerTitle.title = song.title && song.title !== info.title ? `원본: ${song.title}` : info.title;
}

function formatPitch(semi) {
  if (semi === 0) return "원키 (0)";
  return `${semi > 0 ? "+" : ""}${semi}키`;
}

function activeSong() {
  return state.songs.find((s) => s.id === state.activeSongId) || null;
}

// ---------------- Web Audio Core ----------------

function ensureAudioContext() {
  if (!audio.ctx) {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    try {
      // Request absolute minimum hardware buffer latency (0s -> CoreAudio 128 samples ~2.9ms!)
      audio.ctx = new AudioCtx({ latencyHint: 0 });
    } catch (_) {
      try {
        audio.ctx = new AudioCtx({ latencyHint: "interactive" });
      } catch (_2) {
        audio.ctx = new AudioCtx();
      }
    }

    audio.mrComp = audio.ctx.createDynamicsCompressor();
    audio.mrMakeup = audio.ctx.createGain();
    audio.mrGain = audio.ctx.createGain();
    audio.vocalGain = audio.ctx.createGain();
    audio.analyser = audio.ctx.createAnalyser();
    audio.analyser.fftSize = 128;
    audio.analyser.smoothingTimeConstant = 0.8;

    audio.mrGain.gain.value = state.mrVolume;
    audio.vocalGain.gain.value = state.vocalVolume;
    applyMrLevelerSettings(true);

    audio.mrComp.connect(audio.mrMakeup);
    audio.mrMakeup.connect(audio.mrGain);
    audio.mrGain.connect(audio.analyser);
    audio.vocalGain.connect(audio.analyser);
    audio.analyser.connect(audio.ctx.destination);
  }
  if (audio.ctx.state === "suspended") {
    audio.ctx.resume().catch(() => {});
  }
}

function getPlaybackTime() {
  if (!state.isPlaying || !audio.ctx) return state.pauseOffset;
  const elapsed = audio.ctx.currentTime - state.startCtxTime;
  return Math.max(0, Math.min(state.duration, elapsed));
}

function stopSources() {
  if (audio.mrSource) {
    audio.mrSource.onended = null;
    try {
      audio.mrSource.stop();
      audio.mrSource.disconnect();
    } catch (_) {}
    audio.mrSource = null;
  }
  if (audio.vocalSource) {
    audio.vocalSource.onended = null;
    try {
      audio.vocalSource.stop();
      audio.vocalSource.disconnect();
    } catch (_) {}
    audio.vocalSource = null;
  }
}

function startPlaybackAt(offset) {
  if (!audio.mrBuffer) return;
  ensureAudioContext();
  stopSources();

  const clamped = Math.max(0, Math.min(state.duration - 0.05, offset));
  const mrSrc = audio.ctx.createBufferSource();
  mrSrc.buffer = audio.mrBuffer;
  mrSrc.connect(audio.mrComp || audio.mrGain);

  const when = audio.ctx.currentTime + 0.025;
  mrSrc.start(when, clamped);
  audio.mrSource = mrSrc;

  if (audio.vocalBuffer && clamped < audio.vocalBuffer.duration - 0.05) {
    const vocSrc = audio.ctx.createBufferSource();
    vocSrc.buffer = audio.vocalBuffer;
    vocSrc.connect(audio.vocalGain);
    vocSrc.start(when, clamped);
    audio.vocalSource = vocSrc;
  }

  state.startCtxTime = when - clamped;
  state.pauseOffset = clamped;
  state.isPlaying = true;
  updatePlayButtonUI();

  mrSrc.onended = () => {
    if (state.isPlaying && getPlaybackTime() >= state.duration - 0.25) {
      state.isPlaying = false;
      state.pauseOffset = 0;
      stopSources();
      updatePlayButtonUI();
      els.seekSlider.value = "0";
      els.currentTime.textContent = "0:00";
    }
  };
}

function hotAttachVocalSource() {
  if (!state.isPlaying || !audio.ctx || !audio.vocalBuffer) return;
  if (audio.vocalSource) {
    audio.vocalSource.onended = null;
    try {
      audio.vocalSource.stop();
      audio.vocalSource.disconnect();
    } catch (_) {}
    audio.vocalSource = null;
  }

  const when = audio.ctx.currentTime + 0.025;
  const liveOffset = when - state.startCtxTime;
  if (liveOffset < 0 || liveOffset >= audio.vocalBuffer.duration - 0.05) return;

  const vocSrc = audio.ctx.createBufferSource();
  vocSrc.buffer = audio.vocalBuffer;
  vocSrc.connect(audio.vocalGain);

  // Smooth fade-in so MR never clicks or pauses when guide vocals join
  audio.vocalGain.gain.cancelScheduledValues(audio.ctx.currentTime);
  audio.vocalGain.gain.setValueAtTime(0.0, audio.ctx.currentTime);
  audio.vocalGain.gain.linearRampToValueAtTime(state.vocalVolume, when + 0.08);

  vocSrc.start(when, liveOffset);
  audio.vocalSource = vocSrc;
}

function pausePlayback() {
  if (!state.isPlaying) return;
  state.pauseOffset = getPlaybackTime();
  stopSources();
  state.isPlaying = false;
  updatePlayButtonUI();
}

function togglePlayPause() {
  if (state.isLoadingAudio) return;
  if (!audio.mrBuffer) return;
  ensureAudioContext();
  if (state.isPlaying) {
    pausePlayback();
  } else {
    const startPos = state.pauseOffset >= state.duration - 0.2 ? 0 : state.pauseOffset;
    startPlaybackAt(startPos);
  }
}

function seekTo(seconds) {
  if (!audio.mrBuffer) return;
  const clamped = Math.max(0, Math.min(state.duration, seconds));
  state.pauseOffset = clamped;
  els.currentTime.textContent = formatTime(clamped);
  els.seekSlider.value = String(clamped);
  syncActiveLyricLine(clamped, false);
  if (state.isPlaying) {
    startPlaybackAt(clamped);
  }
}

function applyMrLevelerSettings(immediate = false) {
  if (!audio.ctx || !audio.mrComp || !audio.mrMakeup) return;
  const now = audio.ctx.currentTime;
  const setP = (param, val) => {
    if (immediate) param.setValueAtTime(val, now);
    else param.setTargetAtTime(val, now, 0.03);
  };
  if (state.mrLeveler) {
    // Gentle polish compressor (pairs cleanly with backend Vocal De-Ducking)
    setP(audio.mrComp.threshold, -19);
    setP(audio.mrComp.knee, 14);
    setP(audio.mrComp.ratio, 2.5);
    setP(audio.mrComp.attack, 0.015);
    setP(audio.mrComp.release, 0.25);
    setP(audio.mrMakeup.gain, 1.15);
  } else {
    setP(audio.mrComp.threshold, 0);
    setP(audio.mrComp.knee, 0);
    setP(audio.mrComp.ratio, 1.0);
    setP(audio.mrMakeup.gain, 1.0);
  }
}

function updateMrLevelerUI() {
  els.mrLevelerBtn.textContent = state.mrLeveler ? "🎚️ 볼륨 안정화 ON" : "🎚️ 볼륨 안정화 OFF";
  els.mrLevelerBtn.classList.toggle("active", state.mrLeveler);
}

function applyGainValues() {
  if (audio.ctx && audio.mrGain && audio.vocalGain) {
    const now = audio.ctx.currentTime;
    // Gently carve a -2.2dB vocal pocket in MR when mic is LIVE so user voice sits cleanly on top
    const mrEffective = state.micActive ? state.mrVolume * 0.78 : state.mrVolume;
    audio.vocalGain.gain.setTargetAtTime(state.vocalVolume, now, 0.015);
    audio.mrGain.gain.setTargetAtTime(mrEffective, now, 0.03);
  }
}

// ---------------- Live Karaoke Microphone & Zero-Latency FX Chain ----------------

const MIC_PRESETS = {
  karaoke: { micGain: 120, gate: 25, reverb: 28, echo: 10, presence: 4 },
  speaker: { micGain: 115, gate: 28, reverb: 22, echo: 0, presence: 4 },
  hall: { micGain: 125, gate: 20, reverb: 55, echo: 8, presence: 4 },
  dry: { micGain: 115, gate: 25, reverb: 0, echo: 0, presence: 3 },
};

const AFS_FIXED_COUNT = 6;
const AFS_LIVE_COUNT = 4;
const makeSlot = () => ({
  active: false,
  freq: 1000,
  gainDb: 0,
  q: 22,
  hits: 0,
  lastHitMs: 0,
});
const afsState = {
  fixedSlots: Array.from({ length: AFS_FIXED_COUNT }, makeSlot),
  liveSlots: Array.from({ length: AFS_LIVE_COUNT }, makeSlot),
  candidates: new Map(),
  freqBuf: null,
  frameTick: 0,
  calibrating: false,
  calTimer: null,
  calInterval: null,
  calSavedWetOnly: false,
  saveTimer: null,
};

const GATE_WORKLET_CODE = `
class VocalGateLimiterProcessor extends AudioWorkletProcessor {
  static get parameterDescriptors() {
    return [
      { name: 'threshold', defaultValue: 0.0012, minValue: 0.0, maxValue: 0.10 },
      { name: 'preamp', defaultValue: 1.5, minValue: 0.15, maxValue: 8.0 },
    ];
  }
  constructor() {
    super();
    this.env = 0;
    this.gateGain = 1.0;
    this.compEnv = 0;
    this.limEnv = 0;
    this.limGain = 1.0;
    this.isOpen = true;
    this.holdSamples = 0;
    this.clipRun = 0;
    this.clipHold = 0;
    this.tick = 0;
  }
  process(inputs, outputs, parameters) {
    const input = inputs[0];
    const rawInput = inputs[1];
    const output = outputs[0];
    if (!input || !input.length || !output || !output.length) return true;
    const inCh = input[0];
    const rawCh = rawInput && rawInput.length ? rawInput[0] : null;
    const openThresh = parameters.threshold[0];
    const closeThresh = openThresh * 0.5;
    const preamp = parameters.preamp[0];
    const sr = sampleRate || 48000;
    const attackCoeff = Math.exp(-1 / (sr * 0.003));
    const releaseCoeff = Math.exp(-1 / (sr * 0.36));
    const envAttack = Math.exp(-1 / (sr * 0.004));
    const envDecay = Math.exp(-1 / (sr * 0.055));
    const compAttack = Math.exp(-1 / (sr * 0.012));   // 12ms musical vocal compressor attack
    const compRelease = Math.exp(-1 / (sr * 0.14));   // 140ms natural ballad phrasing release
    const limAttack = Math.exp(-1 / (sr * 0.0002));
    const limRelease = Math.exp(-1 / (sr * 0.025));
    const gainSmooth = Math.exp(-1 / (sr * 0.0015));
    const holdLen = Math.floor(sr * 0.32);
    const compThresh = 0.18; // ~-15 dBFS soft knee start
    const compExp = (1 / 2.4) - 1; // 2.4:1 gentle vocal ratio
    const compMakeup = 1.32; // +2.4 dB lifts quiet verses cleanly
    const ceiling = 0.88;

    for (let i = 0; i < inCh.length; i++) {
      const s = inCh[i];
      // True hardware ADC clip detection on UNTOUCHED raw micSource (requires >=4 consecutive clipped samples)
      if (rawCh) {
        if (Math.abs(rawCh[i]) >= 0.992) {
          this.clipRun++;
          if (this.clipRun >= 4) this.clipHold = Math.floor(sr * 1.2);
        } else {
          this.clipRun = 0;
        }
      }
      if (this.clipHold > 0) this.clipHold--;

      const absS = Math.abs(s);
      const eCoeff = absS > this.env ? envAttack : envDecay;
      this.env = eCoeff * this.env + (1 - eCoeff) * absS;

      let targetGate = 1.0;
      if (openThresh > 0.0002) {
        if (this.env >= openThresh) {
          this.isOpen = true;
          this.holdSamples = holdLen;
        } else if (this.isOpen) {
          if (this.env >= closeThresh) {
            this.holdSamples = holdLen;
          } else if (this.holdSamples > 0) {
            this.holdSamples--;
          } else {
            this.isOpen = false;
          }
        }

        if (this.isOpen) {
          targetGate = 1.0;
        } else {
          const ratio = Math.min(1.0, this.env / Math.max(closeThresh, 0.0001));
          targetGate = Math.max(0.03, Math.pow(ratio, 1.8));
        }
      } else {
        this.isOpen = true;
        targetGate = 1.0;
      }

      const coeff = targetGate > this.gateGain ? attackCoeff : releaseCoeff;
      this.gateGain = coeff * this.gateGain + (1 - coeff) * targetGate;

      const gated = s * this.gateGain * preamp;
      const absG = Math.abs(gated);
      // Gentle studio ballad vocal compressor (2.4:1): lifts soft verses & tames climax smoothly
      const cCoeff = absG > this.compEnv ? compAttack : compRelease;
      this.compEnv = cCoeff * this.compEnv + (1 - cCoeff) * absG;
      const compGain = this.compEnv > compThresh
        ? Math.pow(this.compEnv / compThresh, compExp)
        : 1.0;

      const boosted = gated * compGain * compMakeup;
      const absB = Math.abs(boosted);
      // Single-stage fast transparent peak limiter
      const lCoeff = absB > this.limEnv ? limAttack : limRelease;
      this.limEnv = lCoeff * this.limEnv + (1 - lCoeff) * absB;
      const targetLim = this.limEnv > ceiling ? ceiling / this.limEnv : 1.0;
      this.limGain = targetLim < this.limGain
        ? 0.2 * this.limGain + 0.8 * targetLim
        : gainSmooth * this.limGain + (1 - gainSmooth) * targetLim;

      let limited = boosted * this.limGain;
      const absL = Math.abs(limited);
      if (absL > 0.90) {
        limited = Math.sign(limited) * (0.90 + 0.05 * Math.tanh((absL - 0.90) / 0.05));
      }

      for (let ch = 0; ch < output.length; ch++) {
        output[ch][i] = limited;
      }
    }
    if (++this.tick % 4 === 0) {
      this.port.postMessage({ open: this.isOpen || this.gateGain > 0.5, hwClip: this.clipHold > 0 });
    }
    return true;
  }
}
registerProcessor('vocal-gate-limiter', VocalGateLimiterProcessor);

class MicDiagTapProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.recording = false;
    this.chunkLen = 4096;
    this.rawBuf = new Float32Array(this.chunkLen);
    this.outBuf = new Float32Array(this.chunkLen);
    this.pos = 0;
    this.port.onmessage = (e) => {
      if (e.data?.cmd === 'start') {
        this.pos = 0;
        this.recording = true;
      } else if (e.data?.cmd === 'stop') {
        if (this.pos > 0) {
          const r = this.rawBuf.slice(0, this.pos);
          const o = this.outBuf.slice(0, this.pos);
          this.port.postMessage({ raw: r, out: o }, [r.buffer, o.buffer]);
        }
        this.pos = 0;
        this.recording = false;
        this.port.postMessage({ done: true });
      }
    };
  }
  process(inputs) {
    if (!this.recording) return true;
    const rawIn = inputs[0]?.[0];
    const outIn = inputs[1]?.[0];
    const n = rawIn ? rawIn.length : (outIn ? outIn.length : 128);
    for (let i = 0; i < n; i++) {
      this.rawBuf[this.pos] = rawIn ? rawIn[i] : 0;
      this.outBuf[this.pos] = outIn ? outIn[i] : 0;
      this.pos++;
      if (this.pos >= this.chunkLen) {
        const r = this.rawBuf;
        const o = this.outBuf;
        this.port.postMessage({ raw: r, out: o }, [r.buffer, o.buffer]);
        this.rawBuf = new Float32Array(this.chunkLen);
        this.outBuf = new Float32Array(this.chunkLen);
        this.pos = 0;
      }
    }
    return true;
  }
}
registerProcessor('mic-diag-tap', MicDiagTapProcessor);
`;

function makeSoftClipCurve() {
  const n = 2048;
  const curve = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const x = (i * 2) / (n - 1) - 1;
    const ax = Math.abs(x);
    curve[i] = ax > 0.72 ? Math.sign(x) * (0.72 + 0.24 * Math.tanh((ax - 0.72) / 0.24)) : x;
  }
  return curve;
}

function createHallImpulseResponse(ctx, duration = 1.65, decay = 3.2) {
  const sr = ctx.sampleRate;
  const length = Math.floor(sr * duration);
  const preDelay = Math.floor(sr * 0.026); // 26ms pre-delay keeps dry consonants crisp & un-doubled
  const buf = ctx.createBuffer(2, length, sr);

  for (let ch = 0; ch < 2; ch++) {
    const data = buf.getChannelData(ch);
    let lp = 0;
    for (let i = preDelay; i < length; i++) {
      const t = (i - preDelay) / (length - preDelay);
      const env = Math.pow(1 - t, decay);
      const white = Math.random() * 2 - 1;
      // Bright, airy studio plate/hall texture (no boxy low-mid mud!)
      lp = lp * 0.34 + white * 0.66;
      data[i] = lp * env * 0.68;
    }
  }
  return buf;
}

async function ensureMicFxChain() {
  ensureAudioContext();
  if (audio.micMasterGain) return;
  const ctx = audio.ctx;

  // Open studio vocal EQ: 24dB/oct HPF (130Hz speaker / 100Hz earphone) kills 127Hz boom while keeping warmth
  audio.micHpf = ctx.createBiquadFilter();
  audio.micHpf.type = "highpass";
  audio.micHpf.frequency.value = state.micAfs ? 130 : 100;
  audio.micHpf.Q.value = 0.71;

  audio.micHpf2 = ctx.createBiquadFilter();
  audio.micHpf2.type = "highpass";
  audio.micHpf2.frequency.value = state.micAfs ? 130 : 100;
  audio.micHpf2.Q.value = 0.71;

  audio.micMudCut = ctx.createBiquadFilter();
  audio.micMudCut.type = "peaking";
  audio.micMudCut.frequency.value = 270;
  audio.micMudCut.Q.value = 1.1;
  audio.micMudCut.gain.value = -3.0;

  audio.micLpf = ctx.createBiquadFilter();
  audio.micLpf.type = "lowpass";
  audio.micLpf.frequency.value = state.micAfs ? 13500 : 16500;
  audio.micLpf.Q.value = 0.6;

  // Desktop: gentle 8.2kHz tweeter guard | Mobile/iPhone: tames 3.4kHz tiny phone-speaker chassis resonance!
  audio.micTweeterGuard = ctx.createBiquadFilter();
  if (CLIENT_DEVICE.isMobile) {
    audio.micTweeterGuard.type = "peaking";
    audio.micTweeterGuard.frequency.value = 3400;
    audio.micTweeterGuard.Q.value = 1.6;
    audio.micTweeterGuard.gain.value = state.micAfs ? -6.0 : 0;
  } else {
    audio.micTweeterGuard.type = "highshelf";
    audio.micTweeterGuard.frequency.value = 8200;
    audio.micTweeterGuard.gain.value = state.micAfs ? -2.0 : 0;
  }

  // 6 Fixed Room Notches (locked from calibration) + 4 Live Temporary Notches (0ms latency!)
  const makeNotch = () => {
    const f = ctx.createBiquadFilter();
    f.type = "peaking";
    f.frequency.value = 1000;
    f.Q.value = 22;
    f.gain.value = 0;
    return f;
  };
  audio.micAfsFixedFilters = Array.from({ length: AFS_FIXED_COUNT }, makeNotch);
  audio.micAfsLiveFilters = Array.from({ length: AFS_LIVE_COUNT }, makeNotch);

  // High-resolution post-notch FFT analyser (~11.7Hz/bin @48kHz) for closed-loop howling detection
  audio.micAfsAnalyser = ctx.createAnalyser();
  audio.micAfsAnalyser.fftSize = 4096;
  audio.micAfsAnalyser.smoothingTimeConstant = 0.5;
  afsState.freqBuf = new Float32Array(audio.micAfsAnalyser.frequencyBinCount);

  // Vocal Clarity Bell at 3.4kHz + Safe Vocal Air Bell at 5.6kHz (below 7.1kHz+ howling zone!)
  audio.micPresence = ctx.createBiquadFilter();
  audio.micPresence.type = "peaking";
  audio.micPresence.frequency.value = 3400;
  audio.micPresence.Q.value = 0.75;
  audio.micPresence.gain.value = state.micFx.presence;

  audio.micAir = ctx.createBiquadFilter();
  audio.micAir.type = "peaking";
  audio.micAir.frequency.value = 5600;
  audio.micAir.Q.value = 1.2;
  audio.micAir.gain.value = 2.5;

  // Try 0-latency AudioWorklet Noise Gate + +12dB Preamp + Soft Limiter
  let postGateNode = null;
  if (ctx.audioWorklet && !audio.micWorkletLoaded) {
    try {
      const blob = new Blob([GATE_WORKLET_CODE], { type: "application/javascript" });
      const url = URL.createObjectURL(blob);
      await ctx.audioWorklet.addModule(url);
      URL.revokeObjectURL(url);
      audio.micWorkletLoaded = true;
    } catch (_) {
      audio.micWorkletLoaded = false;
    }
  }

  if (audio.micWorkletLoaded) {
    audio.micGateNode = new AudioWorkletNode(ctx, "vocal-gate-limiter", {
      numberOfInputs: 2,
      numberOfOutputs: 1,
      outputChannelCount: [2],
    });
    audio.micGateNode.port.onmessage = (e) => {
      if (!state.micActive) return;
      const isOpen = Boolean(e.data?.open);
      const hwClip = Boolean(e.data?.hwClip);
      if (isOpen !== state.micGateOpen || hwClip !== state.micHwClip) {
        state.micGateOpen = isOpen;
        state.micHwClip = hwClip;
        updateGateLedUI();
      }
    };
    postGateNode = audio.micGateNode;
  } else {
    // Zero-latency WaveShaper fallback
    audio.micFallbackPreamp = ctx.createGain();
    audio.micFallbackPreamp.gain.value = 2.6;
    audio.micFallbackShaper = ctx.createWaveShaper();
    audio.micFallbackShaper.curve = makeSoftClipCurve();
    audio.micFallbackPreamp.connect(audio.micFallbackShaper);
    postGateNode = audio.micFallbackShaper;
  }

  audio.micDryGain = ctx.createGain();
  audio.micDryGain.gain.value = state.micWetOnly ? 0.0 : 1.0;

  // Abbey Road Trick: 420Hz HPF on Reverb/Echo sends so low-end chest mud never clouds the mix!
  audio.micFxHpf = ctx.createBiquadFilter();
  audio.micFxHpf.type = "highpass";
  audio.micFxHpf.frequency.value = 420;
  audio.micFxHpf.Q.value = 0.7;

  // Stereo Studio Hall Reverb
  audio.micReverbSend = ctx.createGain();
  audio.micConvolver = ctx.createConvolver();
  audio.micConvolver.buffer = createHallImpulseResponse(ctx);

  // Clean Musical Karaoke Echo (240ms, crisp 5.5kHz tone so it never muddies vocals)
  audio.micEchoSend = ctx.createGain();
  audio.micEchoDelay = ctx.createDelay(1.0);
  audio.micEchoDelay.delayTime.value = 0.24;
  audio.micEchoLp = ctx.createBiquadFilter();
  audio.micEchoLp.type = "lowpass";
  audio.micEchoLp.frequency.value = 5500;
  audio.micEchoFeedback = ctx.createGain();

  audio.micMasterGain = ctx.createGain();

  // Live VU meter tap (post-gate so user sees actual gated vocal level)
  audio.micMeterAnalyser = ctx.createAnalyser();
  audio.micMeterAnalyser.fftSize = 256;
  audio.micMeterAnalyser.smoothingTimeConstant = 0.72;

  // Wire zero-latency signal path: HPF1 -> HPF2 (24dB/oct) -> MudCut -> LPF -> TweeterGuard -> Fixed AFS[6] -> Live AFS[4] -> Presence -> Gate/Limiter
  audio.micHpf.connect(audio.micHpf2);
  audio.micHpf2.connect(audio.micMudCut);
  audio.micMudCut.connect(audio.micLpf);
  audio.micLpf.connect(audio.micTweeterGuard);
  let afsHead = audio.micTweeterGuard;
  for (const afsFilter of [...audio.micAfsFixedFilters, ...audio.micAfsLiveFilters]) {
    afsHead.connect(afsFilter);
    afsHead = afsFilter;
  }
  afsHead.connect(audio.micAfsAnalyser);
  afsHead.connect(audio.micPresence);
  audio.micPresence.connect(audio.micAir);
  if (audio.micGateNode) {
    audio.micAir.connect(audio.micGateNode, 0, 0);
  } else {
    audio.micAir.connect(audio.micFallbackPreamp);
  }

  postGateNode.connect(audio.micMeterAnalyser);

  // Dry path (direct to master -> destination with 0ms added DSP latency!)
  postGateNode.connect(audio.micDryGain);
  audio.micDryGain.connect(audio.micMasterGain);

  // Clean high-passed FX bus -> Reverb & Echo
  postGateNode.connect(audio.micFxHpf);

  // Reverb path
  audio.micFxHpf.connect(audio.micReverbSend);
  audio.micReverbSend.connect(audio.micConvolver);
  audio.micConvolver.connect(audio.micMasterGain);

  // Echo path
  audio.micFxHpf.connect(audio.micEchoSend);
  audio.micEchoSend.connect(audio.micEchoDelay);
  audio.micEchoDelay.connect(audio.micEchoLp);
  audio.micEchoLp.connect(audio.micMasterGain);
  audio.micEchoLp.connect(audio.micEchoFeedback);
  audio.micEchoFeedback.connect(audio.micEchoDelay);

  // Route to analyser -> destination (AnalyserNode is 0ms pass-through, avoids double-summing)
  audio.micMasterGain.connect(audio.analyser);

  // Zero-overhead dual-tap diagnostic worklet (Input 0 = raw micSource, Input 1 = processed micMasterGain)
  if (audio.micWorkletLoaded) {
    try {
      audio.micDiagNode = new AudioWorkletNode(ctx, "mic-diag-tap", {
        numberOfInputs: 2,
        numberOfOutputs: 1,
        outputChannelCount: [1],
      });
      audio.micDiagMute = ctx.createGain();
      audio.micDiagMute.gain.value = 0.0;
      audio.micMasterGain.connect(audio.micDiagNode, 0, 1);
      audio.micDiagNode.connect(audio.micDiagMute);
      audio.micDiagMute.connect(ctx.destination);
    } catch (_) {
      audio.micDiagNode = null;
    }
  }

  applyMicFxParams(true);
}

function gateKnobToThreshold(knobPct) {
  // Ultra-gentle vocal gate curve: 0% -> OFF, 25% -> 0.0012 (-58dBFS), 50% -> 0.0055 (-45dBFS), 100% -> 0.040 (-28dBFS)
  if (knobPct <= 0) return 0.0;
  const n = knobPct / 100;
  return 0.0003 + Math.pow(n, 2.3) * 0.040;
}

function applyMicFxParams(immediate = false) {
  if (!audio.ctx || !audio.micMasterGain) return;
  const now = audio.ctx.currentTime;
  const setP = (param, val) => {
    if (!param) return;
    if (immediate) param.setValueAtTime(val, now);
    else param.setTargetAtTime(val, now, 0.02);
  };

  const gainNorm = state.micFx.micGain / 100; // 0.0 .. 3.0
  const revNorm = state.micFx.reverb / 100;
  const echoNorm = state.micFx.echo / 100;
  const wetBoost = state.micWetOnly ? 1.35 : 1.0;

  // Smooth vocal preamp curve: 100% -> 1.25x, 150% -> 2.1x, 200% -> 3.2x, 300% -> 6.0x (safe inside clean limiter)
  const effectivePreamp = gainNorm <= 0.001 ? 0.15 : Math.min(7.5, Math.max(0.2, 1.25 * Math.pow(gainNorm, 1.4)));
  const masterTrim = gainNorm <= 0.001 ? 0.0 : 0.95;

  setP(audio.micDryGain.gain, state.micWetOnly ? 0.0 : 1.0);
  setP(audio.micMasterGain.gain, masterTrim);
  setP(audio.micReverbSend.gain, Math.pow(revNorm, 1.2) * 0.95 * wetBoost);
  setP(audio.micEchoSend.gain, echoNorm * 0.42 * wetBoost);
  setP(audio.micEchoFeedback.gain, echoNorm > 0 ? 0.1 + echoNorm * 0.28 : 0.0);
  setP(audio.micPresence.gain, state.micFx.presence);

  if (audio.micGateNode) {
    setP(audio.micGateNode.parameters.get("threshold"), gateKnobToThreshold(state.micFx.gate));
    setP(audio.micGateNode.parameters.get("preamp"), effectivePreamp);
  }
  applyMicAfsState(immediate);
}

// ---------------- Karaoke Automatic Feedback Suppressor (Howling Killer) ----------------

function formatFreqShort(hz) {
  return hz >= 1000 ? `${(hz / 1000).toFixed(1)}k` : `${Math.round(hz)}`;
}

function getSelectedMicLabel() {
  const opt = els.micDeviceSelect.options?.[els.micDeviceSelect.selectedIndex];
  return opt ? opt.textContent.trim() : "기본 마이크";
}

function hydrateAfsSlots(savedSlots) {
  if (!Array.isArray(savedSlots)) return;
  for (let i = 0; i < AFS_FIXED_COUNT; i++) {
    const src = savedSlots[i];
    const dst = afsState.fixedSlots[i];
    if (src && Number.isFinite(src.freq) && src.freq >= 150 && src.freq <= 12500 && src.gainDb < 0) {
      dst.active = true;
      dst.freq = Number(src.freq);
      dst.gainDb = Math.max(-24, Math.min(-4, Number(src.gainDb)));
      dst.q = Math.max(10, Math.min(30, Number(src.q || 22)));
      dst.hits = Number(src.hits || 1);
      dst.lastHitMs = 0;
    } else {
      dst.active = false;
      dst.gainDb = 0;
      dst.q = 22;
      dst.hits = 0;
      dst.lastHitMs = 0;
    }
  }
  applyMicAfsState(true);
  updateAfsChipUI();
}

async function loadSavedAfsProfile() {
  const localKey = `karaoke_room_afs_${CLIENT_DEVICE.key}`;
  try {
    const localRaw = localStorage.getItem(localKey);
    if (localRaw) {
      const parsed = JSON.parse(localRaw);
      if (parsed?.slots?.length) hydrateAfsSlots(parsed.slots);
    }
  } catch (_) {}
  try {
    const res = await fetch(`/api/mic/afs-profile?device_key=${encodeURIComponent(CLIENT_DEVICE.key)}`);
    if (!res.ok) return;
    const data = await res.json();
    if (Array.isArray(data.slots) && data.slots.length > 0) {
      hydrateAfsSlots(data.slots);
      try {
        localStorage.setItem(localKey, JSON.stringify({ slots: data.slots }));
      } catch (_) {}
    } else {
      hydrateAfsSlots([]);
    }
  } catch (_) {}
}

function scheduleSaveAfsProfile() {
  const localKey = `karaoke_room_afs_${CLIENT_DEVICE.key}`;
  // ONLY persist locked room calibration notches for THIS device (never overwrites other devices!)
  const activeSlots = afsState.fixedSlots
    .filter((s) => s.active)
    .map((s) => ({
      freq: Math.round(s.freq * 10) / 10,
      gainDb: Math.round(s.gainDb * 10) / 10,
      q: Math.round(s.q * 10) / 10,
      hits: s.hits || 1,
    }));
  try {
    localStorage.setItem(localKey, JSON.stringify({ slots: activeSlots }));
  } catch (_) {}
  clearTimeout(afsState.saveTimer);
  afsState.saveTimer = setTimeout(() => {
    fetch(`/api/mic/afs-profile?device_key=${encodeURIComponent(CLIENT_DEVICE.key)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        slots: activeSlots,
        device_label: getSelectedMicLabel(),
        client_name: CLIENT_DEVICE.label,
      }),
    }).catch(() => {});
  }, 450);
}

function reportHowlingEvent(freq, gainDb, q, prominenceDb, peakDb) {
  const baseMs = (audio.ctx?.baseLatency || 0) * 1000;
  const outMs = (audio.ctx?.outputLatency || 0) * 1000;
  fetch("/api/mic/howling-log", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      freq: Math.round(freq * 10) / 10,
      gain_db: Math.round(gainDb * 10) / 10,
      q: Math.round(q * 10) / 10,
      prominence_db: Math.round(prominenceDb * 10) / 10,
      peak_db: Math.round(peakDb * 10) / 10,
      source: afsState.calibrating ? "calibration" : "live",
      device_key: CLIENT_DEVICE.key,
      client_name: CLIENT_DEVICE.label,
      device_label: getSelectedMicLabel(),
      sample_rate: audio.ctx?.sampleRate || 48000,
      latency_ms: Math.round((baseMs + outMs) * 10) / 10,
      mic_gain: state.micFx.micGain,
      reverb: state.micFx.reverb,
      echo: state.micFx.echo,
      presence: state.micFx.presence,
      wet_only: state.micWetOnly,
    }),
  }).catch(() => {});
}

function updateAfsChipUI() {
  const fixedActive = afsState.fixedSlots.filter((s) => s.active).sort((a, b) => a.freq - b.freq);
  const liveActive = afsState.liveSlots.filter((s) => s.active).sort((a, b) => a.freq - b.freq);
  const total = fixedActive.length + liveActive.length;
  if (!state.micAfs || (!state.micActive && total === 0)) {
    els.micAfsResetBtn.classList.add("hidden");
    return;
  }
  els.micAfsResetBtn.classList.remove("hidden");
  if (total === 0) {
    els.micAfsResetBtn.textContent = afsState.calibrating ? "🎯 공진 탐색중..." : "🛡️ 감시중";
    els.micAfsResetBtn.classList.remove("cutting");
  } else {
    const all = [...fixedActive, ...liveActive].sort((a, b) => a.freq - b.freq);
    const preview = all.slice(0, 2).map((s) => formatFreqShort(s.freq)).join("·");
    const extra = all.length > 2 ? `+${all.length - 2}` : "";
    const prefix = state.micActive ? "🛡️" : "💾";
    els.micAfsResetBtn.textContent = `${prefix} ${all.length}컷 (${preview}${extra}Hz) ↺`;
    els.micAfsResetBtn.classList.add("cutting");
  }
}

function applyMicAfsState(immediate = false) {
  if (!audio.ctx || !audio.micLpf) return;
  const now = audio.ctx.currentTime;
  const setP = (param, val, tc = 0.015) => {
    if (!param) return;
    if (immediate) param.setValueAtTime(val, now);
    else param.setTargetAtTime(val, now, tc);
  };
  const hpfFreq = state.micAfs ? 130 : 100;
  setP(audio.micHpf.frequency, hpfFreq, 0.03);
  if (audio.micHpf2) setP(audio.micHpf2.frequency, hpfFreq, 0.03);
  setP(audio.micLpf.frequency, state.micAfs ? 13500 : 16500, 0.03);
  if (audio.micTweeterGuard) {
    setP(audio.micTweeterGuard.gain, state.micAfs ? (CLIENT_DEVICE.isMobile ? -6.0 : -2.0) : 0, 0.03);
  }

  const syncBank = (filters, slots) => {
    for (let i = 0; i < filters.length; i++) {
      const f = filters[i];
      const slot = slots[i];
      if (state.micAfs && slot.active) {
        setP(f.frequency, slot.freq, 0.012);
        setP(f.Q, slot.q, 0.015);
        setP(f.gain, slot.gainDb, 0.012);
      } else {
        setP(f.gain, 0, 0.02);
      }
    }
  };
  syncBank(audio.micAfsFixedFilters, afsState.fixedSlots);
  syncBank(audio.micAfsLiveFilters, afsState.liveSlots);
  updateAfsChipUI();
}

function clearLiveAfsSlots() {
  for (const slot of afsState.liveSlots) {
    slot.active = false;
    slot.gainDb = 0;
    slot.q = 22;
    slot.hits = 0;
    slot.lastHitMs = 0;
  }
  applyMicAfsState(false);
}

function resetHowlingKiller(notify = false, clearSaved = false) {
  for (const slot of [...afsState.fixedSlots, ...afsState.liveSlots]) {
    slot.active = false;
    slot.gainDb = 0;
    slot.q = 22;
    slot.hits = 0;
    slot.lastHitMs = 0;
  }
  afsState.candidates.clear();
  applyMicAfsState(false);
  if (clearSaved) {
    try {
      localStorage.removeItem(`karaoke_room_afs_${CLIENT_DEVICE.key}`);
      localStorage.removeItem("karaoke_room_afs_profile_v2");
      localStorage.removeItem("karaoke_room_afs_profile");
    } catch (_) {}
    fetch(`/api/mic/afs-profile?device_key=${encodeURIComponent(CLIENT_DEVICE.key)}`, {
      method: "DELETE",
    }).catch(() => {});
  }
  if (notify) {
    showToast(`🛡️ [${CLIENT_DEVICE.label}] 방 하울링 프로파일과 노치 필터를 초기화했습니다.`);
  }
}

function engageHowlingNotch(freq, prominenceDb = 0, peakDb = -40, toFixedBank = false) {
  if (!audio.ctx) return;
  const slots = toFixedBank ? afsState.fixedSlots : afsState.liveSlots;
  const filters = toFixedBank ? audio.micAfsFixedFilters : audio.micAfsLiveFilters;
  if (!filters.length) return;
  const nowMs = performance.now();

  // If live mode catches a frequency already covered by a fixed room notch, deepen the fixed notch ONLY during calibration;
  // in live mode, use a live assist notch so locked calibration stays clean.
  let targetIdx = -1;
  for (let i = 0; i < slots.length; i++) {
    const s = slots[i];
    if (s.active && Math.abs(s.freq - freq) / s.freq < 0.035) {
      if (nowMs - s.lastHitMs < 260) return;
      targetIdx = i;
      break;
    }
  }

  if (targetIdx >= 0) {
    const s = slots[targetIdx];
    s.freq = s.freq * 0.6 + freq * 0.4;
    s.gainDb = Math.max(-24, s.gainDb - 6);
    s.q = s.gainDb <= -20 ? 15 : 22;
    s.hits = (s.hits || 1) + 1;
    s.lastHitMs = nowMs;
  } else {
    targetIdx = slots.findIndex((s) => !s.active);
    if (targetIdx < 0) {
      let oldest = Infinity;
      for (let i = 0; i < slots.length; i++) {
        if (slots[i].lastHitMs < oldest) {
          oldest = slots[i].lastHitMs;
          targetIdx = i;
        }
      }
    }
    const s = slots[targetIdx];
    s.active = true;
    s.freq = freq;
    s.gainDb = -10;
    s.q = 22;
    s.hits = 1;
    s.lastHitMs = nowMs;
  }

  const f = filters[targetIdx];
  const slot = slots[targetIdx];
  const now = audio.ctx.currentTime;
  f.frequency.setTargetAtTime(slot.freq, now, 0.01);
  f.Q.setTargetAtTime(slot.q, now, 0.012);
  f.gain.setTargetAtTime(slot.gainDb, now, 0.01);
  updateAfsChipUI();
  reportHowlingEvent(slot.freq, slot.gainDb, slot.q, prominenceDb, peakDb);
  if (toFixedBank) {
    scheduleSaveAfsProfile();
  }
}

function stopRoomCalibration(completed = false) {
  if (!afsState.calibrating) return;
  clearTimeout(afsState.calTimer);
  clearInterval(afsState.calInterval);
  afsState.calTimer = null;
  afsState.calInterval = null;
  afsState.calibrating = false;
  state.micWetOnly = afsState.calSavedWetOnly;
  els.micAfsCalBtn.textContent = "🎯 방 측정 (3초)";
  els.micAfsCalBtn.classList.remove("active");
  applyMicFxParams(false);
  updateMicButtonsUI();

  if (completed) {
    scheduleSaveAfsProfile();
    const active = afsState.fixedSlots.filter((s) => s.active).sort((a, b) => a.freq - b.freq);
    if (active.length > 0) {
      const list = active.map((s) => `${formatFreqShort(s.freq)}Hz`).join(", ");
      showToast(`🎯 [${CLIENT_DEVICE.label}] 방 측정 완료! ${active.length}개 공진(${list})을 이 기기 전용으로 저장했습니다.`);
    } else {
      showToast(`🎯 [${CLIENT_DEVICE.label}] 방 측정 완료! 감지된 하울링이 없어 쾌적한 환경입니다.`);
    }
  }
}

async function startRoomCalibration() {
  if (afsState.calibrating) {
    stopRoomCalibration(false);
    showToast("방 하울링 측정을 중단했습니다.");
    return;
  }

  // Ensure AFS ON & browser AEC OFF before measuring true acoustic room resonances
  state.micAfs = true;
  localStorage.setItem("karaoke_mic_afs", "on");
  const needRestartForAec = state.micAec;
  state.micAec = false;

  if (!state.micActive || needRestartForAec) {
    await startMic();
    if (!state.micActive) return;
  }

  // Clear old slots so calibration measures the fresh acoustic room cleanly
  resetHowlingKiller(false, false);

  afsState.calSavedWetOnly = state.micWetOnly;
  state.micWetOnly = false;
  afsState.calibrating = true;
  afsState.candidates.clear();
  updateMicButtonsUI();

  // Gently lift preamp BEFORE the clean limiter & open gate so room resonances reveal themselves safely (<0dBFS)
  const now = audio.ctx.currentTime;
  const calPreamp = Math.min(3.0, Math.max(1.8, 1.35 * (state.micFx.micGain / 100) * 1.45));
  audio.micDryGain.gain.setTargetAtTime(1.0, now, 0.02);
  audio.micMasterGain.gain.setTargetAtTime(0.94, now, 0.04);
  if (audio.micGateNode) {
    audio.micGateNode.parameters.get("threshold").setTargetAtTime(0.0, now, 0.02);
    audio.micGateNode.parameters.get("preamp").setTargetAtTime(calPreamp, now, 0.08);
  }

  let secsLeft = 3;
  els.micAfsCalBtn.classList.add("active");
  els.micAfsCalBtn.textContent = `🎯 측정중 ${secsLeft}초...`;
  showToast("🎯 3초간 조용히 기다려 주세요 — 내 방의 하울링 주파수를 찾아 영구 잠금합니다.");

  afsState.calInterval = setInterval(() => {
    secsLeft--;
    if (secsLeft > 0) {
      els.micAfsCalBtn.textContent = `🎯 측정중 ${secsLeft}초...`;
    }
  }, 1000);

  afsState.calTimer = setTimeout(() => {
    stopRoomCalibration(true);
  }, 3500);
}

function runHowlingKillerStep() {
  if (!state.micActive || !state.micAfs || !audio.micAfsAnalyser || !afsState.freqBuf) return;
  if (++afsState.frameTick % 2 !== 0) return; // ~30Hz scan rate

  const nowMs = performance.now();

  // Auto-release stale temporary LIVE notches after 25s (never touches FIXED room profile!)
  if (!afsState.calibrating) {
    let releasedAny = false;
    for (let i = 0; i < afsState.liveSlots.length; i++) {
      const s = afsState.liveSlots[i];
      if (s.active && nowMs - s.lastHitMs > 25000) {
        s.active = false;
        s.gainDb = 0;
        if (audio.micAfsLiveFilters[i] && audio.ctx) {
          audio.micAfsLiveFilters[i].gain.setTargetAtTime(0, audio.ctx.currentTime, 0.25);
        }
        releasedAny = true;
      }
    }
    if (releasedAny) updateAfsChipUI();
  }

  const db = afsState.freqBuf;
  audio.micAfsAnalyser.getFloatFrequencyData(db);

  const sr = audio.ctx.sampleRate || 48000;
  const binHz = sr / audio.micAfsAnalyser.fftSize;
  const isCal = afsState.calibrating;
  // Calibration scans 180Hz-12.5kHz (quiet room); Live mode guards >=1200Hz emergency lone-sine screeches ONLY!
  const minFreq = isCal ? 180 : 1200;
  const maxFreq = 12500;
  const minBin = Math.max(14, Math.ceil(minFreq / binHz));
  const maxBin = Math.min(db.length - 14, Math.floor(maxFreq / binHz));

  // Account for downstream preamp + compressor makeup so pre-preamp FFT catches loud howling at high micGain!
  const gainNorm = Math.max(0.15, state.micFx.micGain / 100);
  const effectivePreamp = Math.min(7.5, Math.max(0.2, 1.25 * Math.pow(gainNorm, 1.4))) * 1.32;
  const preampDb = 20 * Math.log10(Math.max(effectivePreamp, 0.1));
  const liveMinDb = Math.max(-46, -26 - Math.max(0, preampDb));
  const calMinDb = Math.max(-52, -40 - Math.max(0, preampDb * 0.5));

  // First pass: collect sharp candidate peaks in this frame
  const framePeaks = [];
  for (let k = minBin; k <= maxBin; k++) {
    const val = db[k];
    if (val < (isCal ? calMinDb : liveMinDb)) continue;
    if (val < db[k - 1] || val < db[k + 1]) continue;

    const narrowRatio = val - 0.5 * (db[k - 2] + db[k + 2]);
    if (narrowRatio < (isCal ? 5.0 : 8.0)) continue;

    let floorSum = 0;
    for (let j = 4; j <= 12; j++) {
      floorSum += db[k - j] + db[k + j];
    }
    const localFloor = floorSum / 18;
    const prominence = val - localFloor;
    if (prominence < (isCal ? 14.0 : 18.0)) continue;

    const a = db[k - 1];
    const b = val;
    const c = db[k + 1];
    const denom = a - 2 * b + c;
    const delta = denom < -1e-6 ? Math.max(-0.5, Math.min(0.5, (0.5 * (a - c)) / denom)) : 0;
    const exactFreq = (k + delta) * binHz;
    framePeaks.push({ k, val, prominence, exactFreq });
  }

  // Harmonic Comb Veto during LIVE singing:
  // Singing produces a comb of multiple harmonics + strong low-mid fundamental (120-700Hz).
  // True acoustic howling is ONE dominant lone sine spike (>16dB hotter than every other peak & vocal fundamental)!
  let filteredPeaks = framePeaks;
  if (!isCal && framePeaks.length > 0) {
    // Measure vocal fundamental band peak (120-700Hz)
    const vMin = Math.max(8, Math.floor(120 / binHz));
    const vMax = Math.min(db.length - 2, Math.ceil(700 / binHz));
    let vocalFundPeak = -100;
    for (let v = vMin; v <= vMax; v++) {
      if (db[v] > vocalFundPeak) vocalFundPeak = db[v];
    }
    framePeaks.sort((a, b) => b.val - a.val);
    const top = framePeaks[0];
    const secondVal = framePeaks.length > 1 ? framePeaks[1].val : -100;
    // Only allow if top peak clearly dominates both vocal fundamentals AND any harmonic siblings!
    const isLoneRunawayHowl = top.val > vocalFundPeak + 14 && top.val > secondVal + 14;
    filteredPeaks = isLoneRunawayHowl ? [top] : [];
  }

  const seenKeys = new Set();
  for (const pk of filteredPeaks) {
    const key = Math.round(pk.k / 2);
    seenKeys.add(key);
    const prev = afsState.candidates.get(key) || { hits: 0, freq: pk.exactFreq, lastFreq: pk.exactFreq };

    if (!isCal && Math.abs(pk.exactFreq - prev.lastFreq) / prev.lastFreq > 0.004) {
      prev.hits = Math.max(0, prev.hits - 2);
    }
    prev.lastFreq = pk.exactFreq;
    prev.freq = prev.freq * 0.5 + pk.exactFreq * 0.5;

    const reqHits = isCal ? 5 : 9;
    prev.hits += isCal && pk.prominence >= 20 ? 1.8 : 1.0;
    afsState.candidates.set(key, prev);

    if (prev.hits >= reqHits) {
      engageHowlingNotch(prev.freq, pk.prominence, pk.val, isCal);
      prev.hits = 0;
    }
  }

  // Decay stale candidates
  for (const [key, cand] of afsState.candidates.entries()) {
    if (!seenKeys.has(key)) {
      cand.hits -= 1.8;
      if (cand.hits <= 0) afsState.candidates.delete(key);
    }
  }
}

function updateGateLedUI() {
  if (!state.micActive) {
    els.micGateLed.textContent = "대기";
    els.micGateLed.className = "gate-led hidden";
    return;
  }
  els.micGateLed.classList.remove("hidden");
  if (state.micHwClip) {
    els.micGateLed.textContent = "🔴 입력 과다 (맥 음량↓)";
    els.micGateLed.className = "gate-led clip";
    return;
  }
  if (state.micFx.gate <= 0) {
    els.micGateLed.textContent = "게이트 OFF";
    els.micGateLed.className = "gate-led open";
    return;
  }
  if (state.micGateOpen) {
    els.micGateLed.textContent = "🟢 음성 감지";
    els.micGateLed.className = "gate-led open";
  } else {
    els.micGateLed.textContent = "🔇 잡음 차단";
    els.micGateLed.className = "gate-led closed";
  }
}

function updateMicLatencyUI() {
  if (!state.micActive || !audio.ctx) {
    els.micLatencyPill.classList.add("hidden");
    return;
  }
  const baseMs = (audio.ctx.baseLatency || 0) * 1000;
  const outMs = (audio.ctx.outputLatency || 0) * 1000;
  const totalMs = Math.round(baseMs + outMs);
  els.micLatencyPill.classList.remove("hidden");
  if (totalMs > 0) {
    els.micLatencyPill.textContent = `지연 ~${totalMs}ms`;
    els.micLatencyPill.className = totalMs > 55 ? "pill pill-accent" : "pill pill-cyan";
  } else {
    els.micLatencyPill.textContent = "저지연 모드";
    els.micLatencyPill.className = "pill pill-cyan";
  }
}

function saveMicFx() {
  try {
    localStorage.setItem(MIC_FX_STORAGE_KEY, JSON.stringify(state.micFx));
  } catch (_) {}
}

async function refreshMicDeviceList(activeTrack = null) {
  if (!navigator.mediaDevices?.enumerateDevices) return;
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const inputs = devices.filter((d) => d.kind === "audioinput" && d.deviceId);
    if (inputs.length === 0) {
      els.micDeviceSelect.innerHTML = `<option value="default">기본 마이크 (권한 필요)</option>`;
      return;
    }

    els.micDeviceSelect.innerHTML = "";
    inputs.forEach((dev, idx) => {
      const opt = document.createElement("option");
      opt.value = dev.deviceId;
      opt.textContent = dev.label || (dev.deviceId === "default" ? "시스템 기본 마이크" : `마이크 ${idx + 1}`);
      els.micDeviceSelect.appendChild(opt);
    });

    // Pick saved deviceId -> saved label -> active track -> real "default" -> first device
    const trackDevId = activeTrack?.getSettings?.()?.deviceId;
    const matchById = inputs.find((d) => d.deviceId === state.micDeviceId);
    const matchByLabel = state.micDeviceLabel
      ? inputs.find((d) => d.label && d.label === state.micDeviceLabel)
      : null;
    const matchByTrack = trackDevId ? inputs.find((d) => d.deviceId === trackDevId) : null;
    const matchDefault = inputs.find((d) => d.deviceId === "default");

    const chosen = matchById || matchByLabel || matchByTrack || matchDefault || inputs[0];
    state.micDeviceId = chosen.deviceId;
    if (chosen.label) state.micDeviceLabel = chosen.label;
    els.micDeviceSelect.value = chosen.deviceId;
  } catch (_) {}
}

function updateMicButtonsUI() {
  els.micToggleBtn.textContent = state.micActive ? "🔇 마이크 끄기" : "🎤 마이크 켜기";
  els.micToggleBtn.classList.toggle("live", state.micActive);
  els.micStatusPill.textContent = state.micActive ? "LIVE" : "OFF";
  els.micStatusPill.className = state.micActive ? "pill pill-success" : "pill pill-muted";
  els.micAfsBtn.textContent = state.micAfs ? "🛡️ 하울링 킬러 ON" : "🛡️ 하울링 킬러 OFF";
  els.micAfsBtn.classList.toggle("active", state.micAfs);
  els.micWetOnlyBtn.textContent = state.micWetOnly ? "겹침 방지 ON (잔향만)" : "겹침 방지 OFF";
  els.micWetOnlyBtn.classList.toggle("active", state.micWetOnly);
  els.micNsBtn.textContent = state.micNs ? "통화 잡음필터 ON" : "통화 잡음필터 OFF";
  els.micNsBtn.classList.toggle("active", state.micNs);
  els.micAecBtn.textContent = state.micAec ? "통화 에코제거 ON" : "통화 에코제거 OFF";
  els.micAecBtn.classList.toggle("active", state.micAec);
  updateGateLedUI();
  updateMicLatencyUI();
  updateAfsChipUI();
  if (!state.micActive) {
    els.micMeterFill.style.width = "0%";
  }
}

async function startMic() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    showToast("마이크 기능은 localhost 또는 HTTPS 주소(./run-remote.sh)에서 사용할 수 있습니다.", true);
    return;
  }

  await ensureMicFxChain();
  if (audio.ctx.state === "suspended") {
    await audio.ctx.resume().catch(() => {});
  }

  const baseConstraints = {
    echoCancellation: state.micAec,
    noiseSuppression: state.micNs,
    autoGainControl: false,
    latency: 0,
  };
  const audioConstraints = {
    ...baseConstraints,
    deviceId: { exact: state.micDeviceId || "default" },
  };

  try {
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraints });
    } catch (firstErr) {
      if (firstErr.name === "OverconstrainedError" || firstErr.name === "NotFoundError") {
        // Saved USB mic unplugged -> fall back cleanly to system default mic
        state.micDeviceId = "default";
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { ...baseConstraints, deviceId: { ideal: "default" } },
        });
      } else {
        throw firstErr;
      }
    }
    stopMic(false);
    audio.micStream = stream;
    audio.micSource = audio.ctx.createMediaStreamSource(stream);
    audio.micSource.connect(audio.micHpf);
    if (audio.micGateNode) {
      // Input 1 taps untouched raw micSource purely for accurate hardware ADC clip detection
      audio.micSource.connect(audio.micGateNode, 0, 1);
    }
    if (audio.micDiagNode) {
      audio.micSource.connect(audio.micDiagNode, 0, 0);
    }
    state.micActive = true;
    applyMicFxParams(true);
    applyGainValues();
    updateMicButtonsUI();
    const activeTrack = stream.getAudioTracks()[0] || null;
    await refreshMicDeviceList(activeTrack);
    showToast(
      state.micAfs
        ? `🎤 마이크 ON! (${getSelectedMicLabel()} · 🛡️ 하울링 킬러 감시중)`
        : `🎤 마이크 ON! (${getSelectedMicLabel()})`
    );
  } catch (err) {
    let msg = "마이크 권한을 허용해 주세요.";
    if (err.name === "NotFoundError") msg = "연결된 마이크 장치를 찾을 수 없습니다.";
    else if (err.name === "NotAllowedError") msg = "브라우저에서 마이크 권한이 거부되었습니다.";
    showToast(msg, true);
  }
}

function stopMic(notify = true) {
  if (audio.micSource) {
    try {
      audio.micSource.disconnect();
    } catch (_) {}
    audio.micSource = null;
  }
  if (audio.micStream) {
    audio.micStream.getTracks().forEach((t) => t.stop());
    audio.micStream = null;
  }
  stopRoomCalibration(false);
  const wasActive = state.micActive;
  state.micActive = false;
  state.micGateOpen = false;
  state.micHwClip = false;
  afsState.candidates.clear();
  clearLiveAfsSlots();
  applyGainValues();
  updateMicButtonsUI();
  if (notify && wasActive) {
    showToast("🔇 마이크 모니터링을 껐습니다.");
  }
}

const diagState = {
  active: false,
  rawChunks: [],
  outChunks: [],
  timer: null,
  interval: null,
};

function concatFloat32(chunks) {
  const total = chunks.reduce((acc, c) => acc + c.length, 0);
  const out = new Float32Array(total);
  let off = 0;
  for (const c of chunks) {
    out.set(c, off);
    off += c.length;
  }
  return out;
}

async function finishMicDiagnostic() {
  clearTimeout(diagState.timer);
  clearInterval(diagState.interval);
  diagState.timer = null;
  diagState.interval = null;
  diagState.active = false;
  els.micDiagBtn.classList.remove("active");
  els.micDiagBtn.textContent = "🔬 분석 중...";
  els.micDiagBtn.disabled = true;

  try {
    const rawAll = concatFloat32(diagState.rawChunks);
    const outAll = concatFloat32(diagState.outChunks);
    diagState.rawChunks = [];
    diagState.outChunks = [];

    const form = new FormData();
    form.append("raw_f32", new Blob([rawAll.buffer], { type: "application/octet-stream" }), "raw.f32");
    form.append("out_f32", new Blob([outAll.buffer], { type: "application/octet-stream" }), "out.f32");
    form.append(
      "meta",
      JSON.stringify({
        device_label: getSelectedMicLabel(),
        sample_rate: audio.ctx?.sampleRate || 48000,
        base_latency_ms: Math.round((audio.ctx?.baseLatency || 0) * 10000) / 10,
        output_latency_ms: Math.round((audio.ctx?.outputLatency || 0) * 10000) / 10,
        mic_fx: state.micFx,
        mic_afs: state.micAfs,
        mic_ns: state.micNs,
        mic_aec: state.micAec,
        mic_wet_only: state.micWetOnly,
        fixed_notches: afsState.fixedSlots.filter((s) => s.active).map((s) => ({ freq: s.freq, gainDb: s.gainDb, q: s.q })),
        live_notches: afsState.liveSlots.filter((s) => s.active).map((s) => ({ freq: s.freq, gainDb: s.gainDb, q: s.q })),
      })
    );

    const res = await fetch("/api/mic/diag-capture", { method: "POST", body: form });
    if (!res.ok) throw new Error("진단 저장 실패");
    const rep = await res.json();
    showToast(
      `🔬 진단 저장 완료! 원음 ${rep.raw.peak_dbfs}dB / 출력 ${rep.out.peak_dbfs}dB (클리핑 ${rep.out.over_0db_samples}샘플) — 채팅에서 분석해 달라고 해주세요!`
    );
  } catch (err) {
    showToast(`음질 진단 실패: ${err.message}`, true);
  } finally {
    els.micDiagBtn.disabled = false;
    els.micDiagBtn.textContent = "🔬 음질 진단 (5초)";
  }
}

async function startMicDiagnostic() {
  if (diagState.active) return;
  if (!state.micActive) {
    await startMic();
    if (!state.micActive) return;
  }
  if (!audio.micDiagNode) {
    showToast("이 브라우저에서는 AudioWorklet 진단을 지원하지 않습니다.", true);
    return;
  }

  diagState.active = true;
  diagState.rawChunks = [];
  diagState.outChunks = [];

  audio.micDiagNode.port.onmessage = (e) => {
    if (e.data?.raw && e.data?.out) {
      diagState.rawChunks.push(e.data.raw);
      diagState.outChunks.push(e.data.out);
    }
    if (e.data?.done) {
      finishMicDiagnostic();
    }
  };

  audio.micDiagNode.port.postMessage({ cmd: "start" });
  let secs = 5;
  els.micDiagBtn.classList.add("active");
  els.micDiagBtn.textContent = `🔬 녹음중 ${secs}초...`;
  showToast("🔬 5초간 평소처럼 노래해 주세요! (원음과 출력음을 동시에 캡처합니다)");

  diagState.interval = setInterval(() => {
    secs--;
    if (secs > 0) els.micDiagBtn.textContent = `🔬 녹음중 ${secs}초...`;
  }, 1000);

  diagState.timer = setTimeout(() => {
    audio.micDiagNode.port.postMessage({ cmd: "stop" });
  }, 5000);
}

// ---------------- Rotary Knob UI Controller ----------------

const KNOB_ARC_LEN = 188.5;

function formatKnobValue(key, val) {
  if (key === "presence") {
    const rounded = Math.round(val);
    return `${rounded > 0 ? "+" : ""}${rounded} dB`;
  }
  return `${Math.round(val)}%`;
}

function renderAllKnobs() {
  document.querySelectorAll(".knob-item").forEach((item) => {
    const key = item.dataset.knob;
    const min = Number(item.dataset.min);
    const max = Number(item.dataset.max);
    const val = Number(state.micFx[key] ?? item.dataset.default);
    const norm = Math.max(0, Math.min(1, (val - min) / (max - min)));

    const ctrl = item.querySelector(".knob-control");
    const dial = item.querySelector(".knob-dial");
    const arc = item.querySelector(".knob-arc");
    const valEl = item.querySelector(".knob-value");

    const deg = -135 + norm * 270;
    dial.style.transform = `rotate(${deg.toFixed(1)}deg)`;
    arc.style.strokeDashoffset = (KNOB_ARC_LEN * (1 - norm)).toFixed(1);
    ctrl.setAttribute("aria-valuenow", String(Math.round(val)));
    valEl.textContent = formatKnobValue(key, val);
  });
}

function setKnobValue(key, rawVal, min, max) {
  const clamped = Math.max(min, Math.min(max, Math.round(rawVal)));
  if (state.micFx[key] === clamped) return;
  state.micFx[key] = clamped;
  renderAllKnobs();
  applyMicFxParams(false);
  if (key === "gate") updateGateLedUI();
  saveMicFx();
}

function bindRotaryKnobs() {
  document.querySelectorAll(".knob-item").forEach((item) => {
    const key = item.dataset.knob;
    const min = Number(item.dataset.min);
    const max = Number(item.dataset.max);
    const defVal = Number(item.dataset.default);
    const ctrl = item.querySelector(".knob-control");

    let startY = 0;
    let startX = 0;
    let startVal = defVal;
    let dragging = false;

    ctrl.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      dragging = true;
      startY = e.clientY;
      startX = e.clientX;
      startVal = Number(state.micFx[key] ?? defVal);
      ctrl.classList.add("dragging");
      ctrl.setPointerCapture(e.pointerId);
    });

    ctrl.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      // Drag up or right increases; 150px full sweep
      const deltaPx = (startY - e.clientY) + (e.clientX - startX) * 0.45;
      const nextVal = startVal + (deltaPx / 145) * (max - min);
      setKnobValue(key, nextVal, min, max);
    });

    const endDrag = (e) => {
      if (!dragging) return;
      dragging = false;
      ctrl.classList.remove("dragging");
      try {
        ctrl.releasePointerCapture(e.pointerId);
      } catch (_) {}
    };
    ctrl.addEventListener("pointerup", endDrag);
    ctrl.addEventListener("pointercancel", endDrag);

    // Mouse wheel support
    ctrl.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const step = key === "presence" ? 1 : 4;
        const dir = e.deltaY < 0 ? 1 : -1;
        setKnobValue(key, (state.micFx[key] ?? defVal) + dir * step, min, max);
      },
      { passive: false }
    );

    // Double-click resets to default
    ctrl.addEventListener("dblclick", () => {
      setKnobValue(key, defVal, min, max);
      showToast(`${item.querySelector(".knob-label").textContent} 기본값(${formatKnobValue(key, defVal)}) 복원`);
    });

    // Keyboard arrow support
    ctrl.addEventListener("keydown", (e) => {
      const step = key === "presence" ? 1 : 5;
      if (e.key === "ArrowUp" || e.key === "ArrowRight") {
        e.preventDefault();
        setKnobValue(key, (state.micFx[key] ?? defVal) + step, min, max);
      } else if (e.key === "ArrowDown" || e.key === "ArrowLeft") {
        e.preventDefault();
        setKnobValue(key, (state.micFx[key] ?? defVal) - step, min, max);
      }
    });
  });
}

function setAudioLoading(loading, text = "오디오 불러오는 중...") {
  state.isLoadingAudio = loading;
  els.audioLoadingText.textContent = text;
  els.audioLoadingOverlay.classList.toggle("hidden", !loading);
  els.playPauseBtn.disabled = loading;
}

async function fetchAndDecode(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`오디오 다운로드 실패 (${res.status})`);
  const arr = await res.arrayBuffer();
  ensureAudioContext();
  return await audio.ctx.decodeAudioData(arr);
}

function cachePut(key, pair) {
  if (audio.cache.has(key)) audio.cache.delete(key);
  audio.cache.set(key, pair);
  while (audio.cache.size > 4) {
    const oldest = audio.cache.keys().next().value;
    audio.cache.delete(oldest);
  }
}

async function loadSongStems(songId, semitones, resumePlay = false, resumeOffset = 0, engine = state.pitchEngine) {
  const token = ++state.loadToken;
  const song = state.songs.find((s) => s.id === songId);
  const drumFlag = song?.has_drum_stem ? 1 : 0;
  const effectiveEngine = semitones === 0 ? "orig" : engine;
  const cacheKey = `${songId}:${effectiveEngine}:${drumFlag}:${semitones}`;
  const wantVocals = state.vocalVolume > 0;

  if (audio.cache.has(cacheKey)) {
    const pair = audio.cache.get(cacheKey);
    if (!wantVocals || pair.vocals) {
      audio.mrBuffer = pair.mr;
      audio.vocalBuffer = pair.vocals || null;
      state.currentPitch = semitones;
      state.pitchEngine = engine;
      state.duration = pair.vocals ? Math.min(pair.mr.duration, pair.vocals.duration) : pair.mr.duration;
      els.seekSlider.max = String(state.duration);
      els.totalTime.textContent = formatTime(state.duration);
      renderPitchControls();
      if (resumePlay) {
        startPlaybackAt(resumeOffset);
      } else {
        state.pauseOffset = resumeOffset;
        els.seekSlider.value = String(resumeOffset);
        els.currentTime.textContent = formatTime(resumeOffset);
      }
      return;
    }
  }

  const engineName = engine === "rubberband" ? "Rubber Band R2 Clean" : "Signalsmith Stretch";
  const drumLabel = drumFlag ? " · 드럼 원음 보존" : "";
  setAudioLoading(
    true,
    semitones === 0
      ? "원키 트랙 로딩 중..."
      : `${engineName}${drumLabel}로 ${formatPitch(semitones)} MR 변환 중...`
  );

  try {
    const pitchRes = await fetch(`/api/songs/${songId}/pitch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ semitones, engine, include_vocals: wantVocals }),
    });
    if (!pitchRes.ok) {
      const err = await pitchRes.json().catch(() => ({}));
      throw new Error(err.detail || "피치 변환 요청에 실패했습니다.");
    }
    const pitchData = await pitchRes.json();

    if (token !== state.loadToken) return;

    if (song) {
      song.cached_pitches = pitchData.cached_pitches;
      song.saved_pitch = semitones;
      song.pitch_engine = engine;
      if (typeof pitchData.has_drum_stem === "boolean") {
        song.has_drum_stem = pitchData.has_drum_stem;
      }
    }

    const shouldFetchVocals = Boolean(pitchData.vocals_url) && (wantVocals || semitones === 0);
    setAudioLoading(true, shouldFetchVocals ? "고음질 MR · 보컬 디코딩 중..." : "고음질 MR 디코딩 중...");

    let mrBuf = null;
    let vocBuf = null;
    if (shouldFetchVocals) {
      [mrBuf, vocBuf] = await Promise.all([
        fetchAndDecode(pitchData.mr_url),
        fetchAndDecode(pitchData.vocals_url),
      ]);
    } else {
      mrBuf = await fetchAndDecode(pitchData.mr_url);
    }

    if (token !== state.loadToken) return;

    cachePut(cacheKey, { mr: mrBuf, vocals: vocBuf });
    audio.mrBuffer = mrBuf;
    audio.vocalBuffer = vocBuf;
    state.currentPitch = semitones;
    state.pitchEngine = engine;
    state.duration = vocBuf ? Math.min(mrBuf.duration, vocBuf.duration) : mrBuf.duration;
    els.seekSlider.max = String(state.duration);
    els.totalTime.textContent = formatTime(state.duration);

    renderPitchControls();
    renderSongList();

    if (resumePlay) {
      startPlaybackAt(resumeOffset);
    } else {
      state.pauseOffset = Math.min(resumeOffset, state.duration);
      els.seekSlider.value = String(state.pauseOffset);
      els.currentTime.textContent = formatTime(state.pauseOffset);
    }
  } catch (err) {
    if (token === state.loadToken) {
      showToast(err.message || "오디오 로드 실패", true);
    }
  } finally {
    if (token === state.loadToken) {
      setAudioLoading(false);
    }
  }
}

async function ensureVocalsLoaded() {
  const song = activeSong();
  if (!song || audio.vocalBuffer || state.isLoadingVocals || state.isLoadingAudio) return;

  const songId = song.id;
  const semitones = state.currentPitch;
  const engine = state.pitchEngine;
  const drumFlag = song.has_drum_stem ? 1 : 0;
  const effectiveEngine = semitones === 0 ? "orig" : engine;
  const cacheKey = `${songId}:${effectiveEngine}:${drumFlag}:${semitones}`;

  state.isLoadingVocals = true;
  els.vocalValue.textContent = "가이드 보컬 준비 중... (~3초)";

  try {
    const res = await fetch(`/api/songs/${songId}/pitch/vocals`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ semitones, engine, include_vocals: true }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "가이드 보컬 생성 실패");
    }
    const data = await res.json();
    const vocBuf = await fetchAndDecode(data.vocals_url);

    // Ensure user hasn't switched song or key while vocals were generating
    if (state.activeSongId !== songId || state.currentPitch !== semitones || state.pitchEngine !== engine) {
      return;
    }

    audio.vocalBuffer = vocBuf;
    const cached = audio.cache.get(cacheKey);
    if (cached) {
      cached.vocals = vocBuf;
    } else if (audio.mrBuffer) {
      cachePut(cacheKey, { mr: audio.mrBuffer, vocals: vocBuf });
    }

    if (state.isPlaying && state.vocalVolume > 0) {
      hotAttachVocalSource();
    }
  } catch (err) {
    showToast(err.message || "가이드 보컬 로드 실패", true);
  } finally {
    state.isLoadingVocals = false;
    updateMixerLabels();
  }
}

async function selectSong(songId) {
  const song = state.songs.find((s) => s.id === songId);
  if (!song) return;
  if (song.status !== "ready") {
    showToast("아직 AI 음원 분리가 진행 중입니다.");
    return;
  }

  ensureAudioContext();
  pausePlayback();
  clearLoop();

  state.activeSongId = song.id;
  state.currentPitch = song.saved_pitch || 0;
  state.pitchEngine = song.pitch_engine || "signalsmith";
  state.vocalVolume = Number.isFinite(song.vocal_volume) ? song.vocal_volume : 0.0;
  state.mrVolume = Number.isFinite(song.mr_volume) ? song.mr_volume : 1.0;
  state.pauseOffset = 0;

  els.pitchEngineSelect.value = state.pitchEngine;

  // Update Mixer UI
  els.vocalSlider.value = String(Math.round(state.vocalVolume * 100));
  els.mrSlider.value = String(Math.round(state.mrVolume * 100));
  updateMixerLabels();
  applyGainValues();

  // Update Player Header (prefer clean audio-recognized title & artist)
  els.playerEmpty.classList.add("hidden");
  els.playerActive.classList.remove("hidden");
  updatePlayerTrackHeader(song, null);
  const modelLabels = {
    htdemucs: "Demucs v4 · 4-Stem",
    mdx_hq: "UVR-MDX HQ · 드럼보존",
    bs_roformer: "BS-RoFormer · 드럼보존",
  };
  els.playerModelBadge.textContent = modelLabels[song.model_key] || "AI MR";

  if (song.has_cover) {
    els.playerCover.src = `/api/songs/${song.id}/cover`;
    els.playerCover.classList.remove("hidden");
    els.playerCoverFallback.classList.add("hidden");
  } else {
    els.playerCover.classList.add("hidden");
    els.playerCoverFallback.classList.remove("hidden");
  }

  renderSongList();
  renderPitchControls();

  // Load audio stems and lyrics in parallel
  await Promise.all([
    loadSongStems(song.id, state.currentPitch, false, 0),
    loadSongLyrics(song.id, !song.has_lyrics),
  ]);
}

async function changePitch(newSemitones) {
  const song = activeSong();
  if (!song || state.isLoadingAudio) return;
  const clamped = Math.max(-8, Math.min(8, newSemitones));
  if (clamped === state.currentPitch) return;

  ensureAudioContext();
  const wasPlaying = state.isPlaying;
  const currentPos = getPlaybackTime();
  if (wasPlaying) pausePlayback();

  await loadSongStems(song.id, clamped, wasPlaying, currentPos, state.pitchEngine);
}

async function changePitchEngine(newEngine) {
  const song = activeSong();
  if (!song || state.isLoadingAudio) return;
  if (newEngine === state.pitchEngine) return;
  state.pitchEngine = newEngine;
  renderPitchControls();

  if (state.currentPitch === 0) {
    scheduleSaveSettings();
    showToast("피치 엔진 변경됨 (키 조절 시 적용됩니다)");
    return;
  }

  ensureAudioContext();
  const wasPlaying = state.isPlaying;
  const currentPos = getPlaybackTime();
  if (wasPlaying) pausePlayback();
  await loadSongStems(song.id, state.currentPitch, wasPlaying, currentPos, newEngine);
}

async function extractDrumsForActiveSong() {
  const song = activeSong();
  if (!song || state.isLoadingAudio) return;
  els.extractDrumsBtn.disabled = true;
  setAudioLoading(true, "🥁 Demucs로 드럼 스템 분리 중... (약 45초, 1회만 진행)");
  try {
    const res = await fetch(`/api/songs/${song.id}/extract-drums`, { method: "POST" });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "드럼 분리에 실패했습니다.");
    }
    const updated = await res.json();
    Object.assign(song, updated);

    // Clear in-memory decoded cache for this song so pitched stems reload with untouched drums
    for (const k of Array.from(audio.cache.keys())) {
      if (k.startsWith(`${song.id}:`)) audio.cache.delete(k);
    }

    renderPitchControls();
    showToast("🥁 드럼 원음 보존 모드 적용 완료! 이제 키를 내려도 드럼이 선명합니다.");

    const wasPlaying = state.isPlaying;
    const pos = getPlaybackTime();
    if (wasPlaying) pausePlayback();
    setAudioLoading(false);
    await loadSongStems(song.id, state.currentPitch, wasPlaying, pos, state.pitchEngine);
  } catch (err) {
    showToast(err.message, true);
    setAudioLoading(false);
  } finally {
    els.extractDrumsBtn.disabled = false;
  }
}

// ---------------- Lyrics Engine (UI) ----------------

function formatOffsetLabel(offset) {
  const rounded = Math.round(offset * 10) / 10;
  if (Math.abs(rounded) < 0.01) return "0.0s";
  return `${rounded > 0 ? "+" : ""}${rounded.toFixed(1)}s`;
}

function updateOffsetDisplay() {
  els.lyricsOffsetReset.textContent = formatOffsetLabel(state.lyricsOffset);
}

function updateReadingButtonUI() {
  const lang = state.lyrics?.language;
  if (lang === "ja") {
    els.lyricsReadingBtn.classList.remove("hidden");
    const labels = {
      romaji: "🇯🇵 발음: 로마자",
      kana: "🇯🇵 발음: 히라가나",
      off: "🇯🇵 발음: OFF",
    };
    els.lyricsReadingBtn.textContent = labels[state.readingMode] || labels.romaji;
  } else if (lang === "zh") {
    els.lyricsReadingBtn.classList.remove("hidden");
    els.lyricsReadingBtn.textContent =
      state.readingMode === "off" ? "🇨🇳 병음: OFF" : "🇨🇳 병음: ON";
  } else {
    els.lyricsReadingBtn.classList.add("hidden");
  }
}

function cycleReadingMode() {
  const lang = state.lyrics?.language;
  if (lang === "ja") {
    const order = ["romaji", "kana", "off"];
    const next = order[(order.indexOf(state.readingMode) + 1) % order.length];
    state.readingMode = next;
  } else if (lang === "zh") {
    state.readingMode = state.readingMode === "off" ? "romaji" : "off";
  } else {
    return;
  }
  localStorage.setItem("karaoke_reading_mode", state.readingMode);
  updateReadingButtonUI();
  renderLyricsView(null);
}

function updateLyricsSizeUI() {
  els.lyricsViewport.dataset.lyricSize = state.lyricsSize;
  const labels = { md: "🔤 가사: 보통", lg: "🔤 가사: 크게", xl: "🔤 가사: 특대" };
  els.lyricsSizeBtn.textContent = labels[state.lyricsSize] || labels.lg;
  els.lyricsSizeBtn.classList.toggle("active", state.lyricsSize === "xl");
}

function cycleLyricsSize() {
  const order = ["lg", "xl", "md"];
  state.lyricsSize = order[(order.indexOf(state.lyricsSize) + 1) % order.length];
  localStorage.setItem("karaoke_lyrics_size", state.lyricsSize);
  updateLyricsSizeUI();
  syncActiveLyricLine(getPlaybackTime(), true);
}

function updateLyricsModeUI() {
  const isSynced = Boolean(state.lyrics?.synced && state.lyrics?.lines?.length);
  els.lyricsModeBtn.classList.toggle("hidden", !isSynced);
  const focus = isSynced && state.lyricsViewMode === "focus";
  els.lyricsViewport.classList.toggle("karaoke-focus", focus);
  els.lyricsModeBtn.textContent = focus ? "📜 전체 가사" : "📺 노래방 뷰";
  els.lyricsModeBtn.classList.toggle("active", focus);
}

function toggleLyricsViewMode() {
  state.lyricsViewMode = state.lyricsViewMode === "focus" ? "scroll" : "focus";
  localStorage.setItem("karaoke_lyrics_view", state.lyricsViewMode);
  updateLyricsModeUI();
  syncActiveLyricLine(getPlaybackTime(), true);
}

function splitKaraokeTokens(text) {
  // Split into Latin words, individual CJK/Hangul syllables, and whitespace/punctuation
  const regex = /[A-Za-z0-9''-]+|\s+|./gu;
  return text.match(regex) || [text];
}

function tokenWeight(tok) {
  if (/^\s+$/.test(tok)) return 0.25;
  if (/^[,\.\!\?\u3001\u3002\uff0c\uff01\uff1f…~·\-()\[\]「」『』]+$/.test(tok)) return 0.35;
  if (/^[A-Za-z0-9''-]+$/.test(tok)) return Math.max(1.0, tok.length * 0.42);
  return 1.0; // Hangul / Kana / Kanzi syllable
}

function buildLineKaraokeTiming(line, nextTime, songDuration) {
  const start = line.time ?? 0;
  const fallbackEnd = songDuration > start + 1 ? songDuration : start + 4.5;
  const gap = nextTime !== null && nextTime > start ? nextTime - start : fallbackEnd - start;

  // Case 1: True syllable/word-level karaoke timestamps (Kugou KRC / NetEase YRC / Enhanced LRC)
  if (Array.isArray(line.words) && line.words.length >= 2) {
    const tokens = [];
    for (let i = 0; i < line.words.length; i++) {
      const w = line.words[i];
      const wStart = w.time;
      let wEnd;
      if (Number.isFinite(w.end) && w.end > wStart) {
        wEnd = w.end;
      } else {
        const wNext = i + 1 < line.words.length ? line.words[i + 1].time : start + Math.min(gap * 0.94, 5.5);
        wEnd = Math.max(wStart + 0.05, wNext);
      }
      tokens.push({ text: w.text, start: wStart, end: Math.max(wStart + 0.04, wEnd), el: null });
    }
    const singEnd = Number.isFinite(line.end) ? line.end : tokens[tokens.length - 1].end;
    return { start, singEnd, gap, tokens };
  }

  // Case 2: Standard line-level LRC -> syllable-weighted natural karaoke pacing
  const rawToks = splitKaraokeTokens(line.text || "");
  const weights = rawToks.map(tokenWeight);
  const totalW = weights.reduce((a, b) => a + b, 0) || 1;

  // Estimate natural singing time so long instrumental breaks don't crawl
  const estDur = Math.max(1.5, totalW * 0.24 + 0.55);
  let singDur;
  if (gap <= estDur * 1.45) {
    singDur = Math.max(0.4, gap * 0.94);
  } else {
    singDur = Math.min(gap * 0.9, estDur * 1.25);
  }

  const tokens = [];
  let acc = 0;
  for (let i = 0; i < rawToks.length; i++) {
    const w = weights[i];
    const t0 = start + (acc / totalW) * singDur;
    acc += w;
    const t1 = start + (acc / totalW) * singDur;
    tokens.push({ text: rawToks[i], start: t0, end: Math.max(t0 + 0.04, t1), el: null });
  }
  return { start, singEnd: start + singDur, gap, tokens };
}

function renderLyricsView(loadingMessage = null) {
  state.activeLyricIdx = -1;
  state.lyricsLineEls = [];
  state.lyricsLineMeta = [];
  els.karaokeCountdown.classList.remove("is-active");

  if (loadingMessage) {
    els.lyricsBadge.textContent = "인식 중...";
    els.lyricsBadge.className = "pill pill-muted";
    els.lyricsMatchMeta.classList.add("hidden");
    els.lyricsOffsetControls.classList.add("hidden");
    els.lyricsReadingBtn.classList.add("hidden");
    els.lyricsAlignBtn.classList.add("hidden");
    els.lyricsModeBtn.classList.add("hidden");
    els.lyricsViewport.classList.remove("plain-mode", "karaoke-focus");
    els.lyricsViewport.innerHTML = `<div class="lyrics-empty"><div class="spinner"></div><p>${loadingMessage}</p></div>`;
    return;
  }

  const lyr = state.lyrics;
  const curSong = activeSong();
  if (curSong && lyr) {
    let metaChanged = false;
    if (lyr.recognized_title && curSong.recognized_title !== lyr.recognized_title) {
      curSong.recognized_title = lyr.recognized_title;
      metaChanged = true;
    }
    if (lyr.recognized_artist && curSong.recognized_artist !== lyr.recognized_artist) {
      curSong.recognized_artist = lyr.recognized_artist;
      metaChanged = true;
    }
    updatePlayerTrackHeader(curSong, lyr);
    if (metaChanged) renderSongList();
  }
  // Hide redundant match text in lyrics bar since the clean title/artist is now in the top header
  els.lyricsMatchMeta.classList.add("hidden");

  if (!lyr || !lyr.lines || lyr.lines.length === 0) {
    els.lyricsBadge.textContent = "가사 없음";
    els.lyricsBadge.className = "pill pill-muted";
    els.lyricsOffsetControls.classList.add("hidden");
    els.lyricsReadingBtn.classList.add("hidden");
    els.lyricsAlignBtn.classList.add("hidden");
    els.lyricsModeBtn.classList.add("hidden");
    els.lyricsViewport.classList.remove("karaoke-focus");
    els.lyricsViewport.classList.add("plain-mode");
    const recHint =
      lyr && lyr.recognized_title
        ? `오디오 인식 곡: <strong>${lyr.recognized_artist || ""} - ${lyr.recognized_title}</strong><br/>일치하는 싱크 가사를 찾지 못했습니다.`
        : "자동으로 일치하는 가사를 찾지 못했습니다.";
    els.lyricsViewport.innerHTML = `
      <div class="lyrics-empty">
        <p>${recHint}</p>
        <div class="lyrics-empty-actions">
          <button id="retryAutoLyricsBtn" class="btn btn-ghost btn-xs" type="button">🎧 오디오 핑거프린트 재인식</button>
          <button id="openSearchLyricsBtn" class="btn btn-primary btn-xs" type="button">🔍 가사 검색 / 직접 입력</button>
        </div>
      </div>`;
    const retryBtn = document.getElementById("retryAutoLyricsBtn");
    const openBtn = document.getElementById("openSearchLyricsBtn");
    if (retryBtn) {
      retryBtn.addEventListener("click", () => {
        if (state.activeSongId) loadSongLyrics(state.activeSongId, true, true);
      });
    }
    if (openBtn) {
      openBtn.addEventListener("click", openLyricsModal);
    }
    return;
  }

  state.lyricsOffset = Number(lyr.offset || 0);
  updateOffsetDisplay();
  updateReadingButtonUI();
  updateLyricsModeUI();

  els.lyricsAlignBtn.classList.remove("hidden");
  const langTag = { ja: " · 일본어", zh: " · 중국어", ko: " · 한국어", en: " · 영어" }[lyr.language] || "";
  if (lyr.synced) {
    if (lyr.source === "ai-vocal-align") {
      els.lyricsBadge.textContent = `🎯 AI 보컬 싱크${langTag}`;
      els.lyricsBadge.className = "pill pill-success";
    } else {
      els.lyricsBadge.textContent = lyr.word_synced ? `🎤 음절 싱크${langTag}` : `⚡ 줄 싱크${langTag}`;
      els.lyricsBadge.className = lyr.word_synced ? "pill pill-success" : "pill pill-cyan";
    }
    els.lyricsOffsetControls.classList.remove("hidden");
    els.lyricsViewport.classList.remove("plain-mode");
  } else {
    els.lyricsBadge.textContent = `일반 가사${langTag}`;
    els.lyricsBadge.className = "pill pill-accent";
    els.lyricsOffsetControls.classList.add("hidden");
    els.lyricsViewport.classList.add("plain-mode");
  }

  els.lyricsViewport.innerHTML = "";
  const frag = document.createDocumentFragment();
  const totalDur = state.duration || activeSong()?.duration || 0;

  lyr.lines.forEach((line, idx) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = lyr.synced ? "lyric-line" : "lyric-line plain";

    const mainSpan = document.createElement("span");
    mainSpan.className = "lyric-main";

    let meta = null;
    if (lyr.synced && line.time !== null) {
      const nextLine = idx + 1 < lyr.lines.length ? lyr.lines[idx + 1] : null;
      const nextTime = nextLine && nextLine.time !== null ? nextLine.time : null;
      meta = buildLineKaraokeTiming(line, nextTime, totalDur);
      for (const tok of meta.tokens) {
        const sp = document.createElement("span");
        sp.className = "k-tok";
        sp.textContent = tok.text;
        tok.el = sp;
        mainSpan.appendChild(sp);
      }
    } else {
      mainSpan.textContent = line.text;
    }
    btn.appendChild(mainSpan);

    // Optional pronunciation subtitle for Japanese (Romaji/Hiragana) and Chinese (Pinyin)
    let readingEl = null;
    if (state.readingMode !== "off") {
      let subText = null;
      if (lyr.language === "ja") {
        subText = state.readingMode === "kana" ? line.kana || line.reading : line.reading;
      } else if (lyr.language === "zh") {
        subText = line.reading;
      }
      if (subText && subText.trim() && subText.trim() !== line.text.trim()) {
        readingEl = document.createElement("span");
        readingEl.className = "lyric-reading";
        readingEl.textContent = subText;
        btn.appendChild(readingEl);
      }
    }
    if (meta) meta.readingEl = readingEl;

    if (lyr.synced && line.time !== null) {
      btn.title = `${formatTime(Math.max(0, line.time + state.lyricsOffset))}로 이동`;
      btn.addEventListener("click", () => {
        const target = Math.max(0, line.time + state.lyricsOffset);
        seekTo(target);
        if (!state.isPlaying && audio.mrBuffer) {
          startPlaybackAt(target);
        }
      });
    }
    state.lyricsLineEls.push(btn);
    state.lyricsLineMeta.push(meta);
    frag.appendChild(btn);
  });
  els.lyricsViewport.appendChild(frag);
  els.lyricsViewport.scrollTop = 0;
  syncActiveLyricLine(getPlaybackTime(), true);
}

function updateKaraokeCountdown(effectiveTime, activeIdx) {
  const lyr = state.lyrics;
  if (!lyr || !lyr.synced || !lyr.lines.length) {
    els.karaokeCountdown.classList.remove("is-active");
    return;
  }

  const nextIdx = activeIdx + 1;
  const nextLine = nextIdx < lyr.lines.length ? lyr.lines[nextIdx] : null;
  if (!nextLine || nextLine.time === null) {
    els.karaokeCountdown.classList.remove("is-active");
    return;
  }

  const timeUntilNext = nextLine.time - effectiveTime;
  const isIntro = activeIdx === -1 && nextLine.time >= 4.5;
  const curMeta = activeIdx >= 0 ? state.lyricsLineMeta[activeIdx] : null;
  // Measure TRUE silence gap AFTER the current line finishes singing (not start-to-start gap!)
  const silenceGap = curMeta ? nextLine.time - curMeta.singEnd : 0;
  const isInterlude =
    curMeta && silenceGap >= 6.5 && effectiveTime >= curMeta.singEnd + 1.0;

  if ((isIntro || isInterlude) && timeUntilNext > 0.1 && timeUntilNext <= 4.0) {
    els.karaokeCountdown.classList.add("is-active");
    els.countdownLabel.textContent = isIntro ? "전주" : "간주";
    els.countdownNextPreview.textContent = nextLine.text !== "♪" ? `다음: ${nextLine.text}` : "";

    const beatsLeft = Math.ceil(timeUntilNext); // 4, 3, 2, 1
    els.karaokeCountdown.querySelectorAll(".cd-dot").forEach((dot) => {
      const n = Number(dot.dataset.cd);
      dot.classList.toggle("lit", n <= beatsLeft && beatsLeft > 1);
      dot.classList.toggle("pulse", beatsLeft === 1 && n === 1);
    });
  } else {
    els.karaokeCountdown.classList.remove("is-active");
  }
}

function updateActiveKaraokeSweep(effectiveTime, idx) {
  const meta = idx >= 0 ? state.lyricsLineMeta[idx] : null;
  if (!meta) return;

  for (const tok of meta.tokens) {
    if (!tok.el) continue;
    let pct = 0;
    if (effectiveTime >= tok.end) {
      pct = 100;
    } else if (effectiveTime > tok.start) {
      pct = ((effectiveTime - tok.start) / (tok.end - tok.start)) * 100;
    }
    tok.el.style.setProperty("--p", `${pct.toFixed(1)}%`);
  }

  if (meta.readingEl) {
    const dur = Math.max(0.2, meta.singEnd - meta.start);
    const rPct = Math.max(0, Math.min(100, ((effectiveTime - meta.start) / dur) * 100));
    meta.readingEl.style.setProperty("--rp", `${rPct.toFixed(1)}%`);
  }
}

function syncActiveLyricLine(playbackTime, forceScroll = false) {
  const lyr = state.lyrics;
  if (!lyr || !lyr.synced || !lyr.lines.length) return;

  const effectiveTime = playbackTime - state.lyricsOffset;

  let nextIdx = -1;
  for (let i = 0; i < lyr.lines.length; i++) {
    const t = lyr.lines[i].time;
    if (t !== null && t <= effectiveTime + 0.05) {
      nextIdx = i;
    } else {
      break;
    }
  }

  const lineChanged = nextIdx !== state.activeLyricIdx;
  if (lineChanged || forceScroll) {
    // Reset previous active line's token styles cleanly
    if (state.activeLyricIdx >= 0 && state.lyricsLineMeta[state.activeLyricIdx]) {
      for (const tok of state.lyricsLineMeta[state.activeLyricIdx].tokens) {
        if (tok.el) tok.el.style.removeProperty("--p");
      }
    }

    state.activeLyricIdx = nextIdx;
    const focusNextIdx = nextIdx >= 0 ? nextIdx + 1 : 0;

    for (let i = 0; i < state.lyricsLineEls.length; i++) {
      const el = state.lyricsLineEls[i];
      el.classList.toggle("active", i === nextIdx);
      el.classList.toggle("past", nextIdx >= 0 && i < nextIdx);
      el.classList.toggle("next-up", i === focusNextIdx);
    }

    if (state.lyricsViewMode !== "focus" && nextIdx >= 0 && state.lyricsLineEls[nextIdx]) {
      const activeEl = state.lyricsLineEls[nextIdx];
      const vp = els.lyricsViewport;
      const targetTop = activeEl.offsetTop - vp.clientHeight / 2 + activeEl.clientHeight / 2;
      vp.scrollTo({ top: Math.max(0, targetTop), behavior: forceScroll ? "auto" : "smooth" });
    }
  }

  // Smooth 60fps per-syllable sweep on active line + intro/interlude countdown
  updateActiveKaraokeSweep(effectiveTime, nextIdx);
  updateKaraokeCountdown(effectiveTime, nextIdx);
}

async function loadSongLyrics(songId, tryAutoIfMissing = false, forceAuto = false) {
  renderLyricsView("싱크 가사 불러오는 중...");
  try {
    let lyr = null;
    if (!forceAuto) {
      const res = await fetch(`/api/songs/${songId}/lyrics`);
      if (res.ok) lyr = await res.json();
    }

    if (
      state.activeSongId === songId &&
      (forceAuto || (tryAutoIfMissing && (!lyr || !lyr.lines || lyr.lines.length === 0)))
    ) {
      renderLyricsView("🎧 오디오 핑거프린트로 정확한 원곡을 인식하고 가사를 찾는 중...");
      const autoRes = await fetch(`/api/songs/${songId}/lyrics/auto`, { method: "POST" });
      if (autoRes.ok) {
        lyr = await autoRes.json();
        if (lyr.lines && lyr.lines.length > 0) {
          const rec = lyr.recognized_title
            ? ` (${lyr.recognized_artist ? lyr.recognized_artist + " - " : ""}${lyr.recognized_title})`
            : "";
          showToast(
            lyr.synced
              ? `✨ 싱크 가사를 찾았습니다!${rec}`
              : `가사를 찾았습니다.${rec}`
          );
        } else if (lyr.recognized_title) {
          showToast(`곡은 인식(${lyr.recognized_artist} - ${lyr.recognized_title})했지만 가사가 없습니다.`);
        }
      }
    }

    if (state.activeSongId !== songId) return;
    state.lyrics = lyr;
    renderLyricsView(null);
  } catch (_) {
    if (state.activeSongId === songId) {
      state.lyrics = null;
      renderLyricsView(null);
    }
  }
}

async function runAiVocalAlign() {
  const song = activeSong();
  if (!song || !state.lyrics?.lines?.length) return;
  const songId = song.id;
  els.lyricsAlignBtn.disabled = true;
  renderLyricsView("🎯 실제 보컬 음성에 가사를 AI로 정밀 정렬 중... (약 6~15초)");
  try {
    const res = await fetch(`/api/songs/${songId}/lyrics/align`, { method: "POST" });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "AI 보컬 싱크 정렬 실패");
    }
    const aligned = await res.json();
    if (state.activeSongId !== songId) return;
    state.lyrics = aligned;
    renderLyricsView(null);
    showToast("🎯 실제 보컬 음성에 맞춰 정밀 싱크를 완료했습니다!");
  } catch (err) {
    showToast(err.message || "AI 보컬 정렬 실패", true);
    if (state.activeSongId === songId) renderLyricsView(null);
  } finally {
    els.lyricsAlignBtn.disabled = false;
  }
}

function adjustLyricsOffset(newOffset) {
  const song = activeSong();
  if (!song || !state.lyrics || !state.lyrics.synced) return;

  const clamped = Math.max(-60, Math.min(60, Math.round(newOffset * 10) / 10));
  state.lyricsOffset = clamped;
  state.lyrics.offset = clamped;
  updateOffsetDisplay();
  syncActiveLyricLine(getPlaybackTime(), false);

  clearTimeout(state.offsetTimer);
  state.offsetTimer = setTimeout(async () => {
    try {
      await fetch(`/api/songs/${song.id}/lyrics/offset`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ offset: clamped }),
      });
    } catch (_) {}
  }, 350);
}

function updateWebSearchLink(query) {
  const q = `${(query || "").trim()} 가사 lyrics`.trim();
  els.lyricsWebSearchLink.href = `https://www.google.com/search?q=${encodeURIComponent(q)}`;
}

function openLyricsModal() {
  const song = activeSong();
  if (!song) return;
  const prefTitle = state.lyrics?.recognized_title || song.recognized_title || song.title;
  const prefArtist =
    state.lyrics?.recognized_artist ||
    song.recognized_artist ||
    (song.artist !== "URL Import" && song.artist !== "Local Audio" ? song.artist : "");
  const initialQuery = `${prefTitle} ${prefArtist}`.trim();
  els.lyricsSearchInput.value = initialQuery;
  updateWebSearchLink(initialQuery);
  els.lyricsManualInput.value = state.lyrics?.raw_lrc || "";
  els.lyricsSearchResults.innerHTML = `<p class="hint">LRCLIB · NetEase · Kugou · Genie(한국) · Genius 5개 DB를 동시에 검색합니다.</p>`;
  els.lyricsModal.classList.remove("hidden");
  // Automatically search right away for convenience
  searchLyricsModal(initialQuery);
}

function closeLyricsModal() {
  els.lyricsModal.classList.add("hidden");
}

async function searchLyricsModal(query) {
  const q = (query || "").trim();
  if (!q) return;
  updateWebSearchLink(q);
  els.lyricsSearchBtn.disabled = true;
  els.lyricsSearchResults.innerHTML = `<div class="lyrics-empty"><div class="spinner"></div><p>LRCLIB · NetEase · Kugou · Genie · Genius 통합 검색 중...</p></div>`;

  try {
    const res = await fetch(`/api/lyrics/search?q=${encodeURIComponent(q)}`);
    if (!res.ok) throw new Error("가사 검색 실패");
    const data = await res.json();
    const results = data.results || [];

    if (!results.length) {
      els.lyricsSearchResults.innerHTML = `<p class="hint">4개 DB에서 검색 결과가 없습니다. 아래 '웹에서 가사 직접 검색'으로 복사 후 '직접 입력' 탭에 붙여넣어 보세요.</p>`;
      return;
    }

    els.lyricsSearchResults.innerHTML = "";
    for (const item of results) {
      const row = document.createElement("div");
      row.className = "lyrics-result-item";

      const meta = document.createElement("div");
      meta.className = "lyrics-result-meta";

      const title = document.createElement("div");
      title.className = "lyrics-result-title";
      title.textContent = item.title || "(제목 없음)";

      const sub = document.createElement("div");
      sub.className = "lyrics-result-sub";
      const dur = item.duration > 0 ? ` · ${formatTime(item.duration)}` : "";
      const prov = item.provider ? `[${item.provider}] ` : "";
      const badge = item.has_word_sync
        ? "🎤 음절 싱크 (노래방)"
        : item.has_synced
        ? "⚡ 줄 싱크"
        : "일반 가사";
      sub.textContent = `${prov}${item.artist}${dur} · ${badge}`;

      meta.appendChild(title);
      meta.appendChild(sub);

      const applyBtn = document.createElement("button");
      applyBtn.type = "button";
      applyBtn.className = "btn btn-primary btn-xs";
      applyBtn.textContent = "적용";
      applyBtn.addEventListener("click", async () => {
        await saveLyricsToSong({
          raw_text: item.synced_lyrics || item.plain_lyrics,
          matched_title: item.title,
          matched_artist: item.artist,
          source: (item.provider || "lrclib").toLowerCase(),
        });
        closeLyricsModal();
      });

      row.appendChild(meta);
      row.appendChild(applyBtn);
      els.lyricsSearchResults.appendChild(row);
    }
  } catch (err) {
    els.lyricsSearchResults.innerHTML = `<p class="hint">${err.message}</p>`;
  } finally {
    els.lyricsSearchBtn.disabled = false;
  }
}

async function saveLyricsToSong(payload, autoAlignIfPlain = true) {
  const song = activeSong();
  if (!song) return;
  try {
    const res = await fetch(`/api/songs/${song.id}/lyrics`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error("가사 저장 실패");
    state.lyrics = await res.json();
    renderLyricsView(null);
    if (autoAlignIfPlain && state.lyrics.lines?.length > 0 && !state.lyrics.synced) {
      showToast("일반 가사 저장됨 → AI 보컬 싱크 자동 정렬을 시작합니다!");
      await runAiVocalAlign();
    } else {
      showToast(state.lyrics.synced ? "싱크 가사가 적용되었습니다." : "가사가 저장되었습니다.");
    }
  } catch (err) {
    showToast(err.message, true);
  }
}

// ---------------- Loop A-B ----------------

function clearLoop() {
  state.loopA = null;
  state.loopB = null;
  els.loopBtn.classList.remove("active");
  els.loopBtn.textContent = "A-B 반복";
  els.loopRegion.classList.add("hidden");
}

function cycleLoop() {
  if (!audio.mrBuffer) return;
  const now = getPlaybackTime();

  if (state.loopA === null) {
    state.loopA = now;
    els.loopBtn.classList.add("active");
    els.loopBtn.textContent = `A: ${formatTime(now)} · B지정`;
  } else if (state.loopB === null) {
    if (now <= state.loopA + 0.5) {
      showToast("B 지점은 A 지점보다 뒤에 있어야 합니다.");
      return;
    }
    state.loopB = now;
    els.loopBtn.textContent = `반복 ${formatTime(state.loopA)}–${formatTime(state.loopB)}`;
    const leftPct = (state.loopA / state.duration) * 100;
    const widthPct = ((state.loopB - state.loopA) / state.duration) * 100;
    els.loopRegion.style.left = `${leftPct}%`;
    els.loopRegion.style.width = `${widthPct}%`;
    els.loopRegion.classList.remove("hidden");
    seekTo(state.loopA);
  } else {
    clearLoop();
  }
}

// ---------------- UI Rendering ----------------

function updatePlayButtonUI() {
  els.playIcon.classList.toggle("hidden", state.isPlaying);
  els.pauseIcon.classList.toggle("hidden", !state.isPlaying);
}

function updateMixerLabels() {
  const vPct = Math.round(state.vocalVolume * 100);
  const mPct = Math.round(state.mrVolume * 100);
  let vTag = `${vPct}%`;
  if (vPct === 0) vTag = "0% (완전 MR)";
  else if (vPct <= 35) vTag = `${vPct}% (가이드)`;
  else if (vPct === 100) vTag = "100% (원곡)";
  els.vocalValue.textContent = vTag;
  els.mrValue.textContent = `${mPct}%`;
}

function scheduleSaveSettings() {
  const song = activeSong();
  if (!song) return;
  clearTimeout(state.settingsTimer);
  state.settingsTimer = setTimeout(async () => {
    try {
      await fetch(`/api/songs/${song.id}/settings`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          vocal_volume: state.vocalVolume,
          mr_volume: state.mrVolume,
          saved_pitch: state.currentPitch,
          pitch_engine: state.pitchEngine,
        }),
      });
    } catch (_) {}
  }, 450);
}

function renderPitchControls() {
  const song = activeSong();
  const label = formatPitch(state.currentPitch);
  els.pitchBigReadout.textContent = label;
  els.playerPitchStatus.textContent = label;
  els.pitchEngineSelect.value = state.pitchEngine;

  const hasDrums = Boolean(song?.has_drum_stem);
  const engineTitle =
    state.pitchEngine === "rubberband" ? "Rubber Band R2 Clean" : "Signalsmith Stretch";
  els.pitchEngineSub.textContent = hasDrums
    ? `${engineTitle} · 드럼 원음 100% 보존`
    : `${engineTitle} · MR 포먼트 필터 제거`;

  els.drumPreserveBadge.classList.toggle("hidden", !song || !hasDrums);
  els.extractDrumsBtn.classList.toggle("hidden", !song || hasDrums);

  const cached = new Set(song?.cached_pitches || [0]);
  els.pitchPills.innerHTML = "";
  for (const semi of QUICK_PITCHES) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pitch-pill";
    if (semi === state.currentPitch) btn.classList.add("active");
    if (cached.has(semi)) btn.classList.add("cached");
    btn.textContent = semi === 0 ? "0" : `${semi > 0 ? "+" : ""}${semi}`;
    btn.addEventListener("click", () => changePitch(semi));
    els.pitchPills.appendChild(btn);
  }
}

function canDeleteSong(song) {
  if (state.authMode !== "accounts") return true;
  if (!state.user) return false;
  if (state.user.role === "admin") return true;
  return Boolean(song.owner_id && song.owner_id === state.user.id);
}

function renderSongList() {
  const showScope = state.authMode === "accounts" && Boolean(state.user);
  els.libraryScopeTabs.classList.toggle("hidden", !showScope);

  const visibleSongs =
    showScope && state.libraryScope === "mine"
      ? state.songs.filter((s) => s.owner_id === state.user.id)
      : state.songs;

  els.songCount.textContent =
    showScope && state.libraryScope === "mine"
      ? `${visibleSongs.length}/${state.songs.length}`
      : String(visibleSongs.length);

  if (!visibleSongs.length) {
    const emptyMsg =
      showScope && state.libraryScope === "mine"
        ? `<div class="empty-state">
             <p>내가 추가한 곡이 아직 없습니다.</p>
             <span>위에서 곡을 추가하거나 '전체' 탭에서 친구들의 MR을 불러보세요.</span>
           </div>`
        : `<div class="empty-state">
             <p>아직 추가된 곡이 없습니다.</p>
             <span>위에서 URL을 넣거나 음원 파일을 올려 첫 리얼 MR을 만들어 보세요.</span>
           </div>`;
    els.songList.innerHTML = emptyMsg;
    return;
  }

  els.songList.innerHTML = "";
  for (const song of visibleSongs) {
    const item = document.createElement("div");
    item.className = `song-item${song.id === state.activeSongId ? " active" : ""}`;

    const thumb = document.createElement("div");
    thumb.className = "song-thumb";
    if (song.has_cover) {
      const img = document.createElement("img");
      img.src = `/api/songs/${song.id}/cover`;
      img.alt = "";
      thumb.appendChild(img);
    } else {
      thumb.textContent = song.source_type === "url" ? "🔗" : "🎵";
    }

    const info = document.createElement("div");
    info.className = "song-info";

    const disp = getDisplayTrackInfo(song, song.id === state.activeSongId ? state.lyrics : null);
    const title = document.createElement("div");
    title.className = "song-title";
    title.textContent = disp.title;

    const sub = document.createElement("div");
    sub.className = "song-sub";
    const dur = song.duration > 0 ? ` · ${formatTime(song.duration)}` : "";
    sub.textContent = `${disp.artist}${dur}`;
    if (showScope && song.owner_name) {
      const ownerSpan = document.createElement("span");
      ownerSpan.className = "song-owner-tag";
      ownerSpan.textContent = ` · ${song.owner_name}`;
      sub.appendChild(ownerSpan);
    }

    info.appendChild(title);
    info.appendChild(sub);

    if (song.status !== "ready" && song.status !== "error") {
      const bar = document.createElement("div");
      bar.className = "song-progress-bar";
      const fill = document.createElement("div");
      fill.className = "song-progress-fill";
      fill.style.width = `${Math.max(8, song.progress || 10)}%`;
      bar.appendChild(fill);

      const st = document.createElement("div");
      st.className = "song-status-text";
      st.textContent = song.status_message || "처리 중...";

      info.appendChild(bar);
      info.appendChild(st);
    } else if (song.status === "error") {
      const st = document.createElement("div");
      st.className = "song-status-text error";
      st.textContent = song.error_message || song.status_message || "오류 발생";
      info.appendChild(st);
    }

    const right = document.createElement("div");
    right.className = "song-right";

    if (song.status === "ready") {
      const keyTag = document.createElement("span");
      keyTag.className = "key-tag";
      keyTag.textContent = song.saved_pitch === 0 ? "원키" : `${song.saved_pitch > 0 ? "+" : ""}${song.saved_pitch}`;
      right.appendChild(keyTag);
    }

    if (canDeleteSong(song)) {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "del-btn";
      delBtn.title = "곡 삭제";
      delBtn.textContent = "✕";
      delBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        if (!confirm(`'${disp.title}'을(를) 보관함에서 삭제할까요?`)) return;
        await deleteSong(song.id);
      });
      right.appendChild(delBtn);
    }

    item.appendChild(thumb);
    item.appendChild(info);
    item.appendChild(right);

    item.addEventListener("click", () => selectSong(song.id));
    els.songList.appendChild(item);
  }
}

// ---------------- API Actions ----------------

async function loadSystemInfo() {
  try {
    const res = await fetch("/api/system");
    if (!res.ok) return;
    state.system = await res.json();
    if (state.system.cloud_mode) {
      els.deviceBadge.textContent = "☁️ Cloud GPU";
      els.deviceBadge.className = "pill pill-accent";
    } else if (state.system.mps_available) {
      els.deviceBadge.textContent = "⚡ Apple M4 MPS";
      els.deviceBadge.className = "pill pill-cyan";
    } else {
      els.deviceBadge.textContent = "💻 Local Engine";
      els.deviceBadge.className = "pill pill-muted";
    }
    renderNetworkModalUrls();
  } catch (_) {}
}

function renderNetworkModalUrls() {
  const urls = [];
  const pubUrl = state.system?.network?.public_url;
  if (state.system?.cloud_mode) {
    urls.push(window.location.origin);
  } else if (state.system?.network?.urls) {
    urls.push(...state.system.network.urls);
  }
  if (!urls.length) return;
  els.networkUrlList.innerHTML = "";
  for (const url of urls) {
    const isPub = Boolean((pubUrl && url === pubUrl) || state.system?.cloud_mode);
    const row = document.createElement("div");
    row.className = `url-item${isPub ? " public-url" : ""}`;

    const meta = document.createElement("div");
    meta.className = "url-meta";
    if (isPub) {
      const tag = document.createElement("span");
      tag.className = "url-tag";
      tag.textContent = state.system?.cloud_mode
        ? "🌐 친구 공유 주소 (HTTPS · 어디서나 접속)"
        : "🌐 외부 접속 (5G/LTE · 어디서나 HTTPS)";
      meta.appendChild(tag);
    }
    const code = document.createElement("code");
    code.textContent = url;
    meta.appendChild(code);

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn btn-ghost";
    copyBtn.textContent = "복사";
    copyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(url);
        showToast(`주소 복사됨: ${url}`);
      } catch (_) {
        showToast("복사에 실패했습니다. 직접 선택해 복사해 주세요.", true);
      }
    });
    row.appendChild(meta);
    row.appendChild(copyBtn);
    els.networkUrlList.appendChild(row);
  }
}

function setAuthOverlayTab(tab) {
  document.querySelectorAll(".auth-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.authTab === tab);
  });
  els.accountLoginForm.classList.toggle("hidden", tab !== "login");
  els.accountRegisterForm.classList.toggle("hidden", tab !== "register");
  els.loginErrorText.classList.add("hidden");
  els.regErrorText.classList.add("hidden");
  if (tab === "login") els.loginUsername.focus();
  else els.regInviteCode.focus();
}

function showAuthOverlay() {
  const isAccounts = state.authMode === "accounts";
  els.pinLockForm.classList.toggle("hidden", isAccounts);
  els.authAccountCard.classList.toggle("hidden", !isAccounts);
  els.pinLockOverlay.classList.remove("hidden");
  if (isAccounts) {
    setAuthOverlayTab("login");
  } else {
    els.pinInput.focus();
  }
}

function updateAuthUI() {
  const isAccounts = state.authMode === "accounts";
  const authRequired = state.authMode !== "none";
  els.logoutBtn.classList.toggle("hidden", !authRequired);
  els.logoutBtn.textContent = isAccounts ? "로그아웃" : "🔒 잠금";
  els.logoutBtn.title = isAccounts ? "로그아웃" : "세션 잠그기";

  if (isAccounts && state.user) {
    const badgePrefix = state.user.role === "admin" ? "👑 " : "👤 ";
    els.userBadge.textContent = `${badgePrefix}${state.user.display_name || state.user.username}`;
    els.userBadge.classList.remove("hidden");
  } else {
    els.userBadge.classList.add("hidden");
  }
}

async function checkAuthGate() {
  try {
    const res = await fetch("/api/auth/status");
    if (!res.ok) return true;
    const data = await res.json();
    state.authMode = data.mode || (data.auth_required ? "pin" : "none");
    state.user = data.user || null;
    updateAuthUI();
    if (data.auth_required && !data.authenticated) {
      showAuthOverlay();
      return false;
    }
    els.pinLockOverlay.classList.add("hidden");
    return true;
  } catch (_) {
    return true;
  }
}

async function submitPinLogin(pin) {
  els.pinSubmitBtn.disabled = true;
  els.pinErrorText.classList.add("hidden");
  try {
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pin }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      els.pinErrorText.textContent = err.detail || "비밀번호가 일치하지 않습니다.";
      els.pinErrorText.classList.remove("hidden");
      els.pinInput.select();
      return;
    }
    els.pinInput.value = "";
    els.pinLockOverlay.classList.add("hidden");
    updateAuthUI();
    await Promise.all([loadSystemInfo(), fetchSongs(), loadSavedAfsProfile()]);
    showToast("🔓 인증 완료! MR Studio에 오신 걸 환영합니다.");
  } finally {
    els.pinSubmitBtn.disabled = false;
  }
}

async function submitAccountLogin() {
  const username = els.loginUsername.value.trim();
  const password = els.loginPassword.value;
  if (!username || !password) return;
  els.loginSubmitBtn.disabled = true;
  els.loginErrorText.classList.add("hidden");
  try {
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      els.loginErrorText.textContent = data.detail || "아이디 또는 비밀번호가 일치하지 않습니다.";
      els.loginErrorText.classList.remove("hidden");
      return;
    }
    state.user = data.user || null;
    els.loginPassword.value = "";
    els.pinLockOverlay.classList.add("hidden");
    updateAuthUI();
    await Promise.all([loadSystemInfo(), fetchSongs(), loadSavedAfsProfile()]);
    showToast(`🎤 환영합니다, ${state.user?.display_name || username}님!`);
  } finally {
    els.loginSubmitBtn.disabled = false;
  }
}

async function submitAccountRegister() {
  const invite_code = els.regInviteCode.value.trim();
  const username = els.regUsername.value.trim();
  const display_name = els.regDisplayName.value.trim() || username;
  const password = els.regPassword.value;
  if (!invite_code || !username || !password) return;

  els.registerSubmitBtn.disabled = true;
  els.regErrorText.classList.add("hidden");
  try {
    const res = await fetch("/api/auth/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ invite_code, username, display_name, password }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      els.regErrorText.textContent = data.detail || "가입에 실패했습니다.";
      els.regErrorText.classList.remove("hidden");
      return;
    }
    state.user = data.user || null;
    els.regPassword.value = "";
    els.pinLockOverlay.classList.add("hidden");
    updateAuthUI();
    await Promise.all([loadSystemInfo(), fetchSongs(), loadSavedAfsProfile()]);
    showToast(`✨ 가입 완료! 환영합니다, ${state.user?.display_name || display_name}님!`);
  } finally {
    els.registerSubmitBtn.disabled = false;
  }
}

async function fetchSongs() {
  try {
    const res = await fetch("/api/songs");
    if (!res.ok) return;
    const prevById = new Map(state.songs.map((s) => [s.id, s]));
    const nextSongs = await res.json();

    // Notify when a processing song completes
    for (const s of nextSongs) {
      const prev = prevById.get(s.id);
      if (prev && prev.status !== "ready" && s.status === "ready") {
        showToast(`✨ '${s.title}' 리얼 MR 완성!`);
      } else if (prev && prev.status !== "error" && s.status === "error") {
        showToast(`오류: ${s.error_message || s.title}`, true);
      }
    }

    state.songs = nextSongs;
    renderSongList();

    const hasActiveJob = state.songs.some((s) =>
      ["queued", "downloading", "separating", "encoding"].includes(s.status)
    );
    if (hasActiveJob) {
      ensurePolling();
    } else {
      stopPolling();
    }
  } catch (_) {}
}

function ensurePolling() {
  if (state.pollTimer) return;
  state.pollTimer = setInterval(fetchSongs, 2000);
}

function stopPolling() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

async function importFromUrl(url) {
  els.urlSubmitBtn.disabled = true;
  try {
    const res = await fetch("/api/songs/import-url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        model_key: els.modelSelect.value,
      }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "URL 요청 실패");
    }
    els.urlInput.value = "";
    showToast("URL 추출 및 AI MR 분리를 시작했습니다.");
    await fetchSongs();
    ensurePolling();
  } catch (err) {
    showToast(err.message, true);
  } finally {
    els.urlSubmitBtn.disabled = false;
  }
}

async function uploadFile(file) {
  const form = new FormData();
  form.append("file", file);
  form.append("model_key", els.modelSelect.value);

  showToast(`'${file.name}' 업로드 중...`);
  try {
    const res = await fetch("/api/songs/upload", {
      method: "POST",
      body: form,
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "파일 업로드 실패");
    }
    showToast("업로드 완료! AI MR 분리를 시작합니다.");
    await fetchSongs();
    ensurePolling();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function deleteSong(songId) {
  try {
    const res = await fetch(`/api/songs/${songId}`, { method: "DELETE" });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "삭제 실패");
    }

    if (state.activeSongId === songId) {
      pausePlayback();
      clearLoop();
      state.activeSongId = null;
      audio.mrBuffer = null;
      audio.vocalBuffer = null;
      els.playerActive.classList.add("hidden");
      els.playerEmpty.classList.remove("hidden");
    }
    await fetchSongs();
    showToast("보관함에서 삭제했습니다.");
  } catch (err) {
    showToast(err.message, true);
  }
}

// ---------------- Visualizer & Animation Loop ----------------

const visCtx = els.visualizerCanvas.getContext("2d");
const freqBins = new Uint8Array(64);
const micTimeBins = new Uint8Array(256);

function renderLoop() {
  requestAnimationFrame(renderLoop);

  // Sync timeline, lyrics & handle A-B Loop
  if (state.isPlaying && !state.isSeeking) {
    const now = getPlaybackTime();
    if (state.loopA !== null && state.loopB !== null && now >= state.loopB) {
      startPlaybackAt(state.loopA);
    } else {
      els.currentTime.textContent = formatTime(now);
      els.seekSlider.value = String(now);
      syncActiveLyricLine(now, false);
    }
  }

  // Update live Mic VU meter
  if (state.micActive && audio.micMeterAnalyser) {
    audio.micMeterAnalyser.getByteTimeDomainData(micTimeBins);
    let sumSq = 0;
    for (let i = 0; i < micTimeBins.length; i++) {
      const v = (micTimeBins[i] - 128) / 128;
      sumSq += v * v;
    }
    const rms = Math.sqrt(sumSq / micTimeBins.length);
    // True studio logarithmic dBFS VU scale (-54dB = 0%, -22dB = 64%, -4dB = 100%)
    const db = 20 * Math.log10(Math.max(rms, 1e-5));
    const pct = rms < 0.0015 ? 0 : Math.max(0, Math.min(100, Math.round(((db + 54) / 50) * 100)));
    els.micMeterFill.style.width = `${pct}%`;
    runHowlingKillerStep();
  }

  // Draw spectrum visualizer
  const w = els.visualizerCanvas.width;
  const h = els.visualizerCanvas.height;
  visCtx.clearRect(0, 0, w, h);

  if (audio.analyser && (state.isPlaying || state.micActive)) {
    audio.analyser.getByteFrequencyData(freqBins);
  } else {
    freqBins.fill(0);
  }

  const barCount = 48;
  const gap = 4;
  const barW = (w - gap * (barCount - 1)) / barCount;
  const grad = visCtx.createLinearGradient(0, h, 0, 0);
  grad.addColorStop(0, "#7c5cff");
  grad.addColorStop(0.65, "#38bdf8");
  grad.addColorStop(1, "#22d3ee");

  visCtx.fillStyle = grad;
  for (let i = 0; i < barCount; i++) {
    const val = freqBins[i] || 0;
    const barH = Math.max(3, (val / 255) * (h - 10));
    const x = i * (barW + gap);
    const y = h - barH - 4;
    visCtx.beginPath();
    visCtx.roundRect(x, y, barW, barH, 3);
    visCtx.fill();
  }
}

// ---------------- Event Bindings ----------------

function bindEvents() {
  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document
        .querySelectorAll(".tab-panel")
        .forEach((p) => p.classList.toggle("active", p.dataset.panel === target));
    });
  });

  // URL import
  els.urlForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const url = els.urlInput.value.trim();
    if (url) importFromUrl(url);
  });

  // File upload + drag & drop
  els.fileInput.addEventListener("change", () => {
    const file = els.fileInput.files?.[0];
    if (file) {
      uploadFile(file);
      els.fileInput.value = "";
    }
  });

  ["dragenter", "dragover"].forEach((ev) => {
    els.dropZone.addEventListener(ev, (e) => {
      e.preventDefault();
      els.dropZone.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach((ev) => {
    els.dropZone.addEventListener(ev, (e) => {
      e.preventDefault();
      els.dropZone.classList.remove("dragover");
    });
  });
  els.dropZone.addEventListener("drop", (e) => {
    const file = e.dataTransfer?.files?.[0];
    if (file) uploadFile(file);
  });

  // Transport controls
  els.playPauseBtn.addEventListener("click", togglePlayPause);
  els.back10Btn.addEventListener("click", () => seekTo(getPlaybackTime() - 10));
  els.fwd10Btn.addEventListener("click", () => seekTo(getPlaybackTime() + 10));
  els.restartBtn.addEventListener("click", () => {
    seekTo(0);
    if (!state.isPlaying && audio.mrBuffer) startPlaybackAt(0);
  });
  els.loopBtn.addEventListener("click", cycleLoop);

  els.seekSlider.addEventListener("input", () => {
    state.isSeeking = true;
    els.currentTime.textContent = formatTime(Number(els.seekSlider.value));
  });
  els.seekSlider.addEventListener("change", () => {
    state.isSeeking = false;
    seekTo(Number(els.seekSlider.value));
  });

  // Pitch controls
  els.pitchEngineSelect.addEventListener("change", () =>
    changePitchEngine(els.pitchEngineSelect.value)
  );
  els.extractDrumsBtn.addEventListener("click", extractDrumsForActiveSong);
  els.pitchDownBtn.addEventListener("click", () => changePitch(state.currentPitch - 1));
  els.pitchUpBtn.addEventListener("click", () => changePitch(state.currentPitch + 1));
  els.pitchResetBtn.addEventListener("click", () => changePitch(0));

  // Mixer sliders
  els.vocalSlider.addEventListener("input", () => {
    state.vocalVolume = Number(els.vocalSlider.value) / 100;
    updateMixerLabels();
    applyGainValues();
    scheduleSaveSettings();
    if (state.vocalVolume > 0 && !audio.vocalBuffer) {
      ensureVocalsLoaded();
    }
  });

  els.mrLevelerBtn.addEventListener("click", () => {
    state.mrLeveler = !state.mrLeveler;
    localStorage.setItem("karaoke_mr_leveler", state.mrLeveler ? "on" : "off");
    updateMrLevelerUI();
    applyMrLevelerSettings(false);
    showToast(state.mrLeveler ? "🎚️ MR 볼륨 안정화 켜짐" : "MR 볼륨 안정화 꺼짐 (원본 다이나믹)");
  });

  els.mrSlider.addEventListener("input", () => {
    state.mrVolume = Number(els.mrSlider.value) / 100;
    updateMixerLabels();
    applyGainValues();
    scheduleSaveSettings();
  });

  document.querySelectorAll("[data-vocal]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pct = Number(btn.dataset.vocal);
      els.vocalSlider.value = String(pct);
      state.vocalVolume = pct / 100;
      updateMixerLabels();
      applyGainValues();
      scheduleSaveSettings();
      if (state.vocalVolume > 0 && !audio.vocalBuffer) {
        ensureVocalsLoaded();
      }
    });
  });

  // Microphone Console & Knobs
  bindRotaryKnobs();
  els.micToggleBtn.addEventListener("click", () => {
    if (state.micActive) stopMic(true);
    else startMic();
  });
  els.micDeviceSelect.addEventListener("change", () => {
    state.micDeviceId = els.micDeviceSelect.value;
    state.micDeviceLabel = getSelectedMicLabel();
    localStorage.setItem("karaoke_mic_device_id", state.micDeviceId);
    localStorage.setItem("karaoke_mic_device_label", state.micDeviceLabel);
    if (state.micActive) startMic();
  });
  els.micAfsBtn.addEventListener("click", () => {
    state.micAfs = !state.micAfs;
    localStorage.setItem("karaoke_mic_afs", state.micAfs ? "on" : "off");
    let restartedForAec = false;
    if (state.micAfs && state.micAec && !CLIENT_DEVICE.isMobile) {
      // On desktop monitor speakers, disable WebRTC call AEC so voice isn't chopped when using AFS
      state.micAec = false;
      localStorage.setItem("karaoke_mic_aec_v2", "off");
      restartedForAec = true;
    }
    applyMicAfsState(false);
    updateMicButtonsUI();
    if (restartedForAec && state.micActive) {
      startMic();
      showToast("🛡️ 하울링 킬러 ON (통화 에코제거를 자동으로 꺼서 음색을 살렸습니다)");
    } else {
      showToast(
        state.micAfs
          ? "🛡️ 노래방 하울링 킬러 ON (삐- 하울링 주파수만 실시간 자동 차단)"
          : "🛡️ 하울링 킬러 OFF"
      );
    }
  });
  els.micAfsCalBtn.addEventListener("click", startRoomCalibration);
  els.micDiagBtn.addEventListener("click", startMicDiagnostic);
  els.micAfsResetBtn.addEventListener("click", () => resetHowlingKiller(true, true));
  els.micWetOnlyBtn.addEventListener("click", () => {
    state.micWetOnly = !state.micWetOnly;
    localStorage.setItem("karaoke_mic_wet_only", state.micWetOnly ? "on" : "off");
    if (state.micWetOnly && state.micFx.reverb < 25) {
      state.micFx.reverb = 40;
      renderAllKnobs();
      saveMicFx();
    }
    applyMicFxParams(false);
    updateMicButtonsUI();
    showToast(
      state.micWetOnly
        ? "겹침 방지 ON — 원음 지연 겹침을 끄고 맑은 리버브·에코만 스피커로 출력합니다"
        : "겹침 방지 OFF — 원음 + 이펙트를 함께 출력합니다"
    );
  });
  els.micNsBtn.addEventListener("click", () => {
    state.micNs = !state.micNs;
    localStorage.setItem("karaoke_mic_ns_v2", state.micNs ? "on" : "off");
    updateMicButtonsUI();
    if (state.micActive) {
      startMic();
    } else {
      showToast(
        state.micNs
          ? "통화용 잡음필터 ON (배경소음 강할 때만 권장 · 노래 끝음이 줄어들 수 있음)"
          : "통화용 잡음필터 OFF (노래 원음 그대로 유지 · 권장)"
      );
    }
  });
  els.micAecBtn.addEventListener("click", () => {
    state.micAec = !state.micAec;
    localStorage.setItem("karaoke_mic_aec_v2", state.micAec ? "on" : "off");
    updateMicButtonsUI();
    if (state.micActive) {
      startMic();
    } else {
      showToast(
        state.micAec
          ? "통화 에코제거(AEC) ON (하울링 킬러로 안 잡힐 때 보조용 · 노래가 일부 잘릴 수 있음)"
          : "통화 에코제거(AEC) OFF (노래 원음 유지 · 권장)"
      );
    }
  });
  document.querySelectorAll("[data-mic-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const presetKey = btn.dataset.micPreset;
      const preset = MIC_PRESETS[presetKey];
      if (!preset) return;
      state.micFx = { ...preset };
      if (presetKey === "speaker" && !state.micAfs) {
        state.micAfs = true;
        localStorage.setItem("karaoke_mic_afs", "on");
        updateMicButtonsUI();
      }
      renderAllKnobs();
      applyMicFxParams(false);
      updateGateLedUI();
      saveMicFx();
      showToast(`프리셋 적용: ${btn.textContent.trim()}`);
    });
  });

  // Keyboard shortcuts (Desktop)
  window.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
    if (e.code === "Space") {
      e.preventDefault();
      togglePlayPause();
    } else if (e.code === "ArrowLeft") {
      seekTo(getPlaybackTime() - 5);
    } else if (e.code === "ArrowRight") {
      seekTo(getPlaybackTime() + 5);
    }
  });

  // Lyrics controls & modal
  els.lyricsSizeBtn.addEventListener("click", cycleLyricsSize);
  els.lyricsModeBtn.addEventListener("click", toggleLyricsViewMode);
  els.lyricsReadingBtn.addEventListener("click", cycleReadingMode);
  els.lyricsAlignBtn.addEventListener("click", runAiVocalAlign);
  els.lyricsReidentifyBtn.addEventListener("click", () => {
    if (state.activeSongId) loadSongLyrics(state.activeSongId, true, true);
  });
  els.lyricsEditBtn.addEventListener("click", openLyricsModal);
  els.lyricsCloseBtn.addEventListener("click", closeLyricsModal);
  els.lyricsBackdrop.addEventListener("click", closeLyricsModal);

  document.querySelectorAll("[data-offset-delta]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const delta = Number(btn.dataset.offsetDelta);
      adjustLyricsOffset(state.lyricsOffset + delta);
    });
  });
  els.lyricsOffsetReset.addEventListener("click", () => adjustLyricsOffset(0));

  document.querySelectorAll(".lyrics-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.ltab;
      document
        .querySelectorAll(".lyrics-tab-btn")
        .forEach((b) => b.classList.toggle("active", b === btn));
      document
        .querySelectorAll(".lyrics-tab-panel")
        .forEach((p) => p.classList.toggle("active", p.dataset.lpanel === target));
    });
  });

  els.lyricsSearchForm.addEventListener("submit", (e) => {
    e.preventDefault();
    searchLyricsModal(els.lyricsSearchInput.value);
  });

  els.lyricsManualSaveBtn.addEventListener("click", async () => {
    await saveLyricsToSong({
      raw_text: els.lyricsManualInput.value,
      source: "manual",
    });
    closeLyricsModal();
  });

  // Collapsible Advanced Settings Drawers
  const bindDrawer = (btn, drawer) => {
    if (!btn || !drawer) return;
    btn.addEventListener("click", () => {
      const willOpen = drawer.classList.contains("hidden");
      drawer.classList.toggle("hidden", !willOpen);
      btn.classList.toggle("open", willOpen);
      btn.setAttribute("aria-expanded", String(willOpen));
    });
  };
  bindDrawer(els.lyricsAdvBtn, els.lyricsAdvDrawer);
  bindDrawer(els.pitchAdvBtn, els.pitchAdvDrawer);
  bindDrawer(els.mixerAdvBtn, els.mixerAdvDrawer);
  bindDrawer(els.micAdvBtn, els.micAdvDrawer);

  // Library scope tabs (전체 / 내 보관함)
  document.querySelectorAll(".scope-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.libraryScope = btn.dataset.scope || "all";
      document
        .querySelectorAll(".scope-tab")
        .forEach((b) => b.classList.toggle("active", b === btn));
      renderSongList();
    });
  });

  // Auth Lock / Accounts / Logout
  els.pinLockForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const val = els.pinInput.value.trim();
    if (val) submitPinLogin(val);
  });

  document.querySelectorAll(".auth-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      setAuthOverlayTab(btn.dataset.authTab || "login");
    });
  });

  els.accountLoginForm.addEventListener("submit", (e) => {
    e.preventDefault();
    submitAccountLogin();
  });

  els.accountRegisterForm.addEventListener("submit", (e) => {
    e.preventDefault();
    submitAccountRegister();
  });

  els.logoutBtn.addEventListener("click", async () => {
    pausePlayback();
    stopPolling();
    await fetch("/api/auth/logout", { method: "POST" }).catch(() => {});
    state.user = null;
    state.songs = [];
    state.activeSongId = null;
    els.playerActive.classList.add("hidden");
    els.playerEmpty.classList.remove("hidden");
    renderSongList();
    updateAuthUI();
    showAuthOverlay();
  });

  // Network Modal
  const openModal = () => els.networkModal.classList.remove("hidden");
  const closeModal = () => els.networkModal.classList.add("hidden");
  els.networkBtn.addEventListener("click", openModal);
  els.networkCloseBtn.addEventListener("click", closeModal);
  els.networkBackdrop.addEventListener("click", closeModal);
}

// ---------------- Init ----------------

async function init() {
  bindEvents();
  updateLyricsSizeUI();
  updateMrLevelerUI();
  updateMicButtonsUI();
  renderAllKnobs();
  renderPitchControls();
  renderLoop();
  refreshMicDeviceList();
  const authed = await checkAuthGate();
  if (authed) {
    await Promise.all([loadSystemInfo(), fetchSongs(), loadSavedAfsProfile()]);
  }
}

init();
