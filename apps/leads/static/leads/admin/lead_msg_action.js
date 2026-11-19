(function () {
  if (window.KTCrmLeadMsgAction && window.KTCrmLeadMsgAction.version) {
    return;
  }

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

  function getToastManager(button) {
    if (!window.KTCrmAdminToast || typeof window.KTCrmAdminToast.createManager !== "function") {
      return null;
    }
    return window.KTCrmAdminToast.createManager({
      position: (button && button.getAttribute("data-toast-position")) || "top-right",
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

  function setButtonPending(button) {
    if (!button || button.disabled) {
      return false;
    }
    button.disabled = true;
    button.classList.add("is-pending");
    if (!button.dataset.originalHtml) {
      button.dataset.originalHtml = button.innerHTML;
    }
    button.innerHTML = '<span class="lead-msg__spinner" aria-hidden="true"></span>';
    return true;
  }

  function restoreButton(button) {
    if (!button) {
      return;
    }
    button.disabled = false;
    button.classList.remove("is-pending");
    if (button.dataset.originalHtml) {
      button.innerHTML = button.dataset.originalHtml;
    }
  }

  function sendMsgByUrl(button, url, toastManager) {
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
          showNotification(toastManager, {
            variant: "success",
            title: "SMS Sent",
            message: result.payload.message || "Sms sent successfully"
          });
          return result.payload;
        }
        var message = result.payload.error || "Failed to send SMS";
        showNotification(toastManager, {
          variant: "danger",
          title: "SMS Failed",
          message: message
        });
        return result.payload;
      })
      .catch(function () {
        showNotification(toastManager, {
          variant: "danger",
          title: "SMS Failed",
          message: "Failed to communicate with server"
        });
      })
      .finally(function () {
        restoreButton(button);
      });
  }

  function handleMsgButtonClick(button) {
    if (!button) {
      return;
    }
    var url = button.getAttribute("data-url");
    if (!url) {
      return;
    }
    var toastManager = getToastManager(button);
    if (!setButtonPending(button)) {
      return;
    }
    sendMsgByUrl(button, url, toastManager);
  }

  function bindDomActions() {
    var buttons = document.querySelectorAll(".js-lead-msg-btn");
    for (var i = 0; i < buttons.length; i += 1) {
      var button = buttons[i];
      if (button.dataset.leadMsgBound === "true") {
        continue;
      }
      button.dataset.leadMsgBound = "true";
      button.addEventListener("click", function (evt) {
        evt.preventDefault();
        evt.stopPropagation();
        handleMsgButtonClick(evt.currentTarget);
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bindDomActions);
  } else {
    bindDomActions();
  }

  window.KTCrmLeadMsgAction = {
    version: "1.0.0",
    bindDomActions: bindDomActions
  };
})();
