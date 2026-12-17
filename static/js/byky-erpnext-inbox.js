/* ERPNext Inbox (apps/integrations/views.py; owner, 30 Nov 2026).
 *
 * List: tick pending records and approve them together (bulk, parents first --
 * pipeline.bulk_approve). Detail: Approve sends what the approver filled in;
 * Reject asks for a reason; Retry looks at a failed one again. The server has
 * the last word: a refusal is shown as it came.
 */
(function () {
  'use strict';

  var Crud = window.BykyCrud || {};

  function busy(button, on) {
    if (!button) return;
    button.disabled = on;
    button.classList.toggle('is-saving', on);
    if (on) button.setAttribute('aria-busy', 'true'); else button.removeAttribute('aria-busy');
  }

  function send(url, payload, button) {
    if (!Crud.post) return;
    busy(button, true);
    Crud.post(url, payload).then(function (result) {
      var body = result.body || {};
      if (body.ok) {
        if (Crud.toastAfterReload) Crud.toastAfterReload(body.message);
        window.location.href = body.redirect || window.location.href;
        return;
      }
      busy(button, false);
      Crud.showMessages({
        title: result.status === 403 ? 'Not allowed' : 'Not approved',
        items: body.errors || [{ field: '', message: 'Something went wrong.' }]
      });
    });
  }

  /* -- list: bulk approve ----------------------------------------------------- */
  var inbox = document.querySelector('[data-erp-inbox]');
  if (inbox) {
    var bulk = inbox.querySelector('[data-erp-bulk]');
    var all = inbox.querySelector('[data-erp-check-all]');
    var count = inbox.querySelector('[data-erp-bulk-count]');
    var boxes = function () { return Array.prototype.slice.call(inbox.querySelectorAll('[data-erp-check]')); };

    function refresh() {
      var picked = boxes().filter(function (b) { return b.checked; });
      if (bulk) bulk.disabled = !picked.length;
      if (count) count.textContent = picked.length ? '(' + picked.length + ')' : '';
      if (all) {
        var list = boxes();
        all.checked = list.length > 0 && picked.length === list.length;
        all.indeterminate = picked.length > 0 && picked.length < list.length;
      }
    }

    /* A tick never opens the row. */
    inbox.addEventListener('click', function (e) {
      if (e.target.closest('[data-erp-check], [data-erp-check-all], .scr-rel-check')) e.stopPropagation();
    }, true);
    inbox.addEventListener('change', function (e) {
      if (e.target.matches('[data-erp-check-all]')) {
        boxes().forEach(function (b) { b.checked = e.target.checked; });
      }
      if (e.target.matches('[data-erp-check], [data-erp-check-all]')) refresh();
    });
    if (bulk) {
      bulk.addEventListener('click', function () {
        var ids = boxes().filter(function (b) { return b.checked; }).map(function (b) { return b.value; });
        if (!ids.length) return;
        send(inbox.dataset.bulkUrl, { ids: ids }, bulk);
      });
    }
    refresh();
  }

  /* -- detail: approve / reject / retry --------------------------------------- */
  var page = document.querySelector('[data-erp-message]');
  if (page) {
    var approve = page.querySelector('[data-erp-approve]');
    if (approve) {
      approve.addEventListener('click', function () {
        var filled = {};
        page.querySelectorAll('[data-erp-fill]').forEach(function (input) {
          if (input.value) filled[input.dataset.erpFill] = input.value;
        });
        send(page.dataset.approveUrl, { filled: filled }, approve);
      });
    }
    var reject = page.querySelector('[data-erp-reject]');
    if (reject) {
      reject.addEventListener('click', function () {
        var note = (page.querySelector('[data-erp-reject-note]') || {}).value || '';
        if (!note.trim()) {
          Crud.showMessages({ title: 'Please fix the following', items: [{ field: 'Reason', message: 'Say why it is rejected.' }] });
          return;
        }
        send(page.dataset.rejectUrl, { note: note }, reject);
      });
    }
    var retry = page.querySelector('[data-erp-retry]');
    if (retry) retry.addEventListener('click', function () { send(page.dataset.retryUrl, {}, retry); });
  }
})();
