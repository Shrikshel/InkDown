(() => {
  const state = {
    themes: [],
    documents: [],
    sampleDocument: null,
    directory: "",
    tempDirActive: false,
    loopback: false,
    library: { folders: [], total_files: 0, uploaded_files: 0 },
    libraryExpanded: null,
    git: { available: false, is_repo: false, branch: "", statuses: {} },
    activeIndex: 0,
    merge: false,
    format: "pdf",
    fastDraft: false,
    quickRender: true,
    pendingChanges: false,
    renderSeq: 0,
    options: {},
    explicitOptions: new Set(),
    activeBlobUrl: null,
    activeFrameSlot: "a",
    activePreviewKind: "html",
    lastPdfBlob: null,
    abortController: null,
    pdfAbortController: null,
    debounceTimer: null,
    bgPdfTimer: null,
    filterText: "",
  };

  const STORAGE_KEY = "inkdown.studio.v1";

  const $ = (id) => document.getElementById(id);
  const editor = $("editor");
  const frameA = $("preview-frame-a");
  const frameB = $("preview-frame-b");
  const errorBanner = $("error-banner");
  const statusBadge = $("status-badge");
  const studio = $("studio");

  function currentFrame() {
    return state.activeFrameSlot === "a" ? frameA : frameB;
  }

  function backFrame() {
    return state.activeFrameSlot === "a" ? frameB : frameA;
  }

  function swapToBackFrame() {
    const next = backFrame();
    const prev = currentFrame();
    next.classList.add("is-active");
    prev.classList.remove("is-active");
    state.activeFrameSlot = state.activeFrameSlot === "a" ? "b" : "a";
  }

  function persistUiState() {
    try {
      const payload = {
        options: state.options,
        explicitOptions: Array.from(state.explicitOptions),
        quickRender: state.quickRender,
        fastDraft: state.fastDraft,
        fastDraftOptInV2: true,
        format: state.format,
      };
      localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
    } catch {}
  }

  function restoreUiState(cliExplicitSet) {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw);
      if (saved && typeof saved.options === "object" && saved.options !== null) {
        for (const [key, val] of Object.entries(saved.options)) {
          if (!cliExplicitSet.has(key)) {
            state.options[key] = val;
          }
        }
      }
      if (Array.isArray(saved?.explicitOptions)) {
        for (const key of saved.explicitOptions) {
          state.explicitOptions.add(key);
        }
      }
      if (typeof saved?.quickRender === "boolean") state.quickRender = saved.quickRender;
      if (saved?.fastDraftOptInV2 === true && typeof saved?.fastDraft === "boolean") {
        state.fastDraft = saved.fastDraft;
      }
      if (saved?.format === "pdf" || saved?.format === "html") state.format = saved.format;
    } catch {}
  }

  function setStatus(text, kind = "") {
    statusBadge.textContent = text;
    statusBadge.className = "pill" + (kind ? " " + kind : "");
  }

  function setLoading(active, text = "Rendering PDF...") {
    $("loader-text").textContent = text;
    $("preview-loader").classList.toggle("show", active);
    $("btn-generate-big").disabled = active;
  }

  function setSyncing(active, text = "Syncing PDF...") {
    $("sync-pill-text").textContent = text;
    $("sync-pill").classList.toggle("show", active);
  }

  function showError(msg) {
    errorBanner.textContent = msg || "";
    errorBanner.classList.toggle("show", Boolean(msg));
  }

  function activeDoc() {
    return state.documents[state.activeIndex] || null;
  }

  function isDocDirty(doc) {
    return Boolean(doc && doc.source_path && doc.content !== doc.original_content);
  }

  function syncStudioAccent() {
    const t = state.themes.find((item) => item.id === state.options.theme);
    const accent = t ? t.accent : "#38bdf8";
    document.documentElement.style.setProperty("--ui-accent", accent);
    document.documentElement.style.setProperty("--ui-accent-soft", `${accent}26`);
  }

  function updateManualBar() {
    const bar = $("manual-bar");
    bar.classList.toggle("show", !state.quickRender);
    bar.classList.toggle("dirty", !state.quickRender && state.pendingChanges);
    $("btn-generate-big").textContent = state.format === "html" ? "Generate HTML" : "Generate PDF";
    $("manual-hint").textContent = state.pendingChanges
      ? "Pending changes — click Generate to render with your selected config."
      : "Quick Render is Off — preview matches your last generated config.";
  }

  function updateCopySafetyBar() {
    const doc = activeDoc();
    $("active-file-badge").textContent = doc ? (doc.rel_path || doc.name) : "none";
    const dirty = isDocDirty(doc);
    $("copy-safety-bar").classList.toggle("show", dirty);
    $("btn-save-original").style.display = state.loopback && dirty ? "inline-flex" : "none";
  }

  function updateGitPill() {
    const pill = $("git-pill");
    if (state.loopback && state.git?.is_repo) {
      pill.style.display = "inline-flex";
      pill.textContent = `git: ${state.git.branch || "HEAD"}`;
    } else {
      pill.style.display = "none";
    }
  }

  function updateDirChip() {
    const chip = $("dir-chip");
    if (state.directory) {
      chip.style.display = "flex";
      $("dir-path-label").textContent = state.directory;
    } else {
      chip.style.display = "none";
    }
  }

  function updateLibraryBadge() {
    const count = Number(state.library?.uploaded_files ?? state.library?.total_files ?? 0);
    $("library-count").textContent = String(count);
  }

  function renderFileList() {
    const list = $("files-list");
    list.innerHTML = "";
    const q = state.filterText.trim().toLowerCase();
    const statuses = state.git?.statuses || {};

    state.documents.forEach((doc, idx) => {
      const displayName = doc.rel_path || doc.name;
      if (q && !displayName.toLowerCase().includes(q)) return;

      const row = document.createElement("div");
      row.className = "file-item" + (idx === state.activeIndex ? " active" : "");

      if (state.merge) {
        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = doc.included !== false;
        chk.style.accentColor = "var(--ui-accent)";
        chk.addEventListener("click", (e) => e.stopPropagation());
        chk.addEventListener("change", () => {
          doc.included = chk.checked;
          scheduleRender(true);
        });
        row.appendChild(chk);
      }

      const meta = document.createElement("div");
      meta.className = "file-meta";
      const nameEl = document.createElement("div");
      nameEl.className = "file-name";
      nameEl.textContent = doc.name;
      meta.appendChild(nameEl);
      if (doc.rel_path && doc.rel_path !== doc.name) {
        const sub = document.createElement("div");
        sub.className = "file-sub";
        sub.textContent = doc.rel_path;
        meta.appendChild(sub);
      }
      row.appendChild(meta);

      if (isDocDirty(doc)) {
        const dot = document.createElement("span");
        dot.className = "dot-dirty";
        dot.title = "Working copy modified";
        row.appendChild(dot);
      }
      if (doc.source_path && statuses[doc.source_path]) {
        const g = document.createElement("span");
        g.className = "git-tag";
        g.textContent = statuses[doc.source_path];
        row.appendChild(g);
      }
      if (state.documents.length > 1) {
        const close = document.createElement("button");
        close.type = "button";
        close.className = "small ghost";
        close.textContent = "×";
        close.style.padding = "1px 5px";
        close.addEventListener("click", (e) => {
          e.stopPropagation();
          state.documents.splice(idx, 1);
          if (state.activeIndex >= state.documents.length) state.activeIndex = state.documents.length - 1;
          editor.value = activeDoc()?.content || "";
          renderFileList();
          updateCopySafetyBar();
          scheduleRender(true);
        });
        row.appendChild(close);
      }

      row.addEventListener("click", () => {
        if (activeDoc()) activeDoc().content = editor.value;
        state.activeIndex = idx;
        editor.value = doc.content;
        renderFileList();
        updateCopySafetyBar();
        if (!state.merge) scheduleRender(true);
        if (window.innerWidth <= 1024) setMobileTab("write");
      });
      list.appendChild(row);
    });
  }

  function renderThemes() {
    const grid = $("theme-grid");
    grid.innerHTML = "";
    state.themes.forEach((t) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "swatch" + (state.options.theme === t.id ? " active" : "");
      btn.innerHTML = `
        <span class="theme-badge" aria-hidden="true">
          <span class="theme-badge-primary" style="background:${t.accent}"></span>
          <span class="theme-badge-accent" style="background:${t.code_accent || t.accent_soft}"></span>
          <span class="theme-badge-code" style="background:${t.code_bg}"></span>
        </span>
        <span class="tname">${t.name}</span>
      `;
      btn.addEventListener("click", () => {
        state.options.theme = t.id;
        state.explicitOptions.add("theme");
        syncThemeSelection();
        scheduleRender(true);
      });
      grid.appendChild(btn);
    });
    syncThemeSelection();
  }

  function syncThemeSelection() {
    const active = state.options.theme || "";
    $("selected-theme-label").textContent = active ? (state.themes.find((t) => t.id === active)?.name || active) : "Random";
    document.querySelectorAll("#theme-grid .swatch").forEach((el, idx) => {
      el.classList.toggle("active", state.themes[idx]?.id === active);
    });
    syncStudioAccent();
  }

  function syncControlsFromOptions() {
    document.querySelectorAll("[data-opt]").forEach((el) => {
      const key = el.dataset.opt;
      if (el.type === "checkbox") el.checked = Boolean(state.options[key]);
      else el.value = state.options[key] ?? "";
    });
    $("opt-h1-break").checked = !state.options.no_h1_page_break;
    $("opt-page-nums").checked = !state.options.no_page_numbers;
    $("opt-chapter-header").checked = !state.options.no_chapter_header;
    $("opt-notes-enabled").checked = !state.options.no_notes;
    $("opt-stamp-enabled").checked = !state.options.no_stamp;
    $("opt-theme-css").value = state.options.theme_css || "";
    $("opt-merge").checked = state.merge;
    $("opt-fast-draft").checked = state.fastDraft;

    document.querySelectorAll('input[name="quick-render"]').forEach((r) => {
      r.checked = (r.value === "on") === state.quickRender;
    });
    $("mode-pdf").classList.toggle("active", state.format === "pdf");
    $("mode-html").classList.toggle("active", state.format === "html");
    updateManualBar();

    const presets = ["A4", "A5", "Letter", "Legal", "A3", "Tabloid"];
    const paperVal = state.options.paper || "A4";
    const isPreset = presets.includes(paperVal);
    document.querySelectorAll("#paper-cards .paper-card").forEach((btn) => {
      btn.classList.toggle("active", isPreset ? btn.dataset.paper === paperVal : btn.dataset.paper === "__custom__");
    });
    $("custom-paper-wrap").style.display = isPreset ? "none" : "flex";

    const ns = state.options.notes_style || "ruled";
    document.querySelectorAll("#notes-cards .notes-card").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.notesStyle === ns);
    });

    syncThemeSelection();
  }

  function applyPreset(name) {
    const presets = {
      "a5-binder": { paper: "A5", layout: "compact", duplex: true, punch_mark: true, light_code: true, no_tint: true, landscape: false, columns: 1 },
      "a4-study": { paper: "A4", layout: "compact", toc: true, punch_mark: true, duplex: false, landscape: false, columns: 1 },
      "handout": { no_tint: true, no_notes: true, no_stamp: true, light_code: true, duplex: false, landscape: false, columns: 1 },
      "cheatsheet": { paper: "A4", landscape: true, columns: 2, no_h1_page_break: true, no_notes: true },
    };
    const patch = presets[name];
    if (!patch) return;
    Object.entries(patch).forEach(([k, v]) => {
      state.options[k] = v;
      state.explicitOptions.add(k);
    });
    syncControlsFromOptions();
    scheduleRender(true);
  }

  function bindControls() {
    document.querySelectorAll("[data-opt-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.optTab;
        document.querySelectorAll("[data-opt-tab]").forEach((b) => b.classList.toggle("active", b.dataset.optTab === target));
        document.querySelectorAll("[data-opt-panel]").forEach((p) => p.classList.toggle("active", p.dataset.optPanel === target));
      });
    });

    document.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.addEventListener("click", () => applyPreset(btn.dataset.preset));
    });

    document.querySelectorAll("[data-opt]").forEach((el) => {
      const key = el.dataset.opt;
      const evt = el.type === "checkbox" || el.tagName === "SELECT" ? "change" : "input";
      el.addEventListener(evt, () => {
        if (el.type === "checkbox") state.options[key] = el.checked;
        else if (el.type === "number") state.options[key] = Number(el.value || el.min || 1);
        else state.options[key] = el.value;
        state.explicitOptions.add(key);
        scheduleRender(evt === "change");
      });
    });

    const invertToggle = (id, key) => {
      $(id).addEventListener("change", () => {
        state.options[key] = !$(id).checked;
        state.explicitOptions.add(key);
        if (key === "no_notes" && !state.options.no_notes && state.fastDraft) {
          state.fastDraft = false;
          $("opt-fast-draft").checked = false;
        }
        scheduleRender(true);
      });
    };
    invertToggle("opt-h1-break", "no_h1_page_break");
    invertToggle("opt-page-nums", "no_page_numbers");
    invertToggle("opt-chapter-header", "no_chapter_header");
    invertToggle("opt-notes-enabled", "no_notes");
    invertToggle("opt-stamp-enabled", "no_stamp");

    document.querySelectorAll("#paper-cards .paper-card").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = btn.dataset.paper;
        document.querySelectorAll("#paper-cards .paper-card").forEach((b) => b.classList.toggle("active", b === btn));
        if (p === "__custom__") {
          $("custom-paper-wrap").style.display = "flex";
          $("opt-paper").focus();
        } else {
          $("custom-paper-wrap").style.display = "none";
          state.options.paper = p;
          $("opt-paper").value = p;
          state.explicitOptions.add("paper");
          scheduleRender(true);
        }
      });
    });

    document.querySelectorAll("#notes-cards .notes-card").forEach((btn) => {
      btn.addEventListener("click", () => {
        const style = btn.dataset.notesStyle;
        state.options.notes_style = style;
        state.explicitOptions.add("notes_style");
        if (state.fastDraft) {
          state.fastDraft = false;
          $("opt-fast-draft").checked = false;
        }
        document.querySelectorAll("#notes-cards .notes-card").forEach((b) => b.classList.toggle("active", b === btn));
        scheduleRender(true);
      });
    });

    $("opt-theme-css").addEventListener("input", () => {
      state.options.theme_css = $("opt-theme-css").value;
      persistUiState();
      scheduleRender(false);
    });

    $("opt-merge").addEventListener("change", () => {
      state.merge = $("opt-merge").checked;
      renderFileList();
      scheduleRender(true);
    });

    $("opt-fast-draft").addEventListener("change", () => {
      state.fastDraft = $("opt-fast-draft").checked;
      persistUiState();
      scheduleRender(true);
    });

    $("btn-random-theme").addEventListener("click", () => {
      state.options.theme = "";
      state.explicitOptions.delete("theme");
      syncThemeSelection();
      persistUiState();
      scheduleRender(true);
    });

    $("btn-reset-frontmatter").addEventListener("click", () => {
      state.explicitOptions.clear();
      persistUiState();
      scheduleRender(true);
    });
  }

  function cancelPendingBackgroundPdf() {
    clearTimeout(state.bgPdfTimer);
    if (state.pdfAbortController) {
      state.pdfAbortController.abort();
      state.pdfAbortController = null;
    }
    setSyncing(false);
  }

  function scheduleRender(immediate = false) {
    persistUiState();
    clearTimeout(state.debounceTimer);
    cancelPendingBackgroundPdf();
    state.lastPdfBlob = null;
    if (!state.quickRender) {
      state.pendingChanges = true;
      setStatus("Pending", "busy");
      updateManualBar();
      return;
    }
    state.debounceTimer = setTimeout(() => {
      if (state.format === "pdf") {
        renderTwoStagePreview(immediate);
      } else {
        renderPreview({ showOverlay: false });
      }
    }, immediate ? 30 : 200);
  }

  async function requestRender({ format = state.format, fastDraft = state.fastDraft, signal = undefined } = {}) {
    if (activeDoc()) activeDoc().content = editor.value;
    const body = {
      documents: state.documents,
      active_index: state.activeIndex,
      merge: state.merge,
      format,
      fast_draft: fastDraft,
      options: state.options,
      explicit_options: Array.from(state.explicitOptions),
    };
    const resp = await fetch("/api/render", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: signal || state.abortController?.signal,
    });
    if (!resp.ok) {
      let errMsg = `HTTP ${resp.status}`;
      let cancelled = resp.status === 409;
      try {
        const json = await resp.json();
        if (json.error) errMsg = json.error;
        if (json.cancelled) cancelled = true;
      } catch {}
      const err = new Error(errMsg);
      if (cancelled) err.name = "AbortError";
      throw err;
    }
    const blob = await resp.blob();
    return { blob, headers: resp.headers };
  }

  async function applyRenderedFrame({ blob, headers, fmt, reqId }) {
    const targetFrame = backFrame();
    const prevUrl = state.activeBlobUrl;
    const nextUrl = URL.createObjectURL(blob);

    const frameLoaded = new Promise((resolve) => {
      targetFrame.addEventListener("load", resolve, { once: true });
      setTimeout(resolve, 450);
    });

    const prevKind = state.activePreviewKind;
    let prevScrollTop = 0;
    if (fmt === "html" && prevKind === "html") {
      try {
        const prevDoc = currentFrame().contentDocument;
        if (prevDoc) prevScrollTop = prevDoc.documentElement.scrollTop || 0;
      } catch {}
    }

    if (fmt === "pdf") {
      state.lastPdfBlob = blob;
      targetFrame.removeAttribute("srcdoc");
      targetFrame.src = nextUrl + "#navpanes=0";
    } else {
      const htmlText = await blob.text();
      targetFrame.removeAttribute("src");
      targetFrame.srcdoc = htmlText;
    }
    await frameLoaded;
    if (reqId !== state.renderSeq) {
      URL.revokeObjectURL(nextUrl);
      return false;
    }

    if (fmt === "html" && prevKind === "html" && prevScrollTop > 0) {
      try {
        const nextWin = targetFrame.contentWindow;
        if (nextWin) nextWin.scrollTo(0, prevScrollTop);
      } catch {}
    }

    swapToBackFrame();
    state.activePreviewKind = fmt;
    state.activeBlobUrl = nextUrl;
    if (prevUrl) setTimeout(() => URL.revokeObjectURL(prevUrl), 500);

    const pages = headers.get("X-Pages");
    const words = headers.get("X-Words") || "-";
    const readMin = headers.get("X-Reading-Minutes") || "-";
    const theme = headers.get("X-Theme") || "-";
    const ms = headers.get("X-Render-Ms") || "-";
    state.pendingChanges = false;

    $("stat-pages").textContent = "Pages: " + (pages || "Draft");
    $("stat-words").textContent = "Words: " + words;
    $("stat-read").textContent = "Read: ~" + readMin + " min";
    $("stat-theme").textContent = "Theme: " + theme;
    updateManualBar();
    return { ms };
  }

  async function renderTwoStagePreview(immediate = false) {
    if (!state.documents.length) return;
    cancelPendingBackgroundPdf();
    if (state.abortController) state.abortController.abort();
    state.abortController = new AbortController();
    const reqId = ++state.renderSeq;
    setStatus("Drafting...", "busy");
    setLoading(false);
    showError("");

    try {
      const htmlRes = await requestRender({
        format: "html",
        fastDraft: true,
        signal: state.abortController.signal,
      });
      if (reqId !== state.renderSeq) return;
      const applied = await applyRenderedFrame({
        blob: htmlRes.blob,
        headers: htmlRes.headers,
        fmt: "html",
        reqId,
      });
      if (!applied || reqId !== state.renderSeq) return;
      setStatus(`HTML ${applied.ms}ms · syncing PDF`, "busy");
      setSyncing(true, "Syncing PDF...");

      state.bgPdfTimer = setTimeout(async () => {
        if (reqId !== state.renderSeq || state.format !== "pdf") {
          setSyncing(false);
          return;
        }
        state.pdfAbortController = new AbortController();
        try {
          const pdfRes = await requestRender({
            format: "pdf",
            fastDraft: state.fastDraft,
            signal: state.pdfAbortController.signal,
          });
          if (reqId !== state.renderSeq || state.format !== "pdf") return;
          const pdfApplied = await applyRenderedFrame({
            blob: pdfRes.blob,
            headers: pdfRes.headers,
            fmt: "pdf",
            reqId,
          });
          if (!pdfApplied) return;
          setSyncing(false);
          setStatus(`Ready · ${pdfApplied.ms} ms`, "ok");
        } catch (err) {
          if (err.name === "AbortError") return;
          if (reqId === state.renderSeq) {
            setSyncing(false);
            setStatus("PDF Sync Failed", "err");
            showError(err.message);
          }
        }
      }, immediate ? 250 : 850);
    } catch (err) {
      if (err.name === "AbortError") return;
      setSyncing(false);
      setStatus("Error", "err");
      showError(err.message);
    }
  }

  async function renderPreview({ showOverlay = true } = {}) {
    if (!state.documents.length) return;
    cancelPendingBackgroundPdf();
    if (state.abortController) state.abortController.abort();
    state.abortController = new AbortController();
    const reqId = ++state.renderSeq;
    const fmt = state.format;
    setStatus("Rendering...", "busy");
    if (showOverlay) setLoading(true, fmt === "html" ? "Rendering HTML..." : "Rendering PDF...");
    showError("");

    try {
      const { blob, headers } = await requestRender({
        format: fmt,
        fastDraft: state.fastDraft,
        signal: state.abortController.signal,
      });
      if (reqId !== state.renderSeq) return;
      const applied = await applyRenderedFrame({ blob, headers, fmt, reqId });
      if (!applied) return;
      setStatus(`Ready · ${applied.ms} ms`, "ok");
      setLoading(false);
    } catch (err) {
      if (err.name === "AbortError") return;
      if (reqId === state.renderSeq) setLoading(false);
      setStatus("Error", "err");
      showError(err.message);
    }
  }

  function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function baseFileStem() {
    if (state.merge && state.documents.filter((d) => d.included !== false).length > 1) return "merged";
    const name = activeDoc()?.name || "document.md";
    return name.replace(/\.[^.]+$/, "") || "document";
  }

  function quoteShellArg(val) {
    return '"' + String(val).replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"';
  }

  function buildCliCommand() {
    const o = state.options;
    const included = state.documents.filter((d) => d.included !== false);
    const files = state.merge && included.length > 1
      ? included.map((d) => quoteShellArg(d.rel_path || d.name)).join(" ")
      : quoteShellArg(activeDoc()?.rel_path || activeDoc()?.name || "document.md");
    const flags = [];
    if (state.merge && included.length > 1) flags.push("--merge");
    if (o.theme) flags.push(`--theme ${o.theme}`);
    flags.push(`--layout ${o.layout || "compact"}`);
    flags.push(`--paper ${quoteShellArg(o.paper || "A4")}`);
    if (o.margins && String(o.margins).trim()) flags.push(`--margins ${quoteShellArg(String(o.margins).trim())}`);
    if (o.landscape) flags.push("--landscape");
    if (Number(o.columns) > 1) flags.push(`--columns ${o.columns}`);
    if (o.duplex) flags.push("--duplex");
    if (o.punch_mark) flags.push("--punch-mark");
    if (o.toc) {
      flags.push("--toc");
      flags.push(`--toc-depth ${Number(o.toc_depth) || 3}`);
    }
    if (o.title) flags.push(`--title ${quoteShellArg(o.title)}`);
    if (o.font) flags.push(`--font ${quoteShellArg(o.font)}`);
    if (o.mono_font) flags.push(`--mono-font ${quoteShellArg(o.mono_font)}`);
    if (o.no_h1_page_break) flags.push("--no-h1-page-break");
    if (o.no_page_numbers) flags.push("--no-page-numbers");
    if (o.no_chapter_header) flags.push("--no-chapter-header");
    if (o.header_right && o.header_right !== "none") flags.push(`--header-right ${o.header_right}`);
    flags.push(o.no_tint === false ? "--tint" : "--no-tint");
    flags.push(o.light_code === false ? "--dark-code" : "--light-code");
    if (o.line_numbers) flags.push("--line-numbers");
    if (o.chapter_label) flags.push("--chapter-label");
    if (o.section_label) flags.push("--section-label");
    if (o.no_notes) {
      flags.push("--no-notes");
    } else {
      flags.push(`--notes-style ${o.notes_style || "ruled"}`);
    }
    if (o.no_stamp) flags.push("--no-stamp");
    if (o.guess_lang) flags.push("--guess-lang");
    return `inkdown ${files} ${flags.join(" ")}`;
  }

  function buildTomlConfig() {
    const o = state.options;
    const lines = [];
    if (o.theme) lines.push(`theme = "${o.theme}"`);
    lines.push(`layout = "${o.layout || "compact"}"`);
    lines.push(`paper = "${o.paper || "A4"}"`);
    if (o.margins && String(o.margins).trim()) lines.push(`margins = "${String(o.margins).trim()}"`);
    if (o.landscape) lines.push("landscape = true");
    if (Number(o.columns) > 1) lines.push(`columns = ${o.columns}`);
    if (o.duplex) lines.push("duplex = true");
    if (o.punch_mark) lines.push("punch_mark = true");
    if (o.toc) lines.push("toc = true");
    if (Number(o.toc_depth) !== 3) lines.push(`toc_depth = ${o.toc_depth}`);
    if (o.no_chapter_header) lines.push("no_chapter_header = true");
    if (o.header_right && o.header_right !== "none") lines.push(`header_right = "${o.header_right}"`);
    if (o.no_tint === false) lines.push("no_tint = false");
    if (o.light_code === false) lines.push("light_code = false");
    if (o.line_numbers) lines.push("line_numbers = true");
    if (o.chapter_label) lines.push("chapter_label = true");
    if (o.section_label) lines.push("section_label = true");
    if (o.no_notes) lines.push("no_notes = true");
    if (o.notes_style && o.notes_style !== "ruled") lines.push(`notes_style = "${o.notes_style}"`);
    if (o.no_stamp) lines.push("no_stamp = true");
    if (o.guess_lang) lines.push("guess_lang = true");
    return lines.join("\n") + "\n";
  }

  async function copyText(btn, text) {
    const prev = btn.textContent;
    try { await navigator.clipboard.writeText(text); btn.textContent = "Copied!"; }
    catch { window.prompt("Copy:", text); }
    setTimeout(() => { btn.textContent = prev; }, 1200);
  }

  function renderColoredDiff(el, diffText) {
    el.innerHTML = "";
    if (!diffText) {
      el.textContent = "(No differences)";
      return;
    }
    diffText.split("\n").forEach((line) => {
      const span = document.createElement("div");
      if (line.startsWith("+") && !line.startsWith("+++")) span.className = "diff-add";
      else if (line.startsWith("-") && !line.startsWith("---")) span.className = "diff-del";
      else if (line.startsWith("@@")) span.className = "diff-hunk";
      span.textContent = line;
      el.appendChild(span);
    });
  }

  function openModal(id) { $(id).classList.add("open"); }
  function closeModal(id) { $(id).classList.remove("open"); }

  function setMobileTab(tab) {
    studio.dataset.mobileTab = tab;
    document.querySelectorAll("[data-mobile-nav]").forEach((b) => {
      b.classList.toggle("active", b.dataset.mobileNav === tab);
    });
  }

  function setMobileOptionsOpen(open) {
    $("options-pane").classList.toggle("sheet-open", open);
    $("sheet-backdrop").classList.toggle("open", open);
  }

  async function readEntriesRecursively(entry, prefix = "") {
    if (entry.isFile) {
      return new Promise((resolve) => {
        entry.file(async (file) => {
          if (/\.(md|markdown)$/i.test(file.name) && !file.name.startsWith(".")) {
            resolve([{
              name: file.name,
              rel_path: prefix ? `${prefix}/${file.name}` : file.name,
              content: await file.text(),
              original_content: null,
              base_url: state.directory || ".",
              source_path: null,
              included: true,
            }]);
          } else {
            resolve([]);
          }
        });
      });
    }
    if (entry.isDirectory) {
      if (entry.name.startsWith(".") || entry.name === "node_modules" || entry.name === "__pycache__") return [];
      const reader = entry.createReader();
      const readAll = () => new Promise((res) => {
        const acc = [];
        const pump = () => reader.readEntries((batch) => {
          if (!batch.length) res(acc);
          else { acc.push(...batch); pump(); }
        });
        pump();
      });
      const children = await readAll();
      const nested = await Promise.all(children.map((c) => readEntriesRecursively(c, prefix ? `${prefix}/${entry.name}` : entry.name)));
      return nested.flat();
    }
    return [];
  }

  function wireActions() {
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });
    document.querySelectorAll(".modal-backdrop").forEach((bg) => {
      bg.addEventListener("click", (e) => { if (e.target === bg) bg.classList.remove("open"); });
    });

    document.querySelectorAll('input[name="quick-render"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        state.quickRender = radio.value === "on";
        persistUiState();
        updateManualBar();
        if (state.quickRender && state.pendingChanges) renderPreview();
      });
    });

    $("btn-generate-big").addEventListener("click", () => renderPreview());

    $("mode-pdf").addEventListener("click", () => {
      state.format = "pdf";
      $("mode-pdf").classList.add("active");
      $("mode-html").classList.remove("active");
      persistUiState();
      updateManualBar();
      if (state.quickRender) renderPreview({ showOverlay: true });
      else scheduleRender(true);
    });
    $("mode-html").addEventListener("click", () => {
      state.format = "html";
      $("mode-html").classList.add("active");
      $("mode-pdf").classList.remove("active");
      cancelPendingBackgroundPdf();
      persistUiState();
      updateManualBar();
      if (state.quickRender) renderPreview({ showOverlay: false });
      else scheduleRender(true);
    });

    const setView = (mode) => {
      studio.classList.remove("view-write", "view-preview");
      if (mode === "write") studio.classList.add("view-write");
      if (mode === "preview") studio.classList.add("view-preview");
      $("view-split").classList.toggle("active", mode === "split");
      $("view-write").classList.toggle("active", mode === "write");
      $("view-preview").classList.toggle("active", mode === "preview");
    };
    $("view-split").addEventListener("click", () => setView("split"));
    $("view-write").addEventListener("click", () => setView("write"));
    $("view-preview").addEventListener("click", () => setView("preview"));
    $("toggle-files").addEventListener("click", () => studio.classList.toggle("no-files"));
    $("toggle-options").addEventListener("click", () => studio.classList.toggle("no-options"));

    document.querySelectorAll("[data-mobile-nav]").forEach((btn) => {
      btn.addEventListener("click", () => {
        setMobileOptionsOpen(false);
        setMobileTab(btn.dataset.mobileNav);
      });
    });
    $("mobile-options-btn").addEventListener("click", () => {
      const opening = !$("options-pane").classList.contains("sheet-open");
      setMobileOptionsOpen(opening);
    });
    $("sheet-backdrop").addEventListener("click", () => setMobileOptionsOpen(false));

    $("btn-export-menu").addEventListener("click", (e) => {
      e.stopPropagation();
      $("export-menu").classList.toggle("open");
    });
    document.addEventListener("click", () => $("export-menu").classList.remove("open"));
    $("btn-copy-cli").addEventListener("click", () => copyText($("btn-copy-cli"), buildCliCommand()));
    $("btn-copy-toml").addEventListener("click", () => copyText($("btn-copy-toml"), buildTomlConfig()));

    $("btn-download-md").addEventListener("click", () => {
      if (activeDoc()) activeDoc().content = editor.value;
      downloadBlob(new Blob([editor.value], { type: "text/markdown;charset=utf-8" }), activeDoc()?.name || "document.md");
    });

    $("btn-download-html").addEventListener("click", async () => {
      try {
        setLoading(true, "Exporting HTML...");
        const { blob } = await requestRender({ format: "html", fastDraft: false });
        setLoading(false);
        downloadBlob(blob, baseFileStem() + ".html");
      } catch (err) {
        setLoading(false);
        showError(err.message);
      }
    });

    $("btn-download-pdf").addEventListener("click", async () => {
      try {
        cancelPendingBackgroundPdf();
        let blob = state.lastPdfBlob;
        if (state.pendingChanges || state.fastDraft || state.format !== "pdf" || !blob) {
          setStatus("Preparing PDF...", "busy");
          setLoading(true, "Generating full PDF...");
          const res = await requestRender({ format: "pdf", fastDraft: false });
          blob = res.blob;
          setLoading(false);
          setStatus("Downloaded PDF", "ok");
        }
        downloadBlob(blob, baseFileStem() + ".pdf");
      } catch (err) {
        if (err.name === "AbortError") return;
        setLoading(false);
        setStatus("Error", "err");
        showError(err.message);
      }
    });

    // Always prints the generated PDF (never prints HTML preview)
    $("btn-print").addEventListener("click", async () => {
      try {
        cancelPendingBackgroundPdf();
        if (state.pendingChanges || state.format !== "pdf" || state.fastDraft || !state.lastPdfBlob || state.activePreviewKind !== "pdf") {
          state.format = "pdf";
          $("mode-pdf").classList.add("active");
          $("mode-html").classList.remove("active");
          const prevFast = state.fastDraft;
          state.fastDraft = false;
          await renderPreview({ showOverlay: true });
          state.fastDraft = prevFast;
        }
        const active = currentFrame();
        try {
          active.contentWindow.focus();
          active.contentWindow.print();
        } catch {
          if (state.activeBlobUrl) window.open(state.activeBlobUrl, "_blank");
        }
      } catch (err) {
        if (err.name === "AbortError") return;
        showError(err.message);
      }
    });

    document.querySelectorAll("[data-snippet]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const snippet = btn.dataset.snippet.replace(/\\n/g, "\n");
        const start = editor.selectionStart;
        const end = editor.selectionEnd;
        editor.setRangeText(snippet, start, end, "end");
        editor.focus();
        if (activeDoc()) activeDoc().content = editor.value;
        renderFileList();
        updateCopySafetyBar();
        scheduleRender(false);
      });
    });

    editor.addEventListener("input", () => {
      if (activeDoc()) activeDoc().content = editor.value;
      renderFileList();
      updateCopySafetyBar();
      scheduleRender(false);
    });

    editor.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        renderPreview();
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        if (state.loopback && isDocDirty(activeDoc())) openSaveModal(true);
      } else if (e.key === "Tab") {
        e.preventDefault();
        const start = editor.selectionStart;
        const end = editor.selectionEnd;
        editor.setRangeText("  ", start, end, "end");
        if (activeDoc()) activeDoc().content = editor.value;
        scheduleRender(false);
      }
    });

    $("file-filter").addEventListener("input", () => {
      state.filterText = $("file-filter").value;
      renderFileList();
    });

    $("btn-toggle-all-merge").addEventListener("click", () => {
      const anyUnchecked = state.documents.some((d) => d.included === false);
      state.documents.forEach((d) => { d.included = anyUnchecked; });
      renderFileList();
      if (state.merge) scheduleRender(true);
    });

    async function syncOpenedToTempDir(docs, batchName = "") {
      if (!state.tempDirActive || !docs.length) return { docs, directory: state.directory };
      const resp = await fetch("/api/workspace/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ files: docs, batch_name: batchName }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
      return { docs: data.documents, directory: data.directory, counts: data.counts, git: data.git };
    }

    function formatImportSummary(counts) {
      if (!counts) return "";
      const parts = [];
      if (counts.added) parts.push(`${counts.added} added`);
      if (counts.updated) parts.push(`${counts.updated} updated`);
      if (counts.unchanged) parts.push(`${counts.unchanged} unchanged`);
      return parts.join(", ");
    }

    async function refreshLibrary() {
      if (!state.loopback) return;
      try {
        const resp = await fetch("/api/workspace/library");
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        state.library = data;
        updateLibraryBadge();
      } catch {}
    }

    function updateLibraryToggleButton(folders) {
      const btn = $("btn-library-toggle-all");
      if (!folders.length) {
        btn.disabled = true;
        return;
      }
      btn.disabled = false;
      const anyExpanded = folders.some((f) => state.libraryExpanded?.has(f.id));
      btn.textContent = anyExpanded ? "Collapse All" : "Expand All";
    }

    function renderLibraryModal() {
      const list = $("library-list");
      list.innerHTML = "";
      const q = ($("library-filter").value || "").trim().toLowerCase();
      const folders = state.library?.folders || [];
      if (state.libraryExpanded === null) {
        state.libraryExpanded = new Set(folders.length ? [folders[0].id] : []);
      }
      updateLibraryToggleButton(folders);
      let shownFiles = 0;

      folders.forEach((folder) => {
        const matchingFiles = folder.files.filter((f) => {
          if (!q) return true;
          return (
            folder.label.toLowerCase().includes(q) ||
            f.rel_path.toLowerCase().includes(q) ||
            f.checksum.toLowerCase().includes(q)
          );
        });
        if (!matchingFiles.length && !(q && folder.label.toLowerCase().includes(q))) return;

        const isExpanded = Boolean(q) || state.libraryExpanded.has(folder.id);
        const card = document.createElement("div");
        card.className = "library-folder" + (isExpanded ? "" : " collapsed");

        const head = document.createElement("div");
        head.className = "library-folder-head";

        const toggleBtn = document.createElement("button");
        toggleBtn.type = "button";
        toggleBtn.className = "library-folder-toggle";
        toggleBtn.setAttribute("aria-expanded", String(isExpanded));
        toggleBtn.title = "Click to expand or minimize folder";

        const chev = document.createElement("span");
        chev.className = "library-chevron";
        chev.textContent = isExpanded ? "▾" : "▸";

        const title = document.createElement("div");
        title.className = "library-folder-title";
        const nameSpan = document.createElement("span");
        nameSpan.className = "library-folder-name";
        nameSpan.textContent = folder.label;
        const metaSpan = document.createElement("span");
        metaSpan.className = "library-folder-meta";
        metaSpan.textContent = `${folder.kind === "workspace" ? "Workspace" : "Uploaded"} · ${folder.file_count} file(s)${folder.updated_at ? " · " + folder.updated_at : ""}`;
        title.appendChild(chev);
        title.appendChild(nameSpan);
        title.appendChild(metaSpan);
        toggleBtn.appendChild(title);
        toggleBtn.addEventListener("click", () => {
          if (state.libraryExpanded.has(folder.id)) state.libraryExpanded.delete(folder.id);
          else state.libraryExpanded.add(folder.id);
          const nowOpen = state.libraryExpanded.has(folder.id);
          card.classList.toggle("collapsed", !nowOpen);
          toggleBtn.setAttribute("aria-expanded", String(nowOpen));
          chev.textContent = nowOpen ? "▾" : "▸";
          updateLibraryToggleButton(folders);
        });

        const actions = document.createElement("div");
        actions.className = "library-folder-actions";

        const loadBtn = document.createElement("button");
        loadBtn.type = "button";
        loadBtn.className = "small primary";
        loadBtn.textContent = "Load Folder";
        loadBtn.addEventListener("click", async () => {
          try {
            const resp = await fetch("/api/open-dir", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: folder.path, recursive: true }),
            });
            const data = await resp.json();
            if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
            state.directory = data.directory;
            state.documents = data.documents;
            state.git = data.git || state.git;
            state.activeIndex = 0;
            editor.value = activeDoc()?.content || "";
            closeModal("modal-library");
            updateDirChip();
            updateGitPill();
            renderFileList();
            updateCopySafetyBar();
            scheduleRender(true);
          } catch (err) {
            showError(err.message);
          }
        });
        actions.appendChild(loadBtn);

        if (folder.deletable) {
          const delBtn = document.createElement("button");
          delBtn.type = "button";
          delBtn.className = "small warn-btn";
          delBtn.textContent = "Delete";
          delBtn.addEventListener("click", async () => {
            try {
              const resp = await fetch("/api/workspace/delete", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ path: folder.path }),
              });
              const data = await resp.json();
              if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
              state.library = data.library;
              updateLibraryBadge();
              renderLibraryModal();
            } catch (err) {
              showError(err.message);
            }
          });
          actions.appendChild(delBtn);
        }

        head.appendChild(toggleBtn);
        head.appendChild(actions);
        card.appendChild(head);

        const filesWrap = document.createElement("div");
        filesWrap.className = "library-files";
        matchingFiles.forEach((f) => {
          shownFiles += 1;
          const row = document.createElement("div");
          row.className = "library-file-row";

          const pathEl = document.createElement("span");
          pathEl.className = "library-file-path";
          pathEl.textContent = f.rel_path;
          pathEl.title = f.source_path;

          const right = document.createElement("div");
          right.className = "library-file-right";

          if (f.duplicate) {
            const dup = document.createElement("span");
            dup.className = "dup-badge";
            dup.textContent = "DUP";
            dup.title = "Identical SHA-256 checksum exists in another file";
            right.appendChild(dup);
          }

          const csum = document.createElement("span");
          csum.className = "checksum-tag";
          csum.textContent = f.short_checksum;
          csum.title = `SHA-256: ${f.checksum}`;
          right.appendChild(csum);

          const addBtn = document.createElement("button");
          addBtn.type = "button";
          addBtn.className = "small";
          addBtn.textContent = "Open";
          addBtn.addEventListener("click", async () => {
            try {
              const resp = await fetch("/api/workspace/load-file", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ source_path: f.source_path, rel_path: f.rel_path }),
              });
              const data = await resp.json();
              if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
              if (activeDoc()) activeDoc().content = editor.value;
              const existingIdx = state.documents.findIndex((d) => d.source_path === data.document.source_path);
              if (existingIdx >= 0) {
                state.documents[existingIdx] = data.document;
                state.activeIndex = existingIdx;
              } else {
                state.documents.push(data.document);
                state.activeIndex = state.documents.length - 1;
              }
              editor.value = activeDoc().content;
              closeModal("modal-library");
              renderFileList();
              updateCopySafetyBar();
              scheduleRender(true);
            } catch (err) {
              showError(err.message);
            }
          });
          right.appendChild(addBtn);

          if (folder.deletable) {
            const rmFileBtn = document.createElement("button");
            rmFileBtn.type = "button";
            rmFileBtn.className = "small ghost";
            rmFileBtn.textContent = "✕";
            rmFileBtn.title = "Delete uploaded file";
            rmFileBtn.addEventListener("click", async () => {
              try {
                const resp = await fetch("/api/workspace/delete", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ path: f.source_path }),
                });
                const data = await resp.json();
                if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
                state.library = data.library;
                updateLibraryBadge();
                renderLibraryModal();
              } catch (err) {
                showError(err.message);
              }
            });
            right.appendChild(rmFileBtn);
          }

          row.appendChild(pathEl);
          row.appendChild(right);
          filesWrap.appendChild(row);
        });

        card.appendChild(filesWrap);
        list.appendChild(card);
      });

      if (!list.children.length) {
        const empty = document.createElement("div");
        empty.style.cssText = "padding: 20px; text-align: center; font-size: 12px; color: var(--muted);";
        empty.textContent = folders.length ? "No uploaded files match your filter." : "No uploaded folders or workspace Markdown files found yet.";
        list.appendChild(empty);
      }
      $("library-summary").textContent = `${folders.length} folder(s) · ${shownFiles} file(s) shown`;
    }

    async function openLibraryModal() {
      $("library-filter").value = "";
      state.libraryExpanded = null;
      await refreshLibrary();
      renderLibraryModal();
      openModal("modal-library");
    }

    $("btn-open-library").addEventListener("click", openLibraryModal);
    $("btn-library-toggle-all").addEventListener("click", () => {
      const folders = state.library?.folders || [];
      if (!folders.length) return;
      const anyExpanded = folders.some((f) => state.libraryExpanded?.has(f.id));
      state.libraryExpanded = anyExpanded ? new Set() : new Set(folders.map((f) => f.id));
      renderLibraryModal();
    });
    $("btn-refresh-library").addEventListener("click", async () => { await refreshLibrary(); renderLibraryModal(); });
    $("library-filter").addEventListener("input", renderLibraryModal);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        document.querySelectorAll(".modal-backdrop.open").forEach((m) => m.classList.remove("open"));
      }
    });

    $("btn-add-doc").addEventListener("click", async () => {
      if (activeDoc()) activeDoc().content = editor.value;
      const n = state.documents.length + 1;
      let newDoc = {
        name: `note-${n}.md`,
        rel_path: `note-${n}.md`,
        content: `# Note ${n}\n\n`,
        original_content: null,
        base_url: state.directory || ".",
        source_path: null,
        included: true,
      };
      if (state.tempDirActive) {
        try {
          const res = await syncOpenedToTempDir([newDoc], "notes");
          newDoc = res.docs[0];
          await refreshLibrary();
        } catch (err) {
          showError(err.message);
        }
      }
      state.documents.push(newDoc);
      state.activeIndex = state.documents.length - 1;
      editor.value = activeDoc().content;
      renderFileList();
      updateCopySafetyBar();
      scheduleRender(true);
    });

    $("btn-load-sample").addEventListener("click", () => {
      if (!state.sampleDocument) return;
      if (activeDoc()) activeDoc().content = editor.value;
      state.documents.push(structuredClone(state.sampleDocument));
      state.activeIndex = state.documents.length - 1;
      editor.value = activeDoc().content;
      renderFileList();
      updateCopySafetyBar();
      scheduleRender(true);
    });

    $("btn-move-up").addEventListener("click", () => {
      if (state.activeIndex <= 0) return;
      const i = state.activeIndex;
      [state.documents[i - 1], state.documents[i]] = [state.documents[i], state.documents[i - 1]];
      state.activeIndex = i - 1;
      renderFileList();
      if (state.merge) scheduleRender(true);
    });

    $("btn-move-down").addEventListener("click", () => {
      if (state.activeIndex >= state.documents.length - 1) return;
      const i = state.activeIndex;
      [state.documents[i + 1], state.documents[i]] = [state.documents[i], state.documents[i + 1]];
      state.activeIndex = i + 1;
      renderFileList();
      if (state.merge) scheduleRender(true);
    });

    async function loadBrowserFiles(fileList, replaceAll = false) {
      if (!fileList || !fileList.length) return;
      const mdFiles = Array.from(fileList)
        .filter((f) => /\.(md|markdown)$/i.test(f.name) && !f.name.startsWith("."))
        .sort((a, b) => (a.webkitRelativePath || a.name).localeCompare(b.webkitRelativePath || b.name));
      if (!mdFiles.length) {
        showError("No .md files found in the selected folder/files.");
        return;
      }
      if (activeDoc()) activeDoc().content = editor.value;
      let loaded = [];
      for (const file of mdFiles) {
        const text = await file.text();
        loaded.push({
          name: file.name,
          rel_path: file.webkitRelativePath || file.name,
          content: text,
          original_content: null,
          base_url: state.directory || ".",
          source_path: null,
          included: true,
        });
      }
      let importSummary = "";
      if (state.tempDirActive) {
        try {
          const firstRel = loaded[0]?.rel_path || "";
          const folderHint = firstRel.includes("/") ? firstRel.split("/")[0] : "";
          const imported = await syncOpenedToTempDir(loaded, folderHint);
          loaded = imported.docs;
          importSummary = formatImportSummary(imported.counts);
          if (replaceAll && imported.directory) {
            state.directory = imported.directory;
            if (imported.git) state.git = imported.git;
            updateDirChip();
            updateGitPill();
          }
          await refreshLibrary();
        } catch (err) {
          showError(err.message);
        }
      }
      if (replaceAll) {
        state.documents = loaded;
        state.activeIndex = 0;
      } else {
        state.documents.push(...loaded);
        state.activeIndex = state.documents.length - 1;
      }
      editor.value = activeDoc().content;
      renderFileList();
      updateCopySafetyBar();
      if (importSummary) setStatus(`Imported (${importSummary})`, "ok");
      scheduleRender(true);
    }

    $("btn-upload-doc").addEventListener("click", () => { $("file-input").value = ""; $("file-input").click(); });
    $("file-input").addEventListener("change", async (e) => { await loadBrowserFiles(e.target.files, false); e.target.value = ""; });
    $("btn-open-folder").addEventListener("click", () => { $("folder-input").value = ""; $("folder-input").click(); });
    $("folder-input").addEventListener("change", async (e) => { await loadBrowserFiles(e.target.files, true); e.target.value = ""; });

    $("btn-open-path").addEventListener("click", () => {
      if (!state.loopback) {
        showError("Server-side folder path loading is restricted to loopback hosts.");
        return;
      }
      $("input-dir-path").value = state.directory || "";
      $("path-modal-error").style.display = "none";
      openModal("modal-path");
      $("input-dir-path").focus();
    });

    $("btn-confirm-open-path").addEventListener("click", async () => {
      $("path-modal-error").style.display = "none";
      try {
        const resp = await fetch("/api/open-dir", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            path: $("input-dir-path").value,
            recursive: $("input-dir-recursive").checked,
          }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        state.directory = data.directory;
        state.documents = data.documents;
        state.git = data.git || state.git;
        state.activeIndex = 0;
        editor.value = activeDoc()?.content || "";
        closeModal("modal-path");
        updateDirChip();
        updateGitPill();
        renderFileList();
        updateCopySafetyBar();
        scheduleRender(true);
      } catch (err) {
        $("path-modal-error").textContent = err.message;
        $("path-modal-error").style.display = "block";
      }
    });

    const wrap = $("editor-wrap");
    wrap.addEventListener("dragover", (e) => { e.preventDefault(); wrap.classList.add("dragging"); });
    wrap.addEventListener("dragleave", () => wrap.classList.remove("dragging"));
    wrap.addEventListener("drop", async (e) => {
      e.preventDefault();
      wrap.classList.remove("dragging");
      const items = Array.from(e.dataTransfer.items || []);
      const entries = items.map((it) => it.webkitGetAsEntry && it.webkitGetAsEntry()).filter(Boolean);
      if (entries.length && entries.some((en) => en.isDirectory)) {
        let docs = (await Promise.all(entries.map((en) => readEntriesRecursively(en)))).flat();
        if (docs.length) {
          if (state.tempDirActive) {
            try {
              const firstRel = docs[0]?.rel_path || "";
              const folderHint = firstRel.includes("/") ? firstRel.split("/")[0] : "";
              const imported = await syncOpenedToTempDir(docs, folderHint);
              docs = imported.docs;
              if (imported.directory) {
                state.directory = imported.directory;
                if (imported.git) state.git = imported.git;
                updateDirChip();
                updateGitPill();
              }
              await refreshLibrary();
            } catch (err) {
              showError(err.message);
            }
          }
          state.documents = docs;
          state.activeIndex = 0;
          editor.value = activeDoc().content;
          renderFileList();
          updateCopySafetyBar();
          scheduleRender(true);
        } else {
          showError("No .md files found inside dropped folder.");
        }
      } else {
        await loadBrowserFiles(e.dataTransfer.files, false);
      }
    });

    $("btn-revert-copy").addEventListener("click", () => {
      const doc = activeDoc();
      if (!doc || doc.original_content == null) return;
      doc.content = doc.original_content;
      editor.value = doc.content;
      renderFileList();
      updateCopySafetyBar();
      scheduleRender(true);
    });

    async function openSaveModal(allowConfirm) {
      const doc = activeDoc();
      if (!doc || !doc.source_path) return;
      $("save-modal-title").textContent = allowConfirm ? "Confirm Save to Original File" : "Working Copy Diff";
      $("save-target-note").textContent = allowConfirm
        ? `Target on disk: ${doc.source_path} (this will overwrite the original file)`
        : `Comparing working copy against original: ${doc.source_path}`;
      $("btn-confirm-save").style.display = allowConfirm ? "inline-flex" : "none";
      $("save-diff-box").textContent = "Computing diff...";
      openModal("modal-save");
      try {
        const resp = await fetch("/api/diff", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source_path: doc.source_path, content: editor.value }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        renderColoredDiff($("save-diff-box"), data.diff);
      } catch (err) {
        $("save-diff-box").textContent = err.message;
      }
    }

    $("btn-view-diff").addEventListener("click", () => openSaveModal(false));
    $("btn-save-original").addEventListener("click", () => openSaveModal(true));

    $("btn-confirm-save").addEventListener("click", async () => {
      const doc = activeDoc();
      if (!doc || !doc.source_path) return;
      try {
        const resp = await fetch("/api/save", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source_path: doc.source_path, content: editor.value, confirm: true }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        doc.original_content = editor.value;
        doc.content = editor.value;
        if (data.git) state.git = data.git;
        closeModal("modal-save");
        updateGitPill();
        renderFileList();
        updateCopySafetyBar();
        setStatus("Saved to original", "ok");
      } catch (err) {
        showError(err.message);
      }
    });

    $("git-pill").addEventListener("click", async () => {
      const doc = activeDoc();
      $("git-modal-title").textContent = `Git (${state.git.branch || "HEAD"})`;
      $("git-modal-meta").textContent = `Repo root: ${state.git.root || state.directory}`;
      const canCommit = Boolean(doc && doc.source_path && !isDocDirty(doc));
      $("git-commit-form").style.display = doc?.source_path ? "flex" : "none";
      $("btn-confirm-git-commit").style.display = doc?.source_path ? "inline-flex" : "none";
      $("btn-confirm-git-commit").disabled = !canCommit;
      $("git-commit-msg").value = doc ? `Update ${doc.name}` : "";
      if (doc && isDocDirty(doc)) {
        $("git-modal-meta").textContent += " · Save working copy to original before committing.";
      }
      $("git-diff-box").textContent = "Loading git diff...";
      openModal("modal-git");
      if (doc?.source_path) {
        try {
          const resp = await fetch("/api/git/diff", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ source_path: doc.source_path }),
          });
          const data = await resp.json();
          if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
          renderColoredDiff($("git-diff-box"), data.diff || "(No uncommitted git diff against HEAD)");
        } catch (err) {
          $("git-diff-box").textContent = err.message;
        }
      } else {
        $("git-diff-box").textContent = "Select a disk-backed Markdown file to inspect or commit.";
      }
    });

    $("btn-confirm-git-commit").addEventListener("click", async () => {
      const doc = activeDoc();
      if (!doc || !doc.source_path) return;
      try {
        const resp = await fetch("/api/git/commit", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            source_path: doc.source_path,
            message: $("git-commit-msg").value,
            confirm: true,
          }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
        if (data.git) state.git = data.git;
        closeModal("modal-git");
        updateGitPill();
        renderFileList();
        setStatus("Committed file", "ok");
      } catch (err) {
        showError(err.message);
      }
    });
  }

  async function init() {
    const resp = await fetch("/api/init");
    const data = await resp.json();
    $("version-badge").textContent = "v" + data.version;
    state.themes = data.themes;
    state.documents = data.documents;
    state.sampleDocument = data.sample_document;
    state.directory = data.directory || "";
    state.tempDirActive = Boolean(data.temp_dir_active);
    state.loopback = Boolean(data.loopback);
    state.library = data.library || { folders: [], total_files: 0 };
    state.git = data.git || state.git;
    state.merge = Boolean(data.merge);
    state.options = data.defaults;
    const cliExplicit = new Set(data.explicit_options || []);
    state.explicitOptions = new Set(cliExplicit);
    restoreUiState(cliExplicit);

    if (!state.loopback) {
      $("btn-open-path").style.display = "none";
      $("btn-open-library").style.display = "none";
    }

    editor.value = activeDoc()?.content || "";
    updateDirChip();
    updateGitPill();
    updateLibraryBadge();
    renderFileList();
    updateCopySafetyBar();
    renderThemes();
    syncControlsFromOptions();
    bindControls();
    wireActions();
    if (state.format === "pdf") {
      await renderTwoStagePreview(true);
    } else {
      await renderPreview({ showOverlay: false });
    }
  }

  init().catch((err) => {
    setStatus("Init Failed", "err");
    showError(err.message);
  });
})();
