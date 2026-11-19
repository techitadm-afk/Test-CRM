/**
 * User Admin Export CSV Dynamic Filter Sync
 * Synchronizes active URL query parameters (filters, search, sorting)
 * with the Export CSV button on the User admin changelist.
 */

(function () {
    'use strict';

    function initUserExport() {
        var exportBtn = document.getElementById('user-export-btn');
        if (!exportBtn) {
            return;
        }

        var exportBaseUrl = exportBtn.getAttribute('href') || '';
        exportBtn.addEventListener('click', function () {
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

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initUserExport);
    } else {
        initUserExport();
    }
})();
