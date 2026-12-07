/* ==========================================================================
   Antigravity Theme & Display Controller (themes/stylelab.js)
   - Multi-style switcher (glass [流光半透] | editorial [瑞士报刊] | original)
   - Tonal Translucent 5-palette switcher (nebula | sakura | aurora | sunset | mist)
   - Swiss Editorial 5-palette switcher (vermilion | cobalt | forest | amber | graphite)
   - Custom Font selector (auto | sans | serif | rounded | mono | custom + IDB)
   - Ambient motion toggle (html[data-ambient-motion="on" | "off"]) + visibility pause
   - Native Android 0–165Hz LTPO refresh-rate controller + graceful PC Desktop adaptation
   - Native Android system bar & <meta name="theme-color"> live hex sync
   - URL preview query support (?style=&glassPalette=&palette=&theme=&font=&ambientMotion=)
   ========================================================================== */
(() => {
  "use strict";

  const STORAGE_KEY = "agy_stylelab_style_v1";
  const GLASS_PALETTE_KEY = "agy_stylelab_glass_palette_v1";
  const EDITORIAL_PALETTE_KEY = "agy_stylelab_editorial_palette_v1";
  const FONT_STORAGE_KEY = "agy_stylelab_font_v1";
  const FONT_NAME_KEY = "agy_stylelab_custom_font_name_v1";
  const AMBIENT_MOTION_KEY = "agy_stylelab_ambient_motion_v1";
  const REFRESH_HZ_KEY = "agy_stylelab_refresh_hz_v1";
  const FONT_DB_NAME = "agy_stylelab_fonts_db";
  const FONT_STORE_NAME = "fonts";
  const FONT_RECORD_KEY = "active_custom_font";
  const CUSTOM_FONT_FAMILY = "StyleLabCustomFont";

  const DEFAULT_STYLE = "glass";
  const DEFAULT_GLASS_PALETTE = "nebula";
  const DEFAULT_EDITORIAL_PALETTE = "vermilion";
  const DEFAULT_FONT = "auto";
  const DEFAULT_AMBIENT_MOTION = "on";
  const DEFAULT_REFRESH_HZ = 0;

  const STYLE_META = {
    glass: {
      id: "glass",
      name: "流光半透",
      en: "Translucent",
      desc: "无框色调层次与五套精选流光配色",
    },
    editorial: {
      id: "editorial",
      name: "瑞士报刊",
      en: "Editorial Ink",
      desc: "纸墨排版与五套精选报刊配色",
    },
    original: {
      id: "original",
      name: "原版 M3",
      en: "Original Material 3",
      desc: "原生 Material 3 风格",
    },
  };

  const GLASS_PALETTE_META = {
    nebula: { id: "nebula", name: "星云暮蓝", en: "Nebula" },
    sakura: { id: "sakura", name: "暮霞粉紫", en: "Sakura" },
    aurora: { id: "aurora", name: "极光青翠", en: "Aurora" },
    sunset: { id: "sunset", name: "琥珀暖霞", en: "Sunset" },
    mist: { id: "mist", name: "雾灰月白", en: "Mist" },
  };

  const EDITORIAL_PALETTE_META = {
    vermilion: { id: "vermilion", name: "朱砂暖纸", en: "Vermilion" },
    cobalt: { id: "cobalt", name: "普鲁士蓝", en: "Cobalt" },
    forest: { id: "forest", name: "松烟墨绿", en: "Forest" },
    amber: { id: "amber", name: "赭石古报", en: "Amber" },
    graphite: { id: "graphite", name: "极简铅墨", en: "Graphite" },
  };

  const FONT_META = {
    auto: { id: "auto", label: "跟随风格" },
    sans: { id: "sans", label: "现代无衬线" },
    serif: { id: "serif", label: "书卷衬线" },
    rounded: { id: "rounded", label: "柔和圆体" },
    mono: { id: "mono", label: "极客等宽" },
    custom: { id: "custom", label: "本地自定义字体" },
  };

  const VALID_STYLES = Object.keys(STYLE_META);
  const VALID_GLASS_PALETTES = Object.keys(GLASS_PALETTE_META);
  const VALID_EDITORIAL_PALETTES = Object.keys(EDITORIAL_PALETTE_META);
  const VALID_FONTS = Object.keys(FONT_META);

  const $ = (id) => document.getElementById(id);

  function getBridge() {
    return window.__agyStyleLabBridge || null;
  }

  function hasAndroidRefreshBridge() {
    return Boolean(
      window.AndroidBridge &&
      typeof window.AndroidBridge.getDisplayRefreshInfo === "function"
    );
  }

  function normalizeStyleId(raw) {
    const k = String(raw || "").trim().toLowerCase();
    return STYLE_META[k] ? k : DEFAULT_STYLE;
  }

  function normalizeGlassPaletteId(raw) {
    const k = String(raw || "").trim().toLowerCase();
    return GLASS_PALETTE_META[k] ? k : DEFAULT_GLASS_PALETTE;
  }

  function normalizeEditorialPaletteId(raw) {
    const k = String(raw || "").trim().toLowerCase();
    return EDITORIAL_PALETTE_META[k] ? k : DEFAULT_EDITORIAL_PALETTE;
  }

  function normalizeFontId(raw) {
    const k = String(raw || "").trim().toLowerCase();
    return FONT_META[k] ? k : DEFAULT_FONT;
  }

  function normalizeAmbientMotion(raw) {
    const k = String(raw || "").trim().toLowerCase();
    if (k === "off" || k === "0" || k === "false") return "off";
    return DEFAULT_AMBIENT_MOTION;
  }

  function normalizeRefreshHz(raw) {
    const n = Math.round(Number(raw));
    if (!Number.isFinite(n) || n <= 0) return 0;
    return Math.max(30, Math.min(360, n));
  }

  function readSavedAmbientMotion() {
    try {
      const saved = localStorage.getItem(AMBIENT_MOTION_KEY);
      if (saved === "on" || saved === "off") return saved;
    } catch (_) {}
    return DEFAULT_AMBIENT_MOTION;
  }

  function saveAmbientMotion(mode) {
    try {
      localStorage.setItem(AMBIENT_MOTION_KEY, mode);
    } catch (_) {}
  }

  function readSavedRefreshHz() {
    try {
      const saved = localStorage.getItem(REFRESH_HZ_KEY);
      if (saved !== null && saved !== "") {
        return normalizeRefreshHz(saved);
      }
    } catch (_) {}
    return DEFAULT_REFRESH_HZ;
  }

  function saveRefreshHz(hz) {
    try {
      localStorage.setItem(REFRESH_HZ_KEY, String(normalizeRefreshHz(hz)));
    } catch (_) {}
  }

  function readSavedStyle() {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (saved && STYLE_META[saved]) return saved;
    } catch (_) {}
    return DEFAULT_STYLE;
  }

  function saveStyle(styleId) {
    try {
      localStorage.setItem(STORAGE_KEY, styleId);
    } catch (_) {}
  }

  function readSavedGlassPalette() {
    try {
      const saved = localStorage.getItem(GLASS_PALETTE_KEY);
      if (saved && GLASS_PALETTE_META[saved]) return saved;
    } catch (_) {}
    return DEFAULT_GLASS_PALETTE;
  }

  function saveGlassPalette(paletteId) {
    try {
      localStorage.setItem(GLASS_PALETTE_KEY, paletteId);
    } catch (_) {}
  }

  function readSavedEditorialPalette() {
    try {
      const saved = localStorage.getItem(EDITORIAL_PALETTE_KEY);
      if (saved && EDITORIAL_PALETTE_META[saved]) return saved;
    } catch (_) {}
    return DEFAULT_EDITORIAL_PALETTE;
  }

  function saveEditorialPalette(paletteId) {
    try {
      localStorage.setItem(EDITORIAL_PALETTE_KEY, paletteId);
    } catch (_) {}
  }

  function readSavedFont() {
    try {
      const saved = localStorage.getItem(FONT_STORAGE_KEY);
      if (saved && FONT_META[saved]) return saved;
    } catch (_) {}
    return DEFAULT_FONT;
  }

  function saveFont(fontId) {
    try {
      localStorage.setItem(FONT_STORAGE_KEY, fontId);
    } catch (_) {}
  }

  function readSavedCustomFontName() {
    try {
      return String(localStorage.getItem(FONT_NAME_KEY) || "").trim();
    } catch (_) {
      return "";
    }
  }

  function saveCustomFontName(name) {
    try {
      if (name) localStorage.setItem(FONT_NAME_KEY, name);
      else localStorage.removeItem(FONT_NAME_KEY);
    } catch (_) {}
  }

  // =========================================================================
  // IndexedDB Persistence for User Imported Local Fonts (.ttf/.otf/.woff2)
  // =========================================================================
  function openFontDb() {
    return new Promise((resolve, reject) => {
      if (!window.indexedDB) {
        reject(new Error("IndexedDB unavailable"));
        return;
      }
      const req = indexedDB.open(FONT_DB_NAME, 1);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(FONT_STORE_NAME)) {
          db.createObjectStore(FONT_STORE_NAME);
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error("IndexedDB open failed"));
    });
  }

  async function idbSaveCustomFont(name, arrayBuffer) {
    const db = await openFontDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(FONT_STORE_NAME, "readwrite");
      tx.objectStore(FONT_STORE_NAME).put(
        { name: String(name || "CustomFont"), buffer: arrayBuffer, updatedAt: Date.now() },
        FONT_RECORD_KEY
      );
      tx.oncomplete = () => {
        db.close();
        resolve(true);
      };
      tx.onerror = () => {
        db.close();
        reject(tx.error || new Error("IndexedDB write failed"));
      };
    });
  }

  async function idbLoadCustomFont() {
    const db = await openFontDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(FONT_STORE_NAME, "readonly");
      const req = tx.objectStore(FONT_STORE_NAME).get(FONT_RECORD_KEY);
      req.onsuccess = () => {
        db.close();
        resolve(req.result || null);
      };
      req.onerror = () => {
        db.close();
        reject(req.error || new Error("IndexedDB read failed"));
      };
    });
  }

  async function idbDeleteCustomFont() {
    const db = await openFontDb();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(FONT_STORE_NAME, "readwrite");
      tx.objectStore(FONT_STORE_NAME).delete(FONT_RECORD_KEY);
      tx.oncomplete = () => {
        db.close();
        resolve(true);
      };
      tx.onerror = () => {
        db.close();
        reject(tx.error || new Error("IndexedDB delete failed"));
      };
    });
  }

  let loadedCustomFontFace = null;
  let customFontName = readSavedCustomFontName();
  let customFontReady = false;

  async function registerCustomFontBuffer(name, arrayBuffer) {
    if (!window.FontFace || !document.fonts) {
      throw new Error("当前浏览器不支持 FontFace API");
    }
    if (loadedCustomFontFace) {
      try {
        document.fonts.delete(loadedCustomFontFace);
      } catch (_) {}
      loadedCustomFontFace = null;
    }
    const face = new FontFace(CUSTOM_FONT_FAMILY, arrayBuffer);
    const loaded = await face.load();
    document.fonts.add(loaded);
    loadedCustomFontFace = loaded;
    customFontName = String(name || "自定义字体").trim();
    customFontReady = true;
    saveCustomFontName(customFontName);
    return customFontName;
  }

  async function hydrateStoredCustomFont(shouldApplyIfSaved) {
    try {
      const rec = await idbLoadCustomFont();
      if (rec && rec.buffer) {
        await registerCustomFontBuffer(rec.name || customFontName || "自定义字体", rec.buffer);
        if (shouldApplyIfSaved && currentFont === "custom") {
          document.documentElement.dataset.font = "custom";
        }
        updateStyleUiState();
      } else if (currentFont === "custom") {
        applyFont(DEFAULT_FONT, { persist: true, toast: false });
      }
    } catch (_) {
      if (currentFont === "custom") {
        applyFont(DEFAULT_FONT, { persist: false, toast: false });
      }
    }
  }

  async function handleFontFileSelected(file) {
    if (!file) return;
    const fname = String(file.name || "CustomFont.ttf").trim();
    if (!/\.(ttf|otf|woff2|woff)$/i.test(fname)) {
      getBridge()?.showToast?.("请选择 .ttf / .otf / .woff2 字体文件");
      return;
    }
    if (file.size > 32 * 1024 * 1024) {
      getBridge()?.showToast?.("字体文件过大（上限 32MB）");
      return;
    }
    try {
      const buf = await file.arrayBuffer();
      const bufCopy = buf.slice(0);
      await registerCustomFontBuffer(fname, buf);
      await idbSaveCustomFont(fname, bufCopy);
      applyFont("custom", { persist: true, toast: false });
      getBridge()?.showToast?.(`已加载本地字体：${fname}`);
    } catch (err) {
      getBridge()?.showToast?.(`字体解析失败：${(err && err.message) || "请确认字体文件完整"}`);
    }
  }

  async function clearCustomFont() {
    try {
      await idbDeleteCustomFont();
    } catch (_) {}
    if (loadedCustomFontFace && document.fonts) {
      try {
        document.fonts.delete(loadedCustomFontFace);
      } catch (_) {}
    }
    loadedCustomFontFace = null;
    customFontName = "";
    customFontReady = false;
    saveCustomFontName("");
    applyFont("auto", { persist: true, toast: false });
    getBridge()?.showToast?.("已清除本地自定义字体，恢复风格默认");
  }

  // =========================================================================
  // Color & System Bar Sync
  // =========================================================================
  function cssColorToHex(raw, fallbackHex) {
    const s = String(raw || "").trim();
    if (!s) return fallbackHex;
    if (s.startsWith("#")) {
      const hex = s.slice(1);
      if (/^[0-9a-fA-F]{3}$/.test(hex)) {
        return ("#" + hex[0] + hex[0] + hex[1] + hex[1] + hex[2] + hex[2]).toUpperCase();
      }
      if (/^[0-9a-fA-F]{6}$/.test(hex)) {
        return ("#" + hex).toUpperCase();
      }
      if (/^[0-9a-fA-F]{8}$/.test(hex)) {
        return ("#" + hex.slice(0, 6)).toUpperCase();
      }
    }
    const m = s.match(/^rgba?\(\s*([\d.]+)\s*[,\s]\s*([\d.]+)\s*[,\s]\s*([\d.]+)/i);
    if (m) {
      const toHex = (v) => {
        const n = Math.max(0, Math.min(255, Math.round(Number(v) || 0)));
        return n.toString(16).padStart(2, "0");
      };
      return ("#" + toHex(m[1]) + toHex(m[2]) + toHex(m[3])).toUpperCase();
    }
    return fallbackHex;
  }

  function resolveCurrentDark() {
    const attr = document.documentElement.getAttribute("data-theme");
    if (attr === "dark") return true;
    if (attr === "light") return false;
    const bridge = getBridge();
    if (bridge && typeof bridge.getThemeState === "function") {
      return Boolean(bridge.getThemeState().resolvedDark);
    }
    return false;
  }

  function readComputedBgHex(isDark) {
    const fallback = isDark ? "#0C0D10" : "#F5F6F8";
    try {
      const rootStyle = getComputedStyle(document.documentElement);
      const tokenVal = rootStyle.getPropertyValue("--md-bg").trim();
      if (tokenVal) {
        return cssColorToHex(tokenVal, fallback);
      }
      const bodyBg = getComputedStyle(document.body).backgroundColor;
      if (bodyBg && bodyBg !== "transparent" && bodyBg !== "rgba(0, 0, 0, 0)") {
        return cssColorToHex(bodyBg, fallback);
      }
    } catch (_) {}
    return fallback;
  }

  function syncSystemBarColor(forceDark) {
    const isDark = typeof forceDark === "boolean" ? forceDark : resolveCurrentDark();
    const applyNow = () => {
      const hex = readComputedBgHex(isDark);
      const meta = $("meta-theme-color");
      if (meta) {
        meta.setAttribute("content", hex);
      }
      try {
        if (window.AndroidBridge && typeof window.AndroidBridge.setSystemBarColor === "function") {
          window.AndroidBridge.setSystemBarColor(Boolean(isDark), hex);
        } else if (window.AndroidBridge && typeof window.AndroidBridge.setSystemBarTheme === "function") {
          window.AndroidBridge.setSystemBarTheme(Boolean(isDark));
        }
      } catch (_) {}
    };
    applyNow();
    requestAnimationFrame(applyNow);
  }

  let currentStyle = normalizeStyleId(document.documentElement.dataset.style || readSavedStyle());
  let currentGlassPalette = normalizeGlassPaletteId(
    document.documentElement.dataset.glassPalette || readSavedGlassPalette()
  );
  let currentEditorialPalette = normalizeEditorialPaletteId(
    document.documentElement.dataset.editorialPalette || readSavedEditorialPalette()
  );
  let currentFont = normalizeFontId(document.documentElement.dataset.font || readSavedFont());
  let currentAmbientMotion = normalizeAmbientMotion(
    document.documentElement.dataset.ambientMotion || readSavedAmbientMotion()
  );
  let currentRefreshHz = readSavedRefreshHz();
  let displayRefreshInfo = {
    maxHz: 60,
    currentHz: 60,
    supportedHz: [60],
    source: "pending",
  };
  let _switchAnimTimer = null;

  function triggerStyleCrossfade() {
    const root = document.documentElement;
    root.classList.add("stylelab-switching");
    clearTimeout(_switchAnimTimer);
    _switchAnimTimer = setTimeout(() => {
      root.classList.remove("stylelab-switching");
      _switchAnimTimer = null;
    }, 260);
  }

  function getActiveFontLabel() {
    const fontMeta = FONT_META[currentFont] || FONT_META[DEFAULT_FONT];
    return currentFont === "custom" && customFontName
      ? customFontName.replace(/\.(ttf|otf|woff2|woff)$/i, "")
      : fontMeta.label;
  }

  function getActiveStyleLabel() {
    const meta = STYLE_META[currentStyle] || STYLE_META[DEFAULT_STYLE];
    if (currentStyle === "glass") {
      const gMeta = GLASS_PALETTE_META[currentGlassPalette] || GLASS_PALETTE_META[DEFAULT_GLASS_PALETTE];
      return `${meta.name} · ${gMeta.name}`;
    }
    if (currentStyle === "editorial") {
      const pMeta = EDITORIAL_PALETTE_META[currentEditorialPalette] || EDITORIAL_PALETTE_META[DEFAULT_EDITORIAL_PALETTE];
      return `${meta.name} · ${pMeta.name}`;
    }
    return meta.name;
  }

  function updateStyleUiState() {
    const meta = STYLE_META[currentStyle] || STYLE_META[DEFAULT_STYLE];
    const glassPaletteMeta = GLASS_PALETTE_META[currentGlassPalette] || GLASS_PALETTE_META[DEFAULT_GLASS_PALETTE];
    const paletteMeta = EDITORIAL_PALETTE_META[currentEditorialPalette] || EDITORIAL_PALETTE_META[DEFAULT_EDITORIAL_PALETTE];
    const isGlass = currentStyle === "glass";
    const isEditorial = currentStyle === "editorial";

    document.querySelectorAll(".stylelab-mini-card[data-style-id]").forEach((btn) => {
      const active = btn.dataset.styleId === currentStyle;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });

    const glassPaletteRow = $("settings-glass-palette-row");
    if (glassPaletteRow) {
      glassPaletteRow.classList.toggle("is-collapsed", !isGlass);
      glassPaletteRow.classList.toggle("is-visible", isGlass);
      glassPaletteRow.setAttribute("aria-hidden", isGlass ? "false" : "true");
      try {
        glassPaletteRow.inert = !isGlass;
      } catch (_) {}
    }

    document.querySelectorAll(".stylelab-glass-palette-chip[data-glass-palette]").forEach((btn) => {
      const active = btn.dataset.glassPalette === currentGlassPalette;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });

    const glassPaletteBadge = $("settings-glass-palette-badge");
    if (glassPaletteBadge) glassPaletteBadge.textContent = glassPaletteMeta.name;

    const paletteRow = $("settings-editorial-palette-row");
    if (paletteRow) {
      paletteRow.classList.toggle("is-collapsed", !isEditorial);
      paletteRow.classList.toggle("is-visible", isEditorial);
      paletteRow.setAttribute("aria-hidden", isEditorial ? "false" : "true");
      try {
        paletteRow.inert = !isEditorial;
      } catch (_) {}
    }

    document.querySelectorAll(".stylelab-palette-chip[data-editorial-palette]").forEach((btn) => {
      const active = btn.dataset.editorialPalette === currentEditorialPalette;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });

    const paletteBadge = $("settings-editorial-palette-badge");
    if (paletteBadge) paletteBadge.textContent = paletteMeta.name;

    document.querySelectorAll(".stylelab-font-chip[data-stylelab-font]").forEach((btn) => {
      const active = btn.dataset.stylelabFont === currentFont;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });

    const hasCustom = Boolean(customFontReady || customFontName);
    const fontBadgeText = getActiveFontLabel();

    const fBadge = $("settings-stylelab-font-badge");
    if (fBadge) fBadge.textContent = fontBadgeText;

    const customBar = $("settings-custom-font-bar");
    if (customBar) {
      customBar.classList.toggle("hidden", !hasCustom);
      customBar.classList.toggle("active", hasCustom && currentFont === "custom");
    }
    const customNameEl = $("settings-custom-font-name");
    if (customNameEl) customNameEl.textContent = customFontName || "自定义字体";

    const sBadge = $("settings-stylelab-active-badge");
    if (sBadge) {
      sBadge.textContent = isGlass
        ? `${meta.name} · ${glassPaletteMeta.name}`
        : (isEditorial ? `${meta.name} · ${paletteMeta.name}` : meta.name);
    }

    const ambientOn = currentAmbientMotion !== "off";
    const ambientToggle = $("toggle-ambient-motion");
    if (ambientToggle) {
      ambientToggle.classList.toggle("on", ambientOn);
      ambientToggle.setAttribute("aria-checked", ambientOn ? "true" : "false");
    }
    const ambientBadge = $("settings-ambient-motion-badge");
    if (ambientBadge) {
      ambientBadge.textContent = ambientOn ? "已开启" : "已关闭";
    }

    renderRefreshRateUi();

    try {
      getBridge()?.updateSettingsHomeSummaries?.();
    } catch (_) {}
  }

  function applyStyle(styleId, opts = {}) {
    const { persist = true, toast = false, animate = false } = opts || {};
    const next = normalizeStyleId(styleId);
    if (animate && next !== currentStyle) {
      triggerStyleCrossfade();
    }
    currentStyle = next;
    document.documentElement.dataset.style = next;
    document.documentElement.dataset.glassPalette = currentGlassPalette;
    document.documentElement.dataset.editorialPalette = currentEditorialPalette;
    if (persist) {
      saveStyle(next);
    }
    updateStyleUiState();
    syncSystemBarColor();
    if (toast) {
      const meta = STYLE_META[next];
      getBridge()?.showToast?.(`已切换风格：${meta.name} (${meta.en})`);
    }
  }

  function applyGlassPalette(paletteId, opts = {}) {
    const { persist = true, toast = false, animate = false } = opts || {};
    const next = normalizeGlassPaletteId(paletteId);
    if (animate && next !== currentGlassPalette) {
      triggerStyleCrossfade();
    }
    currentGlassPalette = next;
    document.documentElement.dataset.glassPalette = next;
    if (persist) {
      saveGlassPalette(next);
    }
    updateStyleUiState();
    syncSystemBarColor();
    if (toast) {
      const gMeta = GLASS_PALETTE_META[next];
      getBridge()?.showToast?.(`已切换流光配色：${gMeta.name} (${gMeta.en})`);
    }
  }

  function applyEditorialPalette(paletteId, opts = {}) {
    const { persist = true, toast = false, animate = false } = opts || {};
    const next = normalizeEditorialPaletteId(paletteId);
    if (animate && next !== currentEditorialPalette) {
      triggerStyleCrossfade();
    }
    currentEditorialPalette = next;
    document.documentElement.dataset.editorialPalette = next;
    if (persist) {
      saveEditorialPalette(next);
    }
    updateStyleUiState();
    syncSystemBarColor();
    if (toast) {
      const pMeta = EDITORIAL_PALETTE_META[next];
      getBridge()?.showToast?.(`已切换报刊配色：${pMeta.name} (${pMeta.en})`);
    }
  }

  function applyFont(fontId, opts = {}) {
    const { persist = true, toast = false } = opts || {};
    const next = normalizeFontId(fontId);
    if (next === "custom" && !customFontReady && !customFontName) {
      $("stylelab-font-file-input")?.click();
      return;
    }
    currentFont = next;
    document.documentElement.dataset.font = next;
    if (persist) {
      saveFont(next);
    }
    updateStyleUiState();
    if (toast) {
      const label = next === "custom" && customFontName ? customFontName : (FONT_META[next]?.label || next);
      getBridge()?.showToast?.(`已切换字体：${label}`);
    }
  }

  function applyAmbientMotion(mode, opts = {}) {
    const { persist = true, toast = false } = opts || {};
    const next = normalizeAmbientMotion(mode);
    currentAmbientMotion = next;
    document.documentElement.dataset.ambientMotion = next;
    if (persist) {
      saveAmbientMotion(next);
    }
    updateStyleUiState();
    if (toast) {
      getBridge()?.showToast?.(
        next === "on"
          ? "已开启背景流光动效"
          : "已关闭背景流光动效（静态省电模式）"
      );
    }
  }

  // =========================================================================
  // 0–165Hz Adaptive Display Refresh-Rate Detection & Native Bridge Control
  // - Android APK (AndroidBridge present): interactive LTPO / Hz lock chips
  // - PC Desktop / Browser / IDE Sidecar: clean read-only display-rate note
  // =========================================================================
  function parseAndroidRefreshInfo() {
    try {
      if (!hasAndroidRefreshBridge()) {
        return null;
      }
      const raw = window.AndroidBridge.getDisplayRefreshInfo();
      const parsed = typeof raw === "string" ? JSON.parse(raw) : raw;
      if (!parsed || typeof parsed !== "object") return null;
      const listRaw = Array.isArray(parsed.supportedHz) ? parsed.supportedHz : [];
      const uniq = new Set();
      listRaw.forEach((v) => {
        const hz = Math.round(Number(v));
        if (Number.isFinite(hz) && hz >= 24 && hz <= 360) uniq.add(hz);
      });
      const maxHz = Math.round(Number(parsed.maxHz) || 0);
      const currentHz = Math.round(Number(parsed.currentHz) || 0);
      if (maxHz >= 24 && maxHz <= 360) uniq.add(maxHz);
      if (currentHz >= 24 && currentHz <= 360) uniq.add(currentHz);
      const supportedHz = Array.from(uniq).sort((a, b) => b - a);
      const resolvedMax = supportedHz[0] || maxHz || 60;
      const resolvedCur = currentHz || resolvedMax;
      return {
        maxHz: resolvedMax,
        currentHz: resolvedCur,
        supportedHz: supportedHz.length ? supportedHz : [resolvedMax],
        source: "android",
      };
    } catch (_) {
      return null;
    }
  }

  function probeRafRefreshRate() {
    return new Promise((resolve) => {
      if (typeof requestAnimationFrame !== "function" || document.hidden) {
        resolve(0);
        return;
      }
      const deltas = [];
      let prev = 0;
      let count = 0;
      const sample = (ts) => {
        if (prev > 0) {
          const dt = ts - prev;
          if (dt >= 3 && dt <= 50) deltas.push(dt);
        }
        prev = ts;
        count += 1;
        if (count < 14 && !document.hidden) {
          requestAnimationFrame(sample);
          return;
        }
        if (!deltas.length) {
          resolve(0);
          return;
        }
        deltas.sort((a, b) => a - b);
        const medianMs = deltas[Math.floor(deltas.length / 2)] || 16.67;
        const est = 1000 / medianMs;
        const standard = [60, 75, 90, 120, 144, 165, 240];
        let best = 60;
        let bestDiff = Infinity;
        for (let i = 0; i < standard.length; i++) {
          const diff = Math.abs(standard[i] - est);
          if (diff < bestDiff) {
            bestDiff = diff;
            best = standard[i];
          }
        }
        resolve(best);
      };
      requestAnimationFrame(sample);
    });
  }

  function formatRefreshRangeBadge(info) {
    const maxHz = Math.max(60, Math.round(Number(info && info.maxHz) || 60));
    const list = Array.isArray(info && info.supportedHz) ? info.supportedHz : [maxHz];
    const minHz = list.length ? Math.min(...list) : Math.min(60, maxHz);
    if (maxHz >= 120 || minHz <= 30) {
      return `当前屏幕支持 0–${maxHz}Hz`;
    }
    if (list.length > 1 && minHz < maxHz) {
      return `当前屏幕支持 ${minHz}–${maxHz}Hz`;
    }
    return `当前屏幕支持 ${maxHz}Hz`;
  }

  function renderRefreshRateUi() {
    const row = $("settings-refresh-rate-row");
    const badge = $("settings-refresh-rate-badge");
    const grid = $("settings-refresh-rate-grid");
    const hint = $("settings-refresh-rate-hint");
    const isAndroidNative = hasAndroidRefreshBridge();

    if (!isAndroidNative) {
      if (row) row.classList.add("is-desktop-readonly");
      if (grid) {
        grid.classList.add("hidden");
        if (grid.innerHTML) grid.innerHTML = "";
        delete grid.dataset.renderSig;
      }
      if (badge) {
        const probed = displayRefreshInfo && displayRefreshInfo.source === "probe"
          ? Math.round(Number(displayRefreshInfo.maxHz) || 0)
          : 0;
        badge.textContent = probed >= 60
          ? `跟随桌面显示器 · ${probed}Hz`
          : "跟随桌面显示器刷新率";
      }
      if (hint) {
        hint.textContent =
          "当前为桌面端 / 浏览器环境，自动跟随系统显示器刷新率与原生 VSync；所有动效与滚动均采用刷新率无关物理步进。";
      }
      return;
    }

    if (row) row.classList.remove("is-desktop-readonly");
    if (grid) grid.classList.remove("hidden");
    if (hint) {
      hint.textContent =
        "自动 (LTPO) 由系统按画面动静在 0–最高刷间无缝调节；所有动效与滚动均采用刷新率无关物理步进。";
    }

    const info = displayRefreshInfo && displayRefreshInfo.source === "android"
      ? displayRefreshInfo
      : (parseAndroidRefreshInfo() || { maxHz: 60, currentHz: 60, supportedHz: [60], source: "android" });
    const maxHz = Math.max(60, Math.round(Number(info.maxHz) || 60));
    const supported = Array.isArray(info.supportedHz) && info.supportedHz.length
      ? info.supportedHz
      : [maxHz];

    if (badge) {
      badge.textContent = formatRefreshRangeBadge(info);
    }
    if (!grid) return;

    const options = [
      { hz: 0, mode: "auto", label: "自动 (LTPO)", sub: `0–${maxHz}Hz 自适应` },
    ];
    if (maxHz > 60) {
      options.push({ hz: maxHz, mode: "max", label: "最高高刷", sub: `${maxHz}Hz 流畅` });
    }
    supported.forEach((hz) => {
      if (hz <= 0) return;
      if (maxHz > 60 && hz === maxHz) return;
      if (options.some((o) => o.hz === hz)) return;
      const sub = hz <= 60 ? "标准省电" : (hz >= 120 ? "高刷顺滑" : "均衡高刷");
      options.push({ hz, mode: "tier", label: `${hz}Hz`, sub });
    });

    const effectiveSelected = options.some((o) => o.hz === currentRefreshHz)
      ? currentRefreshHz
      : (currentRefreshHz > 0 && currentRefreshHz >= maxHz ? maxHz : 0);

    const sig = options.map((o) => `${o.hz}:${o.label}:${o.sub}`).join("|") + `@${effectiveSelected}`;
    if (grid.dataset.renderSig === sig) return;
    grid.dataset.renderSig = sig;

    grid.innerHTML = options
      .map((opt) => {
        const active = opt.hz === effectiveSelected;
        return (
          `<button type="button" class="stylelab-hz-chip${active ? " active" : ""}" ` +
          `data-refresh-hz="${opt.hz}" data-refresh-mode="${opt.mode}" ` +
          `role="radio" aria-checked="${active ? "true" : "false"}">` +
          `<span class="shz-val">${opt.label}</span>` +
          `<span class="shz-sub">${opt.sub}</span>` +
          `</button>`
        );
      })
      .join("");
  }

  function applyRefreshRate(targetHz, opts = {}) {
    const { persist = true, toast = false, callBridge = true } = opts || {};
    const hz = normalizeRefreshHz(targetHz);
    currentRefreshHz = hz;
    if (persist) {
      saveRefreshHz(hz);
    }
    if (callBridge) {
      try {
        if (window.AndroidBridge && typeof window.AndroidBridge.setPreferredRefreshRate === "function") {
          window.AndroidBridge.setPreferredRefreshRate(hz);
        }
      } catch (_) {}
    }
    renderRefreshRateUi();
    if (toast) {
      const maxHz = Math.max(60, Math.round(Number(displayRefreshInfo.maxHz) || 60));
      const label = hz === 0
        ? "自动 (LTPO)"
        : (maxHz > 60 && hz === maxHz ? `最高高刷 (${hz}Hz)` : `${hz}Hz`);
      getBridge()?.showToast?.(`刷新率已设为：${label}`);
    }
  }

  function refreshDisplayRefreshInfo(opts = {}) {
    const { applySavedToBridge = false } = opts || {};
    const androidInfo = parseAndroidRefreshInfo();
    if (androidInfo) {
      displayRefreshInfo = androidInfo;
      renderRefreshRateUi();
      if (applySavedToBridge) {
        applyRefreshRate(currentRefreshHz, { persist: false, toast: false, callBridge: true });
      }
      return;
    }
    renderRefreshRateUi();
    probeRafRefreshRate().then((probedHz) => {
      const lateAndroid = parseAndroidRefreshInfo();
      if (lateAndroid) {
        displayRefreshInfo = lateAndroid;
      } else if (probedHz >= 60) {
        displayRefreshInfo = {
          maxHz: probedHz,
          currentHz: probedHz,
          supportedHz: [probedHz],
          source: "probe",
        };
      }
      renderRefreshRateUi();
      if (applySavedToBridge && lateAndroid) {
        applyRefreshRate(currentRefreshHz, { persist: false, toast: false, callBridge: true });
      }
    });
  }

  window.__stylelabSyncSystemBar = (isDark) => {
    syncSystemBarColor(Boolean(isDark));
  };
  window.__stylelabOnThemeChange = () => {
    updateStyleUiState();
  };

  function openAppearanceSettings() {
    const bridge = getBridge();
    refreshDisplayRefreshInfo({ applySavedToBridge: false });
    updateStyleUiState();
    if (bridge && typeof bridge.openSettingsModal === "function") {
      bridge.openSettingsModal();
      if (typeof bridge.setSettingsPage === "function") {
        bridge.setSettingsPage("appearance", { direction: "none" });
      }
    } else {
      const modal = $("settings-modal");
      modal?.classList.remove("hidden");
    }
  }

  function bindStyleLabEvents() {
    document.querySelectorAll(".stylelab-mini-card[data-style-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.dataset.styleId;
        if (id) {
          applyStyle(id, { persist: true, toast: true, animate: true });
        }
      });
    });

    document.querySelectorAll(".stylelab-glass-palette-chip[data-glass-palette]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const gid = btn.dataset.glassPalette;
        if (gid) {
          applyGlassPalette(gid, { persist: true, toast: true, animate: true });
        }
      });
    });

    document.querySelectorAll(".stylelab-palette-chip[data-editorial-palette]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pid = btn.dataset.editorialPalette;
        if (pid) {
          applyEditorialPalette(pid, { persist: true, toast: true, animate: true });
        }
      });
    });

    document.querySelectorAll("[data-stylelab-font]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const fid = btn.dataset.stylelabFont;
        if (fid) {
          applyFont(fid, { persist: true, toast: true });
        }
      });
    });

    const fontInput = $("stylelab-font-file-input");
    const triggerFontImport = () => {
      if (!fontInput) return;
      fontInput.value = "";
      fontInput.click();
    };
    $("btn-settings-font-import")?.addEventListener("click", triggerFontImport);
    fontInput?.addEventListener("change", () => {
      const file = fontInput.files && fontInput.files[0];
      if (file) {
        handleFontFileSelected(file);
      }
    });
    $("btn-settings-font-clear")?.addEventListener("click", clearCustomFont);

    $("toggle-ambient-motion")?.addEventListener("click", () => {
      const next = currentAmbientMotion === "off" ? "on" : "off";
      applyAmbientMotion(next, { persist: true, toast: true });
    });

    $("settings-refresh-rate-grid")?.addEventListener("click", (e) => {
      if (!hasAndroidRefreshBridge()) return;
      const chip = e.target.closest(".stylelab-hz-chip[data-refresh-hz]");
      if (!chip) return;
      const hz = Number(chip.dataset.refreshHz);
      if (Number.isFinite(hz)) {
        applyRefreshRate(hz, { persist: true, toast: true, callBridge: true });
      }
    });

    document.querySelector('[data-settings-open="appearance"]')?.addEventListener("click", () => {
      refreshDisplayRefreshInfo({ applySavedToBridge: false });
    });

    const syncPageHidden = () => {
      document.body?.classList.toggle("is-page-hidden", Boolean(document.hidden));
    };
    syncPageHidden();
    document.addEventListener("visibilitychange", syncPageHidden);
  }

  function applyUrlPreviewParams() {
    let qs;
    try {
      qs = new URLSearchParams(location.search || "");
    } catch (_) {
      return;
    }

    const qStyle = (qs.get("style") || "").trim().toLowerCase();
    const qGlassPalette = (qs.get("glassPalette") || qs.get("glasspalette") || "").trim().toLowerCase();
    const qPalette = (qs.get("palette") || "").trim().toLowerCase();
    const qTheme = (qs.get("theme") || "").trim().toLowerCase();
    const qFont = (qs.get("font") || "").trim().toLowerCase();
    const qAmbient = (qs.get("ambientMotion") || qs.get("ambientmotion") || qs.get("ambient") || "").trim().toLowerCase();

    const bridge = getBridge();

    if (qGlassPalette && GLASS_PALETTE_META[qGlassPalette]) {
      applyGlassPalette(qGlassPalette, { persist: false, toast: false });
    } else if (qStyle === "glass" && qPalette && GLASS_PALETTE_META[qPalette]) {
      applyGlassPalette(qPalette, { persist: false, toast: false });
    } else {
      applyGlassPalette(currentGlassPalette, { persist: false, toast: false });
    }

    if (qPalette && EDITORIAL_PALETTE_META[qPalette]) {
      applyEditorialPalette(qPalette, { persist: false, toast: false });
    } else {
      applyEditorialPalette(currentEditorialPalette, { persist: false, toast: false });
    }

    if (qStyle && STYLE_META[qStyle]) {
      applyStyle(qStyle, { persist: false, toast: false });
    } else {
      applyStyle(currentStyle, { persist: false, toast: false });
    }

    if (qFont && FONT_META[qFont]) {
      applyFont(qFont, { persist: false, toast: false });
    } else {
      applyFont(currentFont, { persist: false, toast: false });
    }

    if (qAmbient === "on" || qAmbient === "off") {
      applyAmbientMotion(qAmbient, { persist: false, toast: false });
    } else {
      applyAmbientMotion(currentAmbientMotion, { persist: false, toast: false });
    }

    if (qTheme === "dark" || qTheme === "light") {
      if (bridge && typeof bridge.applyTheme === "function") {
        bridge.applyTheme(qTheme, false);
      } else {
        document.documentElement.setAttribute("data-theme", qTheme);
      }
      syncSystemBarColor(qTheme === "dark");
      updateStyleUiState();
    }
  }

  function init() {
    bindStyleLabEvents();
    applyUrlPreviewParams();
    hydrateStoredCustomFont(true);
    refreshDisplayRefreshInfo({ applySavedToBridge: true });
  }

  window.StyleLab = {
    styles: VALID_STYLES,
    glassPalettes: VALID_GLASS_PALETTES,
    editorialPalettes: VALID_EDITORIAL_PALETTES,
    fonts: VALID_FONTS,
    meta: STYLE_META,
    glassPaletteMeta: GLASS_PALETTE_META,
    editorialPaletteMeta: EDITORIAL_PALETTE_META,
    fontMeta: FONT_META,
    getStyle: () => currentStyle,
    setStyle: (id, persist = true) => applyStyle(id, { persist, toast: false, animate: true }),
    getGlassPalette: () => currentGlassPalette,
    setGlassPalette: (id, persist = true) => applyGlassPalette(id, { persist, toast: false, animate: true }),
    getEditorialPalette: () => currentEditorialPalette,
    setEditorialPalette: (id, persist = true) => applyEditorialPalette(id, { persist, toast: false, animate: true }),
    getFont: () => currentFont,
    setFont: (id, persist = true) => applyFont(id, { persist, toast: false }),
    getAmbientMotion: () => currentAmbientMotion,
    setAmbientMotion: (mode, persist = true) => applyAmbientMotion(mode, { persist, toast: false }),
    getRefreshRate: () => currentRefreshHz,
    setRefreshRate: (hz, persist = true) => applyRefreshRate(hz, { persist, toast: false, callBridge: true }),
    getDisplayRefreshInfo: () => ({ ...displayRefreshInfo }),
    isNativeRefreshSupported: hasAndroidRefreshBridge,
    refreshDisplayInfo: () => refreshDisplayRefreshInfo({ applySavedToBridge: false }),
    getStyleLabel: getActiveStyleLabel,
    getFontLabel: getActiveFontLabel,
    openSheet: openAppearanceSettings,
    openSettings: openAppearanceSettings,
    syncSystemBar: syncSystemBarColor,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
