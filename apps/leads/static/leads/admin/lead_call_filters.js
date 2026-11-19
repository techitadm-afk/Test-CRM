/**
 * Lead Call Admin Dedicated Filter JavaScript Module
 * Handles filter state management for Lead Call Admin:
 * - Preserves existing URL query parameters (e.g. date filters) across form submissions and select changes.
 * - Prevents immediate page reloads / direct link navigations when picking filter choices.
 * - Holds all selected choices (Date, Vendor, Status, Agent, Lead, Retry Count, etc.) in form state.
 * - Applies all selected filters together ONLY when the user clicks "Apply Filters".
 * - Ensures "Clear all filters" resets the form and reloads the clean base URL.
 * - Ensures "Show counts" / "Hide counts" (_facets) toggle links navigate natively.
 * - Synchronizes active filter parameters with the Export CSV button.
 */

(function () {
    'use strict';

    function initLeadCallFilters() {
        var filterForm = document.getElementById('filter-form') || document.getElementById('changelist-filter');
        var exportBtn = document.getElementById('leadcall-export-btn');
        var clearBtn = document.getElementById('leadcall-filter-clear');

        if (!filterForm && !exportBtn) {
            return;
        }

        // Base URL for changelist without query string
        var baseUrl = window.location.pathname;

        // Helper to extract query parameters from URL string
        function getParamsFromUrl(urlStr) {
            var params = {};
            if (!urlStr) return params;
            var searchIndex = urlStr.indexOf('?');
            if (searchIndex === -1) return params;
            var queryString = urlStr.substring(searchIndex + 1);
            var pairs = queryString.split('&');
            for (var i = 0; i < pairs.length; i++) {
                if (!pairs[i]) continue;
                var pair = pairs[i].split('=');
                var key = decodeURIComponent(pair[0] || '');
                var val = decodeURIComponent((pair[1] || '').replace(/\+/g, ' '));
                if (key) {
                    params[key] = val;
                }
            }
            return params;
        }

        // Sync existing URL location parameters into hidden form inputs on load
        var initialParams = getParamsFromUrl(window.location.search);
        for (var initKey in initialParams) {
            if (Object.prototype.hasOwnProperty.call(initialParams, initKey)) {
                if (initKey === 'p') continue;
                setFormInput(filterForm, initKey, initialParams[initKey]);
            }
        }

        // Helper to update or create hidden input in filter form
        function setFormInput(form, key, value) {
            if (!form || !key) return;
            var existingInputs = form.querySelectorAll('input[name="' + CSS.escape(key) + '"]');
            if (value === null || value === undefined || value === '') {
                existingInputs.forEach(function (input) {
                    input.value = '';
                });
            } else {
                if (existingInputs.length > 0) {
                    existingInputs[0].value = value;
                } else {
                    var hiddenInput = document.createElement('input');
                    hiddenInput.type = 'hidden';
                    hiddenInput.name = key;
                    hiddenInput.value = value;
                    form.appendChild(hiddenInput);
                }
            }
        }

        // Clear range inputs when period preset is chosen
        function clearDateRangeInputs(form) {
            if (!form) return;
            var rangeKeys = ['placed_at_from_0', 'placed_at_from_1', 'placed_at_to_0', 'placed_at_to_1'];
            rangeKeys.forEach(function (key) {
                setFormInput(form, key, '');
            });
        }

        // Clear period preset when range inputs are used
        function clearPeriodPresetInputs(form) {
            if (!form) return;
            setFormInput(form, 'placed_at', '');
        }

        // Reset all filters in form and navigate to clean base URL
        function performClearAll() {
            if (filterForm) {
                var inputs = filterForm.querySelectorAll('input, select');
                inputs.forEach(function (elem) {
                    if (elem.tagName === 'SELECT') {
                        elem.selectedIndex = 0;
                    } else if (elem.type === 'checkbox' || elem.type === 'radio') {
                        elem.checked = false;
                    } else {
                        elem.value = '';
                    }
                });
            }
            window.location.href = baseUrl;
        }

        // Intercept filter choice links inside #changelist-filter
        var filterContainer = document.getElementById('changelist-filter');
        if (filterContainer) {
            var allLinks = filterContainer.querySelectorAll('a');
            allLinks.forEach(function (link) {
                var href = link.getAttribute('href') || '';

                // 1. Check if link is a Facet toggle action ("Show counts" / "Hide counts")
                var isFacetAction = link.classList.contains('hidelink') ||
                    link.classList.contains('viewlink') ||
                    Boolean(link.closest('.hidelink')) ||
                    Boolean(link.closest('.viewlink')) ||
                    href.indexOf('_facets') !== -1 ||
                    href.indexOf('remove_facet') !== -1 ||
                    href.indexOf('add_facet') !== -1;

                if (isFacetAction) {
                    // Do NOT intercept facet toggle actions — let browser follow link natively
                    return;
                }

                // 2. Check if link is a Clear All action ("Clear all filters")
                var isClearAll = link.classList.contains('clearall') ||
                    Boolean(link.closest('.clearall')) ||
                    href === '?' ||
                    href === '' ||
                    href === baseUrl ||
                    (href.indexOf('?') === -1 && !isFacetAction);

                if (isClearAll) {
                    link.addEventListener('click', function (e) {
                        e.preventDefault();
                        performClearAll();
                    });
                    return;
                }

                // 3. Otherwise, it's a standard filter choice link — update form state without page reload
                link.addEventListener('click', function (e) {
                    e.preventDefault();

                    var linkParams = getParamsFromUrl(href);

                    // If empty query string, treat as clear all
                    if (Object.keys(linkParams).length === 0) {
                        performClearAll();
                        return;
                    }

                    // If a period preset is clicked (contains 'placed_at'), clear custom date range inputs
                    if (linkParams.placed_at) {
                        clearDateRangeInputs(filterForm);
                    }

                    // Update form inputs with clicked link parameters
                    for (var paramKey in linkParams) {
                        if (Object.prototype.hasOwnProperty.call(linkParams, paramKey)) {
                            if (paramKey === 'p') continue;
                            setFormInput(filterForm, paramKey, linkParams[paramKey]);
                        }
                    }

                    // Highlight active selection visually in UI
                    var parentUl = link.closest('ul') || link.parentElement;
                    if (parentUl) {
                        var siblings = parentUl.querySelectorAll('a');
                        siblings.forEach(function (s) {
                            s.classList.remove('text-primary-600', 'font-semibold', 'dark:text-primary-500');
                            var li = s.closest('li');
                            if (li) {
                                li.classList.remove('font-semibold', 'text-primary-600', 'dark:text-primary-500');
                            }
                        });
                    }
                    link.classList.add('text-primary-600', 'font-semibold', 'dark:text-primary-500');
                    var activeLi = link.closest('li');
                    if (activeLi) {
                        activeLi.classList.add('font-semibold', 'text-primary-600', 'dark:text-primary-500');
                    }
                });
            });

            // Listen for changes on date range input fields
            var dateInputs = filterContainer.querySelectorAll('input[name^="placed_at_from_"], input[name^="placed_at_to_"]');
            dateInputs.forEach(function (dInput) {
                dInput.addEventListener('input', function () {
                    if (dInput.value && dInput.value.trim() !== '') {
                        clearPeriodPresetInputs(filterForm);
                    }
                });
            });
        }

        // Attach listener to explicit Clear button if present in header bar
        if (clearBtn) {
            clearBtn.addEventListener('click', function (e) {
                e.preventDefault();
                performClearAll();
            });
        }

        // Prevent auto-submit on <select> change inside filter form
        if (filterForm) {
            var selects = filterForm.querySelectorAll('select');
            selects.forEach(function (selectEl) {
                if (selectEl.hasAttribute('onchange')) {
                    selectEl.removeAttribute('onchange');
                }
                selectEl.addEventListener('change', function (e) {
                    e.stopPropagation();
                }, true);
            });

            // Clean submission handler: preserve existing location query params + form inputs
            filterForm.addEventListener('submit', function (e) {
                e.preventDefault();

                var targetUrl = new URL(baseUrl, window.location.origin);
                // Start with active location search parameters so existing active URL parameters are preserved
                var searchParams = new URLSearchParams(window.location.search || '');

                // Pagination reset on new filter submit
                searchParams.delete('p');

                // Gather all form inputs inside filterForm
                var elements = filterForm.querySelectorAll('input, select');
                elements.forEach(function (elem) {
                    if (!elem.name || elem.disabled) return;

                    var val = elem.value ? elem.value.trim() : '';

                    // Handle multi-select options if present
                    if (elem.tagName === 'SELECT' && elem.multiple) {
                        var selectedVals = Array.prototype.slice.call(elem.selectedOptions || [])
                            .map(function (opt) { return opt.value; })
                            .filter(function (v) { return v.trim() !== ''; });
                        if (selectedVals.length > 0) {
                            searchParams.set(elem.name, selectedVals.join(','));
                        } else {
                            searchParams.delete(elem.name);
                        }
                    } else if (elem.type === 'checkbox' || elem.type === 'radio') {
                        if (elem.checked) {
                            searchParams.set(elem.name, val);
                        }
                    } else {
                        if (val !== '') {
                            searchParams.set(elem.name, val);
                        } else {
                            // If explicit empty value in input, remove parameter from searchParams
                            searchParams.delete(elem.name);
                        }
                    }
                });

                // Enforce date filter mutual exclusivity:
                // If period preset 'placed_at' is non-empty, remove range parameters
                var activePeriod = searchParams.get('placed_at');
                if (activePeriod && activePeriod.trim() !== '') {
                    ['placed_at_from_0', 'placed_at_from_1', 'placed_at_to_0', 'placed_at_to_1'].forEach(function (k) {
                        searchParams.delete(k);
                    });
                } else {
                    // If any range parameter is set, remove period preset 'placed_at'
                    var hasRange = ['placed_at_from_0', 'placed_at_from_1', 'placed_at_to_0', 'placed_at_to_1'].some(function (k) {
                        var v = searchParams.get(k);
                        return v && v.trim() !== '';
                    });
                    if (hasRange) {
                        searchParams.delete('placed_at');
                    }
                }

                targetUrl.search = searchParams.toString();
                window.location.href = targetUrl.toString();
            });
        }

        // Dynamic export URL sync: append current location search parameters to export button
        if (exportBtn) {
            var exportBaseUrl = exportBtn.getAttribute('href') || '';
            exportBtn.addEventListener('click', function (e) {
                var currentSearch = window.location.search || '';
                if (currentSearch && exportBaseUrl) {
                    var targetUrl = new URL(exportBaseUrl, window.location.origin);
                    var searchParams = new URLSearchParams(currentSearch);
                    var exportParams = new URLSearchParams(targetUrl.search);
                    searchParams.forEach(function (val, key) {
                        exportParams.set(key, val);
                    });
                    targetUrl.search = exportParams.toString();
                    exportBtn.setAttribute('href', targetUrl.toString());
                }
            });
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initLeadCallFilters);
    } else {
        initLeadCallFilters();
    }
})();
