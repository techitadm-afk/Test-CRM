(function () {
  'use strict';

  var FILTER_LIST_sel = '#dashboard-saved-filters-list';
  var SAVE_BTN_sel = '#dashboard-save-filter-btn';
  var MODAL_sel = '#dashboard-save-filter-modal';
  var NAME_INPUT_sel = '#dashboard-save-filter-name';
  var ERROR_sel = '#dashboard-save-filter-error';
  var CANCEL_BTN_sel = '#dashboard-save-filter-cancel';
  var CONFIRM_BTN_sel = '#dashboard-save-filter-confirm';

  function parseJson(id, fallback) {
    var el = document.getElementById(id);
    if (!el) return fallback;
    try { return JSON.parse(el.textContent || ''); } catch (e) { return fallback; }
  }

  function getCsrfToken() {
    var el = document.querySelector('[name=csrfmiddlewaretoken]');
    if (el) return el.value;
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : '';
  }

  function ajax(url, method, body, onSuccess, onError) {
    var xhr = new XMLHttpRequest();
    xhr.open(method, url, true);
    xhr.setRequestHeader('X-CSRFToken', getCsrfToken());
    xhr.setRequestHeader('Content-Type', 'application/json');
    xhr.onload = function () {
      try {
        var resp = JSON.parse(xhr.responseText);
        if (xhr.status >= 200 && xhr.status < 300 && resp.ok) {
          onSuccess(resp);
        } else {
          onError(resp.error || 'Request failed');
        }
      } catch (e) {
        onError('Invalid response');
      }
    };
    xhr.onerror = function () { onError('Network error'); };
    xhr.send(body ? JSON.stringify(body) : null);
  }

  function getCurrentFilters() {
    if (window.DashboardFilters && typeof window.DashboardFilters.getFilters === 'function') {
      return window.DashboardFilters.getFilters();
    }
    return {};
  }

  function buildFilterUrl(filters) {
    var url = new URL(window.location.href);
    
    // Clear existing filter params
    var paramsToClear = ["date_preset", "date_from", "date_to", "source", "assigned_user", "team", "grade", "status", "language"];
    paramsToClear.forEach(function (key) {
      url.searchParams.delete(key);
    });

    // Add new params
    if (filters.date_preset) url.searchParams.set("date_preset", filters.date_preset);
    if (filters.date_from) url.searchParams.set("date_from", filters.date_from);
    if (filters.date_to) url.searchParams.set("date_to", filters.date_to);

    var listKeys = ["source", "assigned_user", "team", "grade", "status", "language"];
    listKeys.forEach(function (key) {
      var val = filters[key];
      if (Array.isArray(val)) {
        val.forEach(function (v) {
          url.searchParams.append(key, v);
        });
      } else if (val) {
        String(val).split(",").forEach(function (v) {
          var trimmed = v.trim();
          if (trimmed) {
            url.searchParams.append(key, trimmed);
          }
        });
      }
    });

    return url.toString();
  }

  function renderFilterList(filters) {
    var container = document.querySelector(FILTER_LIST_sel);
    if (!container) return;
    container.innerHTML = '';

    if (!filters || !filters.length) {
      container.innerHTML = '<div class="dashboard-saved-filter-empty text-xs text-base-500">No saved filters.</div>';
      return;
    }

    filters.forEach(function (f) {
      var item = document.createElement('div');
      item.className = 'dashboard-saved-filter-card flex items-center justify-between rounded-default border border-base-200 bg-base-50 px-3 dark:border-base-700 dark:bg-base-900 gap-2';

      var nameEl = document.createElement('button');
      nameEl.type = 'button';
      nameEl.className = 'dashboard-saved-filter-card__name text-xs font-medium text-base-700 hover:text-primary-600 dark:text-base-100 dark:hover:text-primary-400 text-left truncate';
      nameEl.textContent = f.name;
      nameEl.style.background = 'none';
      nameEl.style.border = 'none';
      nameEl.style.cursor = 'pointer';
      nameEl.style.padding = '0';
      nameEl.addEventListener('click', function () {
        window.location.href = buildFilterUrl(f.filters);
      });

      var deleteBtn = document.createElement('button');
      deleteBtn.type = 'button';
      deleteBtn.className = 'dashboard-saved-filter-card__delete text-base-400 hover:text-red-500 p-0 bg-none border-none cursor-pointer';
      deleteBtn.innerHTML = '<span class="material-symbols-outlined md-16" aria-hidden="true">delete</span>';
      deleteBtn.title = 'Delete filter';
      deleteBtn.addEventListener('click', function (e) {
        e.stopPropagation();
        if (!confirm('Delete dashboard filter "' + f.name + '"?')) return;
        var formUrl = parseJson('dashboard-saved-filter-form-url', null);
        if (!formUrl) return;
        ajax(formUrl + f.id + '/delete/', 'POST', {}, function () {
          var updated = filters.filter(function (x) { return x.id !== f.id; });
          setFilterList(updated);
          renderFilterList(updated);
        }, function (err) { alert('Failed to delete: ' + err); });
      });

      item.appendChild(nameEl);
      item.appendChild(deleteBtn);
      container.appendChild(item);
    });
  }

  function setError(error, message) {
    if (!error) return;
    error.textContent = message || '';
    error.classList.toggle('hidden', !message);
  }

  function openModal() {
    var modal = document.querySelector(MODAL_sel);
    var input = document.querySelector(NAME_INPUT_sel);
    var error = document.querySelector(ERROR_sel);
    if (!modal || !input) return;
    setError(error, '');
    input.value = '';
    modal.classList.remove('hidden');
    input.focus();
  }

  function closeModal() {
    var modal = document.querySelector(MODAL_sel);
    if (modal) modal.classList.add('hidden');
  }

  function getFilterList() {
    return parseJson('dashboard-saved-filters-data', []);
  }

  function setFilterList(filters) {
    var el = document.getElementById('dashboard-saved-filters-data');
    if (el) {
      el.textContent = JSON.stringify(filters);
    }
  }

  function saveFilter(name, filterDict, onSuccess) {
    var formUrl = parseJson('dashboard-saved-filter-form-url', null);
    if (!formUrl) { onSuccess({ok: false, error: 'Form URL not set'}); return; }
    ajax(formUrl, 'POST', { name: name, filters: filterDict }, onSuccess, function (err) { onSuccess({ok: false, error: err}); });
  }

  function init() {
    var filters = getFilterList();
    renderFilterList(filters);

    var saveBtn = document.querySelector(SAVE_BTN_sel);
    if (saveBtn) {
      saveBtn.addEventListener('click', openModal);
    }

    var cancelBtn = document.querySelector(CANCEL_BTN_sel);
    if (cancelBtn) {
      cancelBtn.addEventListener('click', closeModal);
    }

    var modal = document.querySelector(MODAL_sel);
    if (modal) {
      modal.addEventListener('click', function (e) {
        if (e.target === modal) closeModal();
      });
    }

    var confirmBtn = document.querySelector(CONFIRM_BTN_sel);
    if (confirmBtn) {
      confirmBtn.addEventListener('click', function () {
        var input = document.querySelector(NAME_INPUT_sel);
        var error = document.querySelector(ERROR_sel);
        var name = (input ? input.value : '').trim();
        if (!name) {
          setError(error, 'Please enter a filter name.');
          return;
        }
        setError(error, '');

        var currentFilters = getCurrentFilters();
        confirmBtn.disabled = true;
        confirmBtn.textContent = '...';

        saveFilter(name, currentFilters, function (resp) {
          confirmBtn.disabled = false;
          confirmBtn.textContent = 'Save';
          if (!resp.ok) {
            setError(error, resp.error || 'Failed to save');
            return;
          }
          closeModal();
          var current = getFilterList();
          current.unshift(resp.filter);
          setFilterList(current);
          renderFilterList(current);
        });
      });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
