window.DashboardFilters = (function () {
  function byId(id) { return document.getElementById(id); }
  function fmtDate(d) {
    var y = d.getFullYear();
    var m = String(d.getMonth() + 1).padStart(2, "0");
    var day = String(d.getDate()).padStart(2, "0");
    return y + "-" + m + "-" + day;
  }
  function applyDatePreset(preset) {
    var now = new Date();
    var from = new Date(now);
    var to = new Date(now);
    if (preset === "yesterday") {
      from.setDate(now.getDate() - 1);
      to = new Date(from);
    } else if (preset === "this_week") {
      var day = now.getDay();
      var diff = day === 0 ? 6 : day - 1;
      from.setDate(now.getDate() - diff);
    } else if (preset === "this_month") {
      from = new Date(now.getFullYear(), now.getMonth(), 1);
    } else if (preset === "custom") {
      return;
    }
    byId("filter-date-from").value = fmtDate(from);
    byId("filter-date-to").value = fmtDate(to);
  }

  function populateSelect(select, rows, valueKey, labelKey, selectedValues) {
    if (!select) return;
    var selectedSet = {};
    if (Array.isArray(selectedValues)) {
      selectedValues.forEach(function (v) {
        selectedSet[String(v)] = true;
      });
    }
    rows.forEach(function (row) {
      var opt = document.createElement("option");
      opt.value = row[valueKey];
      var label = row[labelKey] || row.email || row.id;
      if (row.agent_profile__team__name) {
        label += " (" + row.agent_profile__team__name + ")";
      }
      opt.textContent = label;
      if (row.agent_profile__team_id) {
        opt.setAttribute("data-team-id", String(row.agent_profile__team_id));
      }
      if (selectedSet[String(row[valueKey])]) {
        opt.selected = true;
      }
      select.appendChild(opt);
    });
  }

  function applyTeamCascade() {
    var selectedTeamIds = selectedValues("filter-team");
    var userSelect = byId("filter-assigned-user");
    if (!userSelect) return;
    var options = Array.prototype.slice.call(userSelect.options || []);
    options.forEach(function (opt) {
      var teamId = opt.getAttribute("data-team-id");
      if (!selectedTeamIds.length || !teamId || selectedTeamIds.indexOf(teamId) >= 0) {
        opt.disabled = false;
        opt.hidden = false;
      } else {
        opt.disabled = true;
        opt.hidden = true;
        opt.selected = false;
      }
    });
    var $ = (window.django && window.django.jQuery) || window.jQuery || window.$;
    if ($ && $.fn && typeof $.fn.select2 === "function") {
      $(userSelect).trigger("change.select2");
    }
  }

  function selectedValues(id) {
    var el = byId(id);
    if (!el) return [];
    return Array.prototype.slice.call(el.selectedOptions || []).map(function (opt) {
      return opt.value;
    }).filter(function (v) { return v !== ""; });
  }

  function initEnhancedMultiSelect(id, placeholder) {
    var el = byId(id);
    if (!el) return;
    var $ = (window.django && window.django.jQuery) || window.jQuery || window.$;
    if (!$ || !$.fn) return;
    if (typeof $.fn.select2 !== "function") return;
    var $el = $(el);
    if ($el.hasClass("select2-hidden-accessible")) {
      $el.select2("destroy");
    }
    $el.select2({
      theme: "admin-autocomplete",
      width: "100%",
      placeholder: placeholder || "Select one or more",
      dropdownAutoWidth: true,
      closeOnSelect: false
    });
    // Trigger widget refresh on Select2 close (not on each selection)
    $el.on('select2:close', function() {
      if (id === "filter-team") {
        applyTeamCascade();
      }
      if (window.DashboardWidgets && window.DashboardWidgets.loadAll) {
        window.DashboardWidgets.loadAll(getFilters());
      }
    });
  }

  function init() {
    var raw = document.getElementById("dashboard-filter-options");
    if (!raw) return;
    var data = JSON.parse(raw.textContent || "{}");

    // Load persisted filters if any
    var stored = window.FilterStorage ? window.FilterStorage.load("dashboardFilters") : null;
    if (stored) {
      data.date_preset = stored.date_preset;
      data.date_from = stored.date_from;
      data.date_to = stored.date_to;
      data.selected_sources = stored.source;
      data.selected_assigned_users = stored.assigned_user;
      data.selected_teams = stored.team;
      data.selected_statuses = stored.status;
      data.selected_grades = stored.grade;
      data.selected_languages = stored.language;
    }

    byId("filter-date-preset").value = data.date_preset || "today";
    byId("filter-date-from").value = data.date_from || "";
    byId("filter-date-to").value = data.date_to || "";
    applyDatePreset(byId("filter-date-preset").value);
    populateSelect(byId("filter-source"), data.sources || [], "id", "name", data.selected_sources);
    populateSelect(byId("filter-assigned-user"), data.assigned_users || [], "id", "name", data.selected_assigned_users);
    populateSelect(byId("filter-team"), data.teams || [], "id", "name", data.selected_teams);
    populateSelect(byId("filter-status"), data.statuses || [], "value", "label", data.selected_statuses);
    populateSelect(byId("filter-grade"), data.grades || [], "code", "code", data.selected_grades);
    populateSelect(byId("filter-language"), data.languages || [], "id", "name", data.selected_languages);
    initEnhancedMultiSelect("filter-status", "Status");
    initEnhancedMultiSelect("filter-source", "Source");
    initEnhancedMultiSelect("filter-assigned-user", "Assigned User");
    initEnhancedMultiSelect("filter-team", "Team");
    initEnhancedMultiSelect("filter-grade", "Grade");
    initEnhancedMultiSelect("filter-language", "Language");

    applyTeamCascade();
    var teamEl = byId("filter-team");
    if (teamEl) {
      teamEl.addEventListener("change", applyTeamCascade);
    }
    byId("filter-date-preset").addEventListener("change", function () {
      applyDatePreset(this.value);
      saveCurrentFilters();
    });

    // Save on standard date inputs changes too
    ["filter-date-from", "filter-date-to"].forEach(function (id) {
      var el = byId(id);
      if (el) {
        el.addEventListener("change", saveCurrentFilters);
      }
    });
  }

  function saveCurrentFilters() {
    if (window.FilterStorage) {
      window.FilterStorage.save("dashboardFilters", getFilters());
    }
  }

  function getFilters() {
    return {
      date_from: byId("filter-date-from").value,
      date_to: byId("filter-date-to").value,
      date_preset: byId("filter-date-preset").value,
      source: selectedValues("filter-source"),
      assigned_user: selectedValues("filter-assigned-user"),
      team: selectedValues("filter-team"),
      grade: selectedValues("filter-grade"),
      status: selectedValues("filter-status"),
      language: selectedValues("filter-language"),
    };
  }

  return { init: init, getFilters: getFilters };
})();
