/* Package add/edit page (apps/fare/templates/fare/package_form.html).

   The whole package lives here until Save posts it in one piece. Lighter than
   byky-fare.js: no live /check/ endpoint, no lock_version, no precedence
   engine. The browser draws the three grids (Promotion Items, Free Item
   Selectable, Time Slabs), keeps number fields clean as they are typed, and
   decides what shows; the server checks everything again on save.

   What shows when (owner, Dec 2026):
   - Branch Wise picks several branches (searchable multi-select).
   - Free rows, All Promotion Items Mandatory and Free Item Selectable exist
     only for Promotion Type = Quantity; other types show no free wording.
   - A time slab only limits when the package works: date, day, from, to. */
(function () {
  'use strict';

  var root = document.querySelector('[data-package]');
  if (!root) return;

  var Crud = window.BykyCrud;
  var Multi = window.BykyMulti;
  var canSave = root.dataset.canSave === '1';
  var initial = JSON.parse(document.getElementById('package-initial').textContent);
  var options = JSON.parse(document.getElementById('package-options').textContent);

  var MAX_MONEY = 9999999999.99;
  var DAY_LABEL = {
    all_days: 'All Days', monday: 'Monday', tuesday: 'Tuesday', wednesday: 'Wednesday',
    thursday: 'Thursday', friday: 'Friday', saturday: 'Saturday', sunday: 'Sunday'
  };
  var PROMOTION_LABEL = { quantity: 'Quantity', amount: 'Amount', percentage: 'Percentage', package_price: 'Package Price' };
  var VEHICLE_NAME = {};
  options.vehicle_types.forEach(function (v) { VEHICLE_NAME[v.id] = v.name; });
  var BRANCH_NAME = {};
  options.branches.forEach(function (b) { BRANCH_NAME[b.id] = b.name; });

  var state = {
    items: (initial.items || []).map(function (r) { r.is_free = !!r.is_free; return r; }),
    selectable_items: initial.selectable_items || [],
    time_slabs: initial.time_slabs || []
  };
  var errors = [];
  var dirty = false;
  var counter = 0;
  var ready = false;   // no reveal motion while the page first fills

  function $(selector, scope) { return (scope || root).querySelector(selector); }
  function $$(selector, scope) { return [].slice.call((scope || root).querySelectorAll(selector)); }
  function esc(text) {
    return String(text == null ? '' : text).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function copy(value) { return JSON.parse(JSON.stringify(value)); }
  function newKey(prefix) { counter += 1; return prefix + 'n' + counter; }
  var PLACES = (parseInt(document.body.dataset.moneyPlaces, 10) || 3);   /* the company's decimals (CR1) */
  function money(value) { var n = parseFloat(value); return isNaN(n) ? '—' : n.toFixed(PLACES); }
  function blank(value) { return value == null || String(value).trim() === ''; }

  /* Show a block; a short fade only when it was hidden, so a show/hide reads as one. */
  function reveal(el, show) {
    if (!el) return;
    var was = el.hidden;
    el.hidden = !show;
    if (show && was && ready) {
      el.classList.remove('scr-package-reveal');
      void el.offsetWidth;
      el.classList.add('scr-package-reveal');
    }
  }

  // -- Dates and times ---------------------------------------------------------------

  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function toIso(d) { return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()); }
  function fromIso(iso) { var p = (iso || '').split('-'); return p.length === 3 ? new Date(+p[0], +p[1] - 1, +p[2]) : null; }
  function dateLabel(iso) { var d = fromIso(iso); return d ? d.getDate() + ' ' + MONTHS[d.getMonth()] + ' ' + d.getFullYear() : '—'; }

  function picker(el, onChange) {
    if (typeof flatpickr === 'undefined') return;
    if (!el._flatpickr) flatpickr(el, { dateFormat: 'd M Y', allowInput: true });
    if (onChange) el._flatpickr.config.onChange.push(onChange);
  }
  function isoOf(el) {
    var fp = el && el._flatpickr;
    if (fp) return fp.selectedDates.length ? toIso(fp.selectedDates[0]) : '';
    return el ? el.value.trim() : '';
  }
  function setIso(el, iso) {
    if (!el) return;
    if (el._flatpickr) { if (iso) el._flatpickr.setDate(iso, false, 'Y-m-d'); else el._flatpickr.clear(false); }
    else el.value = iso || '';
  }
  function timePicker(el) {
    if (typeof flatpickr === 'undefined' || el._flatpickr) return;
    flatpickr(el, { enableTime: true, noCalendar: true, dateFormat: 'H:i', time_24hr: true,
                    allowInput: true, minuteIncrement: 1, disableMobile: true });
  }
  function hhmm(value) { var v = (value || '').trim(); return /^\d:\d\d$/.test(v) ? '0' + v : v; }
  function setTime(el, value) {
    if (el._flatpickr) { if (value) el._flatpickr.setDate(value, false, 'H:i'); else el._flatpickr.clear(false); }
    el.value = value || '';
  }

  // -- Static fields -------------------------------------------------------------

  var company = $('[data-package-field="company"]');
  var packageCode = $('[data-package-field="package_code"]');
  var packageName = $('[data-package-field="package_name"]');
  var status = $('[data-package-field="is_active"]');
  var branchMulti = $('[data-package-branches]');
  var location = $('[data-package-field="location"]');
  var scopeAll = $('[data-package-scope-all]');
  var scopeLabel = $('[data-package-scope-label]');
  var band = $('[data-package-band]');
  var validFrom = $('[data-package-date="valid_from"]');
  var validTo = $('[data-package-date="valid_to"]');
  var promotionFor = $('[data-package-field="promotion_for"]');
  var lowerValue = $('[data-package-field="lower_value"]');
  var upperValue = $('[data-package-field="upper_value"]');
  var promotionType = $('[data-package-field="promotion_type"]');
  var timeSlabToggle = $('[data-package-field="time_slab_applicable"]');
  var freeItemToggle = $('[data-package-field="free_item_selectable"]');
  var freeItemWrap = $('[data-package-free-selectable-wrap]');
  var discountsToggle = $('[data-package-field="include_regular_discounts"]');
  var mandatoryToggle = $('[data-package-field="all_items_mandatory"]');
  var mandatoryWrap = $('[data-package-mandatory-wrap]');
  var selectableCount = $('[data-package-field="free_items_selectable_count"]');
  var selectableCard = $('[data-package-selectable-card]');
  var timeSlabsCard = $('[data-package-time-slabs-card]');

  function level() { var on = $('[data-package-field="level"]:checked'); return on ? on.value : ''; }
  function isQuantity() { return promotionType.value === 'quantity'; }
  function freeRows() { return state.items.filter(function (r) { return r.is_free; }); }
  function toggledOn(el) { return el ? el.classList.contains('is-on') : false; }
  function setToggle(el, on) { if (el) el.classList.toggle('is-on', !!on); showToggleState(el); }
  /* The switch says what it is: aria-checked for screen readers, On / Off beside it. */
  function showToggleState(el) {
    if (!el) return;
    var on = toggledOn(el);
    el.setAttribute('aria-checked', on ? 'true' : 'false');
    var label = el.parentNode.querySelector('[data-toggle-state]');
    if (label) label.textContent = on ? 'On' : 'Off';
  }

  /* What the value column means, by promotion type. */
  var ITEM_VALUE = { amount: 'Discount (AED)', percentage: 'Discount (%)', package_price: 'Package Price (AED)' };
  function itemValueLabel() { return ITEM_VALUE[promotionType.value] || 'Value'; }

  /* The band in words, beside the two numbers: "A rental of 2 to 5 vehicles". */
  function showBand() {
    var lo = lowerValue.value.trim(), hi = upperValue.value.trim();
    var forWhat = promotionFor.value;
    lowerValue.placeholder = upperValue.placeholder = forWhat === 'quantity' ? 'e.g. 2' : (0).toFixed(PLACES);
    if (!forWhat || lo === '' || hi === '') { band.textContent = 'Choose Promotion For and the band.'; return; }
    var a = +lo, b = +hi;
    if (isNaN(a) || isNaN(b)) { band.textContent = 'Enter numbers for the band.'; return; }
    // One element: the cell is a flex row, which would drop the spaces between bare pieces.
    band.innerHTML = '<span>' + (forWhat === 'quantity'
      ? 'A rental of <b>' + esc(String(a)) + (a === b ? '' : ' to ' + esc(String(b))) + '</b> vehicle' + (b === 1 ? '' : 's')
      : 'A rental of <b>AED ' + esc(money(lo)) + (a === b ? '' : ' to ' + esc(money(hi))) + '</b>') + '</span>';
  }

  // -- Branches (Branch Wise) ------------------------------------------------------

  /* The company's branches only. A system user changing the company drops the
     ticks that no longer belong -- same rule as the Fare page. */
  function branchChoices() {
    var companyId = company ? company.value : '';
    return options.branches.filter(function (b) { return !companyId || String(b.company) === String(companyId); });
  }
  function chosenBranches() {
    return Multi ? Multi.values(branchMulti).map(Number) : [];
  }
  function fillBranches(chosen) {
    if (!Multi) return;
    Multi.init(branchMulti);
    Multi.setOptions(branchMulti, branchChoices(), chosen);
  }

  function fillStatic() {
    if (company) company.value = initial.company || '';
    packageCode.value = initial.package_code || '';
    packageName.value = initial.package_name || '';
    status.value = initial.is_active === false ? '0' : '1';
    $$('[data-package-field="level"]').forEach(function (r) { r.checked = r.value === initial.level; });
    fillBranches(initial.branches || []);
    location.value = initial.location || '';
    setIso(validFrom, initial.valid_from);
    setIso(validTo, initial.valid_to);
    promotionFor.value = initial.promotion_for || '';
    // A vehicle count is a whole number: "2", not the stored "2.000".
    var whole = function (v) { return initial.promotion_for === 'quantity' && v ? String(+v) : (v || ''); };
    lowerValue.value = whole(initial.lower_value);
    upperValue.value = whole(initial.upper_value);
    promotionType.value = initial.promotion_type || '';
    promotionType.dataset.prev = promotionType.value;
    setToggle(timeSlabToggle, initial.time_slab_applicable);
    setToggle(freeItemToggle, initial.free_item_selectable);
    setToggle(discountsToggle, initial.include_regular_discounts);
    setToggle(mandatoryToggle, initial.all_items_mandatory);
    selectableCount.value = initial.free_items_selectable_count == null ? '' : String(initial.free_items_selectable_count);
    showLevel();
    showRuleFields();
    showBand();
  }

  /* One cell holds the scope for every level, so the row never changes shape. */
  function showLevel() {
    var l = level();
    scopeAll.hidden = l === 'branch' || l === 'location';
    branchMulti.hidden = l !== 'branch';
    location.hidden = l !== 'location';
    scopeLabel.innerHTML = l === 'branch' ? 'Branches<span class="scr-required">*</span>'
      : l === 'location' ? 'Location<span class="scr-required">*</span>' : 'Applies To';
  }

  /* Everything that depends on Promotion Type and the three switches. */
  function showRuleFields() {
    var quantity = isQuantity();
    var freeOn = quantity && toggledOn(freeItemToggle);
    // Reserved, not hidden: the cells before it stay where they are.
    freeItemWrap.classList.toggle('scr-is-reserved', !quantity);
    freeItemToggle.disabled = !quantity || !canSave;
    [timeSlabToggle, freeItemToggle, discountsToggle, mandatoryToggle].forEach(showToggleState);
    reveal(mandatoryWrap, quantity && freeRows().length > 0);
    reveal(selectableCard, freeOn);
    reveal(timeSlabsCard, toggledOn(timeSlabToggle));
    renderItems();
    renderSelectable();
    renderSlabs();
  }

  function rowsFor(list) {
    var quantity = isQuantity();
    if (list === 'items') {
      return state.items.map(function (r) {
        var free = quantity && r.is_free;
        return { key: r.key, id: r.id, vehicle_type: r.vehicle_type, package_minutes: r.package_minutes,
                 is_free: free, value: free || !quantity ? (blank(r.value) ? null : String(r.value).trim()) : null };
      });
    }
    return state[list];
  }

  function collect() {
    var quantity = isQuantity();
    var freeOn = quantity && toggledOn(freeItemToggle);
    var slabOn = toggledOn(timeSlabToggle);
    var count = selectableCount.value.trim();
    return {
      pk: initial.pk,
      company: company ? company.value : initial.company,
      package_code: packageCode.value.trim(), package_name: packageName.value.trim(),
      level: level(),
      branches: level() === 'branch' ? chosenBranches() : [],
      location: level() === 'location' && location.value ? +location.value : null,
      valid_from: isoOf(validFrom), valid_to: isoOf(validTo),
      is_active: status.value === '1',
      promotion_for: promotionFor.value,
      lower_value: lowerValue.value.trim(), upper_value: upperValue.value.trim(),
      promotion_type: promotionType.value,
      include_regular_discounts: toggledOn(discountsToggle),
      all_items_mandatory: quantity && freeRows().length > 0 && toggledOn(mandatoryToggle),
      time_slab_applicable: slabOn,
      free_item_selectable: freeOn,
      free_items_selectable_count: freeOn && count ? +count : null,
      items: rowsFor('items'),
      selectable_items: freeOn ? rowsFor('selectable_items') : [],
      time_slabs: slabOn ? rowsFor('time_slabs') : []
    };
  }

  // -- Grids -------------------------------------------------------------------------

  var EDIT_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20h4l10-10a2.1 2.1 0 0 0-3-3L5 17z"></path></svg>';
  var DELETE_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2m3 0-1 13a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1L6 7h12"></path></svg>';

  function vehicleName(id) { return VEHICLE_NAME[id] || 'Vehicle type #' + id; }
  function actions(kind, row, what) {
    if (!canSave) return '';
    var name = esc(vehicleName(row.vehicle_type) + ' ' + (row.package_minutes ? row.package_minutes + ' min' : ''));
    return '<td><div class="scr-fare-actions">' +
      '<button type="button" class="scr-icon-btn scr-icon-btn-edit" aria-label="Edit ' + (what ? esc(what) : name) + '" title="Edit" data-' + kind + '-edit="' + esc(row.key) + '">' + EDIT_ICON + '</button>' +
      '<button type="button" class="scr-icon-btn scr-icon-btn-danger" aria-label="Delete ' + (what ? esc(what) : name) + '" title="Delete" data-' + kind + '-delete="' + esc(row.key) + '">' + DELETE_ICON + '</button>' +
      '</div></td>';
  }
  function errorKeys() {
    var keys = {};
    errors.forEach(function (e) { if (e.key) keys[e.key] = true; });
    return keys;
  }
  function table(head, body) {
    return '<div class="scr-table-scroll scr-sb scr-fare-table"><table><thead><tr>' + head +
      (canSave ? '<th><span class="scr-package-sr">Actions</span></th>' : '') +
      '</tr></thead><tbody>' + body + '</tbody></table></div>';
  }
  function setCount(selector, text) { var el = $(selector); if (el) el.textContent = text; }

  function renderItems() {
    var host = $('[data-package-items]');
    var quantity = isQuantity();
    var free = freeRows().length;
    setCount('[data-package-items-count]', !state.items.length ? ''
      : quantity && free ? (state.items.length - free) + ' + ' + free + ' free' : String(state.items.length));
    if (!state.items.length) {
      host.innerHTML = '<div class="scr-fare-empty">No promotion items yet.</div>';
      return;
    }
    var bad = errorKeys();
    var valueHead = quantity ? 'Free Quantity' : itemValueLabel();
    host.innerHTML = table(
      '<th>Vehicle Type</th><th>Fare Package</th><th class="scr-fare-num">' + esc(valueHead) + '</th>' +
      (quantity ? '<th class="scr-package-free-col">Free</th>' : ''),
      state.items.map(function (row) {
        var isFree = quantity && row.is_free;
        var value;
        if (quantity) value = isFree ? esc(String(+row.value || row.value || '—')) : '<span class="scr-package-muted" aria-label="None">—</span>';
        else if (!promotionType.value) value = blank(row.value) ? '<span class="scr-package-muted">—</span>' : money(row.value);
        else value = blank(row.value) ? '<span class="scr-fare-warn">Enter a value</span>' : money(row.value);
        return '<tr' + (bad[row.key] ? ' class="is-error"' : '') + '>' +
          '<td>' + esc(vehicleName(row.vehicle_type)) + '</td>' +
          '<td>' + esc(row.package_minutes) + ' min</td>' +
          '<td class="scr-fare-num">' + value + '</td>' +
          (quantity ? '<td class="scr-package-free-col">' + (isFree ? '<span class="scr-badge scr-badge-free">Free</span>' : '') + '</td>' : '') +
          actions('item', row) + '</tr>';
      }).join(''));
  }

  function renderSelectable() {
    var host = $('[data-package-selectable]');
    var n = state.selectable_items.length;
    setCount('[data-package-selectable-count]', n ? String(n) : '');
    selectableCount.dataset.max = String(n);
    if (!n) {
      host.innerHTML = '<div class="scr-fare-empty">No selectable items yet.</div>';
      return;
    }
    var bad = errorKeys();
    host.innerHTML = table('<th>Vehicle Type</th><th>Fare Package</th>',
      state.selectable_items.map(function (row) {
        return '<tr' + (bad[row.key] ? ' class="is-error"' : '') + '>' +
          '<td>' + esc(vehicleName(row.vehicle_type)) + '</td>' +
          '<td>' + esc(row.package_minutes) + ' min</td>' +
          actions('selectable', row) + '</tr>';
      }).join(''));
  }

  function renderSlabs() {
    var host = $('[data-package-time-slabs]');
    setCount('[data-package-slabs-count]', state.time_slabs.length ? String(state.time_slabs.length) : '');
    if (!state.time_slabs.length) {
      host.innerHTML = '<div class="scr-fare-empty">No time slabs yet.</div>';
      return;
    }
    var bad = errorKeys();
    host.innerHTML = table('<th>Date</th><th>Day</th><th>From</th><th>To</th>',
      state.time_slabs.map(function (row, i) {
        var date = row.date_mode === 'specific_date' ? dateLabel(row.specific_date) : 'All Dates';
        return '<tr' + (bad[row.key] ? ' class="is-error"' : '') + '>' +
          '<td>' + esc(date) + '</td>' +
          '<td>' + esc(DAY_LABEL[row.day] || row.day) + '</td>' +
          '<td class="scr-package-time">' + esc(row.from) + '</td>' +
          '<td class="scr-package-time">' + esc(row.to) + '</td>' +
          actions('slab', row, 'time slab ' + (i + 1)) + '</tr>';
      }).join(''));
  }

  // -- Number fields ---------------------------------------------------------------

  function cleanNumber(el) {
    var v = el.value;
    if (el.dataset.num === 'whole') {
      v = v.replace(/\D/g, '').replace(/^0+(?=\d)/, '');
    } else {
      v = v.replace(/[^\d.]/g, '');
      var dot = v.indexOf('.');
      if (dot !== -1) v = v.slice(0, dot + 1) + v.slice(dot + 1).replace(/\./g, '').slice(0, 3);
      v = v.replace(/^0+(?=\d)/, '');
      if (v.charAt(0) === '.') v = '0' + v;
    }
    if (v !== el.value) el.value = v;
  }

  function numberProblem(el) {
    var v = el.value.trim();
    if (!v) return 'Required.';
    if (el.dataset.num === 'whole') {
      var n = +v, lo = +(el.dataset.min || 1);
      var hi = el.dataset.max === undefined || el.dataset.max === '' ? null : +el.dataset.max;
      if (hi !== null && hi < lo) return 'Add a selectable item first.';
      if (n < lo || (hi !== null && n > hi)) return hi !== null ? 'Enter a whole number from ' + lo + ' to ' + hi + '.' : 'Enter a whole number of ' + lo + ' or more.';
      return '';
    }
    var amount = parseFloat(v);
    if (isNaN(amount)) return 'Enter an amount, such as 50.00.';
    if (amount > MAX_MONEY) return 'That amount is too large.';
    return '';
  }

  function markNumber(el, problem) {
    var field = el.closest('.scr-field');
    var note = field && field.querySelector('.scr-fare-field-error');
    el.classList.toggle('is-invalid', !!problem);
    el.setAttribute('aria-invalid', problem ? 'true' : 'false');
    if (problem && field && !note) {
      note = document.createElement('div');
      note.className = 'scr-fare-field-error';
      note.id = (el.id || 'package-field') + '-error';
      field.appendChild(note);
    }
    if (note) {
      if (problem) { note.textContent = problem; el.setAttribute('aria-describedby', note.id); }
      else { note.remove(); el.removeAttribute('aria-describedby'); }
    }
  }

  function checkNumber(el) {
    var problem = el.disabled ? '' : numberProblem(el);
    if (!problem && el.dataset.num === 'money' && el.value.trim()) {
      var tidy = parseFloat(el.value).toFixed(PLACES);
      if (tidy !== el.value) el.value = tidy;
    }
    markNumber(el, problem);
    return !problem;
  }

  function checkNumbers(scope) {
    return $$('[data-num]', scope).filter(function (el) { return !el.disabled && el.offsetParent !== null && !checkNumber(el); }).length;
  }

  document.addEventListener('input', function (e) {
    var el = e.target;
    if (!el.dataset || !el.dataset.num) return;
    cleanNumber(el);
    if (el.classList.contains('is-invalid') && !numberProblem(el)) markNumber(el, '');
  }, true);
  document.addEventListener('focusin', function (e) {
    var el = e.target;
    if (el.dataset && el.dataset.num && !el.readOnly) setTimeout(function () { el.select(); }, 0);
  });

  function changed() { dirty = true; }

  // -- Fare picker -------------------------------------------------------------------
  /* A row picks an existing fare: only the fares of the package's company, in
     force within its dates, at its scope -- a company fare always; a branch
     fare when the package is Company Wise, shares at least one of the
     package's branches (Branch Wise), or covers a branch in its location
     (Location Wise). package_services.fits_scope re-checks on save.
     Vehicle Type comes first and narrows the Fare Package list; picking a
     Fare Package directly fills its Vehicle Type. */
  var FARES = options.fares || [];

  function fareFits(f) {
    var companyId = company ? company.value : '';
    if (companyId && String(f.company) !== String(companyId)) return false;
    var from = isoOf(validFrom), to = isoOf(validTo);
    if (from && f.valid_to < from) return false;
    if (to && f.valid_from > to) return false;
    var lvl = level();
    if (f.level === 'company' || !lvl || lvl === 'company') return true;
    if (lvl === 'branch') {
      return chosenBranches().some(function (id) { return f.branches.indexOf(id) !== -1; });
    }
    return !!location.value && f.locations.indexOf(+location.value) !== -1;
  }
  function fareSub(f) {
    var scope = f.level === 'company' ? 'Company'
      : f.branches.length === 1 ? (BRANCH_NAME[f.branches[0]] || '1 branch') : f.branches.length + ' branches';
    return dateLabel(f.valid_from) + ' – ' + dateLabel(f.valid_to) + ' · ' + scope;
  }

  var itemBox = document.querySelector('[data-scr-modal="package-item"]');
  var itemVehicleType = itemBox.querySelector('[data-item-vehicle-type]');
  var itemPackage = itemBox.querySelector('[data-item-package]');
  var itemFreeWrap = itemBox.querySelector('[data-item-free-wrap]');
  var itemFree = itemBox.querySelector('[data-item-free]');
  var itemValue = itemBox.querySelector('[data-item-value]');
  var itemValueWrap = itemBox.querySelector('[data-item-value-wrap]');
  var itemErrors = itemBox.querySelector('[data-item-errors]');
  var fareHelp = itemBox.querySelector('[data-fare-picker-help]');
  var fareInput = itemBox.querySelector('[data-fare-picker-input]');
  var fareList = itemBox.querySelector('[data-fare-picker-list]');
  var shown = [], active = -1;

  /* Vehicle types with at least one fitting fare, plus the row's own. */
  function fillVehicleTypes(keep) {
    var fitting = {};
    FARES.filter(fareFits).forEach(function (f) { fitting[f.vehicle_type] = true; });
    if (keep) fitting[keep] = true;
    var types = options.vehicle_types.filter(function (v) { return fitting[v.id]; });
    itemVehicleType.innerHTML = '<option value="">' + (types.length ? 'Select vehicle type' : 'No fare in force') + '</option>' +
      types.map(function (v) { return '<option value="' + v.id + '">' + esc(v.name) + '</option>'; }).join('');
    itemVehicleType.value = keep ? String(keep) : '';
    fareHelp.textContent = types.length
      ? 'Fares in force within the package\'s dates, at its scope.'
      : 'No fare is in force for these dates and scope. Add it in Fare Entry first.';
  }

  function fareLabel(f) {
    return itemVehicleType.value ? f.package_minutes + ' min' : f.vehicle_type_name + ' · ' + f.package_minutes + ' min';
  }
  function fareMatches(query) {
    var words = query.toLowerCase().split(/\s+/).filter(Boolean);
    var type = itemVehicleType.value;
    return FARES.filter(fareFits).filter(function (f) {
      if (type && String(f.vehicle_type) !== type) return false;
      var text = (f.vehicle_type_name + ' ' + f.package_minutes + ' min ' + fareSub(f)).toLowerCase();
      return words.every(function (w) { return text.indexOf(w) !== -1; });
    });
  }
  function closeFares() { fareList.hidden = true; fareInput.setAttribute('aria-expanded', 'false'); fareInput.removeAttribute('aria-activedescendant'); active = -1; }
  function renderFares() {
    // The input shows the pick ("60 min"); while it still does, list every fare.
    var query = itemPackage.value ? '' : fareInput.value;
    shown = fareMatches(query).slice(0, 40);
    fareList.innerHTML = '';
    if (!shown.length) {
      var empty = document.createElement('div');
      empty.className = 'scr-combo-empty';
      empty.textContent = FARES.filter(fareFits).length ? 'No fare package matches.' : 'No fare in force for these dates and scope. Add it in Fare Entry first.';
      fareList.appendChild(empty);
    }
    shown.forEach(function (f, i) {
      var item = document.createElement('div');
      item.className = 'scr-combo-item' + (i === active ? ' is-active' : '');
      item.id = 'item-fare-opt-' + i;
      item.setAttribute('role', 'option');
      item.setAttribute('aria-selected', i === active ? 'true' : 'false');
      item.dataset.index = i;
      item.innerHTML = '<span class="scr-combo-item-main">' + esc(fareLabel(f)) + '</span>' +
        '<span class="scr-combo-item-sub">' + esc(fareSub(f)) + '</span>';
      fareList.appendChild(item);
    });
    if (active >= 0) fareInput.setAttribute('aria-activedescendant', 'item-fare-opt-' + active);
    fareList.hidden = false;
    fareInput.setAttribute('aria-expanded', 'true');
  }
  function setFare(vehicleType, minutes) {
    if (vehicleType && String(itemVehicleType.value) !== String(vehicleType)) {
      if (!itemVehicleType.querySelector('option[value="' + vehicleType + '"]')) fillVehicleTypes(vehicleType);
      itemVehicleType.value = String(vehicleType);
    }
    itemPackage.value = minutes || '';
    fareInput.value = minutes ? minutes + ' min' : '';
    fareInput.classList.remove('is-invalid');
    itemVehicleType.classList.remove('is-invalid');
    closeFares();
  }
  fareInput.addEventListener('focus', renderFares);
  fareInput.addEventListener('input', function () {
    itemPackage.value = '';                // typing undoes the pick until a fare is chosen
    active = -1;
    renderFares();
  });
  fareInput.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (fareList.hidden) renderFares();
      active = Math.max(0, Math.min(shown.length - 1, active + (e.key === 'ArrowDown' ? 1 : -1)));
      renderFares();
    } else if (e.key === 'Enter') {
      e.preventDefault();
      var f = shown[active >= 0 ? active : 0];
      if (f && !fareList.hidden) setFare(f.vehicle_type, f.package_minutes);
    } else if (e.key === 'Escape' && !fareList.hidden) {
      e.preventDefault();
      e.stopPropagation();                 // closes the list, not the dialog
      closeFares();
    }
  });
  fareList.addEventListener('mousedown', function (e) {
    var item = e.target.closest('.scr-combo-item');
    if (!item) return;
    e.preventDefault();                    // keep focus in the input
    var f = shown[+item.dataset.index];
    setFare(f.vehicle_type, f.package_minutes);
  });
  fareInput.addEventListener('blur', function () { setTimeout(closeFares, 120); });

  /* A new vehicle type keeps the fare package only if that type has it too. */
  itemVehicleType.addEventListener('change', function () {
    itemVehicleType.classList.remove('is-invalid');
    var type = itemVehicleType.value, minutes = itemPackage.value;
    var still = type && minutes && FARES.filter(fareFits).some(function (f) {
      return String(f.vehicle_type) === type && String(f.package_minutes) === String(minutes);
    });
    if (!still) { itemPackage.value = ''; fareInput.value = ''; }
    fareInput.placeholder = type ? 'Search minutes' : 'Search vehicle type or minutes';
  });

  // -- Item dialog (Promotion Items and Free Item Selectable) ---------------------------

  var itemDialog = null;      // { list: 'items'|'selectable_items', key }

  /* Value: hidden for a paid Quantity row and for a selectable row; the free
     quantity (whole, 1 or more) on a free row; the type's amount otherwise. */
  function showItemValue() {
    var list = itemDialog.list;
    var free = list === 'items' && isQuantity() && itemFree.checked;
    var show = list === 'items' && (!isQuantity() || free);
    reveal(itemValueWrap, show);
    itemValue.disabled = !show;
    itemBox.querySelector('[data-item-value-label]').textContent = free ? 'Free Quantity' : itemValueLabel();
    itemValue.dataset.num = free ? 'whole' : 'money';
    itemValue.dataset.min = free ? '1' : '';
    itemValue.inputMode = free ? 'numeric' : 'decimal';
    itemValue.maxLength = free ? 4 : 14;
    itemValue.placeholder = free ? 'e.g. 1' : (0).toFixed(PLACES);
    markNumber(itemValue, '');
  }

  function openItem(list, key) {
    var existing = key && state[list].filter(function (r) { return r.key === key; })[0];
    var row = existing ? copy(existing) : { key: newKey(list === 'items' ? 'i' : 's'), id: null, vehicle_type: '', package_minutes: '', value: '', is_free: false };
    itemDialog = { list: list, key: row.key };
    var quantity = isQuantity();
    itemBox.querySelector('[data-item-title]').textContent = (existing ? 'Edit ' : 'Add ') +
      (list === 'items' ? 'promotion item' : 'selectable item');
    itemBox.querySelector('[data-item-save]').textContent = 'Save item';
    fillVehicleTypes(row.vehicle_type);
    setFare(row.vehicle_type, row.package_minutes);
    fareInput.placeholder = row.vehicle_type ? 'Search minutes' : 'Search vehicle type or minutes';
    itemFreeWrap.hidden = !(list === 'items' && quantity);
    itemFree.checked = list === 'items' && quantity && !!row.is_free;
    showItemValue();
    itemValue.value = blank(row.value) ? '' : (itemFree.checked ? String(+row.value || row.value) : row.value);
    itemErrors.hidden = true;
    itemErrors.innerHTML = '';
    Crud.open('package-item');
    itemVehicleType.focus();
  }

  itemFree.addEventListener('change', function () { itemValue.value = ''; showItemValue(); });

  function saveItem() {
    var problems = [];
    var bad = checkNumbers(itemBox);
    if (!itemVehicleType.value) { itemVehicleType.classList.add('is-invalid'); bad = true; }
    if (!itemPackage.value) { fareInput.classList.add('is-invalid'); bad = true; }
    if (bad) problems.push('Fix the highlighted fields.');
    var list = itemDialog.list;
    var free = list === 'items' && isQuantity() && itemFree.checked;
    var row = {
      key: itemDialog.key,
      id: (state[list].filter(function (r) { return r.key === itemDialog.key; })[0] || {}).id || null,
      vehicle_type: +itemVehicleType.value, package_minutes: +itemPackage.value
    };
    if (list === 'items') {
      row.is_free = free;
      row.value = itemValueWrap.hidden ? null : itemValue.value.trim();
    }
    if (!bad) {
      var twin = state[list].some(function (r) {
        return r.key !== row.key && r.vehicle_type === row.vehicle_type && r.package_minutes === row.package_minutes &&
          (list !== 'items' || !!r.is_free === !!row.is_free);
      });
      if (twin) {
        problems.push(list === 'items'
          ? 'This vehicle type and fare package is already a ' + (free ? 'free' : 'paid') + ' row.'
          : 'This vehicle type and fare package is already in the list.');
      }
    }
    if (problems.length) {
      itemErrors.innerHTML = problems.map(function (p) { return '<li class="scr-msg-item">' + esc(p) + '</li>'; }).join('');
      itemErrors.hidden = false;
      return;
    }
    var rows = copy(state[list]);
    var at = rows.map(function (r) { return r.key; }).indexOf(row.key);
    if (at === -1) rows.push(row); else rows[at] = row;
    state[list] = rows;
    Crud.close('package-item');
    showRuleFields();
    changed();
  }

  // -- Time slab dialog -------------------------------------------------------------

  var slabDialog = null;
  var slabBox = document.querySelector('[data-scr-modal="package-slab"]');
  var slabDateWrap = slabBox.querySelector('[data-slab-date-wrap]');
  var slabDate = slabBox.querySelector('[data-slab-date]');
  var slabDay = slabBox.querySelector('[data-slab-day]');
  var slabFrom = slabBox.querySelector('[data-slab-from]');
  var slabTo = slabBox.querySelector('[data-slab-to]');
  var slabErrors = slabBox.querySelector('[data-slab-errors]');
  [slabFrom, slabTo].forEach(timePicker);
  picker(slabDate);

  /* Specific Date keeps its cell either way, so the radios never jump. */
  function showSlabDateMode() {
    var on = slabBox.querySelector('[data-slab-date-mode]:checked');
    var specific = !!on && on.value === 'specific_date';
    slabDateWrap.classList.toggle('scr-is-reserved', !specific);
    slabDate.disabled = !specific;
  }

  function openSlab(key) {
    var existing = key && state.time_slabs.filter(function (r) { return r.key === key; })[0];
    var row = existing ? copy(existing) : {
      key: newKey('t'), id: null, date_mode: 'all_dates', specific_date: '', day: 'all_days', from: '', to: ''
    };
    slabDialog = { key: row.key };
    slabBox.querySelector('[data-slab-title]').textContent = (existing ? 'Edit' : 'Add') + ' time slab';
    $$('[data-slab-date-mode]', slabBox).forEach(function (r) { r.checked = r.value === row.date_mode; });
    setIso(slabDate, row.specific_date);
    slabDay.value = row.day || 'all_days';
    setTime(slabFrom, row.from);
    setTime(slabTo, row.to === '24:00' ? '00:00' : row.to);
    [slabDate, slabFrom, slabTo].forEach(function (el) { el.classList.remove('is-invalid'); });
    slabErrors.hidden = true;
    slabErrors.innerHTML = '';
    showSlabDateMode();
    Crud.open('package-slab');
    slabBox.querySelector('[data-slab-date-mode]:checked').focus();
  }

  function saveSlab() {
    var dateMode = (slabBox.querySelector('[data-slab-date-mode]:checked') || {}).value || 'all_dates';
    var specificDate = dateMode === 'specific_date' ? isoOf(slabDate) : '';
    var from = hhmm(slabFrom.value), to = hhmm(slabTo.value);
    var problems = [];
    var dateBad = dateMode === 'specific_date' && !specificDate;
    var fromBad = !/^\d\d:\d\d$/.test(from), toBad = !/^\d\d:\d\d$/.test(to);
    slabDate.classList.toggle('is-invalid', dateBad);
    slabFrom.classList.toggle('is-invalid', fromBad);
    slabTo.classList.toggle('is-invalid', toBad);
    if (dateBad) problems.push('Pick the specific date.');
    if (fromBad || toBad) problems.push('Enter From and To as HH:MM.');
    else if (to <= from) { slabTo.classList.add('is-invalid'); problems.push('To must be after From.'); }
    if (problems.length) {
      slabErrors.innerHTML = problems.map(function (p) { return '<li class="scr-msg-item">' + esc(p) + '</li>'; }).join('');
      slabErrors.hidden = false;
      return;
    }
    var existing = state.time_slabs.filter(function (r) { return r.key === slabDialog.key; })[0];
    var row = {
      key: slabDialog.key, id: existing ? existing.id : null, date_mode: dateMode, specific_date: specificDate,
      day: slabDay.value, from: from, to: to
    };
    var rows = copy(state.time_slabs);
    var at = rows.map(function (r) { return r.key; }).indexOf(row.key);
    if (at === -1) rows.push(row); else rows[at] = row;
    state.time_slabs = rows;
    Crud.close('package-slab');
    renderSlabs();
    changed();
  }

  // -- Banner ------------------------------------------------------------------------

  function renderBanner() {
    var host = document.querySelector('[data-package-banner]');
    if (!errors.length) { host.innerHTML = ''; return; }
    host.innerHTML = '<ul class="scr-fare-banner is-error"><li class="scr-fare-banner-title">' +
      (errors.length === 1 ? 'This package can\'t be saved yet' : errors.length + ' things stop this package from saving') + '</li>' +
      errors.map(function (e) {
        return '<li>' + (e.field ? '<span class="scr-msg-field">' + esc(e.field) + '</span> ' : '') + esc(e.message) + '</li>';
      }).join('') + '</ul>';
  }

  // -- Save --------------------------------------------------------------------------

  function save(button) {
    checkNumbers(root);
    button.disabled = true;
    Crud.post(root.dataset.saveUrl, collect()).then(function (result) {
      button.disabled = false;
      var body = result.body || {};
      if (body.ok) {
        dirty = false;
        Crud.toastAfterReload(body.message);
        window.location.href = root.dataset.listUrl;
        return;
      }
      errors = body.errors || [{ field: '', message: 'Something went wrong.' }];
      renderBanner();
      renderItems(); renderSelectable(); renderSlabs();      // rows named by key are marked
      if (result.status === 404) {
        Crud.showMessages({ title: 'This package no longer exists', items: errors });
      } else if (result.status === 403) {
        Crud.showMessages({ title: 'Not allowed', items: errors });
      } else {
        Crud.showMessages({ title: 'Please fix the following',
                            subtitle: errors.length + ' thing' + (errors.length === 1 ? ' needs' : 's need') + ' attention',
                            items: errors });
      }
    });
  }

  // -- Promotion Type ------------------------------------------------------------------

  /* Leaving Quantity drops its free rows -- they mean nothing for an amount,
     a percentage or a package price. Ask first; Cancel keeps Quantity. */
  function promotionTypeChanged() {
    var next = promotionType.value, prev = promotionType.dataset.prev || '';
    var free = freeRows().length;
    if (prev === 'quantity' && next !== 'quantity' && free) {
      promotionType.value = 'quantity';
      Crud.confirmThen({
        title: 'Change Promotion Type to ' + (PROMOTION_LABEL[next] || 'none') + '?', subtitle: 'Package',
        body: free === 1 ? 'The free row in Promotion Items applies to Quantity only, and will be removed.'
                         : 'The ' + free + ' free rows in Promotion Items apply to Quantity only, and will be removed.',
        action: 'Change'
      }, function () {
        promotionType.value = next;
        promotionType.dataset.prev = next;
        state.items = state.items.filter(function (r) { return !r.is_free; });
        showRuleFields();
        changed();
      });
      return;
    }
    promotionType.dataset.prev = next;
    showRuleFields();
  }

  // -- Events ------------------------------------------------------------------------

  function remove(list, key) {
    state[list] = state[list].filter(function (r) { return r.key !== key; });
    showRuleFields();
    changed();
  }

  root.addEventListener('click', function (e) {
    var t = e.target, hit;
    if (t.closest('[data-package-add-item]')) { openItem('items', null); return; }
    if (t.closest('[data-package-add-selectable]')) { openItem('selectable_items', null); return; }
    if (t.closest('[data-package-add-slab]')) { openSlab(null); return; }
    if ((hit = t.closest('[data-item-edit]'))) { openItem('items', hit.dataset.itemEdit); return; }
    if ((hit = t.closest('[data-item-delete]'))) { remove('items', hit.dataset.itemDelete); return; }
    if ((hit = t.closest('[data-selectable-edit]'))) { openItem('selectable_items', hit.dataset.selectableEdit); return; }
    if ((hit = t.closest('[data-selectable-delete]'))) { remove('selectable_items', hit.dataset.selectableDelete); return; }
    if ((hit = t.closest('[data-slab-edit]'))) { openSlab(hit.dataset.slabEdit); return; }
    if ((hit = t.closest('[data-slab-delete]'))) { remove('time_slabs', hit.dataset.slabDelete); return; }
    var saveButton = t.closest('[data-package-save]');
    if (saveButton) { save(saveButton); return; }
    var cancel = t.closest('[data-package-cancel]');
    if (cancel && dirty) {
      e.preventDefault();
      Crud.confirmThen({ title: 'Discard your changes?', subtitle: 'Package',
                         body: 'Nothing you changed on this page has been saved.', action: 'Discard' },
        function () { dirty = false; window.location.href = cancel.href; });
    }
  });

  root.addEventListener('change', function (e) {
    var t = e.target;
    if (t === company) fillBranches();
    if (t.dataset.packageField === 'level') showLevel();
    if (t === promotionType) promotionTypeChanged();
    changed();
  });

  itemBox.querySelector('[data-item-save]').addEventListener('click', saveItem);
  slabBox.querySelector('[data-slab-save]').addEventListener('click', saveSlab);
  $$('[data-slab-date-mode]', slabBox).forEach(function (r) { r.addEventListener('change', showSlabDateMode); });
  [validFrom, validTo].forEach(function (el) { picker(el, changed); });
  // Enter in a dialog field saves the row (not inside the open fare list).
  itemBox.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && e.target.matches('[data-item-value]')) { e.preventDefault(); saveItem(); }
  });

  [promotionFor, lowerValue, upperValue].forEach(function (el) {
    el.addEventListener('input', showBand);
    el.addEventListener('change', showBand);
  });

  // The toggle buttons themselves are wired by byky-screen.js's delegated
  // handler (adds/removes .is-on); this page only reacts once that happens.
  root.addEventListener('click', function (e) {
    if (e.target.closest('.scr-toggle[data-package-field]')) {
      setTimeout(function () { showRuleFields(); changed(); }, 0);
    }
  });

  window.addEventListener('beforeunload', function (e) {
    if (dirty) { e.preventDefault(); e.returnValue = ''; }
  });

  // -- Start -------------------------------------------------------------------------

  fillStatic();
  renderBanner();
  if (!canSave) {
    $$('input, select, button.scr-toggle', root).forEach(function (el) { el.disabled = true; });
    branchMulti.classList.add('is-readonly');
    $$('.byky-multi-menu input', branchMulti).forEach(function (el) { el.disabled = true; });
  }
  dirty = false;
  ready = true;
})();
