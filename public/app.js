(() => {
  "use strict";

  const ICONS = {
    maximize: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3H5a2 2 0 0 0-2 2v3"/><path d="M21 8V5a2 2 0 0 0-2-2h-3"/><path d="M3 16v3a2 2 0 0 0 2 2h3"/><path d="M16 21h3a2 2 0 0 0 2-2v-3"/></svg>',
    external: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>',
    download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/></svg>',
  };
  const BRAND_PALETTE = [
    "#14766d", "#ee5d38", "#6a57c8", "#187bb0",
    "#b18414", "#c04470", "#4c833d", "#7f5a38",
  ];
  const EMPTY_DATA = {
    generated_at: null,
    summary: {
      total: 0, new_7d: 0, brands: 0, categories: 0,
      sources_total: 0, sources_ok: 0, storage_bytes: 0,
      last_success_at: null, last_run_status: null, last_run_at: null,
    },
    facets: { brands: {}, categories: {}, orientations: {} },
    posters: [], sources: [], runs: [],
  };

  let DATA = window.POSTER_RADAR_DATA || EMPTY_DATA;
  const viewStoreKey = "poster-radar-view";
  const hasLocalBackend = ["127.0.0.1", "localhost"].includes(location.hostname)
    && location.protocol.startsWith("http");
  let savedView = "masonry";
  try {
    savedView = localStorage.getItem(viewStoreKey) || "masonry";
  } catch (_error) {
    savedView = "masonry";
  }

  const state = {
    brands: new Set(),
    category: "all",
    orientation: "all",
    time: "all",
    search: "",
    sort: "curated",
    view: savedView === "grid" ? "grid" : "masonry",
    limit: 24,
    filtered: [],
    activePoster: null,
    lastFocus: null,
    collecting: false,
  };

  const $ = (selector, scope = document) => scope.querySelector(selector);
  const $$ = (selector, scope = document) => Array.from(scope.querySelectorAll(selector));
  const posterMap = new Map();

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function brandColor(name) {
    let hash = 0;
    for (const char of String(name)) {
      hash = ((hash << 5) - hash + char.charCodeAt(0)) | 0;
    }
    return BRAND_PALETTE[Math.abs(hash) % BRAND_PALETTE.length];
  }

  function parseDate(value) {
    if (!value) return null;
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  function formatDateTime(value, compact = false) {
    const date = parseDate(value);
    if (!date) return "尚未采集";
    const now = new Date();
    const sameYear = now.getFullYear() === date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, "0");
    const day = String(date.getDate()).padStart(2, "0");
    const hour = String(date.getHours()).padStart(2, "0");
    const minute = String(date.getMinutes()).padStart(2, "0");
    if (compact) {
      return sameYear ? `${month}-${day} ${hour}:${minute}` : `${date.getFullYear()}-${month}-${day} ${hour}:${minute}`;
    }
    return `${sameYear ? "" : `${date.getFullYear()}年`}${date.getMonth() + 1}月${date.getDate()}日 ${hour}:${minute}`;
  }

  function formatBytes(bytes) {
    const value = Number(bytes) || 0;
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${Math.round(value / 1024)} KB`;
    return `${(value / 1024 / 1024).toFixed(1)} MB`;
  }

  function formatFullDate(value) {
    const date = parseDate(value);
    if (!date) return "-";
    const pad = (number) => String(number).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }

  function orientationOf(poster) {
    if (poster.height > poster.width * 1.08) return "portrait";
    if (poster.width > poster.height * 1.08) return "landscape";
    return "square";
  }

  function statusClass(source) {
    if (!source.last_status) return "";
    if (source.last_status === "ok") return "ok";
    if (source.last_status === "empty") return "empty";
    return "error";
  }

  function statusText(source) {
    return {
      ok: "运行正常",
      empty: "未提取到素材",
      error: "采集失败",
    }[source.last_status] || "等待首次采集";
  }

  function sanitizeFilename(title) {
    return String(title || "poster")
      .replace(/[\\/:*?"<>|]+/g, "-")
      .replace(/\s+/g, "-")
      .slice(0, 48)
      .replace(/-+$/g, "") || "poster";
  }

  function showToast(message, type = "info") {
    const toast = $("#toast");
    toast.textContent = message;
    toast.className = `toast show${type === "error" ? " error" : ""}`;
    window.clearTimeout(showToast.timer);
    showToast.timer = window.setTimeout(() => {
      toast.className = "toast";
    }, 3200);
  }

  function sanitizeFilters() {
    const validBrands = new Set(Object.keys(DATA.facets?.brands || {}));
    for (const brand of Array.from(state.brands)) {
      if (!validBrands.has(brand)) state.brands.delete(brand);
    }
    if (state.category !== "all" && !(state.category in (DATA.facets?.categories || {}))) {
      state.category = "all";
    }
  }

  function computeFiltered() {
    sanitizeFilters();
    const query = state.search.trim().toLocaleLowerCase("zh-CN");
    const items = (DATA.posters || []).filter((poster) => {
      if (state.brands.size && !state.brands.has(poster.brand)) return false;
      if (state.category !== "all" && poster.category !== state.category) return false;
      if (state.orientation !== "all" && orientationOf(poster) !== state.orientation) return false;
      if (state.time === "new" && !poster.is_new) return false;
      if (query) {
        const haystack = `${poster.title} ${poster.brand} ${poster.category} ${poster.campaign} ${poster.alt || ""}`.toLocaleLowerCase("zh-CN");
        if (!haystack.includes(query)) return false;
      }
      return true;
    });

    const sorters = {
      curated: (a, b) => (b.priority || 50) - (a.priority || 50) || a.id - b.id,
      newest: (a, b) => String(b.first_seen_at).localeCompare(String(a.first_seen_at)) || b.id - a.id,
      oldest: (a, b) => String(a.first_seen_at).localeCompare(String(b.first_seen_at)) || a.id - b.id,
      largest: (a, b) => (b.width * b.height) - (a.width * a.height) || b.id - a.id,
      brand: (a, b) => String(a.brand).localeCompare(String(b.brand), "zh-CN") || String(b.first_seen_at).localeCompare(String(a.first_seen_at)) || b.id - a.id,
    };
    items.sort(sorters[state.sort] || sorters.curated);
    state.filtered = items;
  }

  function renderStats() {
    const summary = DATA.summary || EMPTY_DATA.summary;
    $("#statTotal").textContent = summary.total ?? 0;
    $("#statBrands").textContent = summary.brands ?? 0;
    $("#statSourcesOk").textContent = summary.sources_ok ?? 0;
    $("#statSourcesTotal").textContent = summary.sources_total ?? 0;
    $("#statNew").textContent = summary.new_7d ?? 0;
    $("#lastCollectText").textContent = formatDateTime(summary.last_run_at || summary.last_success_at, true);
    const liveDot = $("#liveDot");
    const latestStatus = summary.last_run_status;
    liveDot.className = `live-dot ${latestStatus === "success" ? "ok" : latestStatus === "failed" ? "error" : latestStatus === "partial" ? "empty" : ""}`;

    const enabledSources = (DATA.sources || []).filter((source) => source.enabled);
    const okCount = enabledSources.filter((source) => source.last_status === "ok").length;
    $("#sourceHealthText").textContent = `${okCount}/${enabledSources.length}`;
    const healthDot = $("#sourceHealthDot");
    healthDot.className = `status-dot ${okCount === enabledSources.length && enabledSources.length ? "ok" : okCount ? "empty" : "error"}`;
  }

  function renderFilterFacets() {
    const brands = Object.entries(DATA.facets?.brands || {});
    const brandHtml = brands.map(([brand, count]) => `
      <label class="brand-option">
        <input type="checkbox" value="${escapeHtml(brand)}">
        <span class="brand-dot" style="background:${brandColor(brand)}"></span>
        <span class="brand-option-name">${escapeHtml(brand)}</span>
        <span class="brand-option-count">${count}</span>
      </label>
    `).join("");
    $("#brandList").innerHTML = brandHtml;

    const categories = Object.entries(DATA.facets?.categories || {});
    $("#categoryFilter").innerHTML = [
      `<button type="button" data-category="all">全部类别</button>`,
      ...categories.map(([category, count]) => `<button type="button" data-category="${escapeHtml(category)}">${escapeHtml(category)} · ${count}</button>`),
    ].join("");
  }

  function renderSources() {
    const enabledSources = (DATA.sources || []).filter((source) => source.enabled);
    $("#sourceList").innerHTML = enabledSources.map((source) => `
      <div class="source-item" title="${escapeHtml(source.last_error || statusText(source))}">
        <span class="status-dot ${statusClass(source)}"></span>
        <span class="source-item-main">
          <strong>${escapeHtml(source.brand)} · ${escapeHtml(source.campaign)}</strong>
          <small>${escapeHtml(statusText(source))}</small>
        </span>
        <span class="source-item-count">${source.poster_count} 张</span>
      </div>
    `).join("");
  }

  function syncControls() {
    $$('#brandList input[type="checkbox"]').forEach((input) => {
      input.checked = state.brands.has(input.value);
    });
    $$("#categoryFilter [data-category]").forEach((button) => {
      button.classList.toggle("active", button.dataset.category === state.category);
    });
    $$("#orientationFilter [data-orientation]").forEach((button) => {
      button.classList.toggle("active", button.dataset.orientation === state.orientation);
    });
    $$("#timeFilter [data-time]").forEach((button) => {
      button.classList.toggle("active", button.dataset.time === state.time);
    });
    $$(".view-switch [data-view]").forEach((button) => {
      button.classList.toggle("active", button.dataset.view === state.view);
    });
    $("#sortSelect").value = state.sort;
    $("#searchInput").value = state.search;

    const activeCount = state.brands.size
      + (state.category !== "all" ? 1 : 0)
      + (state.orientation !== "all" ? 1 : 0)
      + (state.time !== "all" ? 1 : 0);
    const badge = $("#filterCount");
    badge.textContent = activeCount;
    badge.hidden = activeCount === 0;
  }

  function cardHtml(poster) {
    const title = escapeHtml(poster.title);
    const filename = `${sanitizeFilename(poster.title)}.${poster.format === "jpeg" ? "jpg" : poster.format}`;
    const newBadge = poster.is_new ? '<span class="badge-new">新收录</span>' : "";
    return `
      <article class="poster-card" data-id="${poster.id}">
        <div class="poster-media">
          <img src="${escapeHtml(poster.image)}" alt="${title}" width="${poster.width}" height="${poster.height}" loading="lazy" decoding="async" draggable="false">
          ${newBadge}
          <button type="button" class="poster-hit" data-action="open" aria-label="查看 ${title} 详情"></button>
          <div class="card-actions">
            <button type="button" class="card-action" data-action="open" aria-label="查看详情" title="查看详情">${ICONS.maximize}</button>
            <a class="card-action" href="${escapeHtml(poster.image_url)}" target="_blank" rel="noopener noreferrer" aria-label="打开原图" title="打开原图">${ICONS.external}</a>
            <a class="card-action" href="${escapeHtml(poster.image)}" download="${escapeHtml(filename)}" aria-label="下载本地图片" title="下载本地图片">${ICONS.download}</a>
          </div>
        </div>
        <div class="poster-body" data-action="open">
          <div class="poster-topline">
            <span class="brand-name"><span class="brand-dot" style="background:${brandColor(poster.brand)}"></span>${escapeHtml(poster.brand)}</span>
            <span class="category-name">· ${escapeHtml(poster.category)}</span>
          </div>
          <h2 class="poster-title">${title}</h2>
          <div class="poster-meta">
            <span>${poster.width} × ${poster.height}</span>
            <span>${escapeHtml(String(poster.format).toUpperCase())} · ${formatBytes(poster.bytes)}</span>
          </div>
        </div>
      </article>
    `;
  }

  function renderGallery() {
    computeFiltered();
    const grid = $("#galleryGrid");
    const items = state.filtered;
    grid.className = `gallery ${state.view}`;
    $("#resultCount").textContent = `${items.length} 张`;
    $("#emptyState").hidden = items.length !== 0;
    grid.hidden = items.length === 0;
    if (!items.length) {
      grid.innerHTML = "";
      $("#galleryFooter").hidden = true;
      return;
    }
    const visible = items.slice(0, state.limit);
    grid.innerHTML = visible.map(cardHtml).join("");
    const remaining = items.length - visible.length;
    const footer = $("#galleryFooter");
    const button = $("#loadMoreBtn");
    footer.hidden = remaining <= 0;
    button.textContent = remaining > 0 ? `加载更多 · 还有 ${remaining} 张` : "加载更多";
  }

  function renderAll() {
    posterMap.clear();
    for (const poster of DATA.posters || []) posterMap.set(Number(poster.id), poster);
    renderStats();
    renderFilterFacets();
    renderSources();
    syncControls();
    renderGallery();
  }

  function resetFilters(keepSearch = false) {
    state.brands.clear();
    state.category = "all";
    state.orientation = "all";
    state.time = "all";
    if (!keepSearch) state.search = "";
    state.limit = 24;
    syncControls();
    renderGallery();
  }

  function openModal(posterId) {
    const poster = posterMap.get(Number(posterId));
    if (!poster) return;
    state.activePoster = poster;
    state.lastFocus = document.activeElement;
    const modal = $("#posterModal");
    $("#modalVisual").innerHTML = `<img src="${escapeHtml(poster.image)}" alt="${escapeHtml(poster.title)}">`;
    $("#modalBrandDot").style.background = brandColor(poster.brand);
    $("#modalBrand").textContent = poster.brand;
    $("#modalCategory").textContent = poster.category;
    $("#modalTitle").textContent = poster.title;
    $("#modalCampaign").textContent = poster.campaign || poster.category;
    const formatLabel = poster.format === "jpeg" ? "JPG" : String(poster.format).toUpperCase();
    const specs = [
      ["画面尺寸", `${poster.width} × ${poster.height}`],
      ["文件格式", `${formatLabel} · ${formatBytes(poster.bytes)}`],
      ["首次收录", formatFullDate(poster.first_seen_at)],
      ["来源活动", poster.campaign || "-"],
    ];
    $("#modalSpecs").innerHTML = specs.map(([label, value]) => `<dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd>`).join("");
    $("#modalOriginal").href = poster.image_url;
    $("#modalSource").href = poster.page_url;
    $("#modalCopy").dataset.url = poster.image_url;
    modal.hidden = false;
    document.body.style.overflow = "hidden";
    window.requestAnimationFrame(() => $("#modalClose").focus());
  }

  function closeModal() {
    if (!$("#posterModal").hidden) {
      $("#posterModal").hidden = true;
      state.activePoster = null;
      document.body.style.overflow = "";
      if (state.lastFocus && typeof state.lastFocus.focus === "function") state.lastFocus.focus();
    }
  }

  function openSidebar() {
    $("#sidebar").classList.add("open");
    $("#filterBackdrop").classList.add("open");
    window.setTimeout(() => $("#sidebarClose").focus(), 80);
  }

  function closeSidebar() {
    $("#sidebar").classList.remove("open");
    $("#filterBackdrop").classList.remove("open");
  }

  async function copyText(value) {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch (_error) {
      const area = document.createElement("textarea");
      area.value = value;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (_copyError) { ok = false; }
      area.remove();
      return ok;
    }
  }

  function exportCsv() {
    computeFiltered();
    const items = state.filtered;
    if (!items.length) {
      showToast("当前筛选下没有可导出的海报", "error");
      return;
    }
    const columns = ["id", "title", "brand", "category", "campaign", "width", "height", "format", "bytes", "first_seen_at", "source_page", "original_image_url", "local_image"];
    const rows = items.map((poster) => [
      poster.id, poster.title, poster.brand, poster.category, poster.campaign,
      poster.width, poster.height, poster.format, poster.bytes, poster.first_seen_at,
      poster.page_url, poster.image_url, `public/${poster.image}`,
    ]);
    const csvCell = (value) => `"${String(value ?? "").replaceAll('"', '""')}"`;
    const csv = "\ufeff" + [columns, ...rows].map((row) => row.map(csvCell).join(",")).join("\r\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    const href = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    const now = new Date();
    const stamp = [now.getFullYear(), String(now.getMonth() + 1).padStart(2, "0"), String(now.getDate()).padStart(2, "0")].join("");
    anchor.href = href;
    anchor.download = `poster-radar-${stamp}.csv`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => URL.revokeObjectURL(href), 1000);
    showToast(`已导出 ${items.length} 张海报清单`);
  }

  async function collectNow() {
    if (state.collecting) return;
    if (!hasLocalBackend) {
      location.reload();
      return;
    }
    state.collecting = true;
    const button = $("#refreshBtn");
    const label = $("#refreshLabel");
    const lastText = $("#lastCollectText");
    button.disabled = true;
    button.classList.add("loading");
    label.textContent = "采集中…";
    lastText.textContent = `正在检查 ${DATA.summary?.sources_total || 0} 个来源`;
    try {
      const response = await fetch("/api/collect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const payload = await response.json().catch(() => ({ ok: false, error: "采集服务返回异常" }));
      if (!response.ok || !payload.ok) {
        const detail = payload.error || payload.result?.errors?.join("；") || "采集未完成";
        throw new Error(detail);
      }
      const dataResponse = await fetch(`/data.json?t=${Date.now()}`, { cache: "no-store" });
      if (!dataResponse.ok) throw new Error("新数据读取失败");
      DATA = await dataResponse.json();
      renderAll();
      showToast(`采集完成，新增 ${payload.result?.new_items ?? 0} 张海报`);
    } catch (error) {
      showToast(error.message || "采集失败，请查看终端日志", "error");
      lastText.textContent = formatDateTime(DATA.summary?.last_run_at, true);
    } finally {
      state.collecting = false;
      button.disabled = false;
      button.classList.remove("loading");
      label.textContent = "立即采集";
    }
  }

  function bindEvents() {
    $("#brandList").addEventListener("change", (event) => {
      const input = event.target.closest('input[type="checkbox"]');
      if (!input) return;
      if (input.checked) state.brands.add(input.value);
      else state.brands.delete(input.value);
      state.limit = 24;
      renderGallery();
      syncControls();
    });

    $("#clearBrands").addEventListener("click", () => {
      state.brands.clear();
      state.limit = 24;
      renderGallery();
      syncControls();
    });

    $("#categoryFilter").addEventListener("click", (event) => {
      const button = event.target.closest("[data-category]");
      if (!button) return;
      state.category = button.dataset.category;
      state.limit = 24;
      renderGallery();
      syncControls();
    });

    $("#orientationFilter").addEventListener("click", (event) => {
      const button = event.target.closest("[data-orientation]");
      if (!button) return;
      state.orientation = button.dataset.orientation;
      state.limit = 24;
      renderGallery();
      syncControls();
    });

    $("#timeFilter").addEventListener("click", (event) => {
      const button = event.target.closest("[data-time]");
      if (!button) return;
      state.time = button.dataset.time;
      state.limit = 24;
      renderGallery();
      syncControls();
    });

    $("#searchInput").addEventListener("input", (event) => {
      state.search = event.target.value;
      state.limit = 24;
      renderGallery();
    });

    $("#sortSelect").addEventListener("change", (event) => {
      state.sort = event.target.value;
      state.limit = 24;
      renderGallery();
    });

    $$(".view-switch [data-view]").forEach((button) => {
      button.addEventListener("click", () => {
        state.view = button.dataset.view;
        try { localStorage.setItem(viewStoreKey, state.view); } catch (_error) { /* file mode */ }
        syncControls();
        renderGallery();
      });
    });

    $("#loadMoreBtn").addEventListener("click", () => {
      state.limit += 24;
      renderGallery();
      const lastCard = $$(".poster-card", $("#galleryGrid")).at(-1);
      if (lastCard) lastCard.scrollIntoView({ block: "nearest" });
    });

    $("#resetFilters").addEventListener("click", () => {
      resetFilters(false);
      renderFilterFacets();
      syncControls();
    });

    $("#galleryGrid").addEventListener("click", (event) => {
      const action = event.target.closest('[data-action="open"]');
      if (!action) return;
      const card = action.closest(".poster-card");
      if (card) openModal(card.dataset.id);
    });

    $("#galleryGrid").addEventListener("error", (event) => {
      const target = event.target;
      if (target instanceof HTMLImageElement && target.closest(".poster-media")) {
        target.closest(".poster-media").classList.add("is-broken");
        target.style.visibility = "hidden";
      }
    }, true);

    $("#modalClose").addEventListener("click", closeModal);
    $("#modalBackdrop").addEventListener("click", closeModal);
    $("#modalCopy").addEventListener("click", async () => {
      const ok = await copyText($("#modalCopy").dataset.url || "");
      showToast(ok ? "已复制原图地址" : "复制失败，请手动复制", ok ? "info" : "error");
    });

    $("#filterTrigger").addEventListener("click", openSidebar);
    $("#sidebarClose").addEventListener("click", closeSidebar);
    $("#filterBackdrop").addEventListener("click", closeSidebar);

    $("#sourceToggle").addEventListener("click", () => {
      const list = $("#sourceList");
      const expanded = $("#sourceToggle").getAttribute("aria-expanded") === "true";
      $("#sourceToggle").setAttribute("aria-expanded", String(!expanded));
      list.hidden = expanded;
    });

    $("#exportBtn").addEventListener("click", exportCsv);
    $("#refreshBtn").addEventListener("click", collectNow);

    document.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        closeSidebar();
        $("#searchInput").focus();
        $("#searchInput").select();
        return;
      }
      if (event.key === "Escape") {
        if (!$("#posterModal").hidden) {
          closeModal();
          return;
        }
        closeSidebar();
        return;
      }
      if (!$("#posterModal").hidden && event.key === "Tab") {
        const dialog = $(".modal-dialog");
        const focusable = $$('button:not([disabled]), a[href], input, select, textarea, [tabindex]:not([tabindex="-1"])', dialog)
          .filter((element) => element.offsetParent !== null);
        if (!focusable.length) return;
        const first = focusable[0];
        const last = focusable.at(-1);
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    });
  }

  async function init() {
    if (!hasLocalBackend) {
      $("#refreshLabel").textContent = "刷新数据";
    }
    if (!window.POSTER_RADAR_DATA) {
      try {
        const response = await fetch(`data.json?t=${Date.now()}`, { cache: "no-store" });
        if (response.ok) DATA = await response.json();
      } catch (_error) {
        DATA = EMPTY_DATA;
      }
    }
    bindEvents();
    renderAll();
  }

  init();
})();
