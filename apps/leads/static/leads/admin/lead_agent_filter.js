(function () {
  function adminModelBasePath() {
    var parts = window.location.pathname.split("/").filter(Boolean);
    if (parts.length < 3) {
      return "";
    }
    return "/" + parts.slice(0, 3).join("/") + "/";
  }

  function applyOptions(selectEl, items, selectedValue) {
    if (!selectEl) {
      return;
    }

    if (selectEl.tomselect) {
      selectEl.tomselect.clearOptions();
      selectEl.tomselect.addOption({ value: "", text: "---------" });
      items.forEach(function (item) {
        selectEl.tomselect.addOption({ value: String(item.id), text: item.label });
      });
      if (selectedValue && items.some(function (item) { return String(item.id) === String(selectedValue); })) {
        selectEl.tomselect.setValue(String(selectedValue), true);
      } else {
        selectEl.tomselect.clear(true);
      }
      return;
    }

    selectEl.innerHTML = '<option value="">---------</option>';
    var hasSelected = false;
    items.forEach(function (item) {
      var opt = document.createElement("option");
      opt.value = String(item.id);
      opt.textContent = item.label;
      if (String(item.id) === String(selectedValue)) {
        opt.selected = true;
        hasSelected = true;
      }
      selectEl.appendChild(opt);
    });
    if (!hasSelected) {
      selectEl.value = "";
    }
    if (window.django && window.django.jQuery) {
      window.django.jQuery(selectEl).trigger("change");
    }
  }

  function updateAgentOptions(teamId) {
    var agentSelect = document.getElementById("id_assigned_to");
    if (!agentSelect) {
      return;
    }
    if (String(agentSelect.getAttribute("data-disable-team-filter") || "") === "1") {
      return;
    }
    if (!teamId) {
      applyOptions(agentSelect, [], "");
      return;
    }

    var selected = agentSelect.value;
    var url = adminModelBasePath() + "agents-by-team/?team_id=" + encodeURIComponent(teamId);

    fetch(url, { credentials: "same-origin" })
      .then(function (resp) { return resp.json(); })
      .then(function (payload) {
        var items = (payload && payload.results) || [];
        applyOptions(agentSelect, items, selected);
      });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var teamSelect = document.getElementById("id_assigned_team");
    if (!teamSelect) {
      return;
    }
    var trigger = function () { updateAgentOptions(teamSelect.value); };
    teamSelect.addEventListener("change", trigger);
    if (window.django && window.django.jQuery) {
      window.django.jQuery(teamSelect).on("select2:select select2:clear", trigger);
    }
  });
})();
