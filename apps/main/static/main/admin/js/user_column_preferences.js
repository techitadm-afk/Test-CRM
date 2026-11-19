(function () {
  "use strict";

  function getCookie(name) {
    var cookieValue = null;
    if (document.cookie && document.cookie !== "") {
      var cookies = document.cookie.split(";");
      for (var i = 0; i < cookies.length; i++) {
        var cookie = cookies[i].trim();
        if (cookie.substring(0, name.length + 1) === name + "=") {
          cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
          break;
        }
      }
    }
    return cookieValue;
  }

  function injectStyles() {
    if (document.getElementById("user-column-preferences-styles")) {
      return;
    }
    var style = document.createElement("style");
    style.id = "user-column-preferences-styles";
    style.textContent = [
      ".col-pref-item { transition: background-color 150ms ease, border-color 150ms ease; }",
      ".col-pref-item.is-dragging { opacity: 0.4; border: 1px dashed var(--color-primary-500, #3b82f6) !important; }",
      ".col-pref-item.is-drag-over { border-top: 2px solid var(--color-primary-500, #3b82f6) !important; background-color: rgba(59, 130, 246, 0.08) !important; }",
      ".col-resize-handle { position: absolute; top: 0; right: 0; width: 7px; height: 100%; cursor: col-resize; user-select: none; z-index: 20; touch-action: none; }",
      ".col-resize-handle:hover, .col-resize-handle.is-resizing { background-color: var(--color-primary-500, #3b82f6) !important; opacity: 0.8; }",
      "#result_list th[class*='column-'] { position: relative; }",
      ".col-pref-drag-handle { cursor: grab; }",
      ".col-pref-drag-handle:active { cursor: grabbing; }"
    ].join("\n");
    document.head.appendChild(style);
  }

  function initUserColumnPreferences(config) {
    if (!config || !config.endpointUrl) {
      console.warn("initUserColumnPreferences: missing endpointUrl in config.");
      return;
    }

    injectStyles();

    var rootSelector = config.rootSelector || "#column-preferences-root";
    var root = document.querySelector(rootSelector);
    if (!root) {
      return;
    }

    var toggleBtn = root.querySelector("[data-column-toggle]");
    var panel = root.querySelector("[data-column-panel]");
    var closeBtn = root.querySelector("[data-column-close]");
    var saveBtn = root.querySelector("[data-column-save]");
    var resetBtn = root.querySelector("[data-column-reset]");
    var errorEl = root.querySelector("[data-column-error]");
    var listContainer = root.querySelector("[data-column-list]");

    var dataScriptId = config.dataScriptId || "columns-data";
    var widthsScriptId = config.widthsDataScriptId || "column-widths-data";

    var dataEl = document.getElementById(dataScriptId);
    var widthsEl = document.getElementById(widthsScriptId);

    var initialData = {};
    var initialWidths = {};

    if (dataEl) {
      try {
        initialData = JSON.parse(dataEl.textContent || "{}");
      } catch (e) {
        console.error("Failed to parse columns data JSON", e);
      }
    }

    if (widthsEl) {
      try {
        initialWidths = JSON.parse(widthsEl.textContent || "{}");
      } catch (e) {
        console.error("Failed to parse column widths data JSON", e);
      }
    }

    var allAvailable = initialData.all_columns || [];
    var labelsMap = initialData.labels || {};
    var currentSelected = (initialData.selected_columns || []).slice();
    var columnWidths = Object.assign({}, initialWidths);

    var order = [];
    currentSelected.forEach(function (key) {
      if (allAvailable.indexOf(key) !== -1 && order.indexOf(key) === -1) {
        order.push(key);
      }
    });
    allAvailable.forEach(function (key) {
      if (order.indexOf(key) === -1) {
        order.push(key);
      }
    });

    var selectedSet = {};
    currentSelected.forEach(function (key) {
      selectedSet[key] = true;
    });

    var draggedIndex = null;
    var pendingWidthSave = false;

    function setError(msg) {
      if (!errorEl) return;
      if (msg) {
        errorEl.textContent = msg;
        errorEl.classList.remove("hidden");
      } else {
        errorEl.textContent = "";
        errorEl.classList.add("hidden");
      }
    }

    function moveItem(fromIdx, toIdx) {
      if (fromIdx < 0 || fromIdx >= order.length || toIdx < 0 || toIdx >= order.length) {
        return;
      }
      var item = order.splice(fromIdx, 1)[0];
      order.splice(toIdx, 0, item);
      renderList();
    }

    function renderList() {
      if (!listContainer) return;
      listContainer.innerHTML = "";

      order.forEach(function (key, index) {
        var item = document.createElement("div");
        item.className = "col-pref-item flex items-center justify-between py-1.5 px-2 mb-1 bg-white dark:bg-gray-800 border border-gray-200 dark:border-gray-700 rounded text-sm select-none cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-700/60";
        item.draggable = true;
        item.dataset.index = index;
        item.dataset.key = key;

        // Drag handle + Checkbox + Label
        var left = document.createElement("label");
        left.className = "flex items-center gap-2 cursor-pointer grow min-w-0 font-normal text-gray-700 dark:text-gray-200";

        var dragIcon = document.createElement("span");
        dragIcon.className = "col-pref-drag-handle material-symbols-outlined text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 text-lg select-none";
        dragIcon.textContent = "drag_indicator";
        dragIcon.title = "Drag to reorder";

        var cb = document.createElement("input");
        cb.type = "checkbox";
        cb.value = key;
        cb.checked = !!selectedSet[key];
        cb.className = "cursor-pointer rounded border-gray-300 text-primary-600 focus:ring-primary-500 dark:bg-gray-700 dark:border-gray-600";

        cb.addEventListener("change", function (e) {
          selectedSet[key] = cb.checked;
        });

        var span = document.createElement("span");
        span.className = "truncate cursor-pointer";
        span.textContent = labelsMap[key] || key;

        left.appendChild(dragIcon);
        left.appendChild(cb);
        left.appendChild(span);

        // Fallback Up / Down buttons
        var right = document.createElement("div");
        right.className = "flex items-center gap-1 shrink-0 ml-2";

        var upBtn = document.createElement("button");
        upBtn.type = "button";
        upBtn.title = "Move Up";
        upBtn.className = "cursor-pointer px-1.5 py-0.5 text-xs text-gray-500 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white hover:bg-gray-200 dark:hover:bg-gray-600 rounded disabled:opacity-20 disabled:cursor-not-allowed transition-colors";
        upBtn.innerHTML = "↑";
        upBtn.disabled = index === 0;
        upBtn.addEventListener("click", function (e) {
          e.preventDefault();
          e.stopPropagation();
          moveItem(index, index - 1);
        });

        var downBtn = document.createElement("button");
        downBtn.type = "button";
        downBtn.title = "Move Down";
        downBtn.className = "cursor-pointer px-1.5 py-0.5 text-xs text-gray-500 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white hover:bg-gray-200 dark:hover:bg-gray-600 rounded disabled:opacity-20 disabled:cursor-not-allowed transition-colors";
        downBtn.innerHTML = "↓";
        downBtn.disabled = index === order.length - 1;
        downBtn.addEventListener("click", function (e) {
          e.preventDefault();
          e.stopPropagation();
          moveItem(index, index + 1);
        });

        right.appendChild(upBtn);
        right.appendChild(downBtn);

        item.appendChild(left);
        item.appendChild(right);

        // HTML5 Drag and Drop Handlers
        item.addEventListener("dragstart", function (e) {
          draggedIndex = index;
          item.classList.add("is-dragging");
          e.dataTransfer.effectAllowed = "move";
          e.dataTransfer.setData("text/plain", index);
        });

        item.addEventListener("dragover", function (e) {
          e.preventDefault();
          e.dataTransfer.dropEffect = "move";
          if (draggedIndex !== null && draggedIndex !== index) {
            item.classList.add("is-drag-over");
          }
        });

        item.addEventListener("dragleave", function () {
          item.classList.remove("is-drag-over");
        });

        item.addEventListener("drop", function (e) {
          e.preventDefault();
          item.classList.remove("is-drag-over");
          if (draggedIndex !== null && draggedIndex !== index) {
            moveItem(draggedIndex, index);
            draggedIndex = null;
          }
        });

        item.addEventListener("dragend", function () {
          item.classList.remove("is-dragging");
          draggedIndex = null;
          document.querySelectorAll(".col-pref-item").forEach(function (el) {
            el.classList.remove("is-drag-over");
          });
        });

        listContainer.appendChild(item);
      });
    }

    function openPanel() {
      if (panel) {
        panel.classList.remove("hidden");
      }
    }

    function closePanel() {
      if (panel) {
        panel.classList.add("hidden");
      }
      setError("");
    }

    if (toggleBtn && panel) {
      toggleBtn.classList.add("cursor-pointer");
      toggleBtn.addEventListener("click", function (e) {
        e.preventDefault();
        if (panel.classList.contains("hidden")) {
          renderList();
          openPanel();
        } else {
          closePanel();
        }
      });
    }

    if (closeBtn) {
      closeBtn.classList.add("cursor-pointer");
      closeBtn.addEventListener("click", function (e) {
        e.preventDefault();
        closePanel();
      });
    }

    document.addEventListener("click", function (e) {
      if (panel && !panel.classList.contains("hidden") && !root.contains(e.target)) {
        closePanel();
      }
    });

    function postPreferences(payload) {
      var csrftoken = getCookie("csrftoken");
      return fetch(config.endpointUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrftoken || "",
        },
        body: JSON.stringify(payload),
      }).then(function (res) {
        return res.json().then(function (data) {
          return { ok: res.ok, data: data };
        });
      });
    }

    if (saveBtn) {
      saveBtn.classList.add("cursor-pointer");
      saveBtn.addEventListener("click", function (e) {
        e.preventDefault();
        var selectedCols = order.filter(function (k) {
          return !!selectedSet[k];
        });

        if (selectedCols.length === 0) {
          setError("Select at least one column.");
          return;
        }

        setError("");
        saveBtn.disabled = true;

        postPreferences({ columns: selectedCols, column_widths: columnWidths })
          .then(function (result) {
            if (result.ok && result.data.ok) {
              window.location.reload();
            } else {
              setError((result.data && result.data.error) || "Unable to save preferences.");
            }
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
      resetBtn.classList.add("cursor-pointer");
      resetBtn.addEventListener("click", function (e) {
        e.preventDefault();
        resetBtn.disabled = true;
        postPreferences({ reset: true })
          .then(function (result) {
            if (result.ok && result.data.ok) {
              window.location.reload();
            } else {
              setError((result.data && result.data.error) || "Unable to reset preferences.");
            }
          })
          .catch(function () {
            setError("Unable to reset preferences.");
          })
          .finally(function () {
            resetBtn.disabled = false;
          });
      });
    }

    // --- Table Column Width Resizing ---
    function clampWidth(w) {
      return Math.max(50, Math.min(800, Math.round(w)));
    }

    function applyColumnWidth(key, width) {
      var table = document.querySelector("#result_list");
      if (!table) return;
      var pixels = clampWidth(width);
      var selector = "th.column-" + key + ", td.field-" + key;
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

    function keyFromHeaderCell(th) {
      if (!th || !th.classList) return "";
      for (var i = 0; i < th.classList.length; i++) {
        var klass = th.classList[i] || "";
        if (klass.indexOf("column-") === 0) {
          return klass.substring("column-".length);
        }
      }
      return "";
    }

    function attachResizeHandles() {
      var table = document.querySelector("#result_list");
      if (!table) return;

      applyAllSavedWidths();

      var headerCells = table.querySelectorAll("thead th[class*='column-']");
      headerCells.forEach(function (th) {
        var key = keyFromHeaderCell(th);
        if (!key) return;
        if (th.querySelector(".col-resize-handle")) return;

        var handle = document.createElement("span");
        handle.className = "col-resize-handle";
        handle.title = "Drag to resize column width";

        handle.addEventListener("mousedown", function (event) {
          event.preventDefault();
          event.stopPropagation();
          handle.classList.add("is-resizing");

          var startX = event.clientX;
          var startWidth = Math.round(th.getBoundingClientRect().width);

          function onMouseMove(moveEvent) {
            var deltaX = moveEvent.clientX - startX;
            var nextWidth = clampWidth(startWidth + deltaX);
            columnWidths[key] = nextWidth;
            applyColumnWidth(key, nextWidth);
          }

          function onMouseUp() {
            handle.classList.remove("is-resizing");
            document.removeEventListener("mousemove", onMouseMove);
            document.removeEventListener("mouseup", onMouseUp);
            pendingWidthSave = true;
            // Autosave resized widths
            postPreferences({ column_widths: columnWidths }).catch(function () {});
          }

          document.addEventListener("mousemove", onMouseMove);
          document.addEventListener("mouseup", onMouseUp);
        });

        th.appendChild(handle);
      });
    }

    // Attach handles on load
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", attachResizeHandles);
    } else {
      attachResizeHandles();
    }
  }

  window.initUserColumnPreferences = initUserColumnPreferences;
})();
