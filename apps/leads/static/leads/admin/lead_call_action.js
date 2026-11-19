(function () {
  if (window.KTCrmLeadCallAction && window.KTCrmLeadCallAction.version) {
    return;
  }

  var modalState = null;

  function getCookie(name) {
    var cookieValue = null;
    if (document.cookie && document.cookie !== "") {
      var cookies = document.cookie.split(";");
      for (var i = 0; i < cookies.length; i += 1) {
        var cookie = cookies[i].trim();
        if (cookie.substring(0, name.length + 1) === name + "=") {
          cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
          break;
        }
      }
    }
    return cookieValue;
  }

  function toInt(value, fallback) {
    var parsed = parseInt(value, 10);
    if (Number.isNaN(parsed)) {
      return fallback;
    }
    return parsed;
  }

  function escapeHtml(value) {
    return String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/\"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getToastManager(button) {
    if (!window.KTCrmAdminToast || typeof window.KTCrmAdminToast.createManager !== "function") {
      return null;
    }
    return window.KTCrmAdminToast.createManager({
      position: (button && button.getAttribute("data-toast-position")) || "bottom-right",
      delayMs: toInt(button && button.getAttribute("data-toast-delay-ms"), 5000),
      maxStack: toInt(button && button.getAttribute("data-toast-max-stack"), 5)
    });
  }

  function showNotification(manager, options) {
    if (manager) {
      manager.show(options);
      return;
    }
    window.console.warn((options && (options.message || options.title)) || "Action completed");
  }

  function ensureModal() {
    if (modalState) {
      return modalState;
    }
    var overlay = document.createElement("div");
    overlay.className = "smartflo-call-modal__overlay is-hidden";
    overlay.innerHTML = (
      '<div class="smartflo-call-modal" role="dialog" aria-modal="true" aria-label="Call follow-up">' +
        '<div class="smartflo-call-modal__header">' +
          '<h3 class="smartflo-call-modal__title">Call Follow-up</h3>' +
          '<button type="button" class="smartflo-call-modal__close" aria-label="Close">×</button>' +
        '</div>' +
        '<div class="smartflo-call-modal__body">' +
          '<div class="smartflo-call-modal__lead-meta"></div>' +
          '<div class="smartflo-call-modal__grid">' +
            '<label class="smartflo-call-modal__field">' +
              '<span>Lead Status</span>' +
              '<select class="smartflo-call-modal__status"></select>' +
            '</label>' +
            '<label class="smartflo-call-modal__field smartflo-call-modal__remark-wrap">' +
              '<span>Call Remark <strong class="smartflo-call-modal__required">*</strong></span>' +
              '<textarea class="smartflo-call-modal__remark" rows="3" placeholder="Enter call remark"></textarea>' +
            '</label>' +
            '<div class="smartflo-call-modal__reminder-section">' +
              '<div class="smartflo-call-modal__reminder-top">' +
                '<label class="smartflo-call-modal__field smartflo-call-modal__reminder-label">' +
                  '<span>Reminder At <strong class="smartflo-call-modal__required smartflo-call-modal__reminder-required">*</strong></span>' +
                  '<input type="datetime-local" class="smartflo-call-modal__reminder-when" />' +
                '</label>' +
                '<div class="smartflo-call-modal__quick-times">' +
                  '<span class="smartflo-call-modal__quick-label">Quick set:</span>' +
                  '<button type="button" class="smartflo-call-modal__quick-btn" data-hours="1">1h</button>' +
                  '<button type="button" class="smartflo-call-modal__quick-btn" data-hours="2">2h</button>' +
                  '<button type="button" class="smartflo-call-modal__quick-btn" data-hours="3">3h</button>' +
                  '<button type="button" class="smartflo-call-modal__quick-btn" data-hours="4">4h</button>' +
                  '<button type="button" class="smartflo-call-modal__quick-btn" data-hours="5">5h</button>' +
                  '<button type="button" class="smartflo-call-modal__quick-btn" data-hours="6">6h</button>' +
                  '<button type="button" class="smartflo-call-modal__quick-btn" data-hours="24">24h</button>' +
                  '<button type="button" class="smartflo-call-modal__quick-btn" data-hours="48">48h</button>' +
                '</div>' +
              '</div>' +
              '<label class="smartflo-call-modal__field">' +
                '<span>Reminder Note</span>' +
                '<textarea class="smartflo-call-modal__reminder-note" rows="2" placeholder="Optional note for reminder"></textarea>' +
              '</label>' +
            '</div>' +
            '<div class="smartflo-call-modal__error is-hidden"></div>' +
          '</div>' +
          '<div class="smartflo-call-modal__history">' +
            '<h4>Recent Calls</h4>' +
            '<div class="smartflo-call-modal__history-scroll">' +
              '<table class="smartflo-call-modal__table">' +
                '<thead><tr><th>Last Call Time</th><th>Agent</th><th>Status</th><th>Outbound Sec</th><th>Call Remark</th><th>Recording</th></tr></thead>' +
                '<tbody class="smartflo-call-modal__history-body"></tbody>' +
              '</table>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div class="smartflo-call-modal__footer">' +
          '<button type="button" class="smartflo-call-modal__cancel font-medium inline-flex group items-center gap-1 relative rounded-default justify-center whitespace-nowrap cursor-pointer px-3 py-2 border border-base-200 bg-white shadow-xs text-important hover:bg-base-100/80 dark:border-base-700 dark:bg-transparent dark:hover:bg-base-800/80">Cancel</button>' +
          '<button type="button" class="smartflo-call-modal__save font-medium inline-flex group items-center gap-1 relative rounded-default justify-center whitespace-nowrap cursor-pointer px-3 py-2 border border-transparent bg-primary-600 text-white hover:bg-primary-600/80">Save</button>' +
        '</div>' +
      '</div>'
    );
    document.body.appendChild(overlay);

    modalState = {
      overlay: overlay,
      close: overlay.querySelector(".smartflo-call-modal__close"),
      cancel: overlay.querySelector(".smartflo-call-modal__cancel"),
      save: overlay.querySelector(".smartflo-call-modal__save"),
      status: overlay.querySelector(".smartflo-call-modal__status"),
      remarkWrap: overlay.querySelector(".smartflo-call-modal__remark-wrap"),
      remark: overlay.querySelector(".smartflo-call-modal__remark"),
      leadMeta: overlay.querySelector(".smartflo-call-modal__lead-meta"),
      error: overlay.querySelector(".smartflo-call-modal__error"),
      historyBody: overlay.querySelector(".smartflo-call-modal__history-body"),
      reminderSection: overlay.querySelector(".smartflo-call-modal__reminder-section"),
      reminderWhen: overlay.querySelector(".smartflo-call-modal__reminder-when"),
      reminderNote: overlay.querySelector(".smartflo-call-modal__reminder-note"),
      followupUrl: "",
      callId: null,
      leadId: null,
      toastManager: null,
      viewOnly: false,
      initialStatus: null
    };

    function closeModal() {
      modalState.overlay.classList.add("is-hidden");
      modalState.error.classList.add("is-hidden");
      modalState.error.textContent = "";
      modalState.followupUrl = "";
      modalState.callId = null;
      modalState.leadId = null;
      modalState.remark.value = "";
      modalState.reminderWhen.value = "";
      modalState.reminderNote.value = "";
      modalState.viewOnly = false;
      modalState.initialStatus = null;
      // Reset datetime-local constraints and re-enable all quick buttons
      var reminderWhen = modalState.reminderWhen;
      if (reminderWhen) {
        reminderWhen.removeAttribute("min");
        reminderWhen.removeAttribute("max");
      }
      var overlayEl = modalState.overlay;
      if (overlayEl) {
        overlayEl.querySelectorAll(".smartflo-call-modal__quick-btn").forEach(function (btn) {
          btn.disabled = false;
          btn.style.opacity = "";
          btn.style.cursor = "";
        });
      }
      // Restore reminder section visibility (may have been hidden when no window)
      if (modalState.reminderSection) {
        modalState.reminderSection.style.display = "";
      }
    }

    function setError(message) {
      if (!message) {
        modalState.error.classList.add("is-hidden");
        modalState.error.textContent = "";
        return;
      }
      modalState.error.textContent = message;
      modalState.error.classList.remove("is-hidden");
    }

    function setViewMode(isViewOnly) {
      modalState.viewOnly = !!isViewOnly;
      if (modalState.viewOnly) {
        modalState.remarkWrap.classList.add("is-hidden");
        modalState.save.classList.add("is-hidden");
        modalState.status.disabled = true;
        modalState.reminderSection.style.display = "none";
      } else {
        modalState.remarkWrap.classList.remove("is-hidden");
        modalState.save.classList.remove("is-hidden");
        modalState.status.disabled = false;
        modalState.reminderSection.style.display = "";
      }
    }

    function renderHistory(rows) {
      var html = "";
      (rows || []).forEach(function (row) {
        var recordingUrl = String(row.recording_url || "").trim();
        var recordingHtml = recordingUrl
          ? ('<details class="group">' +
             '<summary class="cursor-pointer text-primary-600 dark:text-primary-500 font-medium">Play</summary>' +
             '<audio class="mt-2 w-56" controls preload="none" src="' + '/api/audio-proxy/?url=' + recordingUrl + '"></audio>' +
             '</details>')
          : "-";
        html += (
          "<tr>" +
            "<td>" + escapeHtml(row.placed_at || "-") + "</td>" +
            "<td>" + escapeHtml(row.agent_name || "-") + "</td>" +
            "<td>" + escapeHtml(row.status || "-") + "</td>" +
            "<td>" + escapeHtml(row.outbound_sec || "-") + "</td>" +
            "<td>" + escapeHtml(row.call_remark || "-") + "</td>" +
            "<td>" + recordingHtml + "</td>" +
          "</tr>"
        );
      });
      if (!html) {
        html = '<tr><td colspan="6">No calls yet.</td></tr>';
      }
      modalState.historyBody.innerHTML = html;
    }

    function renderStatuses(options, selected) {
      var html = "";
      (options || []).forEach(function (item) {
        var value = String(item.value || "");
        var isSelected = value === String(selected || "");
        html += '<option value="' + escapeHtml(value) + '"' + (isSelected ? " selected" : "") + ">" + escapeHtml(item.label || value) + "</option>";
      });
      modalState.status.innerHTML = html;
    }

    function updateReminderRequired() {
      var requiredMarker = modalState.reminderSection.querySelector(".smartflo-call-modal__reminder-required");
      if (!requiredMarker) return;
      var selectedStatus = modalState.status ? modalState.status.value : modalState.initialStatus;
      var isFollowUp = selectedStatus === "Follow Up";
      requiredMarker.style.display = isFollowUp ? "" : "none";
    }

    function renderLeadMeta(meta) {
      var payload = meta || {};
      modalState.leadMeta.innerHTML = (
        '<div class="smartflo-call-modal__meta-grid">' +
          '<div><strong>ID</strong><span>' + escapeHtml(payload.id || "-") + "</span></div>" +
          '<div><strong>Name</strong><span>' + escapeHtml(payload.name || "-") + "</span></div>" +
          '<div><strong>Account ID</strong><span>' + escapeHtml(payload.account_id || "-") + "</span></div>" +
          '<div><strong>Source</strong><span>' + escapeHtml(payload.source || "-") + "</span></div>" +
          '<div><strong>Language</strong><span>' + escapeHtml(payload.language || "-") + "</span></div>" +
        "</div>"
      );
    }

    function openModal(payload, toastManager, isViewOnly) {
      modalState.toastManager = toastManager;
      modalState.followupUrl = payload.followup_url || "";
      modalState.callId = payload.call_id;
      modalState.leadId = payload.lead_id;
      modalState.remark.value = "";
      modalState.reminderWhen.value = "";
      modalState.reminderNote.value = "";
      setError("");
      setViewMode(isViewOnly || payload.view_only);
      renderLeadMeta(payload.lead_meta || {});
      renderStatuses(payload.status_options || [], payload.lead_status);
      modalState.initialStatus = payload.lead_status || null;
      updateReminderRequired();
      renderHistory(payload.call_history || []);

      // Apply reminder window cap if max_reminder_dt is provided
      var maxReminderDt = payload.max_reminder_dt;
      var reminderWhen = modalState.reminderWhen;
      var quickBtns = modalState.overlay.querySelectorAll(".smartflo-call-modal__quick-btn");
      if (maxReminderDt) {
        var maxDt = new Date(maxReminderDt);
        var minDt = new Date(Math.min(maxDt.getTime(), Date.now() + 60 * 60 * 1000));
        if (minDt >= maxDt) {
          // Window less than 1 hour — use maxDt as both min and max
          minDt = new Date(maxDt.getTime() - 60 * 1000);
        }
        if (reminderWhen) {
          reminderWhen.min = minDt.toISOString().slice(0, 16);
          reminderWhen.max = maxDt.toISOString().slice(0, 16);
        }
        var maxHours = (maxDt.getTime() - Date.now()) / (1000 * 60 * 60);
        if (maxHours <= 0) {
          // Window exhausted — disable all quick buttons, leave manual picker
          quickBtns.forEach(function (btn) {
            btn.disabled = true;
            btn.style.opacity = "0.4";
            btn.style.cursor = "not-allowed";
          });
        } else {
          quickBtns.forEach(function (btn) {
            var hours = parseInt(btn.getAttribute("data-hours") || "0", 10);
            if (hours > maxHours) {
              btn.disabled = true;
              btn.style.opacity = "0.4";
              btn.style.cursor = "not-allowed";
            } else {
              btn.disabled = false;
              btn.style.opacity = "";
              btn.style.cursor = "";
            }
          });
        }
      } else if (maxReminderDt === null) {
        // Explicit null from server means no reminder window available — hide section
        if (modalState.reminderSection) {
          modalState.reminderSection.style.display = "none";
        }
      }
      // maxReminderDt undefined means no max_reminder_dt key in payload (e.g. direct openFollowupModal call) — leave reminder section visible

      modalState.overlay.classList.remove("is-hidden");
      if (!modalState.viewOnly) {
        modalState.remark.focus();
      }
    }

    function setSavePending(isPending) {
      modalState.save.disabled = isPending;
      modalState.cancel.disabled = isPending;
      modalState.close.disabled = isPending;
      modalState.remark.disabled = isPending;
      modalState.status.disabled = isPending || modalState.viewOnly;
      modalState.save.textContent = isPending ? "Saving..." : "Save";
    }

    function refreshLeadListAfterFollowupSave() {
      window.setTimeout(function () {
        window.location.reload();
      }, 120);
    }

    function saveFollowup() {
      var remark = String(modalState.remark.value || "").trim();
      if (!remark) {
        setError("Call remark is required.");
        modalState.remark.focus();
        return;
      }
      var selectedStatus = modalState.status.value;
      var reminderWhen = String(modalState.reminderWhen.value || "").trim();
      var isFollowUp = selectedStatus === "Follow Up";
      var wasFollowUp = modalState.initialStatus === "Follow Up";
      var reminderRequired = isFollowUp;
      if (reminderRequired && !reminderWhen) {
        setError("Reminder date and time is required for Follow Up status.");
        modalState.reminderWhen.focus();
        return;
      }
      if (!modalState.followupUrl || !modalState.callId) {
        setError("Call follow-up is unavailable.");
        return;
      }

      setSavePending(true);
      var body = {
        call_id: modalState.callId,
        status: selectedStatus,
        remark: remark
      };
      if (reminderWhen) {
        body.reminder_at = reminderWhen;
        body.reminder_note = String(modalState.reminderNote.value || "").trim();
      }
      fetch(modalState.followupUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCookie("csrftoken") || "",
          "X-Requested-With": "XMLHttpRequest"
        },
        body: JSON.stringify(body)
      })
        .then(function (resp) {
          return resp.json().then(function (payload) {
            return { status: resp.status, payload: payload || {} };
          });
        })
        .then(function (result) {
          if (result.status >= 200 && result.status < 300 && result.payload.ok) {
            renderHistory(result.payload.call_history || []);
            showNotification(modalState.toastManager, {
              variant: "success",
              title: "Follow-up saved",
              message: "Lead status and call remark have been updated."
            });
            closeModal();
            refreshLeadListAfterFollowupSave();
            return;
          }
          setError(result.payload.error || "Unable to save call follow-up.");
        })
        .catch(function () {
          setError("Unable to save call follow-up.");
        })
        .finally(function () {
          setSavePending(false);
        });
    }

    modalState.close.addEventListener("click", closeModal);
    modalState.cancel.addEventListener("click", closeModal);
    modalState.save.addEventListener("click", saveFollowup);
    modalState.status.addEventListener("change", updateReminderRequired);
    modalState.overlay.addEventListener("click", function (event) {
      if (event.target === modalState.overlay) {
        closeModal();
      }
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !modalState.overlay.classList.contains("is-hidden")) {
        closeModal();
      }
    });

    // Quick time buttons for reminder
    overlay.querySelectorAll(".smartflo-call-modal__quick-btn").forEach(function (btn) {
      btn.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();
        var hours = parseInt(btn.getAttribute("data-hours") || "0", 10);
        if (!hours) return;
        var dt = new Date(Date.now() + hours * 60 * 60 * 1000);
        // Format: YYYY-MM-DDTHH:mm
        var y = dt.getFullYear();
        var m = String(dt.getMonth() + 1).padStart(2, "0");
        var d = String(dt.getDate()).padStart(2, "0");
        var h = String(dt.getHours()).padStart(2, "0");
        var min = String(dt.getMinutes()).padStart(2, "0");
        var formatted = y + "-" + m + "-" + d + "T" + h + ":" + min;
        modalState.reminderWhen.value = formatted;
      });
    });

    modalState.openModal = openModal;
    return modalState;
  }

  function setPendingState(button, isPending) {
    if (!button) {
      return;
    }
    if (isPending) {
      if (!button.dataset.originalHtml) {
        button.dataset.originalHtml = button.innerHTML;
      }
      button.disabled = true;
      button.classList.add("is-pending");
      button.setAttribute("aria-busy", "true");
      button.setAttribute("aria-pressed", "true");
      button.innerHTML = (
        '<span class="smartflo-call__spinner" aria-hidden="true"></span>' +
        '<span class="smartflo-call__label">Calling...</span>'
      );
      return;
    }

    button.classList.remove("is-pending");
    button.removeAttribute("aria-busy");
    button.setAttribute("aria-pressed", "false");
    button.disabled = false;
    if (button.dataset.originalHtml) {
      button.innerHTML = button.dataset.originalHtml;
    }
  }

  function placeCallByUrl(url, toastManager) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "X-CSRFToken": getCookie("csrftoken") || "",
        "X-Requested-With": "XMLHttpRequest"
      }
    })
      .then(function (resp) {
        return resp.json().then(function (payload) {
          return { status: resp.status, payload: payload || {} };
        });
      })
      .then(function (result) {
        if (result.status >= 200 && result.status < 300 && result.payload.ok) {
          ensureModal().openModal(result.payload, toastManager, false);
          return result.payload;
        }
        if (result.payload.blocked && result.payload.followup_url) {
          var message = result.payload.error || "Please complete previous call remark";
          showNotification(toastManager, {
            variant: "warning",
            title: "Call Blocked",
            message: message
          });
          return fetch(result.payload.followup_url, {
            method: "GET",
            credentials: "same-origin",
            headers: {
              "X-Requested-With": "XMLHttpRequest"
            }
          })
            .then(function (resp) {
              return resp.json().then(function (data) {
                return { status: resp.status, payload: data };
              });
            })
            .then(function (followupResult) {
              if (followupResult.status >= 200 && followupResult.status < 300 && followupResult.payload.ok) {
                var modalPayload = followupResult.payload;
                // Keep submit endpoint from modal payload (`call-followup`), do not
                // overwrite it with the modal fetch endpoint (`call-followup-modal`).
                modalPayload.followup_url = followupResult.payload.followup_url || modalPayload.followup_url;
                modalPayload.call_id = followupResult.payload.call_id;
                ensureModal().openModal(modalPayload, toastManager, false);
              }
              return followupResult.payload;
            });
        }
        var message = result.payload.error || "Unable to place call";
        showNotification(toastManager, {
          variant: "danger",
          title: "Unable to place call",
          message: message
        });
        throw new Error(message);
      })
      .catch(function (err) {
        if (err && err.message && err.message !== "Unable to place call") {
          throw err;
        }
        showNotification(toastManager, {
          variant: "danger",
          title: "Unable to place call",
          message: "Unable to place call"
        });
        throw err || new Error("Unable to place call");
      });
  }

  function buildLeadPlaceCallUrl(leadId) {
    return "/admin/leads/lead/" + encodeURIComponent(String(leadId)) + "/place-call/";
  }

  function placeCallForLead(leadId, options) {
    var opts = options || {};
    var url = opts.url || buildLeadPlaceCallUrl(leadId);
    var toastManager = opts.toastManager || getToastManager(null);
    return placeCallByUrl(url, toastManager);
  }

  function handleCallClick(button) {
    if (button.disabled) {
      return;
    }
    var url = button.getAttribute("data-url");
    if (!url) {
      return;
    }

    var toastManager = getToastManager(button);
    setPendingState(button, true);
    placeCallByUrl(url, toastManager)
      .finally(function () {
        setPendingState(button, false);
      });
  }

  function handleHistoryClick(button) {
    if (button.disabled) {
      return;
    }
    var url = button.getAttribute("data-history-url");
    if (!url) {
      return;
    }
    var toastManager = getToastManager(null);
    fetch(url, {
      method: "GET",
      credentials: "same-origin",
      headers: {
        "X-Requested-With": "XMLHttpRequest"
      }
    })
      .then(function (resp) {
        return resp.json().then(function (payload) {
          return { status: resp.status, payload: payload || {} };
        });
      })
      .then(function (result) {
        if (result.status >= 200 && result.status < 300 && result.payload.ok) {
          ensureModal().openModal(result.payload, toastManager, true);
          return;
        }
        showNotification(toastManager, {
          variant: "danger",
          title: "Unable to load call history",
          message: result.payload.error || "Unable to load call history"
        });
      })
      .catch(function () {
        showNotification(toastManager, {
          variant: "danger",
          title: "Unable to load call history",
          message: "Unable to load call history"
        });
      });
  }

  function bindDomActions() {
    var callButtons = document.querySelectorAll(".js-smartflo-call-btn");
    callButtons.forEach(function (button) {
      if (button.dataset.ktcrmCallBound === "1") {
        return;
      }
      button.dataset.ktcrmCallBound = "1";
      button.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();
        handleCallClick(button);
      });
    });

    var historyButtons = document.querySelectorAll(".js-smartflo-call-history-btn");
    historyButtons.forEach(function (button) {
      if (button.dataset.ktcrmHistoryBound === "1") {
        return;
      }
      button.dataset.ktcrmHistoryBound = "1";
      button.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();
        handleHistoryClick(button);
      });
    });

    var rows = document.querySelectorAll("#result_list tbody tr");
    rows.forEach(function (row) {
      if (row.dataset.ktcrmRowNavBound === "1") {
        return;
      }
      var leadLink = row.querySelector("th a[href], td.field-lead_id_display a[href], td.field-name a[href]");
      if (!leadLink) {
        return;
      }
      row.dataset.ktcrmRowNavBound = "1";
      row.classList.add("js-ktcrm-row-nav");
      row.addEventListener("click", function (event) {
        var interactive = event.target.closest(
          "a,button,input,select,textarea,label,summary,details,[role='button'],.js-smartflo-call-btn,.js-smartflo-call-history-btn"
        );
        if (interactive) {
          return;
        }
        window.location.href = leadLink.getAttribute("href");
      });
    });
  }

  window.KTCrmLeadCallAction = {
    version: "1.0.0",
    bindDomActions: bindDomActions,
    placeCallForLead: placeCallForLead,
    openFollowupModal: function (payload, options) {
      var opts = options || {};
      var toastManager = opts.toastManager || getToastManager(null);
      ensureModal().openModal(payload || {}, toastManager, !!opts.viewOnly);
    }
  };

  document.addEventListener("DOMContentLoaded", function () {
    bindDomActions();
  });
})();
