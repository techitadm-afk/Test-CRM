(function () {
  var bell = null;
  var panel = null;
  var listEl = null;
  var countEl = null;
  var listUrl = "";
  var wsPath = "/ws/agent/";
  var ws = null;
  var reconnectDelay = 1000;
  var reconnectTimer = null;
  var heartbeatTimer = null;
  var promptWrap = null;
  var loadedAssets = {};
  var shownLeadIds = {};
  var pendingPromptsShown = false;
  var isLeadListPage = false;
  var callScriptUrl = "";
  var callStyleUrl = "";
  var toastScriptUrl = "";
  var toastStyleUrl = "";
  var heartbeatMs = 15000;
  var ftdAudioCtx = null;

  function escapeHtml(value) {
    return String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function ensurePromptWrap() {
    if (promptWrap) {
      return promptWrap;
    }
    promptWrap = document.createElement("div");
    promptWrap.className = "ktcrm-call-prompt-wrap";
    document.body.appendChild(promptWrap);
    return promptWrap;
  }

  function ensureStyle(url) {
    if (!url || loadedAssets[url]) {
      return;
    }
    loadedAssets[url] = true;
    var link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = url;
    document.head.appendChild(link);
  }

  function ensureScript(url, globalKey) {
    if (!url) {
      return Promise.resolve();
    }
    if (globalKey && window[globalKey]) {
      return Promise.resolve();
    }
    if (loadedAssets[url]) {
      return loadedAssets[url];
    }
    loadedAssets[url] = new Promise(function (resolve, reject) {
      var script = document.createElement("script");
      script.src = url;
      script.async = true;
      script.onload = function () {
        resolve();
      };
      script.onerror = function () {
        reject(new Error("Unable to load " + url));
      };
      document.body.appendChild(script);
    });
    return loadedAssets[url];
  }

  function ensureCallActionReady() {
    ensureStyle(callStyleUrl);
    ensureStyle(toastStyleUrl);
    return ensureScript(toastScriptUrl, "KTCrmAdminToast")
      .then(function () {
        return ensureScript(callScriptUrl, "KTCrmLeadCallAction");
      });
  }

  function callLeadAction(leadId) {
    var id = parseInt(leadId, 10);
    if (Number.isNaN(id) || id <= 0) {
      return;
    }
    ensureCallActionReady()
      .then(function () {
        if (!window.KTCrmLeadCallAction || typeof window.KTCrmLeadCallAction.placeCallForLead !== "function") {
          throw new Error("Lead call action script is unavailable");
        }
        return window.KTCrmLeadCallAction.placeCallForLead(id);
      })
      .then(function () {
        refreshNotifications();
      })
      .catch(function () {});
  }

  function showCallPrompt(payload) {
    var leadId = parseInt(payload && payload.lead_id, 10);
    if (Number.isNaN(leadId) || leadId <= 0) {
      return;
    }

    var wrap = ensurePromptWrap();
    var context = (payload && payload.lead_context) || {};
    var hasContext = !!(context && context.lead_id);
    var reminderNote = String((payload && payload.note) || "").trim();
    if (!reminderNote && payload && payload.message) {
      var marker = "Note:";
      var noteIndex = String(payload.message).indexOf(marker);
      if (noteIndex >= 0) {
        reminderNote = String(payload.message).substring(noteIndex + marker.length).trim();
      }
    }
    var promptMessage = hasContext ? "Call this lead" : (payload.message || "Call this lead");
    var detailHtml = (
      '<div class="ktcrm-call-prompt__meta">' +
        '<div><strong>Name:</strong> ' + escapeHtml(context.name || "-") + "</div>" +
        '<div><strong>Source:</strong> ' + escapeHtml(context.source || "-") + "</div>" +
        '<div><strong>Language:</strong> ' + escapeHtml(context.language || "-") + "</div>" +
        '<div><strong>Lead ID:</strong> ' + escapeHtml(context.lead_id || ("LEAD-" + String(leadId))) + "</div>" +
        (reminderNote ? ('<div><strong>Note:</strong> ' + escapeHtml(reminderNote) + "</div>") : "") +
      "</div>"
    );
    var card = document.createElement("div");
    card.className = "ktcrm-call-prompt";
    card.innerHTML = (
      '<div class="ktcrm-call-prompt__head">' +
        '<div class="ktcrm-call-prompt__title">' + escapeHtml(payload.title || "New Lead Assigned") + '</div>' +
        '<button type="button" class="ktcrm-call-prompt__close" aria-label="Close">×</button>' +
      "</div>" +
      '<div class="ktcrm-call-prompt__body">' +
        '<div class="ktcrm-call-prompt__message">' + escapeHtml(promptMessage) + "</div>" +
        detailHtml +
        '<div class="ktcrm-call-prompt__actions">' +
          '<button type="button" class="ktcrm-call-prompt__btn font-medium inline-flex group items-center gap-1 relative rounded-default justify-center whitespace-nowrap cursor-pointer px-3 py-2 border border-transparent bg-primary-600 text-white hover:bg-primary-600/80">Call</button>' +
        "</div>" +
      "</div>"
    );

    function removePrompt() {
      if (card && card.parentNode) {
        card.parentNode.removeChild(card);
      }
    }

    function proceedToCall() {
      removePrompt();
      callLeadAction(leadId);
    }

    card.querySelector(".ktcrm-call-prompt__close").addEventListener("click", removePrompt);
    card.querySelector(".ktcrm-call-prompt__btn").addEventListener("click", proceedToCall);

    wrap.appendChild(card);
    var cards = wrap.querySelectorAll(".ktcrm-call-prompt");
    while (cards.length > 3) {
      cards[0].remove();
      cards = wrap.querySelectorAll(".ktcrm-call-prompt");
    }
  }

  function showPendingCallPrompts(results) {
    if (!isLeadListPage || pendingPromptsShown) {
      return;
    }
    pendingPromptsShown = true;
    var rows = results || [];
    if (!rows.length) {
      return;
    }
    rows.forEach(function (item) {
      var isCallAction = !!item.reference_id && (
        item.action === "call" ||
        (item.type === "reminder" && item.action === "due")
      );
      var isRemarkAction = !!item.reference_id && item.type === "lead" && item.action === "remark_pending";
      if (!isCallAction) {
        return;
      }
      var leadId = parseInt(item.reference_id, 10);
      if (Number.isNaN(leadId) || leadId <= 0) {
        return;
      }
      if (shownLeadIds[leadId]) {
        return;
      }
      shownLeadIds[leadId] = true;
      var payload = {
        lead_id: leadId,
        title: item.title || "Pending Action",
        message: item.message || "Call this lead",
        note: item.note || "",
        lead_context: item.lead_context || {}
      };
      showCallPrompt(payload);
    });
  }

  function hasRichLeadContext(context) {
    if (!context || !context.lead_id) {
      return false;
    }
    return (
      String(context.name || "").trim() !== "-" ||
      String(context.source || "").trim() !== "-" ||
      String(context.language || "").trim() !== "-"
    );
  }

  function hydratePromptPayload(payload) {
    if (!payload || !payload.lead_id || !listUrl) {
      return Promise.resolve(payload || {});
    }
    if (hasRichLeadContext(payload.lead_context)) {
      return Promise.resolve(payload);
    }
    var leadId = parseInt(payload.lead_id, 10);
    if (Number.isNaN(leadId) || leadId <= 0) {
      return Promise.resolve(payload);
    }
    return fetch(listUrl, {
      method: "GET",
      credentials: "same-origin",
      headers: {
        "X-Requested-With": "XMLHttpRequest"
      }
    })
      .then(function (resp) {
        return resp.json().then(function (body) {
          return { status: resp.status, payload: body || {} };
        });
      })
      .then(function (result) {
        if (!(result.status >= 200 && result.status < 300 && result.payload && result.payload.ok)) {
          return payload;
        }
        var rows = result.payload.results || [];
        var matched = null;
        for (var i = 0; i < rows.length; i += 1) {
          var item = rows[i] || {};
          if (parseInt(item.reference_id, 10) === leadId) {
            matched = item;
            break;
          }
        }
        if (!matched) {
          return payload;
        }
        var next = Object.assign({}, payload);
        if (!hasRichLeadContext(next.lead_context) && matched.lead_context) {
          next.lead_context = matched.lead_context;
        }
        if (!String(next.note || "").trim() && String(matched.note || "").trim()) {
          next.note = matched.note;
        }
        if (!String(next.title || "").trim() && String(matched.title || "").trim()) {
          next.title = matched.title;
        }
        if (!String(next.message || "").trim() && String(matched.message || "").trim()) {
          next.message = matched.message;
        }
        return next;
      })
      .catch(function () {
        return payload;
      });
  }

  function renderNotifications(results) {
    var rows = results || [];
    if (!rows.length) {
      listEl.innerHTML = '<div class="ktcrm-notification-panel__empty">No pending actions.</div>';
      countEl.textContent = "0";
      countEl.classList.add("is-hidden");
      return;
    }

    countEl.textContent = String(rows.length);
    countEl.classList.remove("is-hidden");

    var html = "";
    rows.forEach(function (item) {
      var isCallAction = !!item.reference_id && (
        item.action === "call" ||
        (item.type === "reminder" && item.action === "due")
      );
      var isRemarkAction = !!item.reference_id && item.type === "lead" && item.action === "remark_pending";
      var context = item.lead_context || {};
      var hasContext = !!(context && context.lead_id);
      var messageText = (isCallAction && hasContext) ? "Call this lead" : (item.message || "");
      var noteText = String(item.note || "").trim();
      if (!noteText && isCallAction && item.type === "reminder") {
        var messageValue = String(item.message || "");
        var marker = "Note:";
        var noteIndex = messageValue.indexOf(marker);
        if (noteIndex >= 0) {
          noteText = messageValue.substring(noteIndex + marker.length).trim();
        }
      }
      var metaText = context && context.lead_id
        ? ("Name: " + (context.name || "-") + " | Source: " + (context.source || "-") + " | Language: " + (context.language || "-") + " | Lead ID: " + (context.lead_id || "-"))
        : ("Lead #" + item.reference_id + " - Action: " + item.action);
      
      var isInfoAction = item.action === "info";
      var dismissBtnHtml = "";
      if ((isRemarkAction && item.is_incoming) || isInfoAction) {
        dismissBtnHtml = '<button type="button" class="ktcrm-notification-panel__dismiss-btn" data-notification-id="' + escapeHtml(item.id) + '" aria-label="Dismiss notification" title="Dismiss notification">' +
          '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z"/></svg>' +
          '</button>';
      }

      var actionButtonsHtml = "";
      if (isCallAction || isRemarkAction) {
        actionButtonsHtml = '<div class="ktcrm-notification-panel__action-container">' +
          '<button type="button" class="ktcrm-notification-panel__call-btn" data-lead-id="' + escapeHtml(item.reference_id) + '" data-action="' + escapeHtml(item.action || "") + '" data-followup-url="' + escapeHtml(item.followup_url || "") + '" data-call-id="' + escapeHtml(item.call_id || "") + '" aria-label="' + (isRemarkAction ? "Add call remark" : "Call lead") + '" title="' + (isRemarkAction ? "Add call remark" : "Call lead") + '">' + (isRemarkAction ? '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M4 4h16v12H7l-3 3V4zm3 3v2h10V7H7zm0 4v2h7v-2H7z"/></svg>' : '<svg viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M3.654 1.328a.678.678 0 0 1 .737-.168l2.522 1.01a.678.678 0 0 1 .39.49l.43 2.39a.678.678 0 0 1-.188.605L6.39 6.81a11.725 11.725 0 0 0 2.8 2.8l1.154-1.154a.678.678 0 0 1 .605-.188l2.39.43a.678.678 0 0 1 .49.39l1.01 2.522a.678.678 0 0 1-.168.737l-1.08 1.08c-.685.685-1.726.94-2.667.64-2.386-.764-4.655-2.56-6.548-4.452C2.484 7.722.688 5.453-.076 3.067c-.3-.94-.045-1.982.64-2.667z"/></svg>') + '</button>' +
          dismissBtnHtml +
        '</div>';
      } else if (dismissBtnHtml) {
        actionButtonsHtml = '<div class="ktcrm-notification-panel__action-container">' +
          dismissBtnHtml +
        '</div>';
      }

      html += (
        '<div class="ktcrm-notification-panel__item">' +
          '<div class="ktcrm-notification-panel__title-row">' +
            '<div class="ktcrm-notification-panel__title">' + escapeHtml(item.title || "Pending action") + "</div>" +
            actionButtonsHtml +
          "</div>" +
          '<div class="ktcrm-notification-panel__message">' + escapeHtml(messageText) + "</div>" +
          (noteText ? ('<div class="ktcrm-notification-panel__message"><strong>Note:</strong> ' + escapeHtml(noteText) + "</div>") : "") +
          '<div class="ktcrm-notification-panel__meta">' + escapeHtml(metaText) + "</div>" +
        "</div>"
      );
    });
    listEl.innerHTML = html;
  }

  function refreshNotifications() {
    if (!listUrl) {
      return;
    }
    fetch(listUrl, {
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
          var rows = result.payload.results || [];
          renderNotifications(rows);
          if (isLeadListPage) {
            showPendingCallPrompts(rows);
          }
        }
      })
      .catch(function () {});
  }

  function clearHeartbeat() {
    if (heartbeatTimer) {
      window.clearInterval(heartbeatTimer);
      heartbeatTimer = null;
    }
  }

  function startHeartbeat() {
    clearHeartbeat();
    heartbeatTimer = window.setInterval(function () {
      if (ws && ws.readyState === window.WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "ping" }));
      }
    }, heartbeatMs);
  }

  function scheduleReconnect() {
    if (reconnectTimer) {
      return;
    }
    reconnectTimer = window.setTimeout(function () {
      reconnectTimer = null;
      connectSocket();
    }, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 2, 30000);
  }

  function playFtdChime() {
    try {
      var AudioContext = window.AudioContext || window.webkitAudioContext;
      if (!AudioContext) return;
      if (!ftdAudioCtx) {
        ftdAudioCtx = new AudioContext();
      }
      if (ftdAudioCtx.state === "suspended") {
        ftdAudioCtx.resume();
      }
      var now = ftdAudioCtx.currentTime;

      // Metallic chime 1 (B5, 987.77Hz)
      var osc1 = ftdAudioCtx.createOscillator();
      var gain1 = ftdAudioCtx.createGain();
      osc1.type = "sine";
      osc1.frequency.setValueAtTime(987.77, now);
      gain1.gain.setValueAtTime(0.08, now);
      gain1.gain.exponentialRampToValueAtTime(0.001, now + 0.12);
      osc1.connect(gain1);
      gain1.connect(ftdAudioCtx.destination);
      osc1.start(now);
      osc1.stop(now + 0.12);

      // Sparkling chime 2 (E6, 1318.51Hz) starting slightly later
      var osc2 = ftdAudioCtx.createOscillator();
      var gain2 = ftdAudioCtx.createGain();
      osc2.type = "sine";
      osc2.frequency.setValueAtTime(1318.51, now + 0.08);
      gain2.gain.setValueAtTime(0.1, now + 0.08);
      gain2.gain.exponentialRampToValueAtTime(0.001, now + 0.5);
      osc2.connect(gain2);
      gain2.connect(ftdAudioCtx.destination);
      osc2.start(now + 0.08);
      osc2.stop(now + 0.5);
    } catch (err) {
      console.warn("Failed to play FTD chime sound:", err);
    }
  }

  function showFtdToast(payload) {
    playFtdChime();
    if (!bell) {
      bell = document.getElementById("ktcrm-notification-bell");
    }
    if (bell && (!toastScriptUrl || !toastStyleUrl)) {
      toastScriptUrl = bell.getAttribute("data-toast-script-url") || "";
      toastStyleUrl = bell.getAttribute("data-toast-style-url") || "";
    }
    if (!toastScriptUrl || !toastStyleUrl) {
      return;
    }
    ensureStyle(toastStyleUrl);
    ensureScript(toastScriptUrl, "KTCrmAdminToast")
      .then(function () {
        if (!window.KTCrmAdminToast || typeof window.KTCrmAdminToast.createManager !== "function") {
          return;
        }
        var manager = window.KTCrmAdminToast.createManager({
          position: "bottom-right",
          delayMs: 10000,
          maxStack: 5
        });
        if (manager) {
          var leadCode = payload.lead_code || "";
          var agentName = payload.agent_name || "";
          var ftdAmount = payload.ftd_amount || "0";
          var seq = payload.sequence_no || "0";

          manager.show({
            variant: "success",
            title: "FTD Completed (#" + seq + ")",
            message: "Agent: " + agentName + " | Lead: " + leadCode + " | Amount: " + ftdAmount
          });
        }
      })
      .catch(function (err) {
        console.error("Failed to show FTD toast:", err);
      });
  }

  function connectSocket() {
    if (!window.WebSocket) {
      return;
    }
    var protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    var url = protocol + "//" + window.location.host + wsPath;
    ws = new window.WebSocket(url);

    ws.onopen = function () {
      reconnectDelay = 1000;
      startHeartbeat();
      refreshNotifications();
    };

    ws.onmessage = function (event) {
      var payload = {};
      try {
        payload = JSON.parse(event.data || "{}");
      } catch (err) {
        return;
      }

      if (payload.event === "lead_call_required" || payload.event === "lead_reminder_due") {
        hydratePromptPayload(payload).then(function (hydratedPayload) {
          if (isLeadListPage) {
            showCallPrompt(hydratedPayload || payload);
          }
        });
      }
      // Primary notification handling
      if (payload.type === "notify") {
        // General refresh for notifications list
        refreshNotifications();
        // Check if nested payload contains an FTD toast
        if (payload.payload && payload.payload.type === "ftd_completed_toast") {
          showFtdToast(payload.payload);
        }
      }
      // Backward compatibility for direct ft d toast messages (unlikely but kept)
      if (payload.type === "ftd_completed_toast") {
        showFtdToast(payload);
      }
      if (payload.type === "remark_pending") {
        refreshNotifications();
      }
      if (payload.type === "remark_cleared") {
        refreshNotifications();
      }
    };

    ws.onclose = function () {
      clearHeartbeat();
      scheduleReconnect();
    };

    ws.onerror = function () {
      if (ws) {
        ws.close();
      }
    };
  }

  function getCsrfToken() {
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? match[1] : "";
  }

  function bindPanelToggle() {
    bell.addEventListener("click", function (event) {
      event.preventDefault();
      event.stopPropagation();
      var isHidden = panel.classList.contains("is-hidden");
      if (isHidden) {
        panel.classList.remove("is-hidden");
        bell.setAttribute("aria-expanded", "true");
      } else {
        panel.classList.add("is-hidden");
        bell.setAttribute("aria-expanded", "false");
      }
    });

    listEl.addEventListener("click", function (event) {
      var dismissTarget = event.target.closest(".ktcrm-notification-panel__dismiss-btn");
      if (dismissTarget) {
        event.preventDefault();
        var notificationId = dismissTarget.getAttribute("data-notification-id");
        if (!notificationId) {
          return;
        }
        dismissTarget.disabled = true;
        dismissTarget.style.opacity = "0.5";
        var dismissUrl = "/notifications/clear/" + notificationId + "/";
        fetch(dismissUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "X-CSRFToken": getCsrfToken(),
            "X-Requested-With": "XMLHttpRequest"
          }
        })
          .then(function (resp) {
            return resp.json();
          })
          .then(function (result) {
            if (result.ok) {
              refreshNotifications();
            } else {
              dismissTarget.disabled = false;
              dismissTarget.style.opacity = "";
            }
          })
          .catch(function () {
            dismissTarget.disabled = false;
            dismissTarget.style.opacity = "";
          });
        return;
      }

      var target = event.target.closest(".ktcrm-notification-panel__call-btn");
      if (!target) {
        return;
      }
      event.preventDefault();
      var leadId = target.getAttribute("data-lead-id");
      panel.classList.add("is-hidden");
      bell.setAttribute("aria-expanded", "false");
      var action = target.getAttribute("data-action") || "call";
      if (action === "remark_pending") {
        var followupUrl = target.getAttribute("data-followup-url");
        if (!followupUrl) {
          return;
        }
        fetch(followupUrl, {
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
          .then(function (result) {
            if (result.status >= 200 && result.status < 300 && result.payload.ok) {
              var payload = result.payload;
              // Keep submit endpoint from payload (`call-followup`) and only
              // fallback if backend did not provide it.
              payload.followup_url = payload.followup_url || followupUrl;
              if (!payload.call_id) {
                payload.call_id = target.getAttribute("data-call-id");
              }
              ensureCallActionReady().then(function () {
                if (window.KTCrmLeadCallAction && typeof window.KTCrmLeadCallAction.openFollowupModal === "function") {
                  window.KTCrmLeadCallAction.openFollowupModal(payload, { viewOnly: false });
                }
              });
            }
          })
          .catch(function () {});
        return;
      }
      callLeadAction(leadId);
    });

    document.addEventListener("click", function (event) {
      if (!panel || panel.classList.contains("is-hidden")) {
        return;
      }
      if (panel.contains(event.target) || bell.contains(event.target)) {
        return;
      }
      panel.classList.add("is-hidden");
      bell.setAttribute("aria-expanded", "false");
    });

  }

  document.addEventListener("DOMContentLoaded", function () {
    bell = document.getElementById("ktcrm-notification-bell");
    panel = document.getElementById("ktcrm-notification-panel");
    listEl = document.getElementById("ktcrm-notification-list");
    countEl = document.getElementById("ktcrm-notification-count");
    if (!bell || !panel || !listEl || !countEl) {
      return;
    }

    listUrl = bell.getAttribute("data-list-url") || "";
    wsPath = bell.getAttribute("data-websocket-path") || "/ws/agent/";
    callScriptUrl = bell.getAttribute("data-call-script-url") || "";
    callStyleUrl = bell.getAttribute("data-call-style-url") || "";
    toastScriptUrl = bell.getAttribute("data-toast-script-url") || "";
    toastStyleUrl = bell.getAttribute("data-toast-style-url") || "";
    var heartbeatAttr = parseInt(bell.getAttribute("data-heartbeat-ms") || "", 10);
    if (!Number.isNaN(heartbeatAttr) && heartbeatAttr >= 5000) {
      heartbeatMs = heartbeatAttr;
    }

    isLeadListPage = /^\/admin\/leads\/(lead|failedftdlead|customerloginlead)\/?$/.test(window.location.pathname);

    bindPanelToggle();
    refreshNotifications();
    connectSocket();


    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState !== "visible") {
        return;
      }
      if (ws && ws.readyState === window.WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "ping" }));
        return;
      }
      connectSocket();
    });

    window.addEventListener("online", function () {
      if (!ws || ws.readyState === window.WebSocket.CLOSED) {
        connectSocket();
      }
    });

    document.addEventListener("click", function () {
      if (ftdAudioCtx && ftdAudioCtx.state === "suspended") {
        ftdAudioCtx.resume();
      }
    }, { once: true });
  });
})();
