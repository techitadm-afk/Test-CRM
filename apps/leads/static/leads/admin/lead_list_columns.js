// --- Fix select-all counter: intercept header checkbox click directly ---
(function () {
  var patched = false;

  function fixCounter() {
    if (patched) return;
    patched = true; // set before early return to prevent double-patch

    // Re-query on each call to avoid stale references if DOM changes (filters, pagination)
    var headerToggle = document.querySelector("#result_list thead input.action-toggle");
    var counter = document.querySelector("span.action-counter");
    if (!headerToggle || !counter) return;

    var stickyToggle = document.querySelector("#lead-sticky-layer-header input.action-toggle");

    var questionLink = document.querySelector("span.question a");
    var clearLink = document.querySelector("span.clear a");
    var selectAcrossInput = document.querySelector("input.select-across");
    var questionSpan = document.querySelector("span.question");
    var clearSpan = document.querySelector("span.clear");
    var allSpan = document.querySelector("span.all");

    var totalCount = 0;
    if (questionLink) {
      var match = questionLink.textContent.match(/\d+/);
      if (match) {
        totalCount = parseInt(match[0], 10);
      }
    }

    if (questionLink) {
      questionLink.addEventListener("click", function (e) {
        e.preventDefault();
        if (selectAcrossInput) {
          selectAcrossInput.value = "1";
          selectAcrossInput.dispatchEvent(new Event("change"));
        }
        if (questionSpan) questionSpan.classList.add("hidden");
        if (counter) counter.classList.add("hidden");
        if (allSpan) allSpan.classList.remove("hidden");
        if (clearSpan) clearSpan.classList.remove("hidden");
      });
    }

    if (clearLink) {
      clearLink.addEventListener("click", function (e) {
        e.preventDefault();
        if (selectAcrossInput) {
          selectAcrossInput.value = "0";
          selectAcrossInput.dispatchEvent(new Event("change"));
        }
        headerToggle.checked = false;
        headerToggle.indeterminate = false;
        var stickyEl = document.querySelector("#lead-sticky-layer-header input.action-toggle");
        if (stickyEl) {
          stickyEl.checked = false;
          stickyEl.indeterminate = false;
        }
        var rows = document.querySelectorAll("#result_list tbody input.action-select[name='_selected_action']");
        rows.forEach(function (cb) { cb.checked = false; });
        if (questionSpan) questionSpan.classList.add("hidden");
        if (allSpan) allSpan.classList.add("hidden");
        if (clearSpan) clearSpan.classList.add("hidden");
        if (counter) {
          counter.classList.remove("hidden");
          var actions_icnt = Number(counter.dataset.actionsIcnt) || 0;
          counter.textContent = interpolate(
            ngettext("%(sel)s of %(cnt)s selected", "%(sel)s of %(cnt)s selected", 0),
            { sel: 0, cnt: actions_icnt },
            true
          );
        }
      });
    }

    headerToggle.addEventListener("click", function () {
      // Re-query rows each click to handle dynamically added/removed rows
      var rows = document.querySelectorAll("#result_list tbody input.action-select[name='_selected_action']");
      var checked = headerToggle.checked;
      rows.forEach(function (cb) { cb.checked = checked; });

      // Re-query counter to avoid stale reference
      var counterEl = document.querySelector("span.action-counter");
      var sel = checked ? rows.length : 0;
      var actions_icnt = Number(counterEl ? counterEl.dataset.actionsIcnt : 0) || 0;
      if (counterEl) {
        counterEl.textContent = interpolate(
          ngettext("%(sel)s of %(cnt)s selected", "%(sel)s of %(cnt)s selected", sel),
          { sel: sel, cnt: actions_icnt },
          true
        );
        counterEl.classList.remove("hidden");
      }
      headerToggle.indeterminate = false;

      var stickyEl = document.querySelector("#lead-sticky-layer-header input.action-toggle");
      if (stickyEl) {
        stickyEl.checked = checked;
        stickyEl.indeterminate = false;
      }

      if (checked && totalCount > rows.length) {
        if (questionSpan) questionSpan.classList.remove("hidden");
        if (clearSpan) clearSpan.classList.add("hidden");
        if (allSpan) allSpan.classList.add("hidden");
      } else {
        if (questionSpan) questionSpan.classList.add("hidden");
        if (clearSpan) clearSpan.classList.add("hidden");
        if (allSpan) allSpan.classList.add("hidden");
        if (selectAcrossInput) selectAcrossInput.value = "0";
      }
    });

    // Individual row checkbox changes update header toggle state
    var resultList = document.querySelector(".result-list");
    if (resultList) {
      resultList.addEventListener("change", function (e) {
        if (!e.target.classList || !e.target.classList.contains("action-select")) return;
        var allRows = document.querySelectorAll("#result_list tbody input.action-select[name='_selected_action']");
        var checked = 0;
        for (var i = 0; i < allRows.length; i++) { if (allRows[i].checked) checked++; }
        var total = allRows.length;
        headerToggle.checked = checked === total && total > 0;
        headerToggle.indeterminate = checked > 0 && checked < total;

        var counterEl = document.querySelector("span.action-counter");
        if (counterEl) {
          counterEl.textContent = interpolate(
            ngettext("%(sel)s of %(cnt)s selected", "%(sel)s of %(cnt)s selected", checked),
            { sel: checked, cnt: Number(counterEl.dataset.actionsIcnt) || 0 },
            true
          );
          counterEl.classList.remove("hidden");
        }

        var stickyEl = document.querySelector("#lead-sticky-layer-header input.action-toggle");
        if (stickyEl) {
          stickyEl.checked = headerToggle.checked;
          stickyEl.indeterminate = headerToggle.indeterminate;
        }

        if (checked === total && totalCount > total) {
          if (questionSpan) questionSpan.classList.remove("hidden");
          if (clearSpan) clearSpan.classList.add("hidden");
          if (allSpan) allSpan.classList.add("hidden");
        } else {
          if (questionSpan) questionSpan.classList.add("hidden");
          if (clearSpan) clearSpan.classList.add("hidden");
          if (allSpan) allSpan.classList.add("hidden");
          if (selectAcrossInput) selectAcrossInput.value = "0";
        }
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", fixCounter);
  } else {
    fixCounter();
  }
})();


(function () {
  var MIN_COLUMN_WIDTH_PX = 80;
  var MAX_COLUMN_WIDTH_PX = 800;

  function byId(id) {
    return document.getElementById(id);
  }

  function parseJsonScript(id) {
    var node = byId(id);
    if (!node) {
      return null;
    }
    try {
      return JSON.parse(node.textContent || "");
    } catch (err) {
      return null;
    }
  }

  function getCsrfToken() {
    var name = "csrftoken=";
    var parts = document.cookie.split(";");
    for (var i = 0; i < parts.length; i += 1) {
      var cookie = parts[i].trim();
      if (cookie.indexOf(name) === 0) {
        return decodeURIComponent(cookie.substring(name.length));
      }
    }
    return "";
  }

  function escapeClassName(value) {
    if (window.CSS && typeof window.CSS.escape === "function") {
      return window.CSS.escape(value);
    }
    return String(value || "").replace(/[^a-zA-Z0-9_-]/g, "\\$&");
  }

  function clampWidth(value) {
    return Math.max(MIN_COLUMN_WIDTH_PX, Math.min(MAX_COLUMN_WIDTH_PX, Number(value) || MIN_COLUMN_WIDTH_PX));
  }

  function initColumnPreferences() {
    var root = byId("lead-column-pref-root");
    if (!root) {
      return;
    }

    var panel = byId("lead-column-pref-panel");
    var toggle = byId("lead-column-pref-toggle");
    var list = byId("lead-column-pref-list");
    var saveBtn = byId("lead-column-pref-save");
    var resetBtn = byId("lead-column-pref-reset");
    var errorEl = byId("lead-column-pref-error");
    var saveUrl = root.dataset.saveUrl || "";
    var hasCustom = String(root.dataset.hasCustom || "") === "1";
    var options = parseJsonScript("lead-column-options-data") || [];
    var selected = parseJsonScript("lead-column-selected-data") || [];
    var selectedWidths = parseJsonScript("lead-column-widths-data") || {};

    var order = [];
    var selectedSet = {};
    var columnWidths = {};
    var pendingWidthSave = false;

    // First: add columns in user's saved order
    selected.forEach(function (key) {
      key = String(key || "").trim();
      if (key) {
        order.push(key);
        selectedSet[key] = true;
      }
    });

    // Second: append remaining columns from options not already in selected
    options.forEach(function (item) {
      var key = String((item && item.key) || "").trim();
      if (!key || selectedSet[key]) {
        return;
      }
      order.push(key);
    });

    Object.keys(selectedWidths).forEach(function (key) {
      var width = clampWidth(selectedWidths[key]);
      if (order.indexOf(key) >= 0) {
        columnWidths[key] = width;
      }
    });

    function setError(message) {
      if (!errorEl) {
        return;
      }
      if (!message) {
        errorEl.textContent = "";
        errorEl.classList.add("is-hidden");
        return;
      }
      errorEl.textContent = message;
      errorEl.classList.remove("is-hidden");
    }

    function itemLabel(key) {
      for (var i = 0; i < options.length; i += 1) {
        if (String(options[i].key) === key) {
          return String(options[i].label || key);
        }
      }
      return key;
    }

    function currentSelectedColumns() {
      var cols = [];
      order.forEach(function (key) {
        if (selectedSet[key]) {
          cols.push(key);
        }
      });
      return cols;
    }

    function moveAt(index, delta) {
      var target = index + delta;
      if (index < 0 || target < 0 || index >= order.length || target >= order.length) {
        return;
      }
      var tmp = order[index];
      order[index] = order[target];
      order[target] = tmp;
      render();
    }

    function rowForKey(key, index) {
      var li = document.createElement("li");
      li.className = "lead-column-pref__item";

      var label = document.createElement("label");
      label.className = "lead-column-pref__label";

      var checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = !!selectedSet[key];
      checkbox.addEventListener("change", function () {
        selectedSet[key] = checkbox.checked;
        setError("");
      });

      var text = document.createElement("span");
      text.textContent = itemLabel(key);

      label.appendChild(checkbox);
      label.appendChild(text);

      var moveWrap = document.createElement("div");
      moveWrap.className = "lead-column-pref__move";

      var upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.textContent = "↑";
      upBtn.dataset.moveDir = "up";
      upBtn.dataset.key = key;
      upBtn.disabled = index <= 0;

      var downBtn = document.createElement("button");
      downBtn.type = "button";
      downBtn.textContent = "↓";
      downBtn.dataset.moveDir = "down";
      downBtn.dataset.key = key;
      downBtn.disabled = index >= order.length - 1;

      moveWrap.appendChild(upBtn);
      moveWrap.appendChild(downBtn);
      li.appendChild(label);
      li.appendChild(moveWrap);
      return li;
    }

    function render() {
      if (!list) {
        return;
      }
      list.innerHTML = "";
      order.forEach(function (key, index) {
        list.appendChild(rowForKey(key, index));
      });
      if (toggle) {
        toggle.textContent = hasCustom ? "Columns *" : "Columns";
      }
    }

    function postPayload(payload, options) {
      var opts = options || {};
      return fetch(saveUrl, {
        method: "POST",
        credentials: "same-origin",
        keepalive: !!opts.keepalive,
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCsrfToken(),
          "X-Requested-With": "XMLHttpRequest"
        },
        body: JSON.stringify(payload || {})
      }).then(function (resp) {
        return resp.json().then(function (data) {
          return { status: resp.status, data: data || {} };
        });
      });
    }

    function applyColumnWidth(key, width) {
      var table = document.querySelector("#result_list");
      if (!table) {
        return;
      }
      var safeKey = escapeClassName(key);
      var pixels = clampWidth(width);
      var selector = "th.column-" + safeKey + ", td.field-" + safeKey;
      table.querySelectorAll(selector).forEach(function (cell) {
        cell.style.width = pixels + "px";
        cell.style.minWidth = pixels + "px";
      });
    }

    function applyAllSavedWidths() {
      Object.keys(columnWidths).forEach(function (key) {
        applyColumnWidth(key, columnWidths[key]);
      });
    }

    function persistWidths() {
      if (!pendingWidthSave) {
        return;
      }
      postPayload({ column_widths: columnWidths }, { keepalive: true })
        .then(function (result) {
          if (result.status >= 200 && result.status < 300 && result.data.ok) {
            pendingWidthSave = false;
          }
        })
        .catch(function () {
        // No noisy toast/popup for background autosave.
      });
    }

    function keyFromHeaderCell(th) {
      if (!th || !th.classList) {
        return "";
      }
      for (var i = 0; i < th.classList.length; i += 1) {
        var klass = th.classList[i] || "";
        if (klass.indexOf("column-") === 0) {
          return klass.substring("column-".length);
        }
      }
      return "";
    }

    function attachResizeHandles() {
      var table = document.querySelector("#result_list");
      if (!table) {
        return;
      }
      var headerCells = table.querySelectorAll("thead th[class*='column-']");
      headerCells.forEach(function (th) {
        var key = keyFromHeaderCell(th);
        if (!key || order.indexOf(key) < 0) {
          return;
        }
        if (th.querySelector(".lead-column-resize-handle")) {
          return;
        }

        var handle = document.createElement("span");
        handle.className = "lead-column-resize-handle";
        handle.dataset.key = key;

        handle.addEventListener("mousedown", function (event) {
          event.preventDefault();
          event.stopPropagation();

          var startX = event.clientX;
          var startWidth = Math.round(th.getBoundingClientRect().width);

          function onMouseMove(moveEvent) {
            var deltaX = moveEvent.clientX - startX;
            var nextWidth = clampWidth(startWidth + deltaX);
            columnWidths[key] = nextWidth;
            applyColumnWidth(key, nextWidth);
          }

          function onMouseUp() {
            document.removeEventListener("mousemove", onMouseMove);
            document.removeEventListener("mouseup", onMouseUp);
            pendingWidthSave = true;
            persistWidths();
          }

          document.addEventListener("mousemove", onMouseMove);
          document.addEventListener("mouseup", onMouseUp);
        });

        th.appendChild(handle);
      });
    }

    if (list) {
      list.addEventListener("click", function (event) {
        var btn = event.target.closest("button[data-move-dir][data-key]");
        if (!btn) {
          return;
        }
        event.preventDefault();
        event.stopPropagation();
        var key = String(btn.dataset.key || "");
        var dir = String(btn.dataset.moveDir || "");
        var index = order.indexOf(key);
        if (index < 0) {
          return;
        }
        if (dir === "up") {
          moveAt(index, -1);
          return;
        }
        if (dir === "down") {
          moveAt(index, 1);
        }
      });
    }

    function openPanel() {
      if (panel) {
        panel.classList.remove("is-hidden");
      }
    }

    function closePanel() {
      if (panel) {
        panel.classList.add("is-hidden");
      }
      setError("");
    }

    if (toggle && panel) {
      toggle.addEventListener("click", function () {
        if (panel.classList.contains("is-hidden")) {
          openPanel();
          return;
        }
        closePanel();
      });

      document.addEventListener("click", function (event) {
        if (!root.contains(event.target)) {
          closePanel();
        }
      });
    }

    if (saveBtn) {
      saveBtn.addEventListener("click", function () {
        var selectedCols = currentSelectedColumns();
        if (!selectedCols.length) {
          setError("Select at least one column.");
          return;
        }
        setError("");
        saveBtn.disabled = true;
        postPayload({ columns: selectedCols, column_widths: columnWidths })
          .then(function (result) {
            if (result.status >= 200 && result.status < 300 && result.data.ok) {
              pendingWidthSave = false;
              window.location.reload();
              return;
            }
            setError((result.data && result.data.error) || "Unable to save preferences.");
          })
          .catch(function () {
            setError("Unable to save preferences.");
          })
          .finally(function () {
            saveBtn.disabled = false;
          });
      });
    }

    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        setError("");
        resetBtn.disabled = true;
        postPayload({ reset: true })
          .then(function (result) {
            if (result.status >= 200 && result.status < 300 && result.data.ok) {
              pendingWidthSave = false;
              window.location.reload();
              return;
            }
            setError((result.data && result.data.error) || "Unable to reset columns.");
          })
          .catch(function () {
            setError("Unable to reset columns.");
          })
          .finally(function () {
            resetBtn.disabled = false;
          });
      });
    }

    window.addEventListener("beforeunload", function () {
      if (pendingWidthSave) {
        persistWidths();
      }
    });

    render();
    applyAllSavedWidths();
    attachResizeHandles();
  }

  function initStickyLayer() {
    var table = document.querySelector("#result_list");
    if (!table) {
      return;
    }
    var thead = table.querySelector("thead");
    if (!thead) {
      return;
    }
    var layer = byId("lead-sticky-layer");
    var layerHeader = byId("lead-sticky-layer-header");
    var layerScroll = byId("lead-sticky-layer-scroll");
    var layerScrollInner = byId("lead-sticky-layer-scroll-inner");
    var layerVisual = byId("lead-sticky-layer-scroll-visual");
    var layerVisualThumb = byId("lead-sticky-layer-scroll-visual-thumb");

    if (!layer || !layerHeader || !layerScroll || !layerScrollInner) {
      var tableContainer = table.closest("[data-simplebar]") || table.parentElement;
      if (!tableContainer || !tableContainer.parentNode) {
        return;
      }
      layer = document.createElement("div");
      layer.id = "lead-sticky-layer";
      layer.className = "lead-sticky-layer is-hidden";
      layer.setAttribute("aria-hidden", "true");

      layerHeader = document.createElement("div");
      layerHeader.id = "lead-sticky-layer-header";
      layerHeader.className = "lead-sticky-layer__header";

      layerScroll = document.createElement("div");
      layerScroll.id = "lead-sticky-layer-scroll";
      layerScroll.className = "lead-sticky-layer__scroll is-hidden";

      layerScrollInner = document.createElement("div");
      layerScrollInner.id = "lead-sticky-layer-scroll-inner";
      layerScrollInner.className = "lead-sticky-layer__scroll-inner";
      layerVisual = document.createElement("div");
      layerVisual.id = "lead-sticky-layer-scroll-visual";
      layerVisual.className = "lead-sticky-layer__scroll-visual";
      layerVisualThumb = document.createElement("div");
      layerVisualThumb.id = "lead-sticky-layer-scroll-visual-thumb";
      layerVisualThumb.className = "lead-sticky-layer__scroll-visual-thumb";
      layerVisual.appendChild(layerVisualThumb);
      layerScroll.appendChild(layerScrollInner);
      layerScroll.appendChild(layerVisual);
      layer.appendChild(layerHeader);
      layer.appendChild(layerScroll);
      tableContainer.parentNode.insertBefore(layer, tableContainer);
    }

    if (!layer || !layerHeader || !layerScroll || !layerScrollInner) {
      return;
    }
    if (!layerVisual || !layerVisualThumb) {
      layerVisual = document.createElement("div");
      layerVisual.id = "lead-sticky-layer-scroll-visual";
      layerVisual.className = "lead-sticky-layer__scroll-visual";
      layerVisualThumb = document.createElement("div");
      layerVisualThumb.id = "lead-sticky-layer-scroll-visual-thumb";
      layerVisualThumb.className = "lead-sticky-layer__scroll-visual-thumb";
      layerVisual.appendChild(layerVisualThumb);
      layerScroll.appendChild(layerVisual);
    }
    layerHeader.innerHTML = "";
    var stickyTable = document.createElement("table");
    stickyTable.className = "result-list border-base-200 border-spacing-none border-separate w-full lg:table";
    var clonedHead = thead.cloneNode(true);
    stickyTable.appendChild(clonedHead);
    layerHeader.appendChild(stickyTable);

    var syncing = false;
    var attachedScroller = null;

    function resolveHorizontalScroller() {
      var simplebarHost = table.closest("[data-simplebar]");
      if (simplebarHost) {
        var wrapper = simplebarHost.querySelector(".simplebar-content-wrapper");
        if (wrapper) {
          return wrapper;
        }
      }
      var node = table.parentElement;
      while (node && node !== document.body) {
        var style = window.getComputedStyle(node);
        var canScrollX = /(auto|scroll|overlay)/.test(style.overflowX || "") && node.scrollWidth > node.clientWidth + 1;
        if (canScrollX) {
          return node;
        }
        node = node.parentElement;
      }
      return document.scrollingElement || document.documentElement;
    }

    function getScrollLeft() {
      var scroller = resolveHorizontalScroller();
      if (scroller === document.scrollingElement || scroller === document.documentElement) {
        return window.scrollX || 0;
      }
      return scroller.scrollLeft || 0;
    }

    function setScrollLeft(value) {
      var scroller = resolveHorizontalScroller();
      if (scroller === document.scrollingElement || scroller === document.documentElement) {
        window.scrollTo(value, window.scrollY || 0);
        return;
      }
      scroller.scrollLeft = value;
    }

    function setHeaderCellWidths() {
      var srcCells = thead.querySelectorAll("tr:first-child > th");
      var dstCells = clonedHead.querySelectorAll("tr:first-child > th");
      var count = Math.min(srcCells.length, dstCells.length);
      for (var i = 0; i < count; i += 1) {
        var width = Math.round(srcCells[i].getBoundingClientRect().width);
        dstCells[i].style.width = width + "px";
        dstCells[i].style.minWidth = width + "px";
      }
      stickyTable.style.width = Math.max(table.scrollWidth || 0, layer.clientWidth || 0) + "px";
    }

    function shouldShowLayer() {
      var rect = table.getBoundingClientRect();
      var layerHeight = Math.max(1, Math.round(layer.getBoundingClientRect().height || 0));
      var topOffset = parseInt(getComputedStyle(document.documentElement).getPropertyValue("--lead-admin-sticky-top"), 10) || 8;
      return rect.top < topOffset && rect.bottom > (topOffset + layerHeight + 8);
    }

    function syncVisibility() {
      if (shouldShowLayer()) {
        layer.classList.remove("is-hidden");
      } else {
        layer.classList.add("is-hidden");
      }
      // Keep the sticky horizontal bar always visible with the sticky layer.
      layerScroll.classList.remove("is-hidden");
    }

    function bindScrollerListener() {
      var nextScroller = resolveHorizontalScroller();
      if (attachedScroller === nextScroller) {
        return;
      }
      if (attachedScroller && attachedScroller.removeEventListener) {
        attachedScroller.removeEventListener("scroll", syncFromMain);
      }
      attachedScroller = nextScroller;
      if (attachedScroller && attachedScroller.addEventListener) {
        attachedScroller.addEventListener("scroll", syncFromMain, { passive: true });
      }
    }

    function syncFromMain() {
      if (syncing) {
        return;
      }
      syncing = true;
      var left = getScrollLeft();
      layerHeader.scrollLeft = left;
      syncing = false;
    }

    function syncFromLayer() {
      return;
    }

    function renderVisualThumb() {
      var scroller = resolveHorizontalScroller();
      var trackWidth = layerScroll.clientWidth || 0;
      var contentWidth = scroller ? (scroller.scrollWidth || 0) : 0;
      var viewportWidth = scroller ? (scroller.clientWidth || 0) : 0;
      var maxScroll = Math.max(0, contentWidth - viewportWidth);
      if (maxScroll <= 0 || trackWidth <= 0) {
        layerVisual.style.display = "none";
        return;
      }
      layerVisual.style.display = "block";
      var thumbWidth = Math.max(40, Math.round((trackWidth * viewportWidth) / contentWidth));
      var leftRange = Math.max(0, trackWidth - thumbWidth);
      var progress = maxScroll > 0 ? (getScrollLeft() / maxScroll) : 0;
      layerVisualThumb.style.width = thumbWidth + "px";
      layerVisualThumb.style.left = Math.round(leftRange * progress) + "px";
    }

    function refresh() {
      bindScrollerListener();
      setHeaderCellWidths();
      layerScrollInner.style.width = Math.max(table.scrollWidth || 0, 1) + "px";
      syncVisibility();
      syncFromMain();
      renderVisualThumb();
    }

    var draggingThumb = false;
    var dragStartX = 0;
    var dragStartLeft = 0;

    layerVisualThumb.addEventListener("mousedown", function (event) {
      event.preventDefault();
      draggingThumb = true;
      dragStartX = event.clientX;
      dragStartLeft = layerScroll.scrollLeft || 0;
      document.body.style.userSelect = "none";
    });

    document.addEventListener("mousemove", function (event) {
      if (!draggingThumb) {
        return;
      }
      var scroller = resolveHorizontalScroller();
      var trackWidth = layerScroll.clientWidth || 0;
      var contentWidth = scroller ? (scroller.scrollWidth || 0) : 0;
      var viewportWidth = scroller ? (scroller.clientWidth || 0) : 0;
      var maxScroll = Math.max(0, contentWidth - viewportWidth);
      if (maxScroll <= 0) {
        return;
      }
      var thumbWidth = Math.max(40, Math.round((trackWidth * viewportWidth) / contentWidth));
      var leftRange = Math.max(1, trackWidth - thumbWidth);
      var ratio = maxScroll / leftRange;
      var dx = event.clientX - dragStartX;
      setScrollLeft(Math.max(0, Math.min(maxScroll, dragStartLeft + (dx * ratio))));
      layerHeader.scrollLeft = getScrollLeft();
      renderVisualThumb();
    });

    document.addEventListener("mouseup", function () {
      if (!draggingThumb) {
        return;
      }
      draggingThumb = false;
      document.body.style.userSelect = "";
    });

    layerScroll.addEventListener("mousedown", function (event) {
      if (event.target === layerVisualThumb) {
        return;
      }
      var scroller = resolveHorizontalScroller();
      var trackWidth = layerScroll.clientWidth || 0;
      var contentWidth = scroller ? (scroller.scrollWidth || 0) : 0;
      var viewportWidth = scroller ? (scroller.clientWidth || 0) : 0;
      var maxScroll = Math.max(0, contentWidth - viewportWidth);
      if (maxScroll <= 0 || trackWidth <= 0) {
        return;
      }
      var rect = layerScroll.getBoundingClientRect();
      var clickX = Math.max(0, Math.min(trackWidth, event.clientX - rect.left));
      var next = (clickX / trackWidth) * maxScroll;
      setScrollLeft(next);
      layerHeader.scrollLeft = getScrollLeft();
      renderVisualThumb();
    });

    window.addEventListener("scroll", function () {
      syncFromMain();
      syncVisibility();
      renderVisualThumb();
    }, { passive: true });
    window.addEventListener("resize", refresh);

    if (window.ResizeObserver) {
      var observer = new ResizeObserver(refresh);
      observer.observe(table);
      observer.observe(thead);
    }

    window.requestAnimationFrame(refresh);
    window.setTimeout(refresh, 180);
  }

  function initNativeStickyHeaderOffset() {
    function computeTopOffset() {
      var headerInner = document.querySelector("#header-inner");
      if (!headerInner) {
        return 8;
      }
      var rect = headerInner.getBoundingClientRect();
      if (rect.bottom > 0 && rect.top <= 0) {
        return Math.round(rect.bottom + 8);
      }
      return 8;
    }

    function applyTopOffset() {
      document.documentElement.style.setProperty("--lead-admin-sticky-top", computeTopOffset() + "px");
    }

    applyTopOffset();
    window.addEventListener("scroll", applyTopOffset, { passive: true });
    window.addEventListener("resize", applyTopOffset);
  }

  function initLeadSelectCountControl() {
    var input = byId("lead-select-count-input");
    var applyBtn = byId("lead-select-count-apply");
    var statusEl = byId("lead-select-count-status");
    if (!input || !applyBtn) {
      return;
    }
    var selectUrl = String(applyBtn.getAttribute("data-select-url") || "");
    var changelistForm = document.querySelector("#changelist-form");

    function getRowCheckboxes() {
      return Array.prototype.slice.call(
        document.querySelectorAll("#result_list tbody input.action-select[name='_selected_action']")
      );
    }

    function emitCheckboxChange(checkbox) {
      if (!checkbox) {
        return;
      }
      checkbox.dispatchEvent(new Event("change", { bubbles: true }));
    }

    function syncHeaderToggle(rowCheckboxes) {
      var topToggle = document.querySelector("#result_list thead input.action-select");
      if (!topToggle) {
        return;
      }
      var total = rowCheckboxes.length;
      var checkedCount = rowCheckboxes.filter(function (cb) {
        return !!cb.checked;
      }).length;
      topToggle.checked = total > 0 && checkedCount === total;
      topToggle.indeterminate = checkedCount > 0 && checkedCount < total;
      emitCheckboxChange(topToggle);
    }

    function clearExtraHiddenSelections() {
      if (!changelistForm) {
        return;
      }
      changelistForm.querySelectorAll("input.lead-select-count-hidden[name='_selected_action']").forEach(function (node) {
        node.remove();
      });
    }

    function addExtraHiddenSelection(idValue) {
      if (!changelistForm) {
        return;
      }
      var inputEl = document.createElement("input");
      inputEl.type = "hidden";
      inputEl.name = "_selected_action";
      inputEl.value = String(idValue || "");
      inputEl.className = "lead-select-count-hidden";
      changelistForm.appendChild(inputEl);
    }

    function setSelectAcrossOff() {
      if (!changelistForm) {
        return;
      }
      var selectAcross = changelistForm.querySelector("input[name='select_across']");
      if (selectAcross) {
        selectAcross.value = "0";
      }
    }

    function setStatus(message) {
      if (!statusEl) {
        return;
      }
      statusEl.textContent = String(message || "");
    }

    function applySelectionIds(idList) {
      var requestedIds = (idList || []).map(function (id) {
        return String(id);
      });
      var requestedSet = {};
      requestedIds.forEach(function (id) {
        requestedSet[id] = true;
      });

      var visibleRows = getRowCheckboxes();
      var visibleIdSet = {};

      visibleRows.forEach(function (checkbox) {
        var rowId = String(checkbox.value || "");
        visibleIdSet[rowId] = true;
        var shouldCheck = !!requestedSet[rowId];
        if (checkbox.checked !== shouldCheck) {
          checkbox.checked = shouldCheck;
          emitCheckboxChange(checkbox);
        }
      });

      clearExtraHiddenSelections();
      requestedIds.forEach(function (id) {
        if (!visibleIdSet[id]) {
          addExtraHiddenSelection(id);
        }
      });

      setSelectAcrossOff();
      syncHeaderToggle(visibleRows);
      if (requestedIds.length > visibleRows.length) {
        setStatus("Selected " + requestedIds.length + " leads (across pages).");
      } else {
        setStatus("Selected " + requestedIds.length + " leads.");
      }
    }

    function requestIdsAcrossPages(count) {
      if (!selectUrl) {
        return Promise.resolve([]);
      }
      return fetch(selectUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCsrfToken(),
          "X-Requested-With": "XMLHttpRequest"
        },
        body: JSON.stringify({
          count: count,
          query: String(window.location.search || "").replace(/^\?/, "")
        })
      })
        .then(function (resp) {
          return resp.json().then(function (payload) {
            return { status: resp.status, payload: payload || {} };
          });
        })
        .then(function (result) {
          if (result.status >= 200 && result.status < 300 && result.payload.ok) {
            return result.payload.ids || [];
          }
          return [];
        })
        .catch(function () {
          return [];
        });
    }

    function applySelectionCount() {
      var totalRows = getRowCheckboxes();
      if (!totalRows.length) {
        return;
      }
      var raw = String(input.value || "").trim();
      if (!raw) {
        return;
      }
      var requested = parseInt(raw, 10);
      if (!requested || requested < 1) {
        return;
      }
      applyBtn.disabled = true;
      setStatus("Selecting...");
      requestIdsAcrossPages(requested)
        .then(function (ids) {
          if (!ids.length) {
            // Fallback to visible rows only if backend result is unavailable.
            var fallbackCount = Math.min(requested, totalRows.length);
            var fallbackIds = totalRows.slice(0, fallbackCount).map(function (cb) {
              return String(cb.value || "");
            });
            applySelectionIds(fallbackIds);
            setStatus("Selected " + fallbackIds.length + " leads (page-only fallback).");
            return;
          }
          applySelectionIds(ids);
        })
        .finally(function () {
          applyBtn.disabled = false;
        });
    }

    applyBtn.addEventListener("click", applySelectionCount);
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
        applySelectionCount();
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      initColumnPreferences();
      initStickyLayer();
      initNativeStickyHeaderOffset();
      initLeadSelectCountControl();
    });
  } else {
    initColumnPreferences();
    initStickyLayer();
    initNativeStickyHeaderOffset();
    initLeadSelectCountControl();
  }
})();
