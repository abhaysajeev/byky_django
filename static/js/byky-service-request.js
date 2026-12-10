/* Service & Maintenance list: the Raise Warehouse Service drawer
 * (apps/fleet/maintenance_views.py; owner, 10 Dec 2026).
 *
 * The Vehicle dropdown lists the picked station's vehicles with no open
 * service request, reloaded whenever the station changes -- the same idea as
 * the Inventory Transfer drawer (byky-transfer.js).
 * apps/fleet/service_requests.raise_on_web has the last word on every rule.
 */
(function () {
  'use strict';

  var root = document.querySelector('[data-service-requests]');
  if (!root) return;

  function setupDrawer() {
    var drawer = document.getElementById('drawerServiceRequest');
    if (!drawer || !drawer.__bykyFill || drawer.__srWrapped) return;
    drawer.__srWrapped = true;
    var field = function (name) { return drawer.querySelector('[data-field="' + name + '"]'); };
    var vehicle = field('vehicle');
    var branch = field('branch');
    var request = 0;

    function setOptions(items, emptyLabel) {
      if (!vehicle) return;
      vehicle.innerHTML = '';
      var first = document.createElement('option');
      first.value = '';
      first.textContent = emptyLabel;
      vehicle.appendChild(first);
      items.forEach(function (item) {
        var option = document.createElement('option');
        option.value = item.id;
        option.textContent = item.name;
        vehicle.appendChild(option);
      });
      vehicle.disabled = !items.length;
    }

    function reload() {
      if (!branch || !branch.value) {
        setOptions([], 'Pick the station first');
        return;
      }
      var mine = ++request;
      setOptions([], 'Loading…');
      fetch(root.dataset.vehiclesUrl + '?branch=' + encodeURIComponent(branch.value),
        { credentials: 'same-origin', headers: { Accept: 'application/json' } })
        .then(function (r) { return r.json(); })
        .then(function (body) {
          if (mine !== request) return;          // a newer station won
          var items = (body && body.vehicles) || [];
          setOptions(items, items.length ? 'Select' : 'No free vehicles at this station');
        })
        .catch(function () {
          if (mine !== request) return;
          setOptions([], 'Could not load the vehicles');
        });
    }

    var fill = drawer.__bykyFill;
    drawer.__bykyFill = function (mode, record) {
      fill(mode, record);
      reload();
    };
    if (branch) branch.addEventListener('change', reload);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', setupDrawer);
  else setupDrawer();
})();
