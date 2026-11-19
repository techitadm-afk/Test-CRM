document.addEventListener("DOMContentLoaded", function () {
  if (typeof window.initUserColumnPreferences === "function") {
    window.initUserColumnPreferences({
      endpointUrl: window.LEAD_CALL_COLUMN_PREFERENCES_URL || "/admin/leads/leadcall/column-preferences/",
      rootSelector: "#leadcall-column-preferences-root",
      dataScriptId: "leadcall-columns-data",
      widthsDataScriptId: "leadcall-column-widths-data",
    });
  }
});
