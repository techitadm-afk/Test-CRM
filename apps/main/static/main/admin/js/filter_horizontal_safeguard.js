(function () {
  "use strict";

  function hardenDualListboxButtons() {
    // Ensure all dual-listbox transfer buttons explicitly specify type="button"
    var buttons = document.querySelectorAll(
      ".selector button, .selector-chooseall, .selector-add, .selector-remove, .selector-clearall, a.selector-chooseall, a.selector-clearall"
    );
    buttons.forEach(function (btn) {
      if (btn.tagName === "BUTTON" && (!btn.hasAttribute("type") || btn.getAttribute("type") === "submit")) {
        btn.setAttribute("type", "button");
      }
    });
  }

  function ensureAllChosenOptionsSelectedOnSubmit(e) {
    // For any form being submitted that contains a .selector widget,
    // ensure all chosen options in *_to select boxes are un-filtered and selected
    var form = e.target;
    if (!form || !form.querySelectorAll) return;
    var toBoxes = form.querySelectorAll("select[id$='_to'].filtered, select[name].filtered");
    toBoxes.forEach(function (toBox) {
      if (toBox.id && toBox.id.endsWith("_to") && window.SelectBox) {
        if (window.SelectBox.cache && window.SelectBox.cache[toBox.id]) {
          window.SelectBox.filter(toBox.id, "");
          window.SelectBox.select_all(toBox.id);
        }
      }
      // Also ensure all options inside the chosen select box are marked selected
      if (toBox.id && toBox.id.endsWith("_to")) {
        for (var i = 0; i < toBox.options.length; i++) {
          toBox.options[i].selected = true;
        }
      }
    });
  }

  function preventEnterFromTriggeringDualListbox(e) {
    if (e.key === "Enter" || e.keyCode === 13) {
      var target = e.target;
      if (
        target &&
        target.tagName === "INPUT" &&
        (target.type === "text" || target.type === "tel" || target.type === "number" || target.type === "email" || target.type === "password")
      ) {
        // If the user is inside a filter input (.selector-filter), allow SelectFilter2's filter_key_press to handle it.
        // For standard form inputs like name, mobile, etc., prevent triggering selector buttons.
        if (target.closest && target.closest(".selector-filter")) {
          return;
        }
        var activeEl = document.activeElement;
        if (
          activeEl &&
          activeEl !== target &&
          activeEl.classList &&
          (activeEl.classList.contains("selector-chooseall") ||
            activeEl.classList.contains("selector-add") ||
            activeEl.classList.contains("selector-remove") ||
            activeEl.classList.contains("selector-clearall"))
        ) {
          e.preventDefault();
          e.stopPropagation();
        }
      }
    }
  }

  function init() {
    hardenDualListboxButtons();
    document.addEventListener("keydown", preventEnterFromTriggeringDualListbox, true);
    document.addEventListener("submit", ensureAllChosenOptionsSelectedOnSubmit, true);

    // Also re-run harden after dynamic inline adds, DOM loads, or attribute modifications
    if (window.MutationObserver) {
      var observer = new MutationObserver(function () {
        hardenDualListboxButtons();
      });
      observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["type"] });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
  window.addEventListener("load", hardenDualListboxButtons);
})();
