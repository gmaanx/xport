(() => {
  "use strict";

  const PAGE_SIZE = 25;
  let currentOffset = 0;
  let currentQuery = "";
  let currentView = "bookmarks";
  let lastSnapshot = null;
  let lastBookmarkItems = [];
  let lastFailedEntries = [];
  let searchDebounce = null;
  let pollTimer = null;

  const els = {
    authBadge: document.getElementById("auth-badge"),
    runStatusBadge: document.getElementById("run-status-badge"),
    alertBanner: document.getElementById("alert-banner"),
    alertTitle: document.getElementById("alert-title"),
    alertText: document.getElementById("alert-text"),
    btnSignIn: document.getElementById("btn-sign-in"),
    btnCheckAuth: document.getElementById("btn-check-auth"),
    btnStart: document.getElementById("btn-start"),
    btnPause: document.getElementById("btn-pause"),
    btnRetry: document.getElementById("btn-retry"),
    btnFresh: document.getElementById("btn-fresh"),
    exportFormat: document.getElementById("export-format"),
    btnExport: document.getElementById("btn-export"),
    progress: document.getElementById("collection-progress"),
    completenessTag: document.getElementById("completeness-tag"),
    statusMessage: document.getElementById("status-message"),
    metricUnique: document.getElementById("metric-unique"),
    metricFailed: document.getElementById("metric-failed"),
    metricDuplicates: document.getElementById("metric-duplicates"),
    metricPages: document.getElementById("metric-pages"),
    exportStatusBox: document.getElementById("export-status-box"),
    exportStatusText: document.getElementById("export-status-text"),
    exportLinks: document.getElementById("export-links"),
    tabBookmarks: document.getElementById("tab-bookmarks"),
    tabFailed: document.getElementById("tab-failed"),
    tabBookmarksCount: document.getElementById("tab-bookmarks-count"),
    tabFailedCount: document.getElementById("tab-failed-count"),
    searchContainer: document.getElementById("search-container"),
    searchInput: document.getElementById("preview-search"),
    bookmarksView: document.getElementById("bookmarks-view"),
    emptyPreview: document.getElementById("empty-preview"),
    bookmarksRegion: document.getElementById("bookmarks-table-region"),
    bookmarksTbody: document.getElementById("bookmarks-tbody"),
    paginationBar: document.getElementById("pagination-bar"),
    paginationInfo: document.getElementById("pagination-info"),
    btnPrevPage: document.getElementById("btn-prev-page"),
    btnNextPage: document.getElementById("btn-next-page"),
    failedView: document.getElementById("failed-view"),
    emptyFailed: document.getElementById("empty-failed"),
    failedRegion: document.getElementById("failed-table-region"),
    failedTbody: document.getElementById("failed-tbody"),
    exportsDirLabel: document.getElementById("exports-dir-label"),
    btnClearProfile: document.getElementById("btn-clear-profile"),
    dialog: document.getElementById("bookmark-dialog"),
    dialogTitle: document.getElementById("dialog-title"),
    dialogSubtitle: document.getElementById("dialog-subtitle"),
    dialogText: document.getElementById("dialog-text"),
    dialogMeta: document.getElementById("dialog-meta"),
    dialogMedia: document.getElementById("dialog-media"),
    dialogClose: document.getElementById("dialog-close"),
  };

  async function api(path, options = {}) {
    const resp = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `Request failed (${resp.status})`);
    }
    return data;
  }

  function formatStatusLabel(status) {
    const map = {
      idle: "Idle",
      signing_in: "Waiting for Sign-In",
      ready: "Ready",
      collecting: "Collecting...",
      paused: "Paused (Partial)",
      paused_challenge: "Action Needed: Verification",
      paused_rate_limit: "Paused: Rate Limit",
      session_expired: "Session Expired",
      error: "Interrupted (Partial)",
      completed: "Complete",
    };
    return map[status] || status;
  }

  function showAlert(title, message, isDanger = false) {
    els.alertTitle.textContent = title;
    els.alertText.textContent = message;
    els.alertBanner.classList.toggle("alert-danger", isDanger);
    els.alertBanner.hidden = false;
  }

  function hideAlert() {
    els.alertBanner.hidden = true;
  }

  function renderStatus(snap) {
    lastSnapshot = snap;
    const meta = snap.metadata || {};
    const status = meta.status || "idle";
    const isCollecting = Boolean(snap.is_collecting || status === "collecting");
    const uniqueCount = Number(snap.unique_count || 0);
    const failedCount = Number(snap.failed_count || 0);

    // Header auth badge
    if (meta.authenticated) {
      els.authBadge.textContent = meta.authenticated_handle
        ? `Signed in · @${meta.authenticated_handle}`
        : "Signed in to X";
      els.authBadge.className = "pill pill-success";
    } else if (status === "signing_in") {
      els.authBadge.textContent = "Waiting for X sign-in...";
      els.authBadge.className = "pill pill-warn";
    } else if (status === "session_expired") {
      els.authBadge.textContent = "Session expired";
      els.authBadge.className = "pill pill-danger";
    } else {
      els.authBadge.textContent = "Not signed in";
      els.authBadge.className = "pill pill-muted";
    }

    // Run status badge
    els.runStatusBadge.textContent = formatStatusLabel(status);
    els.runStatusBadge.className = "status-pill";
    if (status === "completed") {
      els.runStatusBadge.classList.add("status-completed");
    } else if (isCollecting) {
      els.runStatusBadge.classList.add("status-active");
    } else if (["paused", "paused_challenge", "paused_rate_limit"].includes(status)) {
      els.runStatusBadge.classList.add("status-partial");
    } else if (["error", "session_expired"].includes(status)) {
      els.runStatusBadge.classList.add("status-error");
    }

    // Metrics
    els.metricUnique.textContent = uniqueCount.toLocaleString();
    els.metricFailed.textContent = failedCount.toLocaleString();
    els.metricDuplicates.textContent = Number(meta.duplicates_skipped || 0).toLocaleString();
    els.metricPages.textContent = Number(meta.pages_loaded || 0).toLocaleString();
    els.tabBookmarksCount.textContent = uniqueCount.toLocaleString();
    els.tabFailedCount.textContent = failedCount.toLocaleString();
    els.statusMessage.textContent = meta.status_message || "";

    if (snap.exports_dir) {
      els.exportsDirLabel.textContent = snap.exports_dir;
    }

    // Progress bar (native <progress>)
    els.progress.classList.remove("progress-complete", "progress-partial");
    if (isCollecting) {
      els.progress.removeAttribute("value"); // Indeterminate state while scrolling unknown total
      els.completenessTag.hidden = true;
    } else if (meta.is_complete) {
      els.progress.value = 100;
      els.progress.classList.add("progress-complete");
      els.completenessTag.textContent = "Verified Complete";
      els.completenessTag.className = "completeness-tag pill-success";
      els.completenessTag.hidden = false;
    } else if (uniqueCount > 0) {
      els.progress.value = 60;
      els.progress.classList.add("progress-partial");
      els.completenessTag.textContent = "Partial · Incomplete";
      els.completenessTag.className = "completeness-tag pill-warn";
      els.completenessTag.hidden = false;
    } else {
      els.progress.value = 0;
      els.completenessTag.hidden = true;
    }

    // Alert banners for honesty & action-needed states
    if (status === "paused_challenge") {
      showAlert(
        "Verification required in X browser window",
        meta.stop_reason || "Complete the challenge in the opened browser window, then click Resume.",
        false
      );
    } else if (status === "session_expired") {
      showAlert(
        "X session expired or not signed in",
        meta.stop_reason || "Click 'Sign in to X', sign into your account, and then resume collection.",
        true
      );
    } else if (status === "paused_rate_limit") {
      showAlert(
        "X rate limit reached (partial data saved)",
        meta.stop_reason || "Wait a few minutes and click Resume to continue without losing progress.",
        false
      );
    } else if (status === "error") {
      showAlert(
        "Collection interrupted (partial data saved)",
        meta.stop_reason || meta.last_error || "An error interrupted collection. Click Resume or Retry.",
        true
      );
    } else if (!isCollecting && uniqueCount > 0 && !meta.is_complete) {
      showAlert(
        "Partial collection — not yet complete",
        meta.stop_reason || "Collection paused before reaching the end of your bookmarks. Exported files will be labeled PARTIAL.",
        false
      );
    } else {
      hideAlert();
    }

    // Controls visibility & state
    els.btnSignIn.disabled = isCollecting;
    els.btnCheckAuth.disabled = isCollecting;
    els.btnStart.hidden = isCollecting;
    els.btnPause.hidden = !isCollecting;

    const canResume = Boolean(snap.can_resume || (uniqueCount > 0 && !meta.is_complete));
    els.btnStart.textContent = canResume ? "Resume collection" : "Start collection";

    els.btnRetry.hidden = isCollecting || !(status === "error" || status === "paused_rate_limit" || status === "paused");
    els.btnFresh.hidden = isCollecting || uniqueCount === 0;
    els.btnExport.disabled = isCollecting || (uniqueCount === 0 && !meta.is_complete);

    // Export status panel
    if (meta.last_export_status) {
      els.exportStatusBox.hidden = false;
      els.exportStatusText.textContent = meta.last_export_status;
      const files = meta.last_export_files || [];
      const anyPartial = files.some((f) => !f.is_complete);
      els.exportStatusBox.classList.toggle("export-partial", anyPartial);
      els.exportLinks.innerHTML = "";
      for (const f of files) {
        const a = document.createElement("a");
        a.href = f.download_url || `/api/exports/${encodeURIComponent(f.filename)}`;
        a.download = f.filename;
        a.textContent = `Download ${f.format.toUpperCase()} (${f.filename})`;
        els.exportLinks.appendChild(a);
      }
    } else {
      els.exportStatusBox.hidden = true;
    }

    // Adjust polling cadence
    scheduleNextPoll(isCollecting || status === "signing_in" ? 1200 : 4000);
  }

  function formatShortDate(iso) {
    if (!iso) return "—";
    return iso.replace("T", " ").replace("Z", " UTC");
  }

  function renderBookmarksTable(data) {
    lastBookmarkItems = data.items || [];
    lastFailedEntries = data.failed_entries || [];

    const total = Number(data.total || 0);
    const filteredTotal = Number(data.filtered_total || 0);

    if (total === 0) {
      els.emptyPreview.hidden = false;
      els.bookmarksRegion.hidden = true;
      els.paginationBar.hidden = true;
    } else {
      els.emptyPreview.hidden = true;
      els.bookmarksRegion.hidden = false;
      els.bookmarksTbody.innerHTML = "";

      if (lastBookmarkItems.length === 0) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 6;
        td.textContent = "No collected bookmarks match your filter.";
        tr.appendChild(td);
        els.bookmarksTbody.appendChild(tr);
      } else {
        for (const bm of lastBookmarkItems) {
          const tr = document.createElement("tr");

          const tdOrder = document.createElement("td");
          tdOrder.className = "cell-order";
          tdOrder.textContent = String(bm.bookmark_order);

          const tdAuthor = document.createElement("td");
          const nameSpan = document.createElement("span");
          nameSpan.className = "author-name";
          nameSpan.textContent = bm.author || "Unknown";
          const handleSpan = document.createElement("span");
          handleSpan.className = "author-handle";
          handleSpan.textContent = bm.username ? `@${bm.username}` : "";
          tdAuthor.appendChild(nameSpan);
          if (bm.username) tdAuthor.appendChild(handleSpan);

          const tdText = document.createElement("td");
          const textDiv = document.createElement("div");
          textDiv.className = "tweet-preview-text";
          textDiv.textContent = bm.text || "(No text)";
          tdText.appendChild(textDiv);
          if (bm.is_long_post) {
            const badge = document.createElement("span");
            badge.className = "badge-long";
            badge.textContent = "Long post";
            tdText.appendChild(badge);
          }

          const tdDate = document.createElement("td");
          tdDate.className = "cell-date";
          tdDate.textContent = formatShortDate(bm.published_at);

          const tdMedia = document.createElement("td");
          const mediaCount = (bm.media_urls || []).length;
          tdMedia.textContent = mediaCount > 0 ? `${mediaCount} file${mediaCount > 1 ? "s" : ""}` : "—";

          const tdAction = document.createElement("td");
          const actionWrap = document.createElement("div");
          actionWrap.className = "action-cell";

          const viewBtn = document.createElement("button");
          viewBtn.type = "button";
          viewBtn.className = "btn btn-ghost btn-sm";
          viewBtn.textContent = "View";
          viewBtn.setAttribute("aria-label", `View full bookmark #${bm.bookmark_order}`);
          viewBtn.addEventListener("click", () => openBookmarkDialog(bm));

          const openLink = document.createElement("a");
          openLink.href = bm.url;
          openLink.target = "_blank";
          openLink.rel = "noopener noreferrer";
          openLink.className = "cell-link";
          openLink.textContent = "Open";
          openLink.setAttribute("aria-label", `Open bookmark #${bm.bookmark_order} on X`);

          actionWrap.appendChild(viewBtn);
          actionWrap.appendChild(openLink);
          tdAction.appendChild(actionWrap);

          tr.append(tdOrder, tdAuthor, tdText, tdDate, tdMedia, tdAction);
          els.bookmarksTbody.appendChild(tr);
        }
      }

      // Pagination
      if (filteredTotal > PAGE_SIZE) {
        const startIdx = currentOffset + 1;
        const endIdx = Math.min(currentOffset + PAGE_SIZE, filteredTotal);
        els.paginationInfo.textContent = `Showing ${startIdx}–${endIdx} of ${filteredTotal.toLocaleString()} bookmarks`;
        els.btnPrevPage.disabled = currentOffset === 0;
        els.btnNextPage.disabled = currentOffset + PAGE_SIZE >= filteredTotal;
        els.paginationBar.hidden = false;
      } else {
        els.paginationBar.hidden = true;
      }
    }

    renderFailedTable(lastFailedEntries);
  }

  function renderFailedTable(entries) {
    if (!entries || entries.length === 0) {
      els.emptyFailed.hidden = false;
      els.failedRegion.hidden = true;
      return;
    }
    els.emptyFailed.hidden = true;
    els.failedRegion.hidden = false;
    els.failedTbody.innerHTML = "";
    for (const fe of entries) {
      const tr = document.createElement("tr");
      const vals = [
        fe.entry_id || "—",
        fe.post_id || "—",
        fe.reason || "unknown",
        fe.detail || "",
        formatShortDate(fe.recorded_at),
      ];
      for (const val of vals) {
        const td = document.createElement("td");
        td.textContent = val;
        tr.appendChild(td);
      }
      els.failedTbody.appendChild(tr);
    }
  }

  function openBookmarkDialog(bm) {
    els.dialogTitle.textContent = bm.author || "Bookmark Detail";
    els.dialogSubtitle.textContent = `${bm.username ? "@" + bm.username + " · " : ""}Order #${bm.bookmark_order} · Post ID ${bm.post_id}`;
    els.dialogText.textContent = bm.text || "(No text)";

    els.dialogMeta.innerHTML = "";
    const metaRows = [
      ["Post URL", bm.url, true],
      ["Published (UTC)", bm.published_at || "—", false],
      ["Capture Source", bm.source || "graphql", false],
      ["Collected (UTC)", bm.collected_at || "—", false],
    ];
    for (const [label, value, isLink] of metaRows) {
      const dt = document.createElement("dt");
      dt.textContent = label;
      const dd = document.createElement("dd");
      if (isLink && value) {
        const a = document.createElement("a");
        a.href = value;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.className = "cell-link";
        a.textContent = value;
        dd.appendChild(a);
      } else {
        dd.textContent = value;
      }
      els.dialogMeta.append(dt, dd);
    }

    els.dialogMedia.innerHTML = "";
    if (bm.media_urls && bm.media_urls.length > 0) {
      const strong = document.createElement("strong");
      strong.textContent = `Media URLs (${bm.media_urls.length})`;
      const ul = document.createElement("ul");
      for (const url of bm.media_urls) {
        const li = document.createElement("li");
        const a = document.createElement("a");
        a.href = url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.className = "cell-link";
        a.textContent = url;
        li.appendChild(a);
        ul.appendChild(li);
      }
      els.dialogMedia.append(strong, ul);
    }

    els.dialog.showModal();
  }

  async function refreshAll() {
    try {
      const [status, preview] = await Promise.all([
        api("/api/status"),
        api(`/api/bookmarks?q=${encodeURIComponent(currentQuery)}&offset=${currentOffset}&limit=${PAGE_SIZE}`),
      ]);
      renderStatus(status);
      renderBookmarksTable(preview);
    } catch (err) {
      showAlert("Connection error", `Could not reach local Xport server: ${err.message}`, true);
    }
  }

  function scheduleNextPoll(ms) {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(refreshAll, ms);
  }

  function switchView(view) {
    currentView = view;
    const isBookmarks = view === "bookmarks";
    els.tabBookmarks.classList.toggle("active", isBookmarks);
    els.tabBookmarks.setAttribute("aria-pressed", String(isBookmarks));
    els.tabFailed.classList.toggle("active", !isBookmarks);
    els.tabFailed.setAttribute("aria-pressed", String(!isBookmarks));
    els.bookmarksView.hidden = !isBookmarks;
    els.failedView.hidden = isBookmarks;
    els.searchContainer.hidden = !isBookmarks;
  }

  // Event Listeners
  els.btnSignIn.addEventListener("click", async () => {
    els.btnSignIn.disabled = true;
    try {
      const snap = await api("/api/auth/open", { method: "POST" });
      renderStatus(snap);
    } catch (err) {
      showAlert("Sign-in error", err.message, true);
    } finally {
      els.btnSignIn.disabled = false;
    }
  });

  els.btnCheckAuth.addEventListener("click", async () => {
    try {
      const snap = await api("/api/auth/check", { method: "POST" });
      renderStatus(snap);
    } catch (err) {
      showAlert("Session check failed", err.message, true);
    }
  });

  els.btnStart.addEventListener("click", async () => {
    try {
      const snap = await api("/api/collection/start", {
        method: "POST",
        body: JSON.stringify({ resume: true }),
      });
      renderStatus(snap);
    } catch (err) {
      showAlert("Could not start collection", err.message, true);
    }
  });

  els.btnPause.addEventListener("click", async () => {
    try {
      const snap = await api("/api/collection/pause", { method: "POST" });
      renderStatus(snap);
    } catch (err) {
      showAlert("Pause error", err.message, true);
    }
  });

  els.btnRetry.addEventListener("click", async () => {
    try {
      const snap = await api("/api/collection/retry", { method: "POST" });
      renderStatus(snap);
    } catch (err) {
      showAlert("Retry failed", err.message, true);
    }
  });

  els.btnFresh.addEventListener("click", async () => {
    if (!window.confirm("Start a fresh collection? Previously collected bookmarks in the current session will be cleared.")) {
      return;
    }
    try {
      currentOffset = 0;
      const snap = await api("/api/collection/start", {
        method: "POST",
        body: JSON.stringify({ resume: false }),
      });
      renderStatus(snap);
      await refreshAll();
    } catch (err) {
      showAlert("Reset failed", err.message, true);
    }
  });

  els.btnExport.addEventListener("click", async () => {
    const fmt = els.exportFormat.value;
    if (lastSnapshot && !lastSnapshot.metadata?.is_complete) {
      const proceed = window.confirm(
        "This collection is PARTIAL (did not reach the verified end of your bookmarks). " +
          "Exported files will be clearly labeled PARTIAL. Continue exporting?"
      );
      if (!proceed) return;
    }

    els.btnExport.disabled = true;
    try {
      const result = await api("/api/export", {
        method: "POST",
        body: JSON.stringify({ format: fmt }),
      });
      await refreshAll();
      // Auto-trigger download for single-file exports
      if (result.files && result.files.length === 1) {
        const a = document.createElement("a");
        a.href = result.files[0].download_url;
        a.download = result.files[0].filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
      }
    } catch (err) {
      showAlert("Export failed", err.message, true);
    } finally {
      els.btnExport.disabled = false;
    }
  });

  els.btnClearProfile.addEventListener("click", async () => {
    if (
      !window.confirm(
        "Clear local X browser session cookies and saved bookmark checkpoint? Your exported files in ./exports will not be deleted."
      )
    ) {
      return;
    }
    try {
      currentOffset = 0;
      const snap = await api("/api/collection/reset", {
        method: "POST",
        body: JSON.stringify({ clear_browser_profile: true }),
      });
      renderStatus(snap);
      await refreshAll();
    } catch (err) {
      showAlert("Reset failed", err.message, true);
    }
  });

  els.tabBookmarks.addEventListener("click", () => switchView("bookmarks"));
  els.tabFailed.addEventListener("click", () => switchView("failed"));

  els.searchInput.addEventListener("input", () => {
    clearTimeout(searchDebounce);
    searchDebounce = setTimeout(() => {
      currentQuery = els.searchInput.value;
      currentOffset = 0;
      refreshAll();
    }, 200);
  });

  els.btnPrevPage.addEventListener("click", () => {
    currentOffset = Math.max(0, currentOffset - PAGE_SIZE);
    refreshAll();
  });

  els.btnNextPage.addEventListener("click", () => {
    currentOffset += PAGE_SIZE;
    refreshAll();
  });

  els.dialogClose.addEventListener("click", () => els.dialog.close());
  els.dialog.addEventListener("click", (e) => {
    if (e.target === els.dialog) els.dialog.close();
  });

  // Initial load
  refreshAll();
})();
