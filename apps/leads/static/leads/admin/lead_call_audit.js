(function () {
  'use strict';

  var pendingCallId = null;

  function getCsrfToken() {
    var cookieValue = null;
    if (document.cookie && document.cookie !== '') {
      var cookies = document.cookie.split(';');
      for (var i = 0; i < cookies.length; i++) {
        var cookie = cookies[i].trim();
        if (cookie.substring(0, 10) === 'csrftoken=') {
          cookieValue = decodeURIComponent(cookie.substring(10));
          break;
        }
      }
    }
    return cookieValue;
  }

  function markCallRead(callId, audioElement) {
    if (!callId) return;
    var url = '/admin/leads/leadcall/' + callId + '/mark-read/';
    fetch(url, {
      method: 'POST',
      headers: {
        'X-CSRFToken': getCsrfToken(),
        'Content-Type': 'application/json',
      },
    })
      .then(function (res) {
        return res.json();
      })
      .then(function (data) {
        if (data.ok) {
          var row = audioElement ? audioElement.closest('tr') : null;
          if (row) {
            var readCell = row.querySelector('.field-is_read_by_auditor');
            if (readCell) {
              readCell.innerHTML = '<span class="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-emerald-100 text-emerald-800 dark:bg-emerald-900/30 dark:text-emerald-400">True</span>';
            }
          }
        }
      })
      .catch(function (err) {
        console.error('Error marking call read:', err);
      });
  }

  function fetchComments(callId, containerEl) {
    if (!callId || !containerEl) return;
    containerEl.innerHTML = '<div class="text-xs text-slate-500 py-2">Loading comments...</div>';

    var url = '/admin/leads/leadcall/' + callId + '/audit-comments-list/';
    fetch(url)
      .then(function (res) {
        return res.json();
      })
      .then(function (data) {
        if (!data.ok || !data.comments || data.comments.length === 0) {
          containerEl.innerHTML = '<div class="text-xs text-slate-400 py-2 italic">No comments submitted yet.</div>';
          return;
        }
        var html = '<div class="space-y-2 max-h-44 overflow-y-auto pr-1">';
        data.comments.forEach(function (c) {
          var roleBadgeClass = 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300';
          if (c.role === 'AUDITOR') roleBadgeClass = 'bg-blue-100 text-blue-800 dark:bg-blue-900/40 dark:text-blue-300';
          if (c.role === 'SUPER_ADMIN') roleBadgeClass = 'bg-purple-100 text-purple-800 dark:bg-purple-900/40 dark:text-purple-300';
          if (c.role === 'TEAM_LEADER') roleBadgeClass = 'bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300';
          if (c.role === 'MANAGER') roleBadgeClass = 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300';

          html +=
            '<div class="p-2.5 rounded bg-slate-50 dark:bg-slate-900 border border-slate-200 dark:border-slate-800 text-xs">' +
            '<div class="flex items-center justify-between gap-2 mb-1">' +
            '<span class="font-semibold text-slate-800 dark:text-slate-200">' + escapeHtml(c.user_name) + '</span>' +
            '<span class="px-1.5 py-0.5 rounded text-[10px] font-medium ' + roleBadgeClass + '">' + escapeHtml(c.role) + '</span>' +
            '</div>' +
            '<div class="text-slate-600 dark:text-slate-300 whitespace-pre-wrap mb-1">' + escapeHtml(c.comment) + '</div>' +
            '<div class="text-[10px] text-slate-400">' + escapeHtml(c.created_at) + '</div>' +
            '</div>';
        });
        html += '</div>';
        containerEl.innerHTML = html;
      })
      .catch(function (err) {
        containerEl.innerHTML = '<div class="text-xs text-red-500 py-2">Failed to load comments.</div>';
      });
  }

  function escapeHtml(str) {
    if (!str) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function showCommentModal(callId, isMandatory) {
    var modalId = 'lead-call-audit-modal';
    var existingModal = document.getElementById(modalId);
    if (existingModal) {
      existingModal.remove();
    }

    var modal = document.createElement('div');
    modal.id = modalId;
    modal.style.cssText = 'position: fixed; inset: 0; z-index: 9999; display: flex; align-items: center; justify-content: center; padding: 1rem; background-color: rgba(15, 23, 42, 0.6); backdrop-filter: blur(4px);';

    var mandatoryNotice = isMandatory
      ? '<div class="mb-3 p-2.5 rounded bg-amber-50 border border-amber-200 dark:bg-amber-950/30 dark:border-amber-800 text-xs text-amber-800 dark:text-amber-300 font-medium flex items-center gap-2">' +
        '<svg class="w-4 h-4 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z"></path></svg>' +
        '<span>Auditor Comment Required: Please add a comment for this recording before playing another audio.</span>' +
        '</div>'
      : '';

    modal.innerHTML =
      '<div class="bg-white dark:bg-slate-950 rounded-xl shadow-2xl border border-slate-200 dark:border-slate-800 flex flex-col overflow-hidden" style="width: min(520px, 92vw); max-width: 520px; max-height: 85vh;">' +
      '<div class="flex items-center justify-between px-5 py-3.5 border-b border-slate-200 dark:border-slate-800">' +
      '<h3 class="text-sm font-semibold text-slate-900 dark:text-slate-100 flex items-center gap-2">' +
      '<svg class="w-4 h-4 text-primary-600" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 10h.01M12 10h.01M16 10h.01M9 16H5a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v8a2 2 0 01-2 2h-5l-5 5v-5z"></path></svg>' +
      'Call Recording Audit #' + escapeHtml(callId) +
      '</h3>' +
      (!isMandatory
        ? '<button type="button" class="lead-call-modal-close text-slate-400 hover:text-slate-600 dark:hover:text-slate-200 p-1"><svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"></path></svg></button>'
        : '') +
      '</div>' +
      '<div class="p-4 overflow-y-auto space-y-3 flex-1">' +
      mandatoryNotice +
      '<div>' +
      '<label class="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">Previous Comments</label>' +
      '<div id="lead-call-comments-list" class="rounded-lg border border-slate-200 dark:border-slate-800 p-2.5 bg-slate-50/50 dark:bg-slate-900/50"></div>' +
      '</div>' +
      '<div>' +
      '<label for="lead-call-comment-text" class="block text-xs font-semibold text-slate-700 dark:text-slate-300 mb-1">Add Your Remark / Audit Comment <span class="text-red-500">*</span></label>' +
      '<textarea id="lead-call-comment-text" rows="3" class="w-full px-3 py-2 text-xs rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 focus:ring-2 focus:ring-primary-500 focus:border-primary-500" placeholder="Enter detailed call review feedback..."></textarea>' +
      '<div id="lead-call-comment-error" class="hidden mt-1 text-xs text-red-600 font-medium"></div>' +
      '</div>' +
      '</div>' +
      '<div class="flex items-center justify-end gap-2.5 px-5 py-3 border-t border-slate-200 dark:border-slate-800 bg-slate-50/50 dark:bg-slate-900/50">' +
      (!isMandatory ? '<button type="button" class="lead-call-modal-close px-3 py-1.5 text-xs font-medium text-slate-600 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200">Cancel</button>' : '') +
      '<button type="button" id="lead-call-submit-comment-btn" class="px-3.5 py-1.5 text-xs font-medium text-white bg-primary-600 hover:bg-primary-700 rounded-lg shadow-sm focus:outline-none focus:ring-2 focus:ring-primary-500 focus:ring-offset-2 flex items-center gap-1.5">' +
      '<span>Submit Comment</span>' +
      '</button>' +
      '</div>' +
      '</div>';

    document.body.appendChild(modal);

    // Backdrop click close for non-mandatory modals
    if (!isMandatory) {
      modal.addEventListener('click', function (e) {
        if (e.target === modal) {
          modal.remove();
        }
      });
    }

    var commentsListEl = document.getElementById('lead-call-comments-list');
    fetchComments(callId, commentsListEl);

    var closeBtns = modal.querySelectorAll('.lead-call-modal-close');
    closeBtns.forEach(function (btn) {
      btn.addEventListener('click', function () {
        if (!isMandatory) {
          modal.remove();
        }
      });
    });

    var submitBtn = document.getElementById('lead-call-submit-comment-btn');
    var textEl = document.getElementById('lead-call-comment-text');
    var errorEl = document.getElementById('lead-call-comment-error');

    submitBtn.addEventListener('click', function () {
      var commentValue = textEl.value.trim();
      if (!commentValue) {
        errorEl.textContent = 'Please enter a comment before submitting.';
        errorEl.classList.remove('hidden');
        return;
      }
      errorEl.classList.add('hidden');
      submitBtn.disabled = true;
      submitBtn.innerHTML = '<span>Submitting...</span>';

      var url = '/admin/leads/leadcall/' + callId + '/audit-comment/';
      fetch(url, {
        method: 'POST',
        headers: {
          'X-CSRFToken': getCsrfToken(),
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ comment: commentValue }),
      })
        .then(function (res) {
          return res.json();
        })
        .then(function (data) {
          submitBtn.disabled = false;
          submitBtn.innerHTML = '<span>Submit Comment</span>';
          if (!data.ok) {
            errorEl.textContent = data.error || 'Failed to submit comment.';
            errorEl.classList.remove('hidden');
            return;
          }

          pendingCallId = null;
          modal.remove();

          var wrap = document.querySelector('.lead-call-audit-wrap[data-call-id="' + callId + '"]');
          var row = wrap ? wrap.closest('tr') : null;
          if (row && data.flags) {
            Object.keys(data.flags).forEach(function (flagKey) {
              var cell = row.querySelector('.field-' + flagKey);
              if (cell && data.flags[flagKey]) {
                cell.innerHTML = '<span class="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-emerald-100 text-emerald-800 dark:bg-emerald-900/30 dark:text-emerald-400">True</span>';
              }
            });
          }
        })
        .catch(function (err) {
          submitBtn.disabled = false;
          submitBtn.innerHTML = '<span>Submit Comment</span>';
          errorEl.textContent = 'Network error submitting comment.';
          errorEl.classList.remove('hidden');
        });
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    document.addEventListener(
      'play',
      function (e) {
        if (!e.target || !e.target.matches('.lead-call-audio-player')) {
          return;
        }
        var audio = e.target;
        var callId = audio.getAttribute('data-call-id');
        if (!callId) return;

        markCallRead(callId, audio);

        if (pendingCallId && pendingCallId !== callId) {
          audio.pause();
          showCommentModal(pendingCallId, true);
          return;
        }

        pendingCallId = callId;
        showCommentModal(callId, true);
      },
      true
    );

    document.addEventListener('click', function (e) {
      var btn = e.target.closest('.lead-call-comment-btn');
      if (!btn) return;
      var callId = btn.getAttribute('data-call-id');
      if (callId) {
        showCommentModal(callId, false);
      }
    });
  });
})();
