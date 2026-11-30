/* Inventory Transfer (apps/fleet/transfer_views.py; owner, 30 Nov 2026).
 *
 * List: the Raise drawer's Vehicles picker reloads the From branch's vehicles
 * whenever the branch changes. Detail: Cancel (reason), Confirm and Retry send.
 * apps/fleet/transfers.py has the last word on every rule.
 */
(function () {
  'use strict';

  var root = document.querySelector('[data-transfer]');
  if (!root) return;
  var Crud = window.BykyCrud || {};

  /* -- the drawer's vehicle picker ---------------------------------------- */

  function setupDrawer() {
    var drawer = document.getElementById('drawerTransfer');
    if (!drawer || !drawer.__bykyFill || drawer.__trWrapped) return;
    drawer.__trWrapped = true;
    var field = function (name) { return drawer.querySelector('[data-field="' + name + '"]'); };
    var multi = field('vehicles');
    var from = field('from_branch');
    var request = 0;

    function reload() {
      if (!multi || !window.BykyMulti) return;
      if (!from || !from.value) {
        multi.dataset.emptyText = 'Pick the From branch to list its vehicles.';
        window.BykyMulti.setOptions(multi, [], []);
        return;
      }
      var mine = ++request;
      fetch(root.dataset.vehiclesUrl + '?branch=' + encodeURIComponent(from.value),
        { credentials: 'same-origin', headers: { Accept: 'application/json' } })
        .then(function (r) { return r.json(); })
        .then(function (body) {
          if (mine !== request) return;          // a newer branch won
          multi.dataset.emptyText = 'No vehicles free to transfer at this branch.';
          window.BykyMulti.setOptions(multi, (body && body.vehicles) || [], []);
        })
        .catch(function () {
          if (mine !== request) return;
          multi.dataset.emptyText = 'Could not load the vehicles. Check the connection and try again.';
          window.BykyMulti.setOptions(multi, [], []);
        });
    }

    var fill = drawer.__bykyFill;
    drawer.__bykyFill = function (mode, record) {
      fill(mode, record);
      reload();
    };
    if (from) from.addEventListener('change', reload);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', setupDrawer);
  else setupDrawer();

  /* -- detail: cancel / confirm / retry ------------------------------------ */

  root.querySelectorAll('[data-tr-go]').forEach(function (go) {
    go.addEventListener('click', function () {
      if (go.disabled || !Crud.post) return;
      var action = go.dataset.trGo;
      var modal = go.closest('.scr-modal');
      var payload = {};
      if (action === 'cancel') {
        payload.reason = ((modal && modal.querySelector('[data-tr-note]')) || {}).value || '';
        if (!payload.reason.trim()) {
          Crud.showMessages({ title: 'Please fix the following',
            items: [{ field: 'Reason', message: 'Say why the transfer is cancelled.' }] });
          return;
        }
      }
      var url = { cancel: root.dataset.cancelUrl, confirm: root.dataset.confirmUrl,
                  retry: root.dataset.retryUrl }[action];
      go.disabled = true;
      go.classList.add('is-saving');
      Crud.post(url, payload).then(function (result) {
        var body = result.body || {};
        if (body.ok) {
          if (Crud.toastAfterReload) Crud.toastAfterReload(body.message);
          window.location.href = body.redirect || window.location.href;
          return;
        }
        go.disabled = false;
        go.classList.remove('is-saving');
        Crud.showMessages({ title: result.status === 403 ? 'Not allowed' : 'Could not save',
          items: body.errors || [{ field: '', message: 'Something went wrong.' }] });
      });
    });
  });
})();
