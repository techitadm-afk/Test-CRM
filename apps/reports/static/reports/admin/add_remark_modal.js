(function () {
  function parseJsonScript(id, fallback) {
    var node = document.getElementById(id);
    if (!node) return fallback;
    try {
      return JSON.parse(node.textContent || '');
    } catch (e) {
      return fallback;
    }
  }

  function createModalOverlay() {
    var existing = document.querySelector('.bulk-action-modal-overlay');
    if (existing) existing.remove();

    var overlay = document.createElement('div');
    overlay.className = 'bulk-action-modal-overlay';

    var modal = document.createElement('div');
    modal.className = 'bulk-action-modal';
    overlay.appendChild(modal);
    document.body.appendChild(overlay);
    return { overlay: overlay, modal: modal };
  }

  function buildAgentOptions() {
    var choices = parseJsonScript('report-filter-options', {});
    var agents = choices['agent_name'] || [];
    if (!agents.length) {
      return '<option value="">No agents available</option>';
    }
    return agents.map(function (a) {
      return '<option value="' + a.value + '">' + a.label + '</option>';
    }).join('');
  }

  function openAddRemarkModal() {
    var _a = createModalOverlay(),
      overlay = _a.overlay,
      modal = _a.modal;

    var agentOptions = buildAgentOptions();

    modal.innerHTML =
      '<h2>Add Agent Remark</h2>' +
      '<div class="modal-body">' +
      '<p style="margin-bottom:12px;">' +
      '<label for="remark-agent" style="display:block;margin-bottom:4px;font-weight:600;">Agent</label>' +
      '<select id="remark-agent" style="width:100%;padding:6px;">' +
      agentOptions +
      '</select>' +
      '</p>' +
      '<p style="margin-bottom:12px;">' +
      '<label for="remark-message" style="display:block;margin-bottom:4px;font-weight:600;">Remark (max 100 chars)</label>' +
      '<textarea id="remark-message" maxlength="100" rows="3" style="width:100%;resize:none;padding:6px;" placeholder="Enter a short remark..."></textarea>' +
      '<div id="remark-char-count" style="text-align:right;font-size:12px;color:#666;margin-top:2px;">0 / 100</div>' +
      '</p>' +
      '<div id="remark-error" style="color:#dc3545;font-size:13px;display:none;margin-top:4px;"></div>' +
      '</div>' +
      '<div class="actions">' +
      '<button class="btn btn-secondary" id="modal-cancel">Cancel</button>' +
      '<button class="btn btn-primary" id="modal-submit" disabled>Add Remark</button>' +
      '</div>';

    var cancelBtn = modal.querySelector('#modal-cancel');
    var submitBtn = modal.querySelector('#modal-submit');
    var agentSelect = modal.querySelector('#remark-agent');
    var messageInput = modal.querySelector('#remark-message');
    var charCount = modal.querySelector('#remark-char-count');
    var errorDiv = modal.querySelector('#remark-error');

    cancelBtn.addEventListener('click', function () {
      overlay.remove();
    });
    overlay.addEventListener('click', function (e) {
      if (e.target === overlay) overlay.remove();
    });

    function validate() {
      var agentId = agentSelect.value;
      var message = messageInput.value.trim();
      submitBtn.disabled = !agentId || !message;
    }

    agentSelect.addEventListener('change', validate);
    messageInput.addEventListener('input', function () {
      var len = messageInput.value.length;
      charCount.textContent = len + ' / 100';
      if (len > 100) {
        charCount.style.color = '#dc3545';
      } else {
        charCount.style.color = '#666';
      }
      validate();
    });

    submitBtn.addEventListener('click', function () {
      errorDiv.style.display = 'none';
      
      var message = messageInput.value.trim();
      var agentId = agentSelect.value;

      // Find user_id from agent_name by looking up the visible users
      // We send agent_name as identifier; the view will resolve via agent_name
      var payload = { agent_id: agentId, message: message };

      submitBtn.disabled = true;
      submitBtn.textContent = 'Adding...';

      var xhr = new XMLHttpRequest();
      xhr.open('POST', '/admin/reports/add-remark/');
      xhr.setRequestHeader('Content-Type', 'application/json');
      xhr.setRequestHeader('X-Requested-With', 'XMLHttpRequest');
      xhr.setRequestHeader('X-CSRFToken', getCSRFToken());
      xhr.onload = function () {
        try {
          var resp = JSON.parse(xhr.responseText);
        } catch (e) {
          resp = { ok: false, error: 'Server error' };
        }
        if (resp && resp.ok) {
          overlay.remove();
          // DataTable will auto-refresh in 30s; reload if needed
          location.reload();
        } else {
          errorDiv.textContent = (resp && resp.error) || 'Failed to add remark.';
          errorDiv.style.display = 'block';
          submitBtn.disabled = false;
          submitBtn.textContent = 'Add Remark';
        }
      };
      xhr.onerror = function () {
        errorDiv.textContent = 'Network error. Please try again.';
        errorDiv.style.display = 'block';
        submitBtn.disabled = false;
        submitBtn.textContent = 'Add Remark';
      };
      xhr.send(JSON.stringify(payload));
    });
  }

  function getCSRFToken() {
    var name = 'csrftoken';
    var cookieValue = null;
    var cookies = document.cookie ? document.cookie.split(';') : [];
    for (var i = 0; i < cookies.length; i++) {
      var cookie = cookies[i].trim();
      if (cookie.substring(0, name.length + 1) === name + '=') {
        cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
        break;
      }
    }
    return cookieValue || '';
  }

  function isAgentOnly() {
    // Heuristic: check if user is in Agent group only
    // The server enforces permission; we just hide the button from agents
    var body = document.body;
    // Check for agent-only indicator in DOM if available
    return false; // Let server decide; hide button via CSS when we know
 }

  function addBulkActionCSS() {
    if (document.getElementById('bulk-actions-styles')) return;
    var style = document.createElement('style');
    style.id = 'bulk-actions-styles';
    style.textContent =
      '.bulk-action-modal-overlay {\n' +
      '    position: fixed;\n' +
      '    inset: 0;\n' +
      '    background: rgba(0, 0, 0, 0.5);\n' +
      '    z-index: 9999;\n' +
      '    display: flex;\n' +
      '    align-items: center;\n' +
      '    justify-content: center;\n' +
      '}\n' +
      '.bulk-action-modal {\n' +
      '    background: white;\n' +
      '    border-radius: 8px;\n' +
      '    padding: 24px;\n' +
      '    max-width: 600px;\n' +
      '    width: 90%;\n' +
      '    max-height: 80vh;\n' +
      '    overflow-y: auto;\n' +
      '    box-shadow: 0 4px 20px rgba(0,0,0,0.15);\n' +
      '}\n' +
      '.bulk-action-modal h2 {\n' +
      '    margin: 0 0 16px 0;\n' +
      '    font-size: 18px;\n' +
      '}\n' +
      '.bulk-action-modal .actions {\n' +
      '    display: flex;\n' +
      '    gap: 8px;\n' +
      '    justify-content: flex-end;\n' +
      '}\n' +
      '.bulk-action-modal .btn {\n' +
      '    padding: 8px 16px;\n' +
      '    border-radius: 6px;\n' +
      '    border: none;\n' +
      '    cursor: pointer;\n' +
      '    font-size: 14px;\n' +
      '}\n' +
      '.bulk-action-modal .btn-primary {\n' +
      '    background: #2563eb;\n' +
      '    color: white;\n' +
      '}\n' +
      '.bulk-action-modal .btn-secondary {\n' +
      '    background: #e5e7eb;\n' +
      '    color: #374151;\n' +
      '}\n' +
      '.bulk-action-modal .btn-primary:disabled {\n' +
      '    background: #93c5fd;\n' +
      '    cursor: not-allowed;\n' +
      '}';
    document.head.appendChild(style);
  }

  function init() {
    addBulkActionCSS();
    var actionsEl = document.querySelector('.reports-df-actions');
    if (!actionsEl) return;

    // Avoid adding multiple buttons
    if (document.getElementById('add-remark-btn')) return;

    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'add-remark-btn';
    btn.style.cssText = 'margin-left:8px;padding:4px 12px;font-size:13px;cursor:pointer;';
    btn.textContent = '+ Add Remark';
    btn.title = 'Add a remark for an agent';

    var reportSelect = actionsEl.querySelector('select[name="report"]');
    if (reportSelect && reportSelect.nextSibling) {
      actionsEl.insertBefore(btn, reportSelect.nextSibling);
    } else {
      actionsEl.insertBefore(btn, actionsEl.firstChild);
    }

    btn.addEventListener('click', function () {
      openAddRemarkModal();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
