(function () {
    'use strict';

    var FILTER_LIST_sel = '#lead-saved-filters-list';
    var SAVE_BTN_sel = '#lead-save-filter-btn';
    var MODAL_sel = '#lead-save-filter-modal';
    var NAME_INPUT_sel = '#lead-save-filter-name';
    var ERROR_sel = '#lead-save-filter-error';
    var CANCEL_BTN_sel = '#lead-save-filter-cancel';
    var CONFIRM_BTN_sel = '#lead-save-filter-confirm';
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

    function getCurrentFilterRows() {
        var rows = document.querySelectorAll('#lead-filter-rows .lead-df-row');
        var result = [];
        rows.forEach(function (row) {
            var field = row.querySelector('[data-df-key="df_field"]');
            var op = row.querySelector('[data-df-key="df_op"]');
            var value = row.querySelector('[data-df-key="df_value"]');
            var value2 = row.querySelector('[data-df-key="df_value2"]');
            if (field && field.value && op && op.value) {
                result.push({
                    field: field.value,
                    op: op.value,
                    value: getInputValue(value),
                    value2: value2 ? value2.value : '',
                });
            }
        });
        return result;
    }

    function getInputValue(input) {
        if (!input) return '';
        if (input.tagName === 'SELECT' && input.multiple) {
            return Array.prototype.slice.call(input.selectedOptions || [])
                .map(function (opt) { return opt.value; })
                .filter(Boolean)
                .join(',');
        }
        return input.value || '';
    }

    function buildFilterUrl(filterRows) {
        var url = new URL(window.location.href);
        // Remove old df_ params
        var keysToRemove = [];
        url.searchParams.forEach(function (_, key) {
            if (/^df_(field|op|value|value2)_\d+$/.test(key)) {
                keysToRemove.push(key);
            }
        });
        keysToRemove.forEach(function (k) { url.searchParams.delete(k); });

        // Add new params
        filterRows.forEach(function (row, i) {
            var idx = i + 1;
            url.searchParams.set('df_field_' + idx, row.field);
            url.searchParams.set('df_op_' + idx, row.op);
            if (row.value) url.searchParams.set('df_value_' + idx, row.value);
            if (row.value2) url.searchParams.set('df_value2_' + idx, row.value2);
        });
        return url.toString();
    }

    function renderFilterList(filters) {
        var container = document.querySelector(FILTER_LIST_sel);
        if (!container) return;
        container.innerHTML = '';

        if (!filters || !filters.length) {
            container.innerHTML = '<div class="lead-saved-filter-empty text-xs text-base-500">No saved filters.</div>';
            return;
        }

        filters.forEach(function (f) {
            var item = document.createElement('div');
            item.className = 'lead-saved-filter-card flex items-center justify-between rounded-default border border-base-200 bg-base-50 px-3 dark:border-base-700 dark:bg-base-900 gap-2';

            var nameEl = document.createElement('button');
            nameEl.type = 'button';
            nameEl.className = 'lead-saved-filter-card__name text-xs font-medium text-base-700 hover:text-primary-600 dark:text-base-100 dark:hover:text-primary-400 text-left truncate';
            nameEl.textContent = f.name;
            nameEl.style.background = 'none';
            nameEl.style.border = 'none';
            nameEl.style.cursor = 'pointer';
            nameEl.style.padding = '0';
            nameEl.addEventListener('click', function () {
                window.location.href = buildFilterUrl(f.filter_rows);
            });

            var countEl = document.createElement('span');
            countEl.className = 'text-xs text-base-500 whitespace-nowrap';
            countEl.textContent = '(' + f.count + ')';

            var deleteBtn = document.createElement('button');
            deleteBtn.type = 'button';
            deleteBtn.className = 'lead-saved-filter-card__delete text-base-400 hover:text-red-500 p-0 bg-none border-none cursor-pointer';
            deleteBtn.innerHTML = '<span class="material-symbols-outlined md-16" aria-hidden="true">delete</span>';
            deleteBtn.title = 'Delete filter';
            deleteBtn.addEventListener('click', function (e) {
                e.stopPropagation();
                if (!confirm('Delete filter "' + f.name + '"?')) return;
                var formUrl = parseJson('lead-saved-filter-form-url', null);
                if (!formUrl) return;
                ajax(formUrl + f.id + '/delete/', 'POST', {}, function () {
                    var updated = filters.filter(function (x) { return x.id !== f.id; });
                    setFilterList(updated);
                    renderFilterList(updated);
                }, function (err) { alert('Failed to delete: ' + err); });
            });

            item.appendChild(nameEl);
            item.appendChild(countEl);
            item.appendChild(deleteBtn);
            container.appendChild(item);
        });
    }

    function setError(error, message) {
        if (!error) return;
        error.textContent = message || '';
        error.classList.toggle('hidden', !message);
        error.classList.toggle('is-hidden', !message);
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
        return parseJson('lead-saved-filters-data', []);
    }

    function setFilterList(filters) {
        // Update the data script tag so a page reload restores correct state
        var el = document.getElementById('lead-saved-filters-data');
        if (el) {
            el.textContent = JSON.stringify(filters);
        }
    }

    function saveFilter(name, filterRows, onSuccess) {
        var formUrl = parseJson('lead-saved-filter-form-url', null);
        if (!formUrl) { onSuccess({ok: false, error: 'Form URL not set'}); return; }
        ajax(formUrl, 'POST', { name: name, filter_rows: filterRows }, onSuccess, function (err) { onSuccess({ok: false, error: err}); });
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

                var rows = getCurrentFilterRows();
                confirmBtn.disabled = true;
                confirmBtn.textContent = '...';

                saveFilter(name, rows, function (resp) {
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
