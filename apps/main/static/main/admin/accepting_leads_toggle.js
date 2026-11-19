(function () {
  'use strict';

  function getCsrfToken() {
    var name = 'csrftoken=';
    var parts = document.cookie.split(';');
    for (var i = 0; i < parts.length; i += 1) {
      var cookie = parts[i].trim();
      if (cookie.indexOf(name) === 0) {
        return decodeURIComponent(cookie.substring(name.length));
      }
    }
    return '';
  }

  function showToast(variant, title, message) {
    if (window.KTCrmAdminToast) {
      var manager = window.KTCrmAdminToast.createManager({
        position: 'bottom-right',
        delayMs: 4000,
        maxStack: 3,
      });
      manager.show({ variant: variant, title: title, message: message });
    }
  }

  function toggleAcceptingLeads(url, value, checkbox) {
    if (checkbox) {
      checkbox.disabled = true;
    }

    fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrfToken(),
        'X-Requested-With': 'XMLHttpRequest',
      },
      body: JSON.stringify({ is_accepting_leads: value }),
    })
      .then(function (resp) {
        return resp.json().then(function (data) {
          return { status: resp.status, data: data };
        });
      })
      .then(function (result) {
        if (result.status >= 200 && result.status < 300 && result.data.ok) {
          showToast('success', 'Updated', 'Accepting leads: ' + (result.data.is_accepting_leads ? 'ON' : 'OFF'));
        } else {
          showToast('danger', 'Update failed', result.data.error || 'Unknown error');
          if (checkbox) {
            checkbox.checked = !value;
          }
        }
      })
      .catch(function (err) {
        showToast('danger', 'Update failed', 'Request failed');
        if (checkbox) {
          checkbox.checked = !value;
        }
      })
      .finally(function () {
        if (checkbox) {
          checkbox.disabled = false;
        }
      });
  }

  function getToggleUrl(pk) {
    return '/admin/main/agentprofile/' + pk + '/toggle-accepting-leads/';
  }

  function attachHandlers() {
    var checkboxes = document.querySelectorAll('input.accepting-leads-toggle[data-pk]');
    if (!checkboxes.length) {
      return;
    }

    checkboxes.forEach(function (checkbox) {
      if (checkbox.dataset.agentProfileToggleBound) {
        return;
      }
      checkbox.dataset.agentProfileToggleBound = '1';

      checkbox.addEventListener('change', function (e) {
        e.preventDefault();
        e.stopPropagation();

        var pk = checkbox.dataset.pk;
        if (!pk) {
          checkbox.checked = !checkbox.checked;
          showToast('danger', 'Error', 'Could not determine agent profile ID');
          return;
        }

        toggleAcceptingLeads(getToggleUrl(pk), checkbox.checked, checkbox);
      });
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', attachHandlers);
  } else {
    attachHandlers();
  }
})();