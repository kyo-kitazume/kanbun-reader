(() => {
  const PAGE_MODE = document.body.dataset.pageMode === "student" ? "student" : "business";
  const IS_STUDENT_PAGE = PAGE_MODE === "student";

  const SPEEDS = [0.8, 1.0, 1.25, 1.5];
  const CHAPTER_GAP_MS = 2000; // ステップ・章の合間の余韻（2秒）
  const FONT_SIZES = ["sm", "md", "lg"];
  const FONT_LABELS = { sm: "文字：小", md: "文字：中", lg: "文字：大" };
  const THEMES = IS_STUDENT_PAGE
    ? ["kpop-light", "kpop-dark", "light", "dark"]
    : ["light", "dark"];
  const DEFAULT_THEME = IS_STUDENT_PAGE ? "kpop-light" : "light";
  const THEME_META_COLORS = {
    light: "#F7F4EC",
    dark: "#141413",
    "kpop-light": "#F6F4FB",
    "kpop-dark": "#0F0D18",
  };
  const THEME_ICONS = IS_STUDENT_PAGE
    ? { "kpop-light": "🌌", "kpop-dark": "和", light: "☾", dark: "💜" }
    : { light: "☾", dark: "☀" };
  const STEP_LABELS = {
    aruaru: "① 日常あるある",
    idiom: "② 故事成語",
    reading: "③ 読み下し文",
    modern: "④ 現代語訳",
    review: "⑤ 日常おさらい",
  };

  const STORAGE_KEY_API = "kanbun_gemini_api_key";
  const STORAGE_KEY_VOICE = `kanbun_${PAGE_MODE}_voice`;
  const STORAGE_KEY_MODEL = "kanbun_gemini_model";
  const STORAGE_KEY_PREFS = `kanbun_${PAGE_MODE}_prefs_v2`;
  const STORAGE_KEY_LAST_EP = `kanbun_${PAGE_MODE}_last_ep`;
  const STORAGE_KEY_PROGRESS = `kanbun_${PAGE_MODE}_progress_v1`;

  const MEDIA_CACHE = "kanbun-media-v1";
  const DB_NAME = "KanbunAudioCacheDB";
  const STORE_NAME = "audioBlobs";

  const state = {
    index: null,
    pageEpisodes: [],
    episode: null,
    currentIdx: -1,
    isPlaying: false,
    speedIdx: 1,
    autoSync: true,
    showOriginal: true,
    showRuby: true,
    showNotes: false,
    fontIdx: 1,
    theme: DEFAULT_THEME,
    audioSources: new Map(),
    isGenerating: false,
    isOfflineDownloading: false,
    isEpisodeOfflineSaved: false,
    gapTimerId: null,
  };

  function cancelPendingGap() {
    if (state.gapTimerId !== null) {
      clearTimeout(state.gapTimerId);
      state.gapTimerId = null;
    }
  }

  const els = {
    seriesLabel: document.getElementById("series-label"),
    episodeTitle: document.getElementById("episode-title"),
    episodeSource: document.getElementById("episode-source"),
    episodeSubtitle: document.getElementById("episode-subtitle"),
    heroCompletedPill: document.getElementById("hero-completed-pill"),
    chaptersList: document.getElementById("chapters-list"),
    sourcesBox: document.getElementById("sources-box"),
    sourcesList: document.getElementById("sources-list"),
    audio: document.getElementById("audio-el"),
    seekBar: document.getElementById("seek-bar"),
    timeCurrent: document.getElementById("time-current"),
    timeDuration: document.getElementById("time-duration"),
    nowPlaying: document.getElementById("now-playing-label"),
    btnPlay: document.getElementById("btn-play"),
    iconPlay: document.getElementById("icon-play"),
    iconPause: document.getElementById("icon-pause"),
    btnPrev: document.getElementById("btn-prev"),
    btnNext: document.getElementById("btn-next"),
    btnSpeed: document.getElementById("btn-speed"),
    btnAutoSync: document.getElementById("btn-autosync"),
    btnTheme: document.getElementById("btn-theme"),
    themeIcon: document.getElementById("theme-icon"),
    metaThemeColor: document.getElementById("meta-theme-color"),
    toggleOriginal: document.getElementById("toggle-original"),
    toggleRuby: document.getElementById("toggle-ruby"),
    toggleNotes: document.getElementById("toggle-notes"),
    btnFontSize: document.getElementById("btn-font-size"),
    btnOfflineSave: document.getElementById("btn-offline-save"),
    offlineBanner: document.getElementById("offline-banner"),
    toast: document.getElementById("celebration-toast"),
    audioStatusDot: document.getElementById("audio-status-dot"),
    // Library modal
    libraryModal: document.getElementById("library-modal"),
    libraryList: document.getElementById("library-list"),
    libraryCount: document.getElementById("library-count"),
    statCleared: document.getElementById("stat-cleared"),
    statStreak: document.getElementById("stat-streak"),
    btnOpenLibrary: document.getElementById("btn-open-library"),
    btnOpenLibraryBrand: document.getElementById("btn-open-library-brand"),
    btnCloseLibrary: document.getElementById("btn-close-library"),
    // Studio modal
    studioModal: document.getElementById("studio-modal"),
    btnOpenStudio: document.getElementById("btn-open-studio"),
    btnCloseStudio: document.getElementById("btn-close-studio"),
    inputApiKey: document.getElementById("input-api-key"),
    selectVoice: document.getElementById("select-voice"),
    selectModel: document.getElementById("select-model"),
    inputStyle: document.getElementById("input-style"),
    btnTestCh1: document.getElementById("btn-test-ch1"),
    btnGenAll: document.getElementById("btn-gen-all"),
    btnClearCache: document.getElementById("btn-clear-cache"),
    studioStatus: document.getElementById("studio-status"),
  };

  // ---------- Progress & Positive Streak (Zero network, localStorage only) ----------
  function getProgress() {
    try {
      const p = JSON.parse(localStorage.getItem(STORAGE_KEY_PROGRESS) || "{}");
      return {
        completedIds: Array.isArray(p.completedIds) ? p.completedIds : [],
        dates: Array.isArray(p.dates) ? p.dates : [],
      };
    } catch (_) {
      return { completedIds: [], dates: [] };
    }
  }

  function todayStr() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function calcStreak(dates) {
    if (!dates.length) return 0;
    const set = new Set(dates);
    let streak = 0;
    const cur = new Date();
    // 今日まだでも昨日まで続いていればカウント
    if (!set.has(todayStr())) {
      cur.setDate(cur.getDate() - 1);
    }
    while (true) {
      const key = `${cur.getFullYear()}-${String(cur.getMonth() + 1).padStart(2, "0")}-${String(cur.getDate()).padStart(2, "0")}`;
      if (!set.has(key)) break;
      streak++;
      cur.setDate(cur.getDate() - 1);
    }
    return streak;
  }

  function markEpisodeCompleted(ep) {
    const prog = getProgress();
    const isNew = !prog.completedIds.includes(ep.id);
    if (isNew) prog.completedIds.push(ep.id);
    const today = todayStr();
    if (!prog.dates.includes(today)) prog.dates.push(today);
    localStorage.setItem(STORAGE_KEY_PROGRESS, JSON.stringify(prog));

    updateProgressUI();
    const streak = calcStreak(prog.dates);
    const total = prog.completedIds.length;
    showToast(`✨ 「${ep.title}」クリア！ 通算 ${total} 作品・連続 ${streak} 日目！`);
  }

  function updateProgressUI() {
    const prog = getProgress();
    const streak = calcStreak(prog.dates);
    if (els.statCleared) {
      const doneWord = IS_STUDENT_PAGE ? "✨ クリア" : "✓ 読了";
      els.statCleared.textContent = `${doneWord} ${prog.completedIds.length} 作品`;
    }
    if (els.statStreak) {
      els.statStreak.textContent = `🔥 連続 ${streak} 日`;
    }
    if (state.episode && els.heroCompletedPill) {
      els.heroCompletedPill.hidden = !prog.completedIds.includes(state.episode.id);
    }
  }

  let toastTimer = null;
  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 4200);
  }

  // ---------- Service Worker & Online Status ----------
  function registerServiceWorker() {
    if ("serviceWorker" in navigator && location.protocol !== "file:") {
      navigator.serviceWorker.register("./sw.js", { scope: "./" }).catch((err) => {
        console.warn("SW registration failed:", err);
      });
    }
  }

  function updateOnlineBanner() {
    els.offlineBanner.hidden = navigator.onLine;
  }

  // ---------- IndexedDB Helpers ----------
  function openDB() {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        if (!req.result.objectStoreNames.contains(STORE_NAME)) {
          req.result.createObjectStore(STORE_NAME);
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  async function idbGet(key) {
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readonly");
      const req = tx.objectStore(STORE_NAME).get(key);
      req.onsuccess = () => resolve(req.result || null);
      req.onerror = () => reject(req.error);
    });
  }

  async function idbSet(key, blob) {
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).put(blob, key);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  async function idbClear() {
    const db = await openDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).clear();
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  function cacheKey(episodeId, chapterId) {
    return `${episodeId}::${chapterId}`;
  }

  // ---------- Cache Storage (Offline Episode Download) ----------
  function resolveAssetUrl(relPath) {
    return new URL(relPath, location.href).href;
  }

  async function checkEpisodeOfflineStatus(episode) {
    if (!("caches" in window) || location.protocol === "file:") {
      return false;
    }
    try {
      const cache = await caches.open(MEDIA_CACHE);
      const audioUrls = episode.chapters
        .map((c) => c.audioFile)
        .filter(Boolean)
        .map((p) => resolveAssetUrl(p));
      if (audioUrls.length === 0) return false;
      for (const u of audioUrls) {
        const hit = await cache.match(u);
        if (!hit) return false;
      }
      return true;
    } catch (_) {
      return false;
    }
  }

  async function updateOfflineButtonUI() {
    if (!state.episode) return;
    if (location.protocol === "file:" || !("caches" in window)) {
      els.btnOfflineSave.hidden = true;
      return;
    }
    els.btnOfflineSave.hidden = false;

    const allIdb =
      state.episode.chapters.length > 0 &&
      state.episode.chapters.every((c) => state.audioSources.get(c.id)?.source === "idb");

    state.isEpisodeOfflineSaved = await checkEpisodeOfflineStatus(state.episode);

    if (state.isOfflineDownloading) return;

    if (state.isEpisodeOfflineSaved || allIdb) {
      els.btnOfflineSave.classList.add("saved");
      els.btnOfflineSave.textContent = "✓ オフライン可";
    } else {
      els.btnOfflineSave.classList.remove("saved");
      els.btnOfflineSave.textContent = "📥 オフライン保存";
    }
  }

  async function toggleOfflineSave() {
    if (!state.episode || state.isOfflineDownloading) return;
    if (!("caches" in window)) return;

    const cache = await caches.open(MEDIA_CACHE);
    const ep = state.episode;

    if (state.isEpisodeOfflineSaved) {
      const ok = confirm("この回のオフライン保存音声を端末から削除しますか？");
      if (!ok) return;
      for (const ch of ep.chapters) {
        if (ch.audioFile) await cache.delete(resolveAssetUrl(ch.audioFile));
      }
      await updateOfflineButtonUI();
      return;
    }

    state.isOfflineDownloading = true;
    els.btnOfflineSave.disabled = true;
    let savedCount = 0;
    const total = ep.chapters.length;

    try {
      const epMeta = state.index?.episodes?.find((e) => e.id === ep.id);
      if (epMeta?.path) {
        const res = await fetch(resolveAssetUrl(epMeta.path));
        if (res.ok) await cache.put(resolveAssetUrl(epMeta.path), res);
      }

      for (let i = 0; i < total; i++) {
        const ch = ep.chapters[i];
        els.btnOfflineSave.textContent = `保存中 ${i + 1}/${total}...`;
        if (!ch.audioFile) continue;
        const absUrl = resolveAssetUrl(ch.audioFile);
        const res = await fetch(absUrl);
        if (!res.ok) {
          throw new Error(`音声ファイル (${ch.id}) がサーバーにまだありません。`);
        }
        await cache.put(absUrl, res);
        savedCount++;
      }

      await probeAudioSources(ep);
      showToast(`📥 全${savedCount}パート保存完了！通学中はパケット消費ゼロで聴けます`);
    } catch (err) {
      alert(`オフライン保存できませんでした：\n${err.message}`);
    } finally {
      state.isOfflineDownloading = false;
      els.btnOfflineSave.disabled = false;
      await updateOfflineButtonUI();
    }
  }

  // ---------- PCM -> WAV Encoder ----------
  function base64ToUint8Array(base64) {
    const bin = atob(base64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) {
      bytes[i] = bin.charCodeAt(i);
    }
    return bytes;
  }

  function pcmToWavBlob(pcmBytes, sampleRate = 24000) {
    const numChannels = 1;
    const bitsPerSample = 16;
    const byteRate = (sampleRate * numChannels * bitsPerSample) / 8;
    const blockAlign = (numChannels * bitsPerSample) / 8;
    const buffer = new ArrayBuffer(44 + pcmBytes.length);
    const view = new DataView(buffer);

    const writeStr = (offset, str) => {
      for (let i = 0; i < str.length; i++) {
        view.setUint8(offset + i, str.charCodeAt(i));
      }
    };

    writeStr(0, "RIFF");
    view.setUint32(4, 36 + pcmBytes.length, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, numChannels, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, byteRate, true);
    view.setUint16(32, blockAlign, true);
    view.setUint16(34, bitsPerSample, true);
    writeStr(36, "data");
    view.setUint32(40, pcmBytes.length, true);

    new Uint8Array(buffer, 44).set(pcmBytes);
    return new Blob([buffer], { type: "audio/wav" });
  }

  // ---------- Gemini TTS Browser API Call ----------
  async function generateChapterWithGemini(chapter, apiKey, voice, modelChoice, stylePrompt) {
    const models =
      modelChoice === "auto"
        ? ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]
        : [modelChoice];

    let lastError = null;

    for (const model of models) {
      const url = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent?key=${encodeURIComponent(apiKey)}`;
      const partObj = { text: chapter.speechText };
      if (stylePrompt && model.includes("3.8")) {
        partObj.speechMetadata = { style: stylePrompt };
      }
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          contents: [{ role: "user", parts: [partObj] }],
          generationConfig: {
            responseModalities: ["AUDIO"],
            speechConfig: {
              voiceConfig: {
                prebuiltVoiceConfig: { voiceName: voice },
              },
            },
          },
        }),
      });

      if (!res.ok) {
        const errText = await res.text();
        lastError = new Error(`HTTP ${res.status} (${model}): ${errText.slice(0, 200)}`);
        if (res.status === 404 && models.length > 1) continue;
        throw lastError;
      }

      const data = await res.json();
      const parts = data?.candidates?.[0]?.content?.parts || [];
      for (const part of parts) {
        const inline = part.inlineData || part.inline_data;
        if (inline && inline.data) {
          const bytes = base64ToUint8Array(inline.data);
          const mime = (inline.mimeType || inline.mime_type || "audio/L16;rate=24000").toLowerCase();
          let blob;
          if (mime.includes("wav") && bytes[0] === 0x52 && bytes[1] === 0x49) {
            blob = new Blob([bytes], { type: "audio/wav" });
          } else {
            const match = mime.match(/rate=(\d+)/);
            const rate = match ? parseInt(match[1], 10) : 24000;
            blob = pcmToWavBlob(bytes, rate);
          }
          return { blob, model };
        }
      }
      throw new Error("レスポンスに音声データが含まれていませんでした。");
    }

    throw lastError || new Error("音声生成に失敗しました。");
  }

  // ---------- Episode Loading ----------
  async function loadIndex() {
    if (location.protocol !== "file:") {
      try {
        const res = await fetch("./episodes/index.json", { cache: "no-cache" });
        if (res.ok) return await res.json();
      } catch (_) {}
    }
    if (window.__KANBUN_INDEX__) return window.__KANBUN_INDEX__;
    throw new Error("エピソード一覧を読み込めませんでした。");
  }

  async function loadEpisodeData(meta) {
    if (location.protocol !== "file:") {
      try {
        const res = await fetch(`./${meta.path}`, { cache: "no-cache" });
        if (res.ok) return await res.json();
      } catch (_) {}
    }
    if (window.__KANBUN_EPISODES__ && window.__KANBUN_EPISODES__[meta.id]) {
      return window.__KANBUN_EPISODES__[meta.id];
    }
    throw new Error(`エピソード ${meta.id} を読み込めませんでした。`);
  }

  async function probeAudioSources(episode) {
    for (const info of state.audioSources.values()) {
      if (info.source === "idb") URL.revokeObjectURL(info.url);
    }
    state.audioSources.clear();

    const mediaCache = "caches" in window && location.protocol !== "file:"
      ? await caches.open(MEDIA_CACHE).catch(() => null)
      : null;

    await Promise.all(
      episode.chapters.map(async (ch) => {
        try {
          const cachedBlob = await idbGet(cacheKey(episode.id, ch.id));
          if (cachedBlob) {
            state.audioSources.set(ch.id, {
              url: URL.createObjectURL(cachedBlob),
              source: "idb",
            });
            return;
          }
        } catch (_) {}

        if (ch.audioFile && mediaCache) {
          const absUrl = resolveAssetUrl(ch.audioFile);
          const hit = await mediaCache.match(absUrl);
          if (hit) {
            state.audioSources.set(ch.id, { url: `./${ch.audioFile}`, source: "cached-static" });
            return;
          }
        }

        // 省パケット最適化：audioReady フラグがある場合は無駄な HEAD 通信を省略
        if (ch.audioFile && location.protocol !== "file:" && navigator.onLine) {
          if (ch.audioReady === true) {
            state.audioSources.set(ch.id, { url: `./${ch.audioFile}`, source: "static" });
            return;
          }
          try {
            const head = await fetch(`./${ch.audioFile}`, { method: "HEAD", cache: "no-cache" });
            if (head.ok) {
              state.audioSources.set(ch.id, { url: `./${ch.audioFile}`, source: "static" });
            }
          } catch (_) {}
        }
      })
    );

    updateAudioReadyIndicators();
    await updateOfflineButtonUI();
  }

  function updateAudioReadyIndicators() {
    if (!state.episode) return;
    const total = state.episode.chapters.length;
    const readyCount = state.audioSources.size;
    if (els.audioStatusDot) {
      els.audioStatusDot.classList.toggle("ready", readyCount > 0);
    }

    state.episode.chapters.forEach((ch, idx) => {
      const badge = document.querySelector(`.chapter-card[data-idx="${idx}"] .chapter-play-badge`);
      if (!badge) return;
      const hasAudio = state.audioSources.has(ch.id);
      const isActive = idx === state.currentIdx;
      badge.classList.toggle("ready", hasAudio);
      if (isActive && state.isPlaying) {
        badge.textContent = "❚❚ 再生中";
      } else if (isActive) {
        badge.textContent = "▶ 一時停止";
      } else if (hasAudio) {
        badge.textContent = "▶ 再生";
      } else {
        badge.textContent = "音声未生成";
      }
    });

    if (readyCount === 0 && state.currentIdx === -1) {
      els.nowPlaying.textContent = els.studioModal
        ? "右上の「音声」から試聴・生成できます"
        : "音声を準備中です";
    } else if (state.currentIdx === -1) {
      els.nowPlaying.textContent = IS_STUDENT_PAGE
        ? "STEP 1 をタップしてスタート"
        : `準備完了（${readyCount}/${total}）— タップして再生`;
    }
  }

  // ---------- Rendering ----------
  function renderEpisode(episode) {
    cancelPendingGap();
    state.episode = episode;
    state.currentIdx = -1;
    state.isPlaying = false;
    els.audio.pause();
    els.audio.removeAttribute("src");
    els.seekBar.value = "0";
    els.timeCurrent.textContent = "0:00";
    els.timeDuration.textContent = "0:00";

    localStorage.setItem(STORAGE_KEY_LAST_EP, episode.id);

    els.seriesLabel.textContent = episode.series;
    els.episodeTitle.textContent = `${episode.episodeNumber}　${episode.title}`;
    const metaBadges = [];
    if (episode.estimatedMinutes) metaBadges.push(`約${episode.estimatedMinutes}分`);
    if (episode.partTotal && episode.partTotal > 1) {
      metaBadges.push(`第${episode.partIndex}部 / 全${episode.partTotal}部`);
    }
    els.episodeSource.textContent = metaBadges.length
      ? `${episode.source}　・　${metaBadges.join(" / ")}`
      : episode.source;
    els.episodeSubtitle.textContent = episode.subtitle;
    if (els.inputStyle) els.inputStyle.value = episode.ttsStylePrompt || "";

    const isStudent = episode.audience === "student";
    if (els.toggleNotes) els.toggleNotes.hidden = isStudent;

    if (els.selectVoice) {
      const savedVoice = localStorage.getItem(STORAGE_KEY_VOICE) || episode.defaultVoice || "Charon";
      els.selectVoice.value = savedVoice;
    }

    els.chaptersList.innerHTML = "";

    episode.chapters.forEach((ch, idx) => {
      const card = document.createElement("article");
      card.className = `chapter-card ${isStudent ? "student-card" : ""}`;
      card.dataset.idx = String(idx);
      card.dataset.id = ch.id;

      if (isStudent && ch.stepType) {
        renderStudentStepCard(card, ch);
      } else {
        renderBusinessChapterCard(card, ch);
      }

      const playTrigger = (e) => {
        if (e.target.closest("button, details, summary, a")) return;
        e.stopPropagation();
        selectAndPlayChapter(idx);
      };
      card.querySelector(".chapter-head").addEventListener("click", (e) => {
        e.stopPropagation();
        selectAndPlayChapter(idx);
      });
      const kakiBlock = card.querySelector(".kakikudashi-block");
      if (kakiBlock) kakiBlock.addEventListener("click", playTrigger);

      const notesBtn = card.querySelector(".notes-toggle");
      const notesPanel = card.querySelector(".notes-panel");
      if (notesBtn && notesPanel) {
        notesBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          const willOpen = notesPanel.hidden;
          notesPanel.hidden = !willOpen;
          notesBtn.setAttribute("aria-expanded", String(willOpen));
          notesBtn.textContent = willOpen ? "▾ 現代語訳・解説を閉じる" : "▸ 現代語訳・解説を見る";
        });
      }

      // 暗唱チェック（読み下し文ぼかし切替）
      const maskBtn = card.querySelector(".quiz-mask-btn");
      const kakiText = card.querySelector(".kakikudashi-text");
      if (maskBtn && kakiText) {
        maskBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          const willBlur = !kakiText.classList.contains("quiz-blurred");
          kakiText.classList.toggle("quiz-blurred", willBlur);
          maskBtn.classList.toggle("masked", willBlur);
          maskBtn.textContent = willBlur ? "👀 答えを見る" : "🙈 読み下しを隠す";
        });
        kakiText.addEventListener("click", (e) => {
          if (kakiText.classList.contains("quiz-blurred")) {
            e.stopPropagation();
            kakiText.classList.remove("quiz-blurred");
            maskBtn.classList.remove("masked");
            maskBtn.textContent = "🙈 読み下しを隠す";
          }
        });
      }

      els.chaptersList.appendChild(card);
    });

    const srcs = episode.groundingSources || [];
    if (srcs.length > 0) {
      els.sourcesBox.hidden = false;
      els.sourcesList.innerHTML = srcs
        .map(
          (s) =>
            `<li><a href="${escapeHtml(s.url)}" target="_blank" rel="noopener">${escapeHtml(s.title || s.url)}</a></li>`
        )
        .join("");
    } else {
      els.sourcesBox.hidden = true;
    }

    updateProgressUI();
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  function renderStudentStepCard(card, ch) {
    const stepBadge = STEP_LABELS[ch.stepType] || ch.numberLabel;
    let bodyHtml = "";

    if (ch.stepType === "idiom" && ch.idiom) {
      bodyHtml += `
        <div class="idiom-spotlight">
          <div class="idiom-kanji">${escapeHtml(ch.idiom.word)}</div>
          <div class="idiom-reading">${escapeHtml(ch.idiom.reading || "")}</div>
          ${ch.idiom.coreMeaning ? `<div class="idiom-meaning">${escapeHtml(ch.idiom.coreMeaning)}</div>` : ""}
        </div>`;
    }

    if (ch.original) {
      bodyHtml += `
        <div class="original-block">
          <span class="block-tag">原文（白文）</span>
          <p class="original-text">${escapeHtml(ch.original)}</p>
        </div>`;
    }

    if (ch.kakikudashi) {
      bodyHtml += `
        <div class="kakikudashi-block">
          <div class="block-tag-row">
            <span class="block-tag">読み下し文</span>
            <button class="quiz-mask-btn" type="button">🙈 読み下しを隠す</button>
          </div>
          <p class="kakikudashi-text">${ch.kakikudashiRuby || escapeHtml(ch.kakikudashi)}</p>
        </div>`;
    }

    if (Array.isArray(ch.glossary) && ch.glossary.length > 0) {
      const itemsHtml = ch.glossary
        .map(
          (g) =>
            `<li><span class="gloss-term">${escapeHtml(g.term)}</span>${
              g.reading ? `<span class="gloss-reading">（${escapeHtml(g.reading)}）</span>` : ""
            }<span class="gloss-meaning">${escapeHtml(g.meaning)}</span></li>`
        )
        .join("");
      bodyHtml += `
        <div class="glossary-box">
          <div class="glossary-title">📖 語句＆ドヤ顔ポイント</div>
          <ul class="glossary-list">${itemsHtml}</ul>
        </div>`;
    }

    if (ch.modern) {
      bodyHtml += `<p class="story-body">${escapeHtml(ch.modern)}</p>`;
    }

    if (ch.commentary) {
      bodyHtml += `<p class="story-body">${escapeHtml(ch.commentary)}</p>`;
    }

    if (ch.takeaway) {
      bodyHtml += `<div class="review-callout">💡 ${escapeHtml(ch.takeaway)}</div>`;
    }

    card.innerHTML = `
      <div class="chapter-head">
        <div class="chapter-meta">
          <span class="step-pill">${escapeHtml(stepBadge)}</span>
          <h2 class="chapter-title">${escapeHtml(ch.title)}</h2>
        </div>
        <button class="chapter-play-badge" type="button">確認中</button>
      </div>
      ${bodyHtml}
    `;
  }

  function renderBusinessChapterCard(card, ch) {
    const hasKanbun = Boolean(ch.original || ch.kakikudashi);
    const hasNotes = Boolean(ch.modern || ch.commentary);

    const originalHtml = ch.original
      ? `<div class="original-block">
           <span class="block-tag">原文</span>
           <p class="original-text">${escapeHtml(ch.original)}</p>
         </div>`
      : "";

    const kakikudashiHtml = ch.kakikudashi
      ? `<div class="kakikudashi-block">
           <span class="block-tag">読み下し文</span>
           <p class="kakikudashi-text">${ch.kakikudashiRuby || escapeHtml(ch.kakikudashi)}</p>
         </div>`
      : `<p class="opening-text">${escapeHtml(ch.commentary)}</p>`;

    const notesHtml =
      hasKanbun && hasNotes
        ? `<button class="notes-toggle" type="button" aria-expanded="${state.showNotes}">
             ${state.showNotes ? "▾ 現代語訳・解説を閉じる" : "▸ 現代語訳・解説を見る"}
           </button>
           <div class="notes-panel" ${state.showNotes ? "" : "hidden"}>
             ${ch.modern ? `<p><span class="notes-sublabel">現代語訳</span>${escapeHtml(ch.modern)}</p>` : ""}
             ${ch.commentary ? `<p><span class="notes-sublabel">解説</span>${escapeHtml(ch.commentary)}</p>` : ""}
             ${ch.speechText ? `<details class="script-details"><summary>音声用台本（読み校正版）を見る</summary><pre class="script-preview">${escapeHtml(ch.speechText)}</pre></details>` : ""}
           </div>`
        : "";

    card.innerHTML = `
      <div class="chapter-head">
        <div class="chapter-meta">
          <span class="chapter-num">${escapeHtml(ch.numberLabel)}</span>
          <h2 class="chapter-title">${escapeHtml(ch.title)}</h2>
        </div>
        <button class="chapter-play-badge" type="button">確認中</button>
      </div>
      ${originalHtml}
      ${kakikudashiHtml}
      ${notesHtml}
    `;
  }

  // ---------- Library / Bookshelf Modal ----------
  async function openLibrary() {
    els.libraryModal.hidden = false;
    updateProgressUI();
    await renderLibraryList();
  }

  function closeLibrary() {
    els.libraryModal.hidden = true;
  }

  async function renderLibraryList() {
    const filtered = state.pageEpisodes || [];
    const prog = getProgress();
    els.libraryList.innerHTML = "";

    if (filtered.length === 0) {
      els.libraryList.innerHTML = `<p class="modal-desc">エピソードはまだありません。</p>`;
      return;
    }

    const groups = new Map();
    for (const ep of filtered) {
      const key = ep.series || "その他";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(ep);
    }

    for (const [seriesName, items] of groups.entries()) {
      const groupEl = document.createElement("div");
      groupEl.className = "library-group";
      groupEl.innerHTML = `<h3 class="library-group-title">${escapeHtml(seriesName)}</h3>`;

      for (const meta of items) {
        const isCurrent = state.episode && state.episode.id === meta.id;
        const isDone = prog.completedIds.includes(meta.id);
        let isOffline = false;
        try {
          const epData = await loadEpisodeData(meta);
          isOffline = await checkEpisodeOfflineStatus(epData);
        } catch (_) {}

        const durTag = meta.estimatedMinutes ? `<span class="library-dur-tag">約${meta.estimatedMinutes}分</span>` : "";
        const doneTag = isDone ? `<span class="library-done-tag">✨ クリア済</span>` : "";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `library-item ${isCurrent ? "current" : ""}`;
        btn.innerHTML = `
          <div>
            <div class="library-item-title">${escapeHtml(meta.episodeNumber)}　${escapeHtml(meta.title)}</div>
            <div class="library-item-sub">${escapeHtml(meta.subtitle)}</div>
          </div>
          <div class="library-tags">
            ${durTag}
            ${doneTag}
            ${isOffline ? `<span class="library-offline-tag">✓ オフライン可</span>` : ""}
          </div>
        `;
        btn.addEventListener("click", async () => {
          closeLibrary();
          if (state.episode && state.episode.id === meta.id) return;
          const epData = await loadEpisodeData(meta);
          renderEpisode(epData);
          await probeAudioSources(epData);
        });
        groupEl.appendChild(btn);
      }

      els.libraryList.appendChild(groupEl);
    }
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ---------- Playback & Auto-Sync ----------
  async function selectAndPlayChapter(idx, autoPlay = true, forceReload = false) {
    cancelPendingGap();
    if (!state.episode) return;
    if (idx < 0 || idx >= state.episode.chapters.length) return;

    const ch = state.episode.chapters[idx];
    const audioInfo = state.audioSources.get(ch.id);

    if (!forceReload && idx === state.currentIdx && audioInfo) {
      togglePlayPause();
      return;
    }

    if (!audioInfo) {
      if (els.studioModal) {
        openStudio(`「${ch.title}」の音声がまだありません。\nAPIキーで生成するか、Macで generate_audio.py を実行してください。`);
      } else {
        showToast("このパートの音声はまだ準備中です");
      }
      return;
    }

    state.currentIdx = idx;
    els.audio.src = audioInfo.url;
    els.audio.playbackRate = SPEEDS[state.speedIdx];
    const labelPrefix = ch.stepType && STEP_LABELS[ch.stepType] ? STEP_LABELS[ch.stepType] : ch.numberLabel;
    els.nowPlaying.textContent = `${labelPrefix}　${ch.title}`;
    highlightActiveCard(idx, true);
    updateMediaSession(ch);

    if (autoPlay) {
      try {
        await els.audio.play();
      } catch (err) {
        console.warn("Play blocked:", err);
      }
    }
  }

  function highlightActiveCard(idx, shouldScroll) {
    document.querySelectorAll(".chapter-card").forEach((card, i) => {
      card.classList.toggle("active", i === idx);
    });
    if (shouldScroll && state.autoSync) {
      const target = document.querySelector(`.chapter-card[data-idx="${idx}"]`);
      if (target) {
        target.scrollIntoView({ behavior: "smooth", block: "center" });
      }
    }
    updateAudioReadyIndicators();
  }

  function togglePlayPause() {
    cancelPendingGap();
    if (!state.episode) return;
    if (state.currentIdx === -1) {
      const firstReady = state.episode.chapters.findIndex((c) => state.audioSources.has(c.id));
      if (firstReady === -1) {
        openStudio("まずは音声を生成して試聴してみましょう。");
        return;
      }
      selectAndPlayChapter(firstReady, true);
      return;
    }

    if (els.audio.paused) {
      els.audio.play().catch(() => {});
    } else {
      els.audio.pause();
    }
  }

  function findNextReadyIndex(delta) {
    if (!state.episode) return -1;
    const len = state.episode.chapters.length;
    let next = state.currentIdx + delta;
    while (next >= 0 && next < len) {
      if (state.audioSources.has(state.episode.chapters[next].id)) {
        return next;
      }
      next += delta;
    }
    return -1;
  }

  function playAdjacent(delta, fromEnded = false) {
    cancelPendingGap();
    if (!state.episode) return;
    const nextIdx = findNextReadyIndex(delta);
    if (nextIdx >= 0) {
      if (fromEnded) {
        const nextCh = state.episode.chapters[nextIdx];
        const nextLabel = nextCh.stepType && STEP_LABELS[nextCh.stepType] ? STEP_LABELS[nextCh.stepType] : nextCh.numberLabel;
        els.nowPlaying.textContent = `まもなく次へ：${nextLabel}…`;
        state.gapTimerId = setTimeout(() => {
          state.gapTimerId = null;
          selectAndPlayChapter(nextIdx, true);
        }, CHAPTER_GAP_MS);
      } else {
        selectAndPlayChapter(nextIdx, true);
      }
      return;
    }
    // 最終章を最後まで聴き終えたらクリア記録！
    if (fromEnded && delta > 0 && state.currentIdx >= 0) {
      markEpisodeCompleted(state.episode);
    }
  }

  function updateMediaSession(ch) {
    if (!("mediaSession" in navigator) || !state.episode) return;
    navigator.mediaSession.metadata = new MediaMetadata({
      title: `${ch.numberLabel} ${ch.title}`,
      artist: state.episode.series,
      album: `${state.episode.episodeNumber} ${state.episode.title}`,
    });
    navigator.mediaSession.setActionHandler("play", () => els.audio.play());
    navigator.mediaSession.setActionHandler("pause", () => els.audio.pause());
    navigator.mediaSession.setActionHandler("previoustrack", () => playAdjacent(-1));
    navigator.mediaSession.setActionHandler("nexttrack", () => playAdjacent(1));
  }

  function formatTime(sec) {
    if (!Number.isFinite(sec) || sec < 0) return "0:00";
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  // ---------- Preferences ----------
  function applyPrefs() {
    document.documentElement.dataset.theme = state.theme;
    document.documentElement.dataset.font = FONT_SIZES[state.fontIdx];
    els.themeIcon.textContent = THEME_ICONS[state.theme] || "☾";
    els.metaThemeColor.setAttribute("content", THEME_META_COLORS[state.theme] || "#F7F4EC");

    document.body.classList.toggle("hide-original", !state.showOriginal);
    document.body.classList.toggle("hide-ruby", !state.showRuby);

    els.toggleOriginal.classList.toggle("active", state.showOriginal);
    els.toggleOriginal.setAttribute("aria-pressed", String(state.showOriginal));
    els.toggleRuby.classList.toggle("active", state.showRuby);
    els.toggleRuby.setAttribute("aria-pressed", String(state.showRuby));
    if (els.toggleNotes) {
      els.toggleNotes.classList.toggle("active", state.showNotes);
      els.toggleNotes.setAttribute("aria-pressed", String(state.showNotes));
    }
    els.btnFontSize.textContent = FONT_LABELS[FONT_SIZES[state.fontIdx]];
    els.btnAutoSync.classList.toggle("active", state.autoSync);

    document.querySelectorAll(".swatch-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.themeChoice === state.theme);
    });

    localStorage.setItem(
      STORAGE_KEY_PREFS,
      JSON.stringify({
        theme: state.theme,
        fontIdx: state.fontIdx,
        showOriginal: state.showOriginal,
        showRuby: state.showRuby,
        showNotes: state.showNotes,
        autoSync: state.autoSync,
      })
    );
  }

  function loadPrefs() {
    try {
      const saved = JSON.parse(localStorage.getItem(STORAGE_KEY_PREFS) || "{}");
      if (saved.theme && THEMES.includes(saved.theme)) state.theme = saved.theme;
      if (typeof saved.fontIdx === "number") state.fontIdx = saved.fontIdx;
      if (typeof saved.showOriginal === "boolean") state.showOriginal = saved.showOriginal;
      if (typeof saved.showRuby === "boolean") state.showRuby = saved.showRuby;
      if (typeof saved.showNotes === "boolean") state.showNotes = saved.showNotes;
      if (typeof saved.autoSync === "boolean") state.autoSync = saved.autoSync;
    } catch (_) {}
    applyPrefs();
  }

  // ---------- Studio Modal Logic ----------
  function openStudio(message = "") {
    if (!els.studioModal) {
      if (message) showToast(message);
      return;
    }
    els.studioModal.hidden = false;
    if (message) setStudioStatus(message);
  }

  function closeStudio() {
    if (state.isGenerating || !els.studioModal) return;
    els.studioModal.hidden = true;
  }

  function setStudioStatus(msg) {
    if (!els.studioStatus) return;
    els.studioStatus.hidden = false;
    els.studioStatus.textContent = msg;
  }

  function setGeneratingUI(busy) {
    state.isGenerating = busy;
    els.btnTestCh1.disabled = busy;
    els.btnGenAll.disabled = busy;
    els.btnClearCache.disabled = busy;
  }

  async function runGeneration(targetChapters, playFirstAfter) {
    const apiKey = els.inputApiKey.value.trim();
    if (!apiKey) {
      setStudioStatus("Google AI Studio の無料APIキーを入力してください。");
      els.inputApiKey.focus();
      return;
    }
    const voice = els.selectVoice.value;
    const model = els.selectModel.value;
    const style = els.inputStyle.value.trim();

    localStorage.setItem(STORAGE_KEY_API, apiKey);
    localStorage.setItem(STORAGE_KEY_VOICE, voice);
    localStorage.setItem(STORAGE_KEY_MODEL, model);

    setGeneratingUI(true);
    let generatedCount = 0;

    try {
      for (let i = 0; i < targetChapters.length; i++) {
        const ch = targetChapters[i];
        setStudioStatus(`🔊 生成中 (${i + 1}/${targetChapters.length})：${ch.title}\n声: ${voice} ...`);

        const { blob, model: usedModel } = await generateChapterWithGemini(ch, apiKey, voice, model, style);
        await idbSet(cacheKey(state.episode.id, ch.id), blob);

        const old = state.audioSources.get(ch.id);
        if (old && old.source === "idb") URL.revokeObjectURL(old.url);
        state.audioSources.set(ch.id, { url: URL.createObjectURL(blob), source: "idb" });
        updateAudioReadyIndicators();
        generatedCount++;

        setStudioStatus(`✅ 完了 (${i + 1}/${targetChapters.length})：${ch.title}（${usedModel}）`);

        if (i < targetChapters.length - 1) {
          await new Promise((r) => setTimeout(r, 3000));
        }
      }

      await updateOfflineButtonUI();
      setStudioStatus(`✨ ${generatedCount}パートの音声生成が完了しました！`);

      if (playFirstAfter && targetChapters.length > 0) {
        const idx = state.episode.chapters.findIndex((c) => c.id === targetChapters[0].id);
        setGeneratingUI(false);
        closeStudio();
        if (idx >= 0) selectAndPlayChapter(idx, true, true);
        return;
      }
    } catch (err) {
      setStudioStatus(`❌ エラーが発生しました：\n${err.message}`);
    } finally {
      setGeneratingUI(false);
    }
  }

  // ---------- Event Wiring ----------
  function bindEvents() {
    window.addEventListener("online", updateOnlineBanner);
    window.addEventListener("offline", updateOnlineBanner);

    els.btnPlay.addEventListener("click", togglePlayPause);
    els.btnPrev.addEventListener("click", () => playAdjacent(-1));
    els.btnNext.addEventListener("click", () => playAdjacent(1));

    els.btnSpeed.addEventListener("click", () => {
      state.speedIdx = (state.speedIdx + 1) % SPEEDS.length;
      const rate = SPEEDS[state.speedIdx];
      els.audio.playbackRate = rate;
      els.btnSpeed.textContent = `${rate.toFixed(rate % 1 === 0 ? 1 : 2).replace(/0$/, "")}x`;
    });

    els.btnAutoSync.addEventListener("click", () => {
      state.autoSync = !state.autoSync;
      applyPrefs();
    });

    els.btnTheme.addEventListener("click", () => {
      const idx = THEMES.indexOf(state.theme);
      state.theme = THEMES[(idx + 1) % THEMES.length];
      applyPrefs();
    });

    document.querySelectorAll(".swatch-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.theme = btn.dataset.themeChoice;
        applyPrefs();
      });
    });

    document.querySelectorAll(".shelf-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        state.shelfFilter = tab.dataset.filter;
        applyPrefs();
        renderLibraryList();
      });
    });

    els.toggleOriginal.addEventListener("click", () => {
      state.showOriginal = !state.showOriginal;
      applyPrefs();
    });

    els.toggleRuby.addEventListener("click", () => {
      state.showRuby = !state.showRuby;
      applyPrefs();
    });

    if (els.toggleNotes) {
      els.toggleNotes.addEventListener("click", () => {
        state.showNotes = !state.showNotes;
        applyPrefs();
        document.querySelectorAll(".notes-panel").forEach((panel) => {
          panel.hidden = !state.showNotes;
        });
        document.querySelectorAll(".notes-toggle").forEach((btn) => {
          btn.setAttribute("aria-expanded", String(state.showNotes));
          btn.textContent = state.showNotes ? "▾ 現代語訳・解説を閉じる" : "▸ 現代語訳・解説を見る";
        });
      });
    }

    els.btnFontSize.addEventListener("click", () => {
      state.fontIdx = (state.fontIdx + 1) % FONT_SIZES.length;
      applyPrefs();
    });

    els.btnOfflineSave.addEventListener("click", toggleOfflineSave);

    els.btnOpenLibrary.addEventListener("click", openLibrary);
    els.btnOpenLibraryBrand.addEventListener("click", openLibrary);
    els.btnCloseLibrary.addEventListener("click", closeLibrary);
    els.libraryModal.addEventListener("click", (e) => {
      if (e.target === els.libraryModal) closeLibrary();
    });

    els.audio.addEventListener("play", () => {
      state.isPlaying = true;
      els.iconPlay.hidden = true;
      els.iconPause.hidden = false;
      updateAudioReadyIndicators();
    });

    els.audio.addEventListener("pause", () => {
      state.isPlaying = false;
      els.iconPlay.hidden = false;
      els.iconPause.hidden = true;
      updateAudioReadyIndicators();
    });

    els.audio.addEventListener("timeupdate", () => {
      const cur = els.audio.currentTime || 0;
      const dur = els.audio.duration || 0;
      els.timeCurrent.textContent = formatTime(cur);
      els.timeDuration.textContent = formatTime(dur);
      if (dur > 0) {
        els.seekBar.value = String(Math.round((cur / dur) * 1000));
      }
    });

    els.audio.addEventListener("ended", () => {
      playAdjacent(1, true);
    });

    els.seekBar.addEventListener("input", () => {
      const dur = els.audio.duration || 0;
      if (dur > 0) {
        els.audio.currentTime = (Number(els.seekBar.value) / 1000) * dur;
      }
    });

    if (els.studioModal && els.btnOpenStudio) {
      els.btnOpenStudio.addEventListener("click", () => openStudio());
      els.btnCloseStudio.addEventListener("click", closeStudio);
      els.studioModal.addEventListener("click", (e) => {
        if (e.target === els.studioModal) closeStudio();
      });

      els.btnTestCh1.addEventListener("click", () => {
        if (!state.episode) return;
        const target = state.episode.chapters.find((c) => c.id === "01_ch1") || state.episode.chapters[0];
        runGeneration([target], true);
      });

      els.btnGenAll.addEventListener("click", () => {
        if (!state.episode) return;
        const missing = state.episode.chapters.filter((c) => !state.audioSources.has(c.id));
        const targets = missing.length > 0 ? missing : state.episode.chapters;
        runGeneration(targets, true);
      });

      els.btnClearCache.addEventListener("click", async () => {
        await idbClear();
        await probeAudioSources(state.episode);
        setStudioStatus("端末内のブラウザ生成音声を削除しました。");
      });
    }
  }

  // ---------- Init ----------
  async function init() {
    registerServiceWorker();
    updateOnlineBanner();
    loadPrefs();
    bindEvents();

    if (els.inputApiKey) els.inputApiKey.value = localStorage.getItem(STORAGE_KEY_API) || "";
    const savedModel = localStorage.getItem(STORAGE_KEY_MODEL);
    if (els.selectModel && savedModel) els.selectModel.value = savedModel;

    const index = await loadIndex();
    state.index = index;
    const allEpisodes = index.episodes || [];
    const pageEpisodes = allEpisodes.filter((ep) => (ep.audience || "business") === PAGE_MODE);
    state.pageEpisodes = pageEpisodes;
    els.libraryCount.textContent = String(pageEpisodes.length);

    if (pageEpisodes.length === 0) {
      els.chaptersList.innerHTML = `<p style="padding:16px;color:var(--text-muted)">このページに表示するエピソードはまだありません。</p>`;
      return;
    }

    const urlParams = new URLSearchParams(location.search);
    const reqEp = urlParams.get("ep");
    const lastId = localStorage.getItem(STORAGE_KEY_LAST_EP);
    const initialMeta =
      pageEpisodes.find((e) => e.id === reqEp) ||
      pageEpisodes.find((e) => e.id === lastId) ||
      pageEpisodes[0];

    const epData = await loadEpisodeData(initialMeta);
    renderEpisode(epData);
    await probeAudioSources(epData);
  }

  init().catch((err) => {
    els.chaptersList.innerHTML = `<p style="padding:16px;color:var(--accent)">読み込みエラー: ${err.message}</p>`;
  });
})();
