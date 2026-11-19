/**
 * Bulk lead actions: assign to agent and reset to pool.
 * Hooks into Django admin's checkbox selection and action dropdown.
 */

(function () {
    'use strict';

    // Wait for DOM ready
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initBulkActions);
    } else {
        initBulkActions();
    }

    function initBulkActions() {
        // Check if we're on the lead changelist page
        if (!document.querySelector('#changelist-form')) {
            return;
        }

        // Only show bulk actions to superadmin or backend write users
        // The server enforces permissions, but we hide the UI for non-eligible roles
        // by checking a data attribute set in the template (if needed).
        // For now, we always add the actions — server will reject unauthorized calls.

        addBulkActionCSS();
        observeActionDropdown();
    }

    function addBulkActionCSS() {
        const style = document.createElement('style');
        style.id = 'bulk-actions-styles';
        style.textContent = `
            .bulk-action-modal-overlay {
                position: fixed;
                inset: 0;
                background: rgba(0, 0, 0, 0.5);
                z-index: 9999;
                display: flex;
                align-items: center;
                justify-content: center;
            }
            .bulk-action-modal {
                background: white;
                border-radius: 8px;
                padding: 24px;
                max-width: 600px;
                width: 90%;
                max-height: 80vh;
                overflow-y: auto;
                box-shadow: 0 4px 20px rgba(0,0,0,0.15);
            }
            .bulk-action-modal h2 {
                margin: 0 0 16px 0;
                font-size: 18px;
            }
            .bulk-action-modal table {
                width: 100%;
                border-collapse: collapse;
                margin-bottom: 16px;
                font-size: 13px;
            }
            .bulk-action-modal th, .bulk-action-modal td {
                border: 1px solid #e5e7eb;
                padding: 6px 8px;
                text-align: left;
            }
            .bulk-action-modal th {
                background: #f9fafb;
            }
            .bulk-action-modal .ok { color: #16a34a; }
            .bulk-action-modal .fail { color: #dc2626; }
            .bulk-action-modal .agent-select {
                width: 100%;
                padding: 6px;
                margin-bottom: 12px;
            }
            .bulk-action-modal .actions {
                display: flex;
                gap: 8px;
                justify-content: flex-end;
            }
            .bulk-action-modal .btn {
                padding: 8px 16px;
                border-radius: 6px;
                border: none;
                cursor: pointer;
                font-size: 14px;
            }
            .bulk-action-modal .btn-primary {
                background: #2563eb;
                color: white;
            }
            .bulk-action-modal .btn-secondary {
                background: #e5e7eb;
                color: #374151;
            }
            .bulk-action-modal .btn-primary:disabled {
                background: #93c5fd;
                cursor: not-allowed;
            }
            .bulk-action-summary {
                padding: 8px 12px;
                border-radius: 6px;
                margin-bottom: 12px;
                font-size: 13px;
            }
            .bulk-action-summary.success {
                background: #dcfce7;
                color: #166534;
            }
            .bulk-action-summary.partial {
                background: #fef9c3;
                color: #854d0e;
            }
            .bulk-action-summary.error {
                background: #fee2e2;
                color: #991b1b;
            }
        `;
        document.head.appendChild(style);
    }

    function observeActionDropdown() {
        // Django admin actions are in the "actions" select dropdown.
        // We intercept on select change (not form submit) to avoid Alpine.js conflicts.
        const form = document.querySelector('#changelist-form');
        if (!form) return;

        const actionSelect = form.querySelector('select[name="action"]');
        if (!actionSelect) return;

        actionSelect.addEventListener('change', function (e) {
            const selectedAction = this.value;
            if (!selectedAction) return;

            // Our custom actions are marked with special prefixes
            if (selectedAction === 'bulk_assign_to_agent') {
                e.preventDefault();
                showBulkAssignModal();
            } else if (selectedAction === 'bulk_reset_to_pool') {
                e.preventDefault();
                showBulkResetModal();
            }
        });

        // Also intercept the "Run" button click (form submit) for bulk actions
        form.addEventListener('submit', function (e) {
            const selectedAction = actionSelect.value;
            if (selectedAction === 'bulk_assign_to_agent' || selectedAction === 'bulk_reset_to_pool') {
                e.preventDefault();
                // Re-trigger modal show - it will check for selected leads
                if (selectedAction === 'bulk_assign_to_agent') {
                    showBulkAssignModal();
                } else {
                    showBulkResetModal();
                }
            }
        });
    }

    /**
     * Returns all selected lead IDs from:
     * 1. Checked visible checkboxes (current page selections)
     * 2. Hidden inputs from "Select Count" feature (cross-page selections)
     */
    function getSelectedLeadIds() {
        const checked = document.querySelectorAll('input[name="_selected_action"]:checked');
        const hidden = document.querySelectorAll('input.lead-select-count-hidden[name="_selected_action"]');
        const ids = new Set();
        checked.forEach(cb => ids.add(parseInt(cb.value, 10)));
        hidden.forEach(cb => ids.add(parseInt(cb.value, 10)));
        return Array.from(ids);
    }

    /**
     * Returns lead IDs from the current page checkboxes only (no hidden selections).
     */
    function getCurrentPageLeadIds() {
        const checked = document.querySelectorAll('input[name="_selected_action"]:checked');
        return Array.from(checked).map(cb => parseInt(cb.value, 10));
    }

    /**
     * When "select across pages" is enabled, the selected IDs are not all in the DOM.
     * We must fetch them from the server based on the current filter state.
     */
    async function getAllSelectedLeadIds() {
        // Check if select-across is checked
        const selectAcross = document.querySelector('input.select-across');
        if (!selectAcross || !selectAcross.checked) {
            return getSelectedLeadIds();
        }

        // Build query params from current URL (preserves filters/search)
        const params = new URLSearchParams(window.location.search);
        params.set('select_across', '1');
        params.set('action', 'get_lead_ids');

        try {
            const resp = await fetch(`${window.location.pathname}?${params.toString()}`, {
                method: 'GET',
                headers: { 'X-CSRFToken': getCSRFToken() },
            });
            if (!resp.ok) {
                console.error('Failed to fetch selected lead IDs');
                return getSelectedLeadIds();
            }
            const data = await resp.json();
            return data.lead_ids || [];
        } catch (e) {
            console.error('Error fetching lead IDs:', e);
            return getSelectedLeadIds();
        }
    }

    async function showBulkAssignModal() {
        const leadIds = await getAllSelectedLeadIds();
        if (!leadIds.length) {
            alert('No leads selected.');
            return;
        }

        // Fetch agents list
        fetchAgents().then(agents => {
            const modal = createModal({
                title: 'Bulk Assign Leads to Agent',
                body: `
                    <div class="bulk-action-summary" id="bulk-summary">${leadIds.length} leads selected — loading preview...</div>
                    <label for="agent-select">Select Agent:</label>
                    <select id="agent-select" class="agent-select">
                        <option value="">— Select Agent —</option>
                        ${agents.map(a => `<option value="${a.id}">${a.label} (${a.grade})</option>`).join('')}
                    </select>
                    <div id="lead-preview-table"></div>
                `,
                onExecute: () => executeBulkAssign(leadIds, modal),
            });

            // Agent change triggers preview refresh
            const agentSelect = modal.querySelector('#agent-select');
            agentSelect.addEventListener('change', function () {
                const agentId = this.value;
                if (agentId) {
                    previewBulkAssign(leadIds, parseInt(agentId, 10), modal);
                }
            });
        });
    }

    async function showBulkResetModal() {
        const leadIds = await getAllSelectedLeadIds();
        if (!leadIds.length) {
            alert('No leads selected.');
            return;
        }

        const modal = createModal({
            title: 'Bulk Reset to Pool',
            body: `
                <div class="bulk-action-summary">
                    Fetching preview...
                </div>
                <table id="lead-preview-table">
                    <thead>
                        <tr>
                            <th>Lead ID</th>
                            <th>Current Stage</th>
                            <th>Status</th>
                            <th>Will Reset?</th>
                            <th>Reason</th>
                            <th>Notes</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr><td colspan="6">Loading...</td></tr>
                    </tbody>
                </table>
                <div class="bulk-reset-options" style="margin-top: 16px; padding: 12px; background: #f5f5f5; border-radius: 4px;">
                    <label style="display: flex; align-items: center; gap: 8px; cursor: pointer;">
                        <input type="checkbox" id="unassignable-mode-checkbox">
                        <span><strong>Mark leads as unassignable</strong><br>
                        <small style="color: #666;">Leads will not be auto-assigned. Cannot be undone from this action.</small></span>
                    </label>
                </div>
            `,
            onExecute: () => {
                const mode = modal.querySelector('#unassignable-mode-checkbox').checked ? 'unassignable' : 'pool_to_reassign';
                executeBulkReset(leadIds, modal, mode);
            },
        });

        // Add checkbox change handler to refresh preview
        const checkbox = modal.querySelector('#unassignable-mode-checkbox');
        checkbox.addEventListener('change', () => {
            const mode = checkbox.checked ? 'unassignable' : 'pool_to_reassign';
            previewBulkReset(leadIds, mode).then(results => {
                updateBulkResetTable(modal, results);
            });
        });

        // Initial preview with default mode
        previewBulkReset(leadIds, 'pool_to_reassign').then(results => {
            updateBulkResetTable(modal, results);
        });
    }

    function updateBulkResetTable(modal, results) {
        const summaryEl = modal.querySelector('.bulk-action-summary');
        const succeeded = results.filter(r => r.ok).length;
        const failed = results.filter(r => !r.ok).length;
        const summaryClass = failed === 0 ? 'success' : (succeeded === 0 ? 'error' : 'partial');
        const mode = results.length > 0 ? (results[0].mode || 'pool_to_reassign') : 'pool_to_reassign';

        summaryEl.className = `bulk-action-summary ${summaryClass}`;
        summaryEl.textContent = `${succeeded} will ${mode === 'unassignable' ? 'be marked unassignable' : 'reset'} | ${failed} unchanged`;

        const tableBody = modal.querySelector('#lead-preview-table tbody');
        tableBody.innerHTML = results.map(r => {
            let notes = r.note || (r.new_stage && r.new_stage !== r.current_stage ? `Assigned to cleared → ${r.new_stage} / ${r.new_status}` : '—');
            if (mode === 'unassignable' && r.ok) {
                notes = `Will be marked unassignable (is_assignable=false)`;
            }
            return `
                <tr>
                    <td>LEAD-${r.lead_id}</td>
                    <td>${r.current_stage || '—'}</td>
                    <td>${r.current_status || '—'}</td>
                    <td class="${r.ok ? 'ok' : 'fail'}">${r.ok ? '✓ Yes' : '✗ No'}</td>
                    <td class="${r.ok ? '' : 'fail'}">${r.error || '—'}</td>
                    <td>${notes}</td>
                </tr>
            `;
        }).join('');

        // Enable execute button
        modal.querySelector('#modal-execute').disabled = false;
    }

    async function fetchAgents() {
        // Fetch online agents
        try {
            const resp = await fetch('/admin/leads/lead/agents-by-team/');
            const data = await resp.json();
            return data.results || [];
        } catch (e) {
            console.error('Failed to fetch agents', e);
            return [];
        }
    }

    async function previewBulkAssign(leadIds, agentId, modal) {
        const summaryEl = modal.querySelector('#bulk-summary');
        const tableEl = modal.querySelector('#lead-preview-table');

        summaryEl.textContent = `${leadIds.length} leads selected — fetching preview...`;
        tableEl.innerHTML = '<p>Loading...</p>';

        try {
            const resp = await fetch('/admin/leads/lead/bulk-preview/', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
                body: JSON.stringify({
                    action: 'assign_to_agent',
                    lead_ids: leadIds,
                    agent_id: agentId,
                }),
            });
            const data = await resp.json();
            if (!data.ok) {
                summaryEl.textContent = 'Error: ' + data.error;
                return;
            }

            const succeeded = data.summary.will_succeed;
            const failed = data.summary.will_fail;
            const summaryClass = failed === 0 ? 'success' : (succeeded === 0 ? 'error' : 'partial');
            summaryEl.className = `bulk-action-summary ${summaryClass}`;
            summaryEl.innerHTML = `${succeeded} will assign &nbsp;|&nbsp; ${failed} will fail`;

            let tableHtml = `
                <table>
                    <thead>
                        <tr>
                            <th>Lead ID</th>
                            <th>Current Stage</th>
                            <th>Will Assign?</th>
                            <th>Reason</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${data.results.map(r => `
                            <tr>
                                <td>LEAD-${r.lead_id}</td>
                                <td>${r.current_stage || '—'}</td>
                                <td class="${r.ok ? 'ok' : 'fail'}">${r.ok ? '✓ Yes' : '✗ No'}</td>
                                <td class="${r.ok ? '' : 'fail'}">${r.error || '—'}</td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
            tableEl.innerHTML = tableHtml;

            // Enable execute button after preview loads
            modal.querySelector('#modal-execute').disabled = false;
        } catch (e) {
            summaryEl.textContent = 'Preview failed: ' + e.message;
        }
    }

    async function previewBulkReset(leadIds, mode = 'pool_to_reassign') {
        const resp = await fetch('/admin/leads/lead/bulk-preview/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
            body: JSON.stringify({
                action: 'reset_to_pool',
                lead_ids: leadIds,
                mode: mode,
            }),
        });
        const data = await resp.json();
        return data.results || [];
    }

    async function executeBulkAssign(leadIds, modal) {
        const agentId = parseInt(modal.querySelector('#agent-select').value, 10);
        if (!agentId || isNaN(agentId)) {
            showError(modal, 'Please select an agent');
            return;
        }
        const summaryEl = modal.querySelector('.bulk-action-summary') || modal.querySelector('#bulk-summary');

        try {
            const resp = await fetch('/admin/leads/lead/bulk-assign/', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
                body: JSON.stringify({
                    lead_ids: leadIds,
                    agent_id: agentId,
                }),
            });
            const data = await resp.json();
            if (!data.ok) {
                showError(modal, data.error);
                return;
            }

            showSuccess(modal, data);
        } catch (e) {
            showError(modal, e.message);
        }
    }

    async function executeBulkReset(leadIds, modal, mode = 'pool_to_reassign') {
        try {
            const resp = await fetch('/admin/leads/lead/bulk-reset-to-pool/', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
                body: JSON.stringify({
                    lead_ids: leadIds,
                    mode: mode,
                }),
            });
            const data = await resp.json();
            if (!data.ok) {
                showError(modal, data.error);
                return;
            }

            showSuccess(modal, data);
        } catch (e) {
            showError(modal, e.message);
        }
    }

    function createModal({ title, body, onExecute }) {
        // Remove existing modal if any
        const existing = document.querySelector('.bulk-action-modal-overlay');
        if (existing) existing.remove();

        const overlay = document.createElement('div');
        overlay.className = 'bulk-action-modal-overlay';

        const modal = document.createElement('div');
        modal.className = 'bulk-action-modal';
        modal.innerHTML = `
            <h2>${title}</h2>
            <div class="modal-body">${body}</div>
            <div class="actions">
                <button class="btn btn-secondary" id="modal-cancel">Cancel</button>
                <button class="btn btn-primary" id="modal-execute" disabled>Execute</button>
            </div>
        `;

        overlay.appendChild(modal);
        document.body.appendChild(overlay);

        // Close on cancel
        modal.querySelector('#modal-cancel').addEventListener('click', () => {
            overlay.remove();
        });

        // Close on backdrop click
        overlay.addEventListener('click', (e) => {
            if (e.target === overlay) {
                overlay.remove();
            }
        });

        // Execute button
        const executeBtn = modal.querySelector('#modal-execute');
        executeBtn.addEventListener('click', function () {
            if (typeof onExecute === 'function') {
                onExecute();
            }
        });

        return modal;
    }

    function showSuccess(modal, data) {
        const summaryEl = modal.querySelector('.bulk-action-summary');
        if (summaryEl) {
            summaryEl.className = 'bulk-action-summary success';
            summaryEl.textContent = `Done: ${data.summary.succeeded} succeeded, ${data.summary.failed} failed`;
        }

        modal.querySelector('#modal-execute').disabled = true;
        modal.querySelector('#modal-cancel').textContent = 'Close';

        // Refresh page after close
        const closeBtn = modal.querySelector('#modal-cancel');
        const originalHandler = closeBtn.onclick;
        closeBtn.onclick = function () {
            window.location.reload();
        };

        setTimeout(() => {
            window.location.reload();
        }, 3000);
    }

    function showError(modal, message) {
        const summaryEl = modal.querySelector('.bulk-action-summary');
        if (summaryEl) {
            summaryEl.className = 'bulk-action-summary error';
            summaryEl.textContent = 'Error: ' + message;
        }
        modal.querySelector('#modal-execute').disabled = false;
    }

    function getCSRFToken() {
        // Django CSRF token
        const cookie = document.cookie.split(';').find(c => c.trim().startsWith('csrftoken='));
        return cookie ? cookie.split('=')[1].trim() : '';
    }

    // Register bulk actions in the admin action dropdown
    function registerBulkActions() {
        if (typeof Django !== 'undefined' && Django.actions) {
            // Unfold admin pattern if available
        }
    }

    // Expose a function to add actions to the dropdown via the change_list template
    window.__bulkActionsInit = function (actionsDropdown) {
        if (!actionsDropdown) return;
        const opt = document.createElement('option');
        opt.value = 'bulk_assign_to_agent';
        opt.textContent = 'Bulk assign to agent';
        actionsDropdown.appendChild(opt);

        const opt2 = document.createElement('option');
        opt2.value = 'bulk_reset_to_pool';
        opt2.textContent = 'Bulk reset to pool';
        actionsDropdown.appendChild(opt2);
    };

})();