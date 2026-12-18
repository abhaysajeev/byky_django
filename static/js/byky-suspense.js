/* Suspense Entries (apps/rental/suspense.py; owner, 26 Nov 2026).
 *
 * List page: rows open their entry. Both pages: the Add / Edit drawer's Suspected orders
 * picker reloads that branch's orders for the chosen date whenever either
 * changes. Detail page: Mark resolved and Cancel entry post from their dialogs.
 * The server has the last word on every rule.
 */
(function () {
  'use strict';

  var root = document.querySelector('[data-suspense]');
  if (!root) return;
  var Crud = window.BykyCrud || {};

  /* A row opens its entry, unless the click was on a link or button in it. */
  root.addEventListener('click', function (e) {
    var target = e.target.closest('[data-href]');
    if (!target || e.target.closest('a, button')) return;
    window.location.href = target.dataset.href;
  });

  /* ── the drawer's Suspected orders picker ──────────────────────────── */

  function setupDrawer() {
    var drawer = document.getElementById('drawerSuspense');
    if (!drawer || !drawer.__bykyFill || drawer.__susWrapped) return;
    drawer.__susWrapped = true;
    var field = function (name) { return drawer.querySelector('[data-field="' + name + '"]'); };
    var multi = field('suspected_orders');
    var branch = field('branch');
    var date = field('entry_date');
    var request = 0;

    function reload(chosen) {
      if (!multi || !window.BykyMulti) return;
      var keep = chosen || window.BykyMulti.values(multi);
      if (!branch.value || !date.value) {
        multi.dataset.emptyText = 'Pick a branch and a date to list its orders.';
        window.BykyMulti.setOptions(multi, [], []);
        return;
      }
      var mine = ++request;
      var url = root.dataset.ordersUrl + '?branch=' + encodeURIComponent(branch.value) +
        '&date=' + encodeURIComponent(date.value);
      fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
        .then(function (r) { return r.json(); })
        .then(function (body) {
          if (mine !== request) return;          // a newer branch/date won
          multi.dataset.emptyText = 'No orders at this branch on that day.';
          window.BykyMulti.setOptions(multi, (body && body.orders) || [], keep);
          if (drawer.__susSyncBill) drawer.__susSyncBill();
        })
        .catch(function () {
          if (mine !== request) return;
          multi.dataset.emptyText = 'Could not load the orders. Check the connection and try again.';
          window.BykyMulti.setOptions(multi, [], keep);
        });
    }

    /* ── "Add as a bill" (owner, 18 Dec 2026) ─────────────────────────
       Only for Excess with no suspected orders. Ticked, the Bill section
       shows below: next number, the branch's vehicles and payment modes,
       a phone lookup (an existing customer's name is used, read-only),
       and the VAT inside the amount. */
    var kind = field('kind');
    var amount = field('amount');
    var addBill = field('add_bill');
    var billSection = addBill && drawer.querySelector('[data-section-label="Bill"]');
    var info = null;
    var infoRequest = 0;
    var customerRequest = 0;
    var customerTimer = null;

    function billTab() {
      return [].filter.call(drawer.querySelectorAll('.byky-jump'), function (b) {
        return b.textContent === 'Bill';
      })[0];
    }
    function setValue(el, value) {
      if (!el) return;
      el.value = value == null ? '' : value;
      if (el.classList.contains('byky-select')) el.classList.toggle('has-value', !!el.value);
    }
    function fillSelect(el, options, chosen) {
      if (!el) return;
      var keep = chosen != null ? String(chosen) : el.value;
      el.innerHTML = '';
      var blank = document.createElement('option');
      blank.value = '';
      blank.textContent = 'Select';
      el.appendChild(blank);
      options.forEach(function (o) {
        var opt = document.createElement('option');
        opt.value = o.id;
        opt.textContent = o.name;
        el.appendChild(opt);
      });
      setValue(el, options.some(function (o) { return String(o.id) === keep; }) ? keep : '');
    }
    function showTotals() {
      var places = info ? info.places : 2;
      var amt = parseFloat(amount && amount.value);
      var pct = info ? parseFloat(info.tax_percentage) : NaN;
      var ok = !isNaN(amt) && amt > 0;
      setValue(field('bill_show_amount'), ok ? amt.toFixed(places) : '');
      setValue(field('bill_show_vat_pct'), isNaN(pct) ? '' : pct.toFixed(2));
      setValue(field('bill_show_vat'), ok && !isNaN(pct) ? (amt * pct / (100 + pct)).toFixed(places) : '');
      setValue(field('bill_show_net'), ok ? amt.toFixed(places) : '');
    }
    function loadBillInfo() {
      if (!addBill || !root.dataset.billInfoUrl) return;
      var mine = ++infoRequest;
      if (!branch.value) {
        info = null;
        setValue(field('bill_no'), '');
        fillSelect(field('bill_vehicle'), []);
        fillSelect(field('bill_payment_mode'), []);
        showTotals();
        return;
      }
      fetch(root.dataset.billInfoUrl + '?branch=' + encodeURIComponent(branch.value),
        { credentials: 'same-origin', headers: { Accept: 'application/json' } })
        .then(function (r) { return r.json(); })
        .then(function (body) {
          if (mine !== infoRequest || !body || !body.ok) return;
          info = body;
          setValue(field('bill_no'), body.bill_no);
          fillSelect(field('bill_vehicle'), body.vehicles || []);
          var mode = field('bill_payment_mode');
          fillSelect(mode, body.payment_modes || [], mode && mode.value ? null : body.default_payment_mode);
          showTotals();
        })
        .catch(function () { /* the save still checks everything */ });
    }
    function customerNote() {
      var name = field('bill_customer_name');
      var holder = name && name.closest('.byky-field');
      if (!holder) return null;
      var note = holder.querySelector('[data-sus-customer-note]');
      if (!note) {
        note = document.createElement('div');
        note.className = 'byky-help';
        note.setAttribute('data-sus-customer-note', '');
        holder.appendChild(note);
      }
      return note;
    }
    function showCustomer(customer) {
      var name = field('bill_customer_name');
      var note = customerNote();
      if (!name || !note) return;
      if (customer) {
        name.value = customer.name;
        name.readOnly = true;
        note.textContent = 'Customer already exists — this bill will use ' + customer.name +
          ' (' + customer.code + ').' + (customer.is_blocked ? ' This customer is blocked.' : '');
        note.classList.toggle('text-danger', !!customer.is_blocked);
        name.dataset.fromCustomer = 'true';
      } else {
        if (name.dataset.fromCustomer) name.value = '';
        delete name.dataset.fromCustomer;
        name.readOnly = false;
        note.textContent = '';
        note.classList.remove('text-danger');
      }
    }
    function lookupCustomer() {
      var dial = field('bill_dial_code');
      var phone = field('bill_phone');
      var mine = ++customerRequest;
      if (!root.dataset.customerUrl || !branch.value || !dial || !dial.value || !phone || !phone.value.trim()) {
        showCustomer(null);
        return;
      }
      fetch(root.dataset.customerUrl + '?branch=' + encodeURIComponent(branch.value) +
        '&dial=' + encodeURIComponent(dial.value) + '&phone=' + encodeURIComponent(phone.value),
        { credentials: 'same-origin', headers: { Accept: 'application/json' } })
        .then(function (r) { return r.json(); })
        .then(function (body) { if (mine === customerRequest) showCustomer(body && body.customer); })
        .catch(function () { /* the save looks the phone up again */ });
    }
    function syncBill() {
      if (!addBill) return;
      var picked = multi && window.BykyMulti ? window.BykyMulti.values(multi).length : 0;
      var allowed = kind && kind.value === 'excess' && !picked;
      addBill.disabled = !allowed;
      var row = addBill.closest('.byky-field');
      if (row) row.classList.toggle('is-disabled', !allowed);
      if (!allowed && addBill.checked) {
        addBill.checked = false;
        addBill.dispatchEvent(new Event('change', { bubbles: true }));
      }
      var on = addBill.checked;
      if (billSection) billSection.hidden = !on;
      var tab = billTab();
      if (tab) tab.hidden = !on;
      if (on) showTotals();
    }
    if (addBill) {
      addBill.addEventListener('change', syncBill);
      if (kind) kind.addEventListener('change', syncBill);
      if (multi) multi.addEventListener('change', syncBill);
      if (amount) amount.addEventListener('input', showTotals);
      if (branch) branch.addEventListener('change', function () { loadBillInfo(); lookupCustomer(); });
      ['bill_dial_code', 'bill_phone'].forEach(function (name) {
        var el = field(name);
        if (!el) return;
        el.addEventListener(name === 'bill_phone' ? 'input' : 'change', function () {
          clearTimeout(customerTimer);
          customerTimer = setTimeout(lookupCustomer, 350);
        });
      });
    }

    drawer.__susSyncBill = syncBill;

    /* ── "Add as a bill" asks first (user, 18 Dec 2026) ──────────────
       Save with the box ticked shows the invoice the save would make
       (suspense/bill-preview/ runs the save and rolls it back), and only
       "Confirm & add bill" lets byky-crud.js save it. Any change to the
       drawer afterwards asks again. Runs in the capture phase, before
       byky-crud.js's document-level Save handler. */
    var billModal = document.querySelector('[data-sus-bill-modal]');
    var confirmed = null;              // the Save button the admin confirmed
    var previewing = false;
    function unconfirm() { confirmed = null; }
    drawer.addEventListener('input', unconfirm, true);
    drawer.addEventListener('change', unconfirm, true);

    function previewBill(button) {
      var form = button.closest('form[data-scr-form]');
      if (!form || !Crud.collect || !Crud.post || previewing) return;
      previewing = true;
      button.disabled = true;
      Crud.post(root.dataset.billPreviewUrl, Crud.collect(form)).then(function (result) {
        previewing = false;
        button.disabled = false;
        var body = result.body || {};
        if (!body.ok) {
          Crud.showMessages({ title: result.status === 403 ? 'Not allowed' : 'Please fix the following',
            items: body.errors || [{ field: '', message: 'Something went wrong.' }] });
          return;
        }
        billModal.querySelector('[data-sus-bill-no]').textContent = body.bill_no || '';
        var view = billModal.querySelector('[data-sus-bill-body]');
        view.innerHTML = body.html;
        view.scrollTop = 0;
        billModal.querySelector('[data-sus-bill-confirm]').onclick = function () {
          Crud.close('suspense-bill');
          confirmed = button;
          button.click();              // now byky-crud.js saves it
        };
        Crud.open('suspense-bill');
      });
    }

    if (addBill && billModal) {
      drawer.addEventListener('click', function (e) {
        var button = e.target.closest('[data-scr-save]');
        if (!button || !addBill.checked || addBill.disabled || (billSection && billSection.hidden)) return;
        if (confirmed === button) { confirmed = null; return; }
        e.preventDefault();
        e.stopPropagation();
        previewBill(button);
      }, true);
    }

    var fill = drawer.__bykyFill;
    drawer.__bykyFill = function (mode, record) {
      fill(mode, record);
      if (addBill) {
        confirmed = null;
        addBill.checked = false;
        setValue(field('bill_dial_code'), '971');      // UAE by default; any code may be picked
        showCustomer(null);
        loadBillInfo();
        syncBill();
        setTimeout(syncBill, 0);                       // after the picker reloads
      }
      if (mode !== 'edit') {
        if (date && !date.value && root.dataset.today) {
          if (date._flatpickr) date._flatpickr.setDate(root.dataset.today, false, 'd M Y');
          else date.value = root.dataset.today;
        }
        if (branch && !branch.value && branch.options.length === 2) {
          branch.value = branch.options[1].value;
          branch.classList.add('has-value');
        }
      }
      reload(mode === 'edit' && record ? (record.suspected_orders || []).map(String) : []);
    };
    [branch, date].forEach(function (el) {
      if (el) el.addEventListener('change', function () { reload(); });
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', setupDrawer);
  else setupDrawer();

  /* ── detail: Mark resolved / Cancel entry ──────────────────────────── */

  function busy(go, modal, on) {
    go.disabled = on;
    go.classList.toggle('is-saving', on);
    modal.querySelectorAll('[data-scr-modal-close]').forEach(function (close) { close.disabled = on; });
  }

  root.querySelectorAll('[data-sus-go]').forEach(function (go) {
    go.addEventListener('click', function () {
      if (go.disabled || !Crud.post) return;
      var modal = go.closest('.scr-modal');
      var action = go.dataset.susGo;
      var note = (modal.querySelector('[data-sus-note]') || {}).value || '';
      if (action === 'cancel' && !note.trim()) {
        Crud.showMessages({ title: 'Please fix the following',
          items: [{ field: 'Reason', message: 'Say why the entry is cancelled.' }] });
        return;
      }
      var url = action === 'resolve' ? root.dataset.resolveUrl : root.dataset.cancelUrl;
      var payload = action === 'resolve' ? { remarks: note } : { reason: note };
      busy(go, modal, true);
      Crud.post(url, payload).then(function (result) {
        var body = result.body || {};
        if (body.ok) {
          if (Crud.toastAfterReload) Crud.toastAfterReload(body.message);
          window.location.href = body.redirect || window.location.href;
          return;
        }
        busy(go, modal, false);
        Crud.showMessages({ title: result.status === 403 ? 'Not allowed' : 'Could not save',
          items: body.errors || [{ field: '', message: 'Something went wrong.' }] });
      });
    });
  });
})();
