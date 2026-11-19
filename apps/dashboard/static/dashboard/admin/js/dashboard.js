(function () {
  function getCookie(name) {
    var value = '; ' + document.cookie;
    var parts = value.split('; ' + name + '=');
    if (parts.length === 2) return parts.pop().split(';').shift();
    return '';
  }

  document.addEventListener('DOMContentLoaded', function () {
    if (!window.GridStack || !window.DashboardFilters || !window.DashboardWidgets) return;
    window.DashboardFilters.init();
    var grid = GridStack.init({ cellHeight: 90, margin: 8, float: true }, '#dashboard-grid');
    var layoutRaw = document.getElementById('dashboard-layout-data');
    var layoutData = layoutRaw ? JSON.parse(layoutRaw.textContent || '{}') : {};
    if (layoutData.layout && layoutData.layout.length) {
      layoutData.layout.forEach(function (item) {
        var el = document.querySelector('.grid-stack-item[data-widget-key="' + item.id + '"]');
        if (el) grid.update(el, { x: item.x, y: item.y, w: item.w, h: item.h });
      });
    }
    if (layoutData.visibility) {
      Object.keys(layoutData.visibility).forEach(function (key) {
        var el = document.querySelector('.grid-stack-item[data-widget-key="' + key + '"]');
        if (!el) return;
        if (layoutData.visibility[key]) {
          el.classList.remove('hidden');
        } else {
          el.classList.add('hidden');
        }
      });
    }
    if (!document.querySelector('.grid-stack-item[data-widget-key]:not(.hidden)')) {
      document.querySelectorAll('.grid-stack-item[data-widget-key]').forEach(function (el) {
        el.classList.remove('hidden');
      });
    }

    function refreshWidgets() {
      window.DashboardWidgets.loadAll(window.DashboardFilters.getFilters());
    }

    var saveBtn = document.getElementById('save-dashboard-layout');
    var dirty = false;
    grid.on('change', function () {
      dirty = true;
      if (saveBtn) saveBtn.disabled = false;
    });

    document.getElementById('dashboard-refresh').addEventListener('click', refreshWidgets);

    // Clear Filters button handler
    document.getElementById('dashboard-clear-filters').addEventListener('click', function () {
      // Clear localStorage
      if (window.FilterStorage) {
        window.FilterStorage.clear("dashboardFilters");
      }
      // Reset all filter fields
      var ids = ['filter-date-preset', 'filter-date-from', 'filter-date-to', 'filter-status', 'filter-source', 'filter-assigned-user', 'filter-team', 'filter-grade', 'filter-language'];
      ids.forEach(function (id) {
        var el = document.getElementById(id);
        if (!el) return;
        if (el.tagName === 'SELECT') {
          // Reset Select2 if present
          var $ = (window.django && window.django.jQuery) || window.jQuery || window.$;
          if ($ && $.fn && typeof $.fn.select2 === 'function') {
            $(el).val(null).trigger('change');
          } else {
            el.selectedIndex = -1;
          }
        } else {
          el.value = '';
        }
      });
      // Reset date preset to today and apply
      var presetEl = document.getElementById('filter-date-preset');
      if (presetEl) {
        presetEl.value = 'today';
        var now = new Date();
        var fmt = function (d) { var y = d.getFullYear(); var m = String(d.getMonth() + 1).padStart(2, '0'); var day = String(d.getDate()).padStart(2, '0'); return y + '-' + m + '-' + day; };
        document.getElementById('filter-date-from').value = fmt(now);
        document.getElementById('filter-date-to').value = fmt(now);
      }
      // Refresh widgets with cleared filters
      window.DashboardWidgets.loadAll({});
    });

    // Auto-apply: trigger refresh on any dropdown or date input change
    ['filter-date-from', 'filter-date-to'].forEach(function(id) {
      var el = document.getElementById(id);
      if (el) el.addEventListener('change', refreshWidgets);
    });

    // Delegated event handler for view mode toggles (team/agent views in widgets)
    document.addEventListener('click', function(e) {
      var toggleBtn = e.target.closest('.view-mode-toggle');
      if (!toggleBtn) return;

      var widgetCard = toggleBtn.closest('.widget-card');
      if (!widgetCard) return;

      var view = toggleBtn.dataset.view;
      widgetCard.querySelectorAll('.view-mode-toggle').forEach(function(b) {
        b.classList.toggle('active', b === toggleBtn);
      });
      widgetCard.querySelectorAll('.view-panel').forEach(function(panel) {
        panel.classList.toggle('hidden', panel.dataset.view !== view);
      });
      // Preserve currently selected filters while changing widget view mode.
      var filters = window.DashboardFilters.getFilters();
      filters.view_mode = view;
      window.DashboardWidgets.loadAll(filters);
    });

    // For multi-selects, listen to Select2 close event for accurate value capture.
    ['filter-status', 'filter-source', 'filter-assigned-user', 'filter-team', 'filter-grade'].forEach(function (id) {
      var el = document.getElementById(id);
      if (!el) return;
      var $ = (window.django && window.django.jQuery) || window.jQuery || window.$;
      if ($ && $.fn && typeof $.fn.select2 === "function") {
        $(el).on('select2:close', function() {
          if (window.FilterStorage && window.DashboardFilters) {
            window.FilterStorage.save("dashboardFilters", window.DashboardFilters.getFilters());
          }
          refreshWidgets();
        });
      } else {
        el.addEventListener('change', function() {
          if (window.FilterStorage && window.DashboardFilters) {
            window.FilterStorage.save("dashboardFilters", window.DashboardFilters.getFilters());
          }
          refreshWidgets();
        });
      }
    });

    if (saveBtn) {
      saveBtn.addEventListener('click', function () {
        var items = [];
        (grid.engine.nodes || []).forEach(function (node) {
          if (!node.el) return;
          var widgetKey = node.el.dataset.widgetKey;
          if (!widgetKey) return;
          items.push({
            id: widgetKey,
            x: node.x,
            y: node.y,
            w: node.w,
            h: node.h,
          });
        });
        var visibility = {};
        document.querySelectorAll('.grid-stack-item[data-widget-key]').forEach(function (el) {
          visibility[el.dataset.widgetKey] = !el.classList.contains('hidden');
        });
        fetch('/admin/dashboard/layout/', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') },
          body: JSON.stringify({ layout_json: items, widget_visibility: visibility }),
        }).then(function (response) {
          return response.json();
        }).then(function (payload) {
          if (payload.ok) {
            dirty = false;
            saveBtn.disabled = true;
          }
        });
      });
    }

    document.getElementById('reset-dashboard-layout').addEventListener('click', function () {
      fetch('/admin/dashboard/layout/reset/', {
        method: 'POST',
        headers: { 'X-CSRFToken': getCookie('csrftoken') },
      }).then(function () { window.location.reload(); });
    });

    refreshWidgets();
  });
})();
