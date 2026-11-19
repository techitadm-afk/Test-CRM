(function () {
  function getCookie(name) {
    var value = null;
    if (!document.cookie) {
      return value;
    }
    var cookies = document.cookie.split(";");
    for (var i = 0; i < cookies.length; i += 1) {
      var cookie = cookies[i].trim();
      if (cookie.substring(0, name.length + 1) === name + "=") {
        value = decodeURIComponent(cookie.substring(name.length + 1));
        break;
      }
    }
    return value;
  }

  function escapeHtml(value) {
    return String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function ensureModal() {
    var existing = document.getElementById("lead-reminder-modal-overlay");
    if (existing) {
      return existing;
    }
    var overlay = document.createElement("div");
    overlay.id = "lead-reminder-modal-overlay";
    overlay.className = "lead-reminder-modal__overlay is-hidden";
    overlay.innerHTML = (
      '<div class="lead-reminder-modal" role="dialog" aria-modal="true" aria-label="Lead reminders">' +
        '<div class="lead-reminder-modal__head">' +
          '<h3 class="lead-reminder-modal__title">Lead Reminders</h3>' +
          '<button type="button" class="lead-reminder-modal__close" aria-label="Close">×</button>' +
        "</div>" +
        '<div class="lead-reminder-modal__body">' +
          '<div class="lead-reminder-modal__add">' +
            '<div class="lead-reminder-modal__add-row">' +
              '<label><span>Remind At</span><input type="datetime-local" class="lead-reminder-modal__when"></label>' +
              '<div class="lead-reminder-modal__quick-times">' +
                '<span class="lead-reminder-modal__quick-label">Quick set:</span>' +
                '<button type="button" class="lead-reminder-modal__quick-btn" data-hours="1">1h</button>' +
                '<button type="button" class="lead-reminder-modal__quick-btn" data-hours="2">2h</button>' +
                '<button type="button" class="lead-reminder-modal__quick-btn" data-hours="3">3h</button>' +
                '<button type="button" class="lead-reminder-modal__quick-btn" data-hours="4">4h</button>' +
                '<button type="button" class="lead-reminder-modal__quick-btn" data-hours="5">5h</button>' +
                '<button type="button" class="lead-reminder-modal__quick-btn" data-hours="6">6h</button>' +
                '<button type="button" class="lead-reminder-modal__quick-btn" data-hours="24">24h</button>' +
                '<button type="button" class="lead-reminder-modal__quick-btn" data-hours="48">48h</button>' +
              '</div>' +
            '</div>' +
            '<label><span>Note</span><textarea class="lead-reminder-modal__note" rows="2" placeholder="Optional note"></textarea></label>' +
            '<button type="button" class="lead-reminder-modal__save">Add Reminder</button>' +
          "</div>" +
          '<div class="lead-reminder-modal__error is-hidden"></div>' +
          '<div class="lead-reminder-modal__section"><h4>Upcoming</h4><div class="lead-reminder-modal__upcoming"></div></div>' +
          '<div class="lead-reminder-modal__section"><h4>History</h4><div class="lead-reminder-modal__history"></div></div>' +
        "</div>" +
      "</div>"
    );
    document.body.appendChild(overlay);
    return overlay;
  }

  function setError(overlay, message) {
    var box = overlay.querySelector(".lead-reminder-modal__error");
    if (!box) {
      return;
    }
    if (!message) {
      box.textContent = "";
      box.classList.add("is-hidden");
      return;
    }
    box.textContent = message;
    box.classList.remove("is-hidden");
  }

  function renderRows(container, rows, deleteTemplate, onDelete) {
    if (!rows || !rows.length) {
      container.innerHTML = '<div class="lead-reminder-modal__empty">No entries.</div>';
      return;
    }
    var html = "";
    rows.forEach(function (row) {
      var actions = "";
      if (row.can_delete && deleteTemplate) {
        actions = (
          '<button type="button" class="lead-reminder-modal__delete" data-delete-url="' +
          escapeHtml(deleteTemplate.replace("__id__", String(row.id))) +
          '">Delete</button>'
        );
      }
      html += (
        '<div class="lead-reminder-modal__row">' +
          '<div class="lead-reminder-modal__row-main">' +
            '<div><strong>' + escapeHtml(row.remind_at || "-") + "</strong></div>" +
            '<div>' + escapeHtml(row.note || "-") + "</div>" +
            '<div class="lead-reminder-modal__meta">Triggered: ' + escapeHtml(row.triggered_at || "-") + " | Completed: " + escapeHtml(row.completed_at || "-") + "</div>" +
          "</div>" +
          '<div class="lead-reminder-modal__row-actions">' + actions + "</div>" +
        "</div>"
      );
    });
    container.innerHTML = html;
    container.querySelectorAll(".lead-reminder-modal__delete").forEach(function (btn) {
      btn.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();
        onDelete(btn.getAttribute("data-delete-url") || "");
      });
    });
  }

  function bindButtons() {
    document.querySelectorAll(".js-lead-reminder-btn").forEach(function (button) {
      if (button.dataset.reminderBound === "1") {
        return;
      }
      button.dataset.reminderBound = "1";
      button.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();

        var listUrl = button.getAttribute("data-reminder-list-url");
        var deleteTemplate = button.getAttribute("data-reminder-delete-template") || "";
        if (!listUrl) {
          return;
        }

        var overlay = ensureModal();
        var closeBtn = overlay.querySelector(".lead-reminder-modal__close");
        var saveBtn = overlay.querySelector(".lead-reminder-modal__save");
        var whenInput = overlay.querySelector(".lead-reminder-modal__when");
        var noteInput = overlay.querySelector(".lead-reminder-modal__note");
        var upcomingWrap = overlay.querySelector(".lead-reminder-modal__upcoming");
        var historyWrap = overlay.querySelector(".lead-reminder-modal__history");

        function close() {
          overlay.classList.add("is-hidden");
          setError(overlay, "");
        }

        function refresh() {
          fetch(listUrl, {
            method: "GET",
            credentials: "same-origin",
            headers: { "X-Requested-With": "XMLHttpRequest" }
          })
            .then(function (resp) {
              return resp.json().then(function (payload) {
                return { status: resp.status, payload: payload || {} };
              });
            })
            .then(function (result) {
              if (!(result.status >= 200 && result.status < 300 && result.payload.ok)) {
                setError(overlay, (result.payload && result.payload.error) || "Unable to load reminders.");
                return;
              }
              setError(overlay, "");
              renderRows(upcomingWrap, result.payload.upcoming || [], deleteTemplate, removeReminder);
              renderRows(historyWrap, result.payload.history || [], "", removeReminder);
              // Apply reminder window cap
              var maxReminderDt = result.payload.max_reminder_dt;
              if (maxReminderDt) {
                var maxDt = new Date(maxReminderDt);
                var minDt = new Date(Math.min(maxDt.getTime(), Date.now() + 60 * 60 * 1000));
                if (minDt >= maxDt) {
                  // Window less than 1 hour — use maxDt as both min and max
                  minDt = new Date(maxDt.getTime() - 60 * 1000);
                }
                whenInput.min = minDt.toISOString().slice(0, 16);
                whenInput.max = maxDt.toISOString().slice(0, 16);
                var maxHours = (maxDt.getTime() - Date.now()) / (1000 * 60 * 60);
                if (maxHours <= 0) {
                  overlay.querySelectorAll(".lead-reminder-modal__quick-btn").forEach(function (btn) {
                    btn.disabled = true;
                    btn.style.opacity = "0.4";
                    btn.style.cursor = "not-allowed";
                  });
                } else {
                  overlay.querySelectorAll(".lead-reminder-modal__quick-btn").forEach(function (btn) {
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
              } else {
                whenInput.removeAttribute("min");
                whenInput.removeAttribute("max");
                overlay.querySelectorAll(".lead-reminder-modal__quick-btn").forEach(function (btn) {
                  btn.disabled = false;
                  btn.style.opacity = "";
                  btn.style.cursor = "";
                });
              }
            })
            .catch(function () {
              setError(overlay, "Unable to load reminders.");
            });
        }

        function removeReminder(deleteUrl) {
          if (!deleteUrl) {
            return;
          }
          fetch(deleteUrl, {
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
              if (!(result.status >= 200 && result.status < 300 && result.payload.ok)) {
                setError(overlay, (result.payload && result.payload.error) || "Unable to delete reminder.");
                return;
              }
              setError(overlay, "");
              renderRows(upcomingWrap, result.payload.upcoming || [], deleteTemplate, removeReminder);
              renderRows(historyWrap, result.payload.history || [], "", removeReminder);
            })
            .catch(function () {
              setError(overlay, "Unable to delete reminder.");
            });
        }

        saveBtn.onclick = function () {
          var whenValue = String(whenInput.value || "").trim();
          if (!whenValue) {
            setError(overlay, "Select reminder date and time.");
            return;
          }
          var remindAt = new Date(whenValue);
          if (Number.isNaN(remindAt.getTime())) {
            setError(overlay, "Invalid reminder date and time.");
            return;
          }
          fetch(listUrl, {
            method: "POST",
            credentials: "same-origin",
            headers: {
              "Content-Type": "application/json",
              "X-CSRFToken": getCookie("csrftoken") || "",
              "X-Requested-With": "XMLHttpRequest"
            },
            body: JSON.stringify({
              remind_at: remindAt.toISOString(),
              note: String(noteInput.value || "").trim()
            })
          })
            .then(function (resp) {
              return resp.json().then(function (payload) {
                return { status: resp.status, payload: payload || {} };
              });
            })
            .then(function (result) {
              if (!(result.status >= 200 && result.status < 300 && result.payload.ok)) {
                setError(overlay, (result.payload && result.payload.error) || "Unable to add reminder.");
                return;
              }
              setError(overlay, "");
              noteInput.value = "";
              renderRows(upcomingWrap, result.payload.upcoming || [], deleteTemplate, removeReminder);
              renderRows(historyWrap, result.payload.history || [], "", removeReminder);
            })
            .catch(function () {
              setError(overlay, "Unable to add reminder.");
            });
        };

        closeBtn.onclick = close;
        overlay.onclick = function (clickEvent) {
          if (clickEvent.target === overlay) {
            close();
          }
        };

        // Quick time buttons for reminder
        overlay.querySelectorAll(".lead-reminder-modal__quick-btn").forEach(function (btn) {
          btn.addEventListener("click", function (event) {
            event.preventDefault();
            event.stopPropagation();
            var hours = parseInt(btn.getAttribute("data-hours") || "0", 10);
            if (!hours) return;
            var dt = new Date(Date.now() + hours * 60 * 60 * 1000);
            var y = dt.getFullYear();
            var m = String(dt.getMonth() + 1).padStart(2, "0");
            var d = String(dt.getDate()).padStart(2, "0");
            var h = String(dt.getHours()).padStart(2, "0");
            var min = String(dt.getMinutes()).padStart(2, "0");
            whenInput.value = y + "-" + m + "-" + d + "T" + h + ":" + min;
          });
        });

        overlay.classList.remove("is-hidden");
        refresh();
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindButtons);
  } else {
    bindButtons();
  }
})();
