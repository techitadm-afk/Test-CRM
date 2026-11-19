// Simple wrapper around localStorage for persisting filter state per page.
// Supports saving, loading and clearing JSON-serializable data.
// Attached to window.FilterStorage for easy global access.

window.FilterStorage = {
  save: function (key, data) {
    try {
      var json = JSON.stringify(data);
      localStorage.setItem(key, json);
    } catch (e) {
      console.error('Failed to save filters to localStorage', e);
    }
  },
  load: function (key) {
    try {
      var json = localStorage.getItem(key);
      return json ? JSON.parse(json) : null;
    } catch (e) {
      console.error('Failed to load filters from localStorage', e);
      return null;
    }
  },
  clear: function (key) {
    try {
      localStorage.removeItem(key);
    } catch (e) {
      console.error('Failed to clear filters from localStorage', e);
    }
  }
};
