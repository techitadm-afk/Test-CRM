window.DashboardWidgets = (function () {
  function query(filters) {
    var params = new URLSearchParams();
    Object.keys(filters || {}).forEach(function (key) {
      var value = filters[key];
      if (Array.isArray(value)) {
        value.forEach(function (v) {
          if (v !== null && v !== undefined && String(v) !== "") {
            params.append(key, String(v));
          }
        });
      } else if (value !== null && value !== undefined && String(value) !== "") {
        params.append(key, String(value));
      }
    });
    return params.toString();
  }

  function loadWidget(key, filters) {
    var target = document.querySelector('.widget-placeholder[data-widget-key="' + key + '"]');
    if (!target) return;
    target.innerHTML = "Loading...";
    fetch('/admin/dashboard/widget/' + key + '/?' + query(filters), { headers: { 'X-Requested-With': 'XMLHttpRequest' } })
      .then(function (r) {
        return r.json().catch(function () {
          return { ok: false, error: "Non-JSON response (" + r.status + ")" };
        });
      })
      .then(function (payload) {
        if (payload.ok) {
          target.innerHTML = payload.html;
        } else {
          target.textContent = payload.error || "Widget load failed";
        }
      })
      .catch(function () { target.textContent = "Widget load failed"; });
  }

  function loadAll(filters) {
    document.querySelectorAll('.widget-placeholder[data-widget-key]').forEach(function (el) {
      loadWidget(el.dataset.widgetKey, filters);
    });
  }

  return { loadAll: loadAll };
})();
