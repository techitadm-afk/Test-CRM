(function () {
  function getCsrfToken() {
    var input = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (input && input.value) {
      return input.value;
    }
    var match = document.cookie.match(/csrftoken=([^;]+)/);
    return match ? match[1] : "";
  }

  function parseJsonScript(id, fallback) {
    var node = document.getElementById(id);
    if (!node) return fallback;
    try {
      var text = node.textContent || node.innerHTML || "";
      var textarea = document.createElement("textarea");
      textarea.innerHTML = text;
      var decoded = textarea.value;
      var parsed = JSON.parse(decoded);
      if (typeof parsed === "string") {
        try {
          parsed = JSON.parse(parsed);
        } catch (err) {}
      }
      return parsed;
    } catch (e) {
      return fallback;
    }
  }

  function buildAjaxUrl() {
    var url = new URL(window.location.href);
    url.searchParams.delete("format");
    return url.toString();
  }

  function buildDynamicFilterUI() {
    var columns = parseJsonScript("reports-columns", []);
    var labels = parseJsonScript("reports-column-labels", {});
    var choices = parseJsonScript("report-filter-options", {});
    var initialRows = parseJsonScript("report-filter-rows", []);
    var rowsWrap = document.getElementById("reports-filter-rows");
    var addBtn = document.getElementById("reports-filter-add-row");
    var form = document.getElementById("report-dynamic-filter-form");
    if (!rowsWrap || !addBtn) return;

    var textOps = [["exact", "is"], ["ne", "isn't"], ["icontains", "contains"], ["not_icontains", "doesn't contain"], ["is_empty", "is empty"], ["is_not_empty", "is not empty"]];
    var numberOps = [["exact", "="], ["ne", "!="], ["lt", "<"], ["lte", "<="], ["gt", ">"], ["gte", ">="], ["between", "between"], ["not_between", "not between"], ["is_empty", "is empty"], ["is_not_empty", "is not empty"]];
    var selectOps = [["exact", "is"], ["ne", "isn't"], ["is_empty", "is empty"], ["is_not_empty", "is not empty"]];
    var numberFields = [
      "todays_lead_assigned", "todays_lead_claimed", "todays_created_leads", "todays_follow_up",
      "total_calls", "answered_calls", "missed_calls", "talktime",
      "outbound_total_calls", "outbound_answered_calls", "outbound_missed_calls", "outbound_talktime",
      "inbound_total_calls", "inbound_answered_calls", "inbound_missed_calls", "inbound_talktime",
      "todays_total_ftd", "todays_total_ftd_amount",
      "ftd_from_todays_assigned", "ftd_amount_from_todays_assigned",
      "lead_claimed", "one_attempt", "two_attempt", "three_attempt", "four_attempt", "five_plus_attempt",
      "historical_lead_assigned", "historical_claimed_leads", "historical_created_leads", "follow_up_count",
      "average_calls", "average_answered_calls", "average_missed_calls", "average_talktime",
      "average_outbound_calls", "average_outbound_answered_calls", "average_outbound_missed_calls", "average_outbound_talktime",
      "average_inbound_calls", "average_inbound_answered_calls", "average_inbound_missed_calls", "average_inbound_talktime",
      "total_ftd", "total_ftd_amount", "ftd_from_lead_assigned", "ftd_amount_from_lead_assigned"
    ];
    var selectFields = ["agent_name", "team_name", "team", "team_leader", "agent_grade", "call_status", "source", "language"];

    function initEnhancedSelect(selectEl) {
      if (!selectEl) return;
      var $ = (window.django && window.django.jQuery) || window.jQuery || window.$;
      if (!$ || !$.fn) return;
      if (typeof $.fn.select2 !== "function") return;
      var $el = $(selectEl);
      if ($el.hasClass("select2-hidden-accessible")) {
        $el.select2("destroy");
      }
      $el.select2({
        theme: "admin-autocomplete",
        width: "100%",
        allowClear: !selectEl.multiple,
        placeholder: selectEl.multiple ? "Select one or more" : "Select",
        dropdownAutoWidth: true,
        closeOnSelect: !selectEl.multiple
      });
      if (selectEl.multiple) {
        $el.on("select2:close", function () {
          if (form) form.submit();
        });
      }
    }

    function readControlValue(ctrl) {
      if (!ctrl) return "";
      if (ctrl.tagName === "SELECT" && ctrl.multiple) {
        return Array.prototype.slice.call(ctrl.selectedOptions || []).map(function (o) { return o.value; }).join(",");
      }
      return ctrl.value || "";
    }

    function readControlValues(ctrl) {
      if (!ctrl) return [];
      if (ctrl.tagName === "SELECT" && ctrl.multiple) {
        return Array.prototype.slice.call(ctrl.selectedOptions || []).map(function (o) { return o.value; });
      }
      if (Array.isArray(ctrl._dfInitialValues)) {
        return ctrl._dfInitialValues.slice();
      }
      var val = ctrl.value || "";
      return val ? [val] : [];
    }

    function reindexRows() {
      var rows = rowsWrap.querySelectorAll(".reports-filter-row");
      rows.forEach(function (row, idx) {
        var i = idx + 1;
        row.querySelectorAll("[data-df-key]").forEach(function (input) {
          input.name = input.getAttribute("data-df-key") + "_" + i;
        });
      });
    }

    function opsForField(field) {
      if (numberFields.indexOf(field) >= 0) return numberOps;
      if (selectFields.indexOf(field) >= 0) return selectOps;
      return textOps;
    }

    function renderRow(data) {
      var row = document.createElement("div");
      row.className = "reports-filter-row";

      var field = document.createElement("select");
      field.setAttribute("data-df-key", "df_field");
      columns.forEach(function (c) {
        if (c === "sno") return;
        var o = document.createElement("option");
        o.value = c;
        o.textContent = labels[c] || c;
        if (data && data.field === c) o.selected = true;
        field.appendChild(o);
      });

      var op = document.createElement("select");
      op.setAttribute("data-df-key", "df_op");
      var value = document.createElement("input");
      value.setAttribute("data-df-key", "df_value");
      value.type = "text";
      value._dfInitialValues = Array.isArray(data && data.value) ? data.value.map(function (v) { return String(v); }) : null;
      value.value = value._dfInitialValues ? (value._dfInitialValues[0] || "") : ((data && data.value) || "");
      var value2 = document.createElement("input");
      value2.setAttribute("data-df-key", "df_value2");
      value2.type = "text";
      value2.value = (data && data.value2) || "";
      value2.style.display = "none";

      var remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Remove";
      remove.addEventListener("click", function () {
        row.remove();
        reindexRows();
      });

      function syncOps() {
        var $ = (window.django && window.django.jQuery) || window.jQuery || window.$;
        var selectedField = field.value;
        var ops = opsForField(selectedField);
        var selectedOp = op.value || ((data && data.op) || "");
        var curRaw = readControlValue(value);
        var curValues = readControlValues(value).map(function (v) { return String(v); }).filter(Boolean);
        op.innerHTML = "";
        ops.forEach(function (pair) {
          var oo = document.createElement("option");
          oo.value = pair[0];
          oo.textContent = pair[1];
          if (selectedOp === pair[0]) oo.selected = true;
          op.appendChild(oo);
        });

        if (selectFields.indexOf(selectedField) >= 0) {
          var sel = document.createElement("select");
          sel.setAttribute("data-df-key", "df_value");
          if (op.value === "exact") {
            sel.multiple = true;
          }
          sel.addEventListener("change", function () {
            if (!sel.multiple && form) form.submit();
          });
          var blank = document.createElement("option");
          blank.value = "";
          blank.textContent = "Select";
          if (!sel.multiple) {
            sel.appendChild(blank);
          }
          (choices[selectedField] || []).forEach(function (ch) {
            var chValue = String(ch.value == null ? "" : ch.value);
            var o = document.createElement("option");
            o.value = chValue;
            o.textContent = ch.label;
            if (sel.multiple) {
              o.selected = curValues.indexOf(chValue) >= 0;
            } else if (String(curRaw || "") === chValue) {
              o.selected = true;
            }
            sel.appendChild(o);
          });
          // Destroy any existing Select2 instance before replacing element
          if ($ && $.fn && typeof $.fn.select2 === "function") {
            var $oldValue = $(value);
            if ($oldValue.hasClass("select2-hidden-accessible")) {
              $oldValue.select2("destroy");
            }
          }
          row.replaceChild(sel, value);
          value = sel;
          initEnhancedSelect(value);
        } else if (value.tagName !== "INPUT") {
          var inp = document.createElement("input");
          inp.setAttribute("data-df-key", "df_value");
          inp.type = "text";
          inp.value = value.value || "";
          inp.addEventListener("change", function () { if (form) form.submit(); });
          // Destroy any existing Select2 instance before replacing element
          if ($ && $.fn && typeof $.fn.select2 === "function") {
            var $oldValue = $(value);
            if ($oldValue.hasClass("select2-hidden-accessible")) {
              $oldValue.select2("destroy");
            }
          }
          row.replaceChild(inp, value);
          value = inp;
        }
        syncValue2();
        reindexRows();
      }

      function syncValue2() {
        var needsTwo = op.value === "between" || op.value === "not_between";
        value2.style.display = needsTwo ? "" : "none";
      }

      field.addEventListener("change", syncOps);
      op.addEventListener("change", function () {
        syncOps();
        syncValue2();
        var noValueOps = ["is_empty", "is_not_empty"];
        if (noValueOps.indexOf(op.value) >= 0) {
          if (form) form.submit();
        }
        // Re-attach listener to the new value element created by syncOps()
        var newValueInput = row.querySelector('[data-df-key="df_value"]');
        if (newValueInput && !newValueInput.dataset.listenerAttached) {
          newValueInput.dataset.listenerAttached = "1";
          newValueInput.addEventListener("change", function () {
            if (newValueInput.tagName === "SELECT" && newValueInput.multiple) return;
            window.setTimeout(function () { if (form) form.submit(); }, 0);
          });
        }
      });
      value.addEventListener("change", function () {
        if (value.tagName === "SELECT" && value.multiple) return;
        window.setTimeout(function () { if (form) form.submit(); }, 0);
      });
      value2.addEventListener("change", function () { if (form) form.submit(); });

      row.appendChild(field);
      row.appendChild(op);
      row.appendChild(value);
      row.appendChild(value2);
      row.appendChild(remove);
      rowsWrap.appendChild(row);
      syncOps();
      reindexRows();
    }

    // Save dynamic filter rows to localStorage
    function saveCurrentReportFilters() {
      if (!window.FilterStorage) return;
      var rows = rowsWrap.querySelectorAll(".reports-filter-row");
      var dataToSave = [];
      rows.forEach(function (row) {
        var field = row.querySelector('[data-df-key="df_field"]');
        var op = row.querySelector('[data-df-key="df_op"]');
        var value = row.querySelector('[data-df-key="df_value"]');
        var value2 = row.querySelector('[data-df-key="df_value2"]');
        if (field && field.value && op && op.value) {
          var val = "";
          if (value) {
            if (value.tagName === "SELECT" && value.multiple) {
              val = Array.prototype.slice.call(value.selectedOptions || []).map(function (o) { return o.value; });
            } else {
              val = value.value;
            }
          }
          dataToSave.push({
            field: field.value,
            op: op.value,
            value: val,
            value2: value2 ? value2.value : ""
          });
        }
      });
      var reportKey = parseJsonScript("report-key-data", "default");
      if (dataToSave.length) {
        window.FilterStorage.save("reportsFilters_" + reportKey, dataToSave);
      } else {
        window.FilterStorage.clear("reportsFilters_" + reportKey);
      }
    }

    addBtn.addEventListener("click", function () { renderRow(); saveCurrentReportFilters(); });
    if (Array.isArray(initialRows) && initialRows.length) {
      initialRows.forEach(renderRow);
    } else {
      renderRow();
    }

    if (form) {
      form.addEventListener("submit", saveCurrentReportFilters);
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    var root = document.getElementById("reports-root");
    var table = document.getElementById("reports-table");
    if (!root || !table || !window.jQuery || !window.jQuery.fn || !window.jQuery.fn.DataTable) return;

    var columns = parseJsonScript("reports-columns", []);
    if (!Array.isArray(columns) || !columns.length) return;

    var reportKey = parseJsonScript("report-key-data", null);
    var columnOptions = parseJsonScript("report-columns-options-data", []);
    var selectedColumns = parseJsonScript("report-selected-columns-data", columnOptions);
    var selectedWidths = parseJsonScript("report-column-widths-data", {}) || {};
    var saveUrl = parseJsonScript("report-column-pref-save-url", "");

    var MIN_COLUMN_WIDTH = 60;
    var MAX_COLUMN_WIDTH = 1000;

    function clampWidth(w) {
      return Math.max(MIN_COLUMN_WIDTH, Math.min(MAX_COLUMN_WIDTH, Math.round(Number(w) || MIN_COLUMN_WIDTH)));
    }

    var columnWidths = {};
    if (selectedWidths && typeof selectedWidths === "object") {
      Object.keys(selectedWidths).forEach(function (k) {
        columnWidths[k] = clampWidth(selectedWidths[k]);
      });
    }

    var pendingWidthSave = false;

    function ensureDynamicStyleTag() {
      var style = document.getElementById("reports-column-widths-dynamic");
      if (!style) {
        style = document.createElement("style");
        style.id = "reports-column-widths-dynamic";
        document.head.appendChild(style);
      }
      return style;
    }

    function updateDynamicWidthsStyle() {
      var style = ensureDynamicStyleTag();
      var rules = [];
      Object.keys(columnWidths).forEach(function (key) {
        var width = clampWidth(columnWidths[key]);
        var sel = "#reports-root th.col-" + key + ", #reports-root td.col-" + key + ", #reports-root .dataTables_scrollHead th.col-" + key + ", #reports-root .dataTables_scrollBody td.col-" + key + ", #reports-root .dataTables_scrollFoot td.col-" + key;
        rules.push(sel + " { width: " + width + "px !important; min-width: " + width + "px !important; max-width: " + width + "px !important; white-space: normal !important; word-wrap: break-word !important; overflow-wrap: break-word !important; word-break: break-word !important; line-height: 1.35 !important; box-sizing: border-box !important; }");
      });
      style.textContent = rules.join("\n");
    }

    function persistWidths() {
      if (!saveUrl || !reportKey) return;
      var payload = { report_key: reportKey, column_widths: columnWidths };
      fetch(saveUrl, {
        method: "POST",
        keepalive: true,
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCsrfToken(),
          "X-Requested-With": "XMLHttpRequest"
        },
        body: JSON.stringify(payload)
      }).then(function (resp) {
        return resp.json().then(function (data) {
          if (data && data.ok) {
            pendingWidthSave = false;
          }
        });
      }).catch(function () {
        // Silent error handling for background autosave
      });
    }

    function attachResizeHandles() {
      var headContainers = [
        document.querySelector(".dataTables_scrollHead thead tr"),
        document.querySelector("#reports-table thead tr")
      ];

      headContainers.forEach(function (tr) {
        if (!tr) return;
        var ths = tr.querySelectorAll("th");
        ths.forEach(function (th) {
          var key = th.getAttribute("data-col");
          if (!key) {
            for (var i = 0; i < th.classList.length; i++) {
              if (th.classList[i].indexOf("col-") === 0) {
                key = th.classList[i].substring("col-".length);
                break;
              }
            }
          }
          if (!key) return;

          if (!th.classList.contains("col-" + key)) {
            th.classList.add("col-" + key);
          }

          if (th.querySelector(".report-column-resize-handle")) return;

          var handle = document.createElement("span");
          handle.className = "report-column-resize-handle";
          handle.dataset.col = key;
          handle.title = "Drag to resize column width";

          handle.addEventListener("mousedown", function (event) {
            event.preventDefault();
            event.stopPropagation();
            handle.classList.add("is-resizing");
            document.body.classList.add("is-resizing-column");

            var startX = event.clientX;
            var startWidth = Math.round(th.getBoundingClientRect().width);

            function onMouseMove(moveEvent) {
              var deltaX = moveEvent.clientX - startX;
              var nextWidth = clampWidth(startWidth + deltaX);
              columnWidths[key] = nextWidth;
              updateDynamicWidthsStyle();
            }

            function onMouseUp() {
              handle.classList.remove("is-resizing");
              document.body.classList.remove("is-resizing-column");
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
      });
    }

    var dtColumns = columns.map(function (key) {
      var colDef = {
        data: key,
        name: key,
        className: "col-" + key,
        defaultContent: "",
        orderable: key !== "sno",
        searchable: key !== "sno"
      };
      return colDef;
    });

    var dt = window.jQuery(table).DataTable({
      processing: true,
      serverSide: false,
      searching: true,
      ordering: true,
      orderCellsTop: true,
      pageLength: 1000,
      lengthMenu: [10, 20, 50, 100, 200, 500, 1000],
      scrollX: true,
      scrollY: '60vh',
      scrollCollapse: false,
      autoWidth: false,
      dom: "Blfrtip",
      buttons: [
        { extend: "colvis", text: "Columns" }
      ],
      ajax: {
        url: buildAjaxUrl(),
        dataSrc: function (json) {
          window.__reportTotals = (json && json.totals) || {};
          var rows = (json && Array.isArray(json.rows)) ? json.rows : [];
          return rows;
        },
        beforeSend: function (xhr) {
          xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
        }
      },
      footerCallback: function () {
        var totals = window.__reportTotals || {};
        var api = this.api();
        var footer = document.getElementById('reports-tfoot');
        if (!footer) return;
        footer.innerHTML = '';
        api.columns().eq(0).each(function (colIdx) {
          var th = api.column(colIdx).header();
          var key = th.getAttribute('data-col');
          var td = document.createElement('td');
          if (key) {
            td.className = "col-" + key;
            td.setAttribute('data-col', key);
          }
          if (key === 'sno') {
            td.innerHTML = '<strong>Total</strong>';
          } else if (totals[key] !== undefined && totals[key] !== null && totals[key] !== '') {
            td.innerHTML = '<strong>' + totals[key] + '</strong>';
          } else {
            td.textContent = '';
          }
          footer.appendChild(td);
        });
      },
      columns: dtColumns
    });

    updateDynamicWidthsStyle();

    dt.on("draw.dt", function () {
      var info = dt.page.info();
      var start = info ? info.start : 0;
      dt.column(0, { search: "applied", order: "applied", page: "current" }).nodes().each(function (cell, i) {
        cell.innerHTML = start + i + 1;
      });
      // Add tooltips to any truncated data cells
      var cells = table.querySelectorAll("tbody td");
      for (var i = 0; i < cells.length; i++) {
        var txt = cells[i].textContent.trim();
        if (txt && !cells[i].getAttribute("title")) {
          cells[i].setAttribute("title", txt);
        }
      }
      attachResizeHandles();
      updateDynamicWidthsStyle();
    });

    dt.on("init.dt", function () {
      attachResizeHandles();
      updateDynamicWidthsStyle();
    });

    // Column preferences init
    if (reportKey && Array.isArray(selectedColumns) && selectedColumns.length) {
      // Force sno to first position in selectedColumns
      var snoIdx = selectedColumns.indexOf("sno");
      if (snoIdx > 0) {
        selectedColumns.splice(snoIdx, 1);
        selectedColumns.unshift("sno");
      } else if (snoIdx === -1) {
        selectedColumns.unshift("sno");
      }

      // Apply visibility: hide columns not in selectedColumns
      var settings = dt.settings()[0];
      var aoCols = settings.aoColumns;
      var selectedSet = {};
      for (var si = 0; si < selectedColumns.length; si++) selectedSet[selectedColumns[si]] = true;
      for (var ci = 0; ci < aoCols.length; ci++) {
        var colKey = aoCols[ci].mData;
        if (colKey === "sno") continue;
        if (!selectedSet[colKey]) {
          aoCols[ci].bVisible = false;
        }
      }

      // Reorder thead to match selectedColumns
      var thead = document.querySelector("#reports-table thead tr");
      if (thead) {
        var headers = Array.from(thead.querySelectorAll("th"));
        selectedColumns.forEach(function(key) {
          headers.forEach(function(th) {
            if (th.getAttribute("data-col") === key || th.textContent.trim() === key) {
              thead.appendChild(th);
            }
          });
        });
      }
    }

    // Column picker panel UI wrapper
    var pickerWrapper = document.createElement("div");
    pickerWrapper.className = "reports-col-picker-wrapper";
    pickerWrapper.style.position = "relative";
    pickerWrapper.style.display = "inline-block";

    var pickerBtn = document.createElement("button");
    pickerBtn.type = "button";
    pickerBtn.className = "col-picker-btn";
    pickerBtn.textContent = "Columns";
    pickerBtn.style.marginLeft = "8px";

    pickerWrapper.appendChild(pickerBtn);

    var reportSelect = document.querySelector("select[name='report']");
    if (reportSelect && reportSelect.parentNode) {
      reportSelect.parentNode.insertBefore(pickerWrapper, reportSelect.nextSibling);
    }

    // Build panel HTML using styled CSS classes
    var panelHTML = '<div id="col-picker-panel" class="col-picker-panel" style="position:absolute; left:0; right:auto; top:calc(100% + 0.5rem); z-index:999;">';
    panelHTML += '<div class="col-picker-header"><strong>Drag to reorder & select columns</strong></div>';
    panelHTML += '<ul id="col-picker-items" class="col-picker-list"></ul>';
    panelHTML += '<div style="margin-top:12px; display:flex; justify-content:flex-end; gap:6px;">';
    panelHTML += '<button id="col-picker-save" type="button" class="col-picker-btn" style="padding:0.35rem 0.75rem;">Save</button>';
    panelHTML += '<button id="col-picker-reset" type="button" class="col-picker-btn" style="padding:0.35rem 0.75rem;">Reset</button>';
    panelHTML += '</div></div>';

    pickerWrapper.insertAdjacentHTML("beforeend", panelHTML);

    pickerBtn.addEventListener("click", function(e) {
      e.stopPropagation();
      var panel = document.getElementById("col-picker-panel");
      if (panel) {
        panel.classList.toggle("is-open");
      }
    });

    document.addEventListener("click", function(e) {
      var panel = document.getElementById("col-picker-panel");
      if (panel && panel.classList.contains("is-open") && !pickerWrapper.contains(e.target)) {
        panel.classList.remove("is-open");
      }
    });

    // Build column picker list
    function renderColumnPicker() {
      var list = document.getElementById("col-picker-items");
      if (!list || !Array.isArray(columnOptions) || !columnOptions.length) return;
      list.innerHTML = "";

      // Helper to get label (columnOptions are strings like "agent_name")
      function itemLabel(key) {
        var labelsEl = document.getElementById("reports-column-labels");
        if (labelsEl) {
          try {
            var labels = JSON.parse(labelsEl.textContent);
            if (labels && labels[key]) return labels[key];
          } catch(e) {}
        }
        return key;
      }

      var order = [];
      var selectedSet = {};
      if (Array.isArray(selectedColumns) && selectedColumns.length) {
        selectedColumns.forEach(function(k) {
          k = String(k).trim();
          if (k && k !== "sno") {
            order.push(k);
            selectedSet[k] = true;
          }
        });
      }
      columnOptions.forEach(function(k) {
        k = String(k).trim();
        if (!k || selectedSet[k] || k === "sno") return;
        order.push(k);
      });

      order.forEach(function(key) {
        var li = document.createElement("li");
        li.className = "col-picker-item";
        li.draggable = true;
        li.dataset.key = key;

        var label = document.createElement("label");
        label.className = "col-picker-label";
        label.style.display = "flex";
        label.style.alignItems = "center";
        label.style.cursor = "pointer";

        var checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.checked = !!selectedSet[key];
        checkbox.style.marginRight = "6px";
        checkbox.addEventListener("change", function () {
          selectedSet[key] = checkbox.checked;
        });

        var text = document.createElement("span");
        text.textContent = itemLabel(key);

        label.appendChild(checkbox);
        label.appendChild(text);
        li.appendChild(label);

        var handle = document.createElement("span");
        handle.className = "drag-handle";
        handle.innerHTML = "&#x2630;";
        handle.style.marginLeft = "auto";
        li.appendChild(handle);

        list.appendChild(li);
      });

      // Drag to reorder
      list.querySelectorAll("li").forEach(function(item) {
        item.addEventListener("dragstart", function(e) {
          e.dataTransfer.setData("text/plain", item.dataset.key);
          item.classList.add("dragging");
          item.style.opacity = "0.5";
        });
        item.addEventListener("dragend", function() {
          item.classList.remove("dragging");
          item.style.opacity = "1";
        });
        item.addEventListener("dragover", function(e) {
          e.preventDefault();
          item.classList.add("drag-over");
        });
        item.addEventListener("dragleave", function() {
          item.classList.remove("drag-over");
        });
        item.addEventListener("drop", function(e) {
          e.preventDefault();
          item.classList.remove("drag-over");
          var draggedKey = e.dataTransfer.getData("text/plain");
          var items = Array.from(list.querySelectorAll("li"));
          var fromItem = items.find(function(li) { return li.dataset.key === draggedKey; });
          var toItem = item;
          if (fromItem && toItem && fromItem !== toItem) {
            var fromIdx = items.indexOf(fromItem);
            var toIdx = items.indexOf(toItem);
            if (fromIdx < toIdx) {
              toItem.parentNode.insertBefore(fromItem, toItem.nextSibling);
            } else {
              toItem.parentNode.insertBefore(fromItem, toItem);
            }
          }
        });
      });
    }

    renderColumnPicker();

    // Save/Reset handlers
    var colPickerSave = document.getElementById("col-picker-save");
    if (colPickerSave) {
      colPickerSave.addEventListener("click", function() {
        var list = document.getElementById("col-picker-items");
        var cols = [];
        if (list) {
          list.querySelectorAll("li").forEach(function(li) {
            var key = li.dataset.key;
            var cb = li.querySelector('input[type="checkbox"]');
            if (cb && cb.checked) {
              cols.push(key);
            }
          });
        }
        var payload = { report_key: reportKey, columns: cols, column_widths: columnWidths };
        fetch(saveUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
          body: JSON.stringify(payload)
        }).then(function(res) {
          if (!res.ok) {
            throw new Error("HTTP error " + res.status);
          }
          return res.json();
        })
        .then(function(data) {
          if (data.ok) {
            window.location.reload();
          } else {
            window.alert("Save failed: " + (data.error || "unknown error"));
          }
        })
        .catch(function(err) {
          window.alert("Save failed: " + err.message);
        });
      });
    }

    var colPickerReset = document.getElementById("col-picker-reset");
    if (colPickerReset) {
      colPickerReset.addEventListener("click", function() {
        fetch(saveUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
          body: JSON.stringify({ report_key: reportKey, reset: true })
        }).then(function(res) {
          if (!res.ok) {
            throw new Error("HTTP error " + res.status);
          }
          return res.json();
        })
        .then(function(data) {
          if (data.ok) {
            window.location.reload();
          } else {
            window.alert("Reset failed: " + (data.error || "unknown error"));
          }
        })
        .catch(function(err) {
          window.alert("Reset failed: " + err.message);
        });
      });
    }

    window.addEventListener("beforeunload", function () {
      if (pendingWidthSave) {
        persistWidths();
      }
    });

    attachResizeHandles();

    buildDynamicFilterUI();

    var reportSelect = document.querySelector("select[name='report']");
    var dateRow = document.getElementById("historical-date-row");
    var preset = document.getElementById("historical-date-preset");
    var startDate = document.getElementById("historical-start-date");
    var endDate = document.getElementById("historical-end-date");
    var form = document.getElementById("report-dynamic-filter-form");

    function syncHistoricalDateUi() {
      var isHistorical = reportSelect && (reportSelect.value === "historical_summary" || reportSelect.value === "attempt_distribution");
      if (dateRow) dateRow.style.display = isHistorical ? "flex" : "none";
      var isCustom = preset && preset.value === "custom";
      if (startDate) startDate.style.display = isHistorical && isCustom ? "" : "none";
      if (endDate) endDate.style.display = isHistorical && isCustom ? "" : "none";
    }

    if (reportSelect) reportSelect.addEventListener("change", syncHistoricalDateUi);
    if (preset) preset.addEventListener("change", syncHistoricalDateUi);
    syncHistoricalDateUi();

    if (form) {
      form.addEventListener("submit", function (e) {
        if (reportSelect && (reportSelect.value === "historical_summary" || reportSelect.value === "attempt_distribution")) {
          if (!preset || !preset.value) {
            e.preventDefault();
            window.alert("Date selection is required for this report.");
            return;
          }
          if (preset.value === "custom" && (!startDate.value || !endDate.value)) {
            e.preventDefault();
            window.alert("Start date and end date are required for custom range.");
          }
        }
      });
    }

    var clearLink = document.getElementById("report-filter-clear");
    if (clearLink) {
      clearLink.addEventListener("click", function() {
        if (window.FilterStorage) {
          window.FilterStorage.clear("reportsFilters_" + (reportKey || "default"));
        }
      });
    }

    var ms = Number(root.dataset.refreshMs || 10000);
    window.setInterval(function () {
      dt.ajax.reload(null, false);
    }, ms);
  });
})();
