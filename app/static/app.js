/**
 * 课堂笔记生成器前端交互脚本。
 * 职责：邀请码鉴权、生成参数联动、异步轮询、结果渲染、移动端滚动定位及灯箱手势/缩放预览。
 */
(() => {
  const $ = (id) => document.getElementById(id);
  const FONT_LABELS = { small: "偏小 · 秀气", medium: "适中 · 自然", large: "偏大 · 舒展" };
  const DIVERSITY_LABELS = { "0.60": "标准", "0.85": "强差异", "1.00": "极高" };
  const MOBILE_LAYOUT_MQ = window.matchMedia("(max-width: 900px)");
  const COARSE_POINTER_MQ = window.matchMedia("(pointer: coarse)");
  const IS_IN_APP_BROWSER = /MicroMessenger|QQ\//i.test(navigator.userAgent || "");

  const state = {
    token: null,
    exp: 0,
    meta: null,
    job: null,
    timer: null,
    poll: null,
    lbIndex: 0,
    lbZoomed: false,
    composingCode: false,
    pageUrls: [],
    thumbUrls: [],
    pageStats: [],
    dlCooldownUntil: 0,
    thumbResumeTimer: null,
    fontSize: "medium",
    diversity: 0.85,
    limits: {
      main: { min: 150, max: 450, default: 250 },
      takeaway: { min: 50, max: 150, default: 100 },
    },
  };

  const CODE_RE = /[^A-Z0-9]/g;

  function toast(msg, ms = 2600) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), ms);
  }

  function fmt(sec) {
    sec = Math.max(0, Math.floor(sec));
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function saveSession(token, exp) {
    state.token = token;
    state.exp = exp;
    sessionStorage.setItem("note_token", JSON.stringify({ token, exp }));
  }

  function clearSession() {
    state.token = null;
    state.exp = 0;
    sessionStorage.removeItem("note_token");
  }

  function authHeaders() {
    return state.token ? { Authorization: `Bearer ${state.token}` } : {};
  }

  /**
   * 移动端单列布局下将目标阶段区域平滑滚动到可视区，避免用户停留在顶部设置面板。
   */
  function scrollStageIntoView(targetId) {
    if (!MOBILE_LAYOUT_MQ.matches) return;
    const el = $(targetId);
    if (!el || el.classList.contains("hidden")) return;
    requestAnimationFrame(() => {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }

  /**
   * 将输入内容规范化为 XXXX-XXXX-XXXX-XXXX 格式（中文输入法组合阶段跳过，避免打断拼写）。
   */
  function formatCodeInput(inputEl) {
    const v = inputEl.value.toUpperCase().replace(CODE_RE, "");
    const groups = v.match(/.{1,4}/g);
    inputEl.value = groups ? groups.slice(0, 4).join("-") : "";
    $("loginMsg").classList.remove("error");
    $("loginMsg").textContent = "请输入管理员发放的邀请码";
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      ...opts,
      headers: { "Content-Type": "application/json", ...authHeaders(), ...(opts.headers || {}) },
    });
    let data = null;
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) {
      const err = (data && data.error) || {};
      const e = new Error(err.message || `请求失败（${res.status}）`);
      e.reason = err.reason;
      e.status = res.status;
      throw e;
    }
    return data;
  }

  function startClock() {
    clearInterval(state.timer);
    const tick = () => {
      const left = state.exp - Date.now() / 1000;
      const box = document.querySelector(".session");
      $("clock").textContent = fmt(left);
      box.classList.toggle("low", left < 300);
      if (left <= 0) {
        clearInterval(state.timer);
        doLogout("登录已超时，请重新输入邀请码");
      }
    };
    tick();
    state.timer = setInterval(tick, 1000);
  }

  function showView(name) {
    $("loginView").classList.toggle("hidden", name !== "login");
    $("appView").classList.toggle("hidden", name !== "app");
  }

  function stage(name) {
    $("idleBox").classList.toggle("hidden", name !== "idle");
    $("progressBox").classList.toggle("hidden", name !== "progress");
    $("resultBox").classList.toggle("hidden", name !== "result");
  }

  function doLogout(msg) {
    closeLightbox();
    clearSession();
    clearInterval(state.timer);
    clearInterval(state.poll);
    clearTimeout(state.thumbResumeTimer);
    state.dlCooldownUntil = 0;
    stage("idle");
    showView("login");
    $("codeInput").value = "";
    if (msg) {
      $("loginMsg").textContent = msg;
      $("loginMsg").classList.add("error");
    } else {
      $("loginMsg").textContent = "请输入管理员发放的邀请码";
      $("loginMsg").classList.remove("error");
    }
    if (!COARSE_POINTER_MQ.matches) $("codeInput").focus();
  }

  /* ---------- 登录 ---------- */
  async function doLogin() {
    const raw = $("codeInput").value.trim();
    if (raw.length < 4) {
      $("loginMsg").textContent = "请输入完整邀请码";
      $("loginMsg").classList.add("error");
      return;
    }
    const btn = $("loginBtn");
    btn.disabled = true;
    btn.textContent = "验证中…";
    try {
      const data = await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ code: raw }),
      });
      saveSession(data.token, data.expires_at);
      await enterApp();
    } catch (e) {
      $("loginMsg").textContent = e.message;
      $("loginMsg").classList.add("error");
      if (!COARSE_POINTER_MQ.matches) $("codeInput").select();
    } finally {
      btn.disabled = false;
      btn.textContent = "进入";
    }
  }

  async function enterApp() {
    showView("app");
    startClock();
    try {
      const meta = await api("/api/meta");
      state.meta = meta;
      const mLim = (meta.limits && meta.limits.main) || meta.limits || state.limits.main;
      const tLim = (meta.limits && meta.limits.takeaway) || state.limits.takeaway;
      state.limits = { main: mLim, takeaway: tLim };

      const mainRange = $("mainRange");
      mainRange.min = mLim.min;
      mainRange.max = mLim.max;
      mainRange.value = mLim.default;

      const twRange = $("takeawayRange");
      twRange.min = tLim.min;
      twRange.max = tLim.max;
      twRange.value = tLim.default;

      $("ttlHint").textContent = meta.token_ttl_min;
      const modeText = meta.mode === "ai"
        ? `AI 实时撰写 · 每次内容不同 · ${meta.model}`
        : "内置知识库模式 · 未配置模型服务";
      $("modeLine").textContent = modeText;
      $("modeLine").title = modeText;
      $("srcLine").textContent = meta.mode === "ai" ? "大模型实时生成" : "内置知识库";

      syncMain(mLim.default);
      syncTakeaway(tLim.default);
      syncFontSize(meta.default_font_size || "medium");
      syncDiversity((meta.diversity && meta.diversity.default) ?? 0.85);
      stage("idle");
    } catch (e) {
      if (e.status === 401) doLogout(e.message);
      else toast(e.message);
    }
  }

  /* ---------- 字数与字号控件 ---------- */
  function syncMain(v) {
    const { min, max } = state.limits.main;
    v = Math.max(min, Math.min(max, Math.round(Number(v))));
    $("mainVal").textContent = v;
    $("mainEcho").textContent = v;
    $("mainRange").value = v;
    const pct = max > min ? ((v - min) / (max - min)) * 100 : 50;
    $("mainRange").style.setProperty("--pct", `${pct}%`);
    document.querySelectorAll(".main-chip").forEach((c) =>
      c.classList.toggle("active", Number(c.dataset.v) === v));
  }

  function syncTakeaway(v) {
    const { min, max } = state.limits.takeaway;
    v = Math.max(min, Math.min(max, Math.round(Number(v))));
    $("takeawayVal").textContent = v;
    $("takeawayEcho").textContent = v;
    $("takeawayRange").value = v;
    const pct = max > min ? ((v - min) / (max - min)) * 100 : 50;
    $("takeawayRange").style.setProperty("--pct", `${pct}%`);
    document.querySelectorAll(".takeaway-chip").forEach((c) =>
      c.classList.toggle("active", Number(c.dataset.v) === v));
  }

  function syncFontSize(fs) {
    state.fontSize = FONT_LABELS[fs] ? fs : "medium";
    $("fontSizeLabel").textContent = FONT_LABELS[state.fontSize];
    document.querySelectorAll(".font-chip").forEach((c) =>
      c.classList.toggle("active", c.dataset.fs === state.fontSize));
  }

  function syncDiversity(v) {
    const num = Math.max(0, Math.min(1, Number(v)));
    state.diversity = Number.isFinite(num) ? Math.round(num * 100) / 100 : 0.85;
    const key = state.diversity.toFixed(2);
    const label = DIVERSITY_LABELS[key] || "自定义";
    const el = $("diversityLabel");
    if (el) el.textContent = `${label} · ${key}`;
    document.querySelectorAll(".div-chip").forEach((c) =>
      c.classList.toggle("active", Math.abs(Number(c.dataset.div) - state.diversity) < 0.01));
  }

  /* ---------- 生成 ---------- */
  async function generate() {
    const mainChars = Number($("mainRange").value);
    const takeawayChars = Number($("takeawayRange").value);
    const fillTeaching = $("teachingToggle").checked;
    $("genBtn").disabled = true;
    $("regenBtn").disabled = true;
    stage("progress");
    $("progressPct").textContent = "0%";
    $("progressMsg").textContent = "正在连接生成服务…";
    $("barFill").style.width = "2%";
    $("skeleton").innerHTML = Array.from({ length: 18 }, () => "<i></i>").join("");
    scrollStageIntoView("progressBox");
    try {
      const job = await api("/api/notes/generate", {
        method: "POST",
        body: JSON.stringify({
          chars: mainChars,
          main_chars: mainChars,
          takeaway_chars: takeawayChars,
          font_size: state.fontSize,
          fill_teaching: fillTeaching,
          diversity: state.diversity,
        }),
      });
      state.job = job;
      pollJob(job.id);
    } catch (e) {
      $("genBtn").disabled = false;
      $("regenBtn").disabled = false;
      stage("idle");
      if (e.status === 401) doLogout(e.message);
      else toast(e.message, 3600);
    }
  }

  function pollJob(id) {
    clearInterval(state.poll);
    state.poll = setInterval(async () => {
      try {
        const job = await api(`/api/notes/jobs/${id}`);
        state.job = job;
        const pct = Math.max(0, Math.min(100, job.progress || 0));
        $("barFill").style.width = `${pct}%`;
        $("progressPct").textContent = `${pct}%`;
        $("progressMsg").textContent = job.message || "生成中…";
        if (job.status === "done") {
          clearInterval(state.poll);
          renderResult(job);
        } else if (job.status === "error") {
          clearInterval(state.poll);
          $("genBtn").disabled = false;
          $("regenBtn").disabled = false;
          stage("idle");
          toast(job.error || "生成失败，请重试", 4200);
        }
      } catch (e) {
        clearInterval(state.poll);
        $("genBtn").disabled = false;
        $("regenBtn").disabled = false;
        if (e.status === 401) doLogout(e.message);
        else {
          stage("idle");
          toast(e.message);
        }
      } finally {
        if (state.job && state.job.status === "done") {
          $("genBtn").disabled = false;
          $("regenBtn").disabled = false;
        }
      }
    }, 900);
  }

  /**
   * 下载 PDF 前暂时挂起尚未加载完的缩略图请求，避免与 PDF 争抢同一条 HTTP/2 连接带宽。
   */
  function deferPendingThumbnails(resumeMs = 3500) {
    clearTimeout(state.thumbResumeTimer);
    const deferred = [];
    document.querySelectorAll("#pages img").forEach((img) => {
      const src = img.getAttribute("src");
      if (src && !img.complete) {
        img.dataset.pendingSrc = src;
        img.removeAttribute("src");
        deferred.push(img);
      }
    });
    if (!deferred.length) return;
    state.thumbResumeTimer = setTimeout(() => {
      deferred.forEach((img) => {
        if (img.isConnected && img.dataset.pendingSrc && !img.getAttribute("src")) {
          img.setAttribute("src", img.dataset.pendingSrc);
          delete img.dataset.pendingSrc;
        }
      });
    }, resumeMs);
  }

  function renderResult(job) {
    $("genBtn").disabled = false;
    $("regenBtn").disabled = false;
    clearTimeout(state.thumbResumeTimer);
    state.dlCooldownUntil = 0;
    stage("result");
    const pages = $("pages");
    pages.innerHTML = "";
    state.pageUrls = [];
    state.thumbUrls = [];
    state.pageStats = [];

    const mainArr = (job.main_chars && job.main_chars.length) ? job.main_chars : (job.chars || []);
    const twArr = job.takeaway_chars || [];
    const thumbTpl = job.thumb_url || job.page_url;

    for (let i = 1; i <= job.pages; i++) {
      const fullUrl = job.page_url.replace("{n}", i);
      const thumbUrl = thumbTpl.replace("{n}", i);
      state.pageUrls.push(fullUrl);
      state.thumbUrls.push(thumbUrl);
      const mc = mainArr[i - 1] ?? job.main_target ?? job.target;
      const tc = twArr[i - 1] ?? job.takeaway_target ?? 100;
      state.pageStats.push({ main: mc, takeaway: tc });

      const card = document.createElement("a");
      card.className = "page-card";
      card.href = "javascript:void(0)";
      // 固定逻辑宽高与 .page-card 的 aspect-ratio 配合，使浏览器原生 loading="lazy" 真正生效；
      // 网格列表加载轻量缩略图，点击灯箱后再按需加载高清原图。
      card.innerHTML = `<img loading="lazy" decoding="async" width="320" height="453" src="${thumbUrl}" alt="第 ${i} 页"><span>${i}</span>`;
      card.title = `第 ${i} 页 · 重点 ${mc} 字 / 心得 ${tc} 字`;
      card.addEventListener("click", (ev) => {
        ev.preventDefault();
        openLightbox(i - 1);
      });
      pages.appendChild(card);
    }

    const dl = $("downloadBtn");
    dl.href = job.file_url;
    $("inAppTip").classList.toggle("hidden", !IS_IN_APP_BROWSER);

    const avgMain = mainArr.length
      ? Math.round(mainArr.reduce((a, b) => a + b, 0) / mainArr.length)
      : (job.main_target || job.target);
    const avgTw = twArr.length
      ? Math.round(twArr.reduce((a, b) => a + b, 0) / twArr.length)
      : (job.takeaway_target || 100);
    const uniq = job.uniqueness || {};
    const divTxt = typeof uniq.diversity === "number" ? ` · 随机化 ${uniq.diversity.toFixed(2)}` : "";
    $("resultSub").textContent = `重点均约 ${avgMain} 字 · 心得均约 ${avgTw} 字${divTxt} · 点击任意页放大 · 可下载 PDF`;

    const notes = $("notesBox");
    if (job.notes && job.notes.length) {
      notes.textContent = "";
      const b = document.createElement("b");
      b.textContent = "提示：";
      notes.appendChild(b);
      notes.appendChild(document.createTextNode(job.notes.join("；")));
      notes.classList.remove("hidden");
    } else {
      notes.classList.add("hidden");
    }
    if (MOBILE_LAYOUT_MQ.matches) {
      scrollStageIntoView("resultBox");
    } else {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }

  /* ---------- 灯箱（支持手势切页、放大查看与背景滚锁） ---------- */
  function setLightboxZoom(zoomed) {
    state.lbZoomed = Boolean(zoomed);
    const stageEl = $("lbStage");
    const zoomBtn = $("lbZoomBtn");
    if (stageEl) {
      stageEl.classList.toggle("zoomed", state.lbZoomed);
      stageEl.scrollTop = 0;
      stageEl.scrollLeft = 0;
    }
    if (zoomBtn) {
      zoomBtn.textContent = state.lbZoomed ? "还原" : "放大";
    }
  }

  function preloadNeighbor(idx) {
    const n = state.pageUrls.length;
    if (n <= 1) return;
    // 灯箱打开后仅预加载下一页高清图，减少弱网下的并发带宽占用
    const im = new Image();
    im.src = state.pageUrls[(idx + 1) % n];
  }

  function openLightbox(idx) {
    state.lbIndex = idx;
    setLightboxZoom(false);
    $("lightbox").classList.remove("hidden");
    document.body.classList.add("lb-open");
    updateLightbox();
  }

  function updateLightbox() {
    const urls = state.pageUrls;
    if (!urls.length) return;
    const i = (state.lbIndex + urls.length) % urls.length;
    state.lbIndex = i;
    setLightboxZoom(false);
    $("lbImg").src = urls[i];
    const st = state.pageStats[i];
    $("lbCount").textContent = st
      ? `${i + 1} / ${urls.length} · 重点 ${st.main} 字 / 心得 ${st.takeaway} 字`
      : `${i + 1} / ${urls.length}`;
    preloadNeighbor(i);
  }

  function stepLightbox(delta) {
    if (!state.pageUrls.length) return;
    state.lbIndex += delta;
    updateLightbox();
  }

  function closeLightbox() {
    $("lightbox").classList.add("hidden");
    document.body.classList.remove("lb-open");
    setLightboxZoom(false);
  }

  /**
   * 绑定灯箱触摸交互：未放大时左右滑切页，双击图片切换放大/还原。
   */
  function bindLightboxTouch() {
    const stageEl = $("lbStage");
    const imgEl = $("lbImg");
    let startX = 0;
    let startY = 0;
    let tracking = false;
    let tapStartX = 0;
    let tapStartY = 0;
    let lastTap = 0;

    stageEl.addEventListener("touchstart", (e) => {
      if (e.touches.length !== 1) {
        tracking = false;
        return;
      }
      tapStartX = e.touches[0].clientX;
      tapStartY = e.touches[0].clientY;
      if (state.lbZoomed) {
        tracking = false;
        return;
      }
      startX = tapStartX;
      startY = tapStartY;
      tracking = true;
    }, { passive: true });

    stageEl.addEventListener("touchend", (e) => {
      if (!tracking || state.lbZoomed || !e.changedTouches.length) return;
      tracking = false;
      const dx = e.changedTouches[0].clientX - startX;
      const dy = e.changedTouches[0].clientY - startY;
      if (Math.abs(dx) >= 42 && Math.abs(dx) > Math.abs(dy) * 1.3) {
        lastTap = 0;
        stepLightbox(dx < 0 ? 1 : -1);
      }
    }, { passive: true });

    imgEl.addEventListener("touchend", (e) => {
      if (e.changedTouches.length !== 1) return;
      const dx = Math.abs(e.changedTouches[0].clientX - tapStartX);
      const dy = Math.abs(e.changedTouches[0].clientY - tapStartY);
      if (dx > 12 || dy > 12) return;
      const now = Date.now();
      if (now - lastTap < 280) {
        e.preventDefault();
        setLightboxZoom(!state.lbZoomed);
        lastTap = 0;
      } else {
        lastTap = now;
      }
    });
  }

  /* ---------- 事件 ---------- */
  $("loginBtn").addEventListener("click", doLogin);
  $("codeInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !state.composingCode) doLogin();
  });
  $("codeInput").addEventListener("compositionstart", () => {
    state.composingCode = true;
  });
  $("codeInput").addEventListener("compositionend", (e) => {
    state.composingCode = false;
    formatCodeInput(e.target);
  });
  $("codeInput").addEventListener("input", (e) => {
    if (state.composingCode || e.isComposing) return;
    formatCodeInput(e.target);
  });
  $("logoutBtn").addEventListener("click", () => doLogout(""));
  $("genBtn").addEventListener("click", generate);
  $("regenBtn").addEventListener("click", generate);
  $("downloadBtn").addEventListener("click", (e) => {
    const href = $("downloadBtn").getAttribute("href");
    if (!href) {
      e.preventDefault();
      return;
    }
    const now = Date.now();
    if (now < state.dlCooldownUntil) {
      e.preventDefault();
      toast("PDF 正在下载中，请稍候，无需重复点击", 2400);
      return;
    }
    state.dlCooldownUntil = now + 4000;
    deferPendingThumbnails(3500);
    toast("已开始下载 PDF，请稍候…", 2600);
  });
  $("mainRange").addEventListener("input", (e) => syncMain(e.target.value));
  $("takeawayRange").addEventListener("input", (e) => syncTakeaway(e.target.value));
  document.querySelectorAll(".main-chip").forEach((c) =>
    c.addEventListener("click", () => syncMain(c.dataset.v)));
  document.querySelectorAll(".takeaway-chip").forEach((c) =>
    c.addEventListener("click", () => syncTakeaway(c.dataset.v)));
  document.querySelectorAll(".font-chip").forEach((c) =>
    c.addEventListener("click", () => syncFontSize(c.dataset.fs)));
  document.querySelectorAll(".div-chip").forEach((c) =>
    c.addEventListener("click", () => syncDiversity(c.dataset.div)));
  $("lightbox").addEventListener("click", (e) => {
    if (e.target.id === "lightbox" || e.target.id === "lbStage" || e.target.classList.contains("lb-close")) {
      closeLightbox();
    }
  });
  $("lbZoomBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    setLightboxZoom(!state.lbZoomed);
  });
  $("lbImg").addEventListener("dblclick", (e) => {
    e.stopPropagation();
    setLightboxZoom(!state.lbZoomed);
  });
  document.querySelector(".lb-prev, .prev").addEventListener("click", (e) => {
    e.stopPropagation();
    stepLightbox(-1);
  });
  document.querySelector(".next").addEventListener("click", (e) => {
    e.stopPropagation();
    stepLightbox(1);
  });
  document.addEventListener("keydown", (e) => {
    if ($("lightbox").classList.contains("hidden")) return;
    if (e.key === "Escape") closeLightbox();
    if (e.key === "ArrowLeft") stepLightbox(-1);
    if (e.key === "ArrowRight") stepLightbox(1);
  });
  bindLightboxTouch();

  /* ---------- 启动 ---------- */
  (async () => {
    const saved = sessionStorage.getItem("note_token");
    if (saved) {
      try {
        const { token, exp } = JSON.parse(saved);
        if (token && exp > Date.now() / 1000 + 5) {
          saveSession(token, exp);
          await enterApp();
          return;
        }
      } catch (_) {}
      clearSession();
    }
    showView("login");
    if (!COARSE_POINTER_MQ.matches) {
      setTimeout(() => $("codeInput").focus(), 120);
    }
  })();
})();
