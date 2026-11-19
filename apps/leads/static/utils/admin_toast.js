(function () {
  var REGISTRY_KEY = "__ktcrmToastManagers";

  function ensureRegistry() {
    if (!window[REGISTRY_KEY]) {
      window[REGISTRY_KEY] = {};
    }
    return window[REGISTRY_KEY];
  }

  function normalizePosition(value) {
    var position = (value || "bottom-right").toLowerCase();
    var allowed = ["bottom-right", "bottom-left", "top-right", "top-left"];
    if (allowed.indexOf(position) === -1) {
      return "bottom-right";
    }
    return position;
  }

  function toInt(value, fallback) {
    var parsed = parseInt(value, 10);
    if (Number.isNaN(parsed)) {
      return fallback;
    }
    return parsed;
  }

  function createContainer(position) {
    var existing = document.querySelector('.ktcrm-toast-container[data-position="' + position + '"]');
    if (existing) {
      return existing;
    }

    var container = document.createElement("div");
    container.className = "ktcrm-toast-container";
    container.setAttribute("data-position", position);
    container.setAttribute("aria-live", "polite");
    container.setAttribute("aria-atomic", "true");
    document.body.appendChild(container);
    return container;
  }

  function getVariantClass(variant) {
    if (variant === "success") {
      return "is-success";
    }
    if (variant === "danger" || variant === "error") {
      return "is-danger";
    }
    if (variant === "warning") {
      return "is-warning";
    }
    return "is-info";
  }

  function buildToast(options, removeFn) {
    var toast = document.createElement("div");
    toast.className = "toast " + getVariantClass(options.variant || "info");
    toast.setAttribute("role", "status");

    var header = document.createElement("div");
    header.className = "toast-header";

    var title = document.createElement("strong");
    title.className = "me-auto";
    title.textContent = options.title || "Notification";
    header.appendChild(title);

    var closeButton = document.createElement("button");
    closeButton.type = "button";
    closeButton.className = "btn-close";
    closeButton.setAttribute("aria-label", "Close");
    closeButton.addEventListener("click", removeFn);
    header.appendChild(closeButton);

    var body = document.createElement("div");
    body.className = "toast-body";
    body.textContent = options.message || "";

    if (options.linkLabel && options.linkUrl) {
      var link = document.createElement("a");
      link.href = options.linkUrl;
      link.className = "toast-link";
      link.textContent = options.linkLabel;
      body.appendChild(document.createElement("br"));
      body.appendChild(link);
    }

    toast.appendChild(header);
    toast.appendChild(body);
    return toast;
  }

  function createManager(config) {
    var position = normalizePosition(config && config.position);
    var delayMs = Math.max(1000, Math.min(toInt(config && config.delayMs, 5000), 60000));
    var maxStack = Math.max(1, Math.min(toInt(config && config.maxStack, 5), 10));
    var container = createContainer(position);

    function show(options) {
      var toast;
      var dismissed = false;
      var timeoutId = null;

      function removeToast() {
        if (dismissed) {
          return;
        }
        dismissed = true;
        toast.classList.remove("show");
        setTimeout(function () {
          if (toast && toast.parentNode) {
            toast.parentNode.removeChild(toast);
          }
        }, 180);
      }

      toast = buildToast(options || {}, removeToast);
      container.appendChild(toast);

      var allToasts = container.querySelectorAll(".toast");
      while (allToasts.length > maxStack) {
        allToasts[0].remove();
        allToasts = container.querySelectorAll(".toast");
      }

      window.requestAnimationFrame(function () {
        toast.classList.add("show");
      });

      timeoutId = window.setTimeout(removeToast, delayMs);
      toast.addEventListener("mouseenter", function () {
        if (timeoutId) {
          window.clearTimeout(timeoutId);
          timeoutId = null;
        }
      });
      toast.addEventListener("mouseleave", function () {
        if (!dismissed && !timeoutId) {
          timeoutId = window.setTimeout(removeToast, delayMs);
        }
      });
    }

    return {
      show: show
    };
  }

  window.KTCrmAdminToast = {
    createManager: function (config) {
      var position = normalizePosition(config && config.position);
      var key = [
        position,
        Math.max(1000, Math.min(toInt(config && config.delayMs, 5000), 60000)),
        Math.max(1, Math.min(toInt(config && config.maxStack, 5), 10))
      ].join(":");
      var registry = ensureRegistry();
      if (!registry[key]) {
        registry[key] = createManager(config || {});
      }
      return registry[key];
    }
  };
})();
