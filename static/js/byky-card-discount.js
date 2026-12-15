/* Card Discount add/edit page (apps/discount/templates/discount/card_discount_form.html).

   The browser keeps the form tidy -- the grade list follows the card type, a
   day's % unlocks when its day is ticked, "All Days" locks the day rows, only
   the chosen usage type's count is editable -- and posts it whole, with its
   time windows (a list + dialog; overlaps on a shared day are refused here and
   again by the server). The server (apps/discount/services.py) checks
   everything again. */
(function () {
  'use strict';

  var root = document.querySelector('[data-card-discount]');
  if (!root) return;

  var Crud = window.BykyCrud;
  var canSave = root.dataset.canSave === '1';
  var initial = JSON.parse(document.getElementById('cd-initial').textContent);
  var errors = [];
  var dirty = false;

  function $(selector) { return root.querySelector(selector); }
  function $$(selector) { return [].slice.call(root.querySelectorAll(selector)); }
  function esc(text) {
    return String(text == null ? '' : text).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  var company = $('[data-cd-field="company"]');
  var cardType = $('[data-cd-field="card_type"]');
  var grade = $('[data-cd-field="card_grade"]');
  var status = $('[data-cd-field="is_active"]');
  var validFrom = $('[data-cd-date="valid_from"]');
  var validTo = $('[data-cd-date="valid_to"]');
  var all = $('[data-cd-all]');
  var allPercent = $('[data-cd-all-percent]');
  var windowsOnly = $('[data-cd-windows-only]');
  var dayTable = $('[data-cd-day-table]');
  var WINDOW_DAYS = JSON.parse(document.getElementById('cd-window-days').textContent);   /* Monday first */
  var windows = (initial.windows || []).map(function (w, i) {
    return { key: 'w' + i, id: w.id, weekdays: w.weekdays.slice(), from: w.from_time, to: w.to_time, percent: w.percent };
  });
  var windowCounter = windows.length;

  // -- Dates: shown d M Y, sent ISO -------------------------------------------------

  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function toIso(d) { return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()); }
  function picker(el) {
    if (!window.BykyDate || !BykyDate.attach(el)) return;   /* one picker behaviour app-wide */
    el._flatpickr.config.onChange.push(changed);
  }
  function isoOf(el) {
    var fp = el._flatpickr;
    if (fp) return fp.selectedDates.length ? toIso(fp.selectedDates[0]) : '';
    return el.value.trim();
  }
  function setIso(el, iso) {
    if (el._flatpickr) { if (iso) el._flatpickr.setDate(iso, false, 'Y-m-d'); else el._flatpickr.clear(false); }
    else el.value = iso || '';
  }

  // -- Card type filters the grades (and company filters the types) ---------------

  function filterOptions() {
    var companyId = company ? company.value : '';
    [].forEach.call(cardType.options, function (o) {
      if (o.value) o.hidden = !!companyId && o.dataset.company !== companyId;
    });
    if (cardType.selectedOptions[0] && cardType.selectedOptions[0].hidden) cardType.value = '';
    var typeId = cardType.value;
    [].forEach.call(grade.options, function (o) {
      if (o.value) o.hidden = !typeId || o.dataset.type !== typeId;
    });
    if (grade.selectedOptions[0] && grade.selectedOptions[0].hidden) grade.value = '';
  }

  // -- Days ------------------------------------------------------------------------

  function syncDays() {
    dayTable.hidden = windowsOnly.checked;
    var allOn = all.checked;
    allPercent.disabled = !allOn;
    $$('[data-cd-day]').forEach(function (box) {
      var input = $('[data-cd-day-percent="' + box.dataset.cdDay + '"]');
      if (allOn) box.checked = true;
      box.disabled = allOn;
      input.disabled = allOn || !box.checked;
    });
  }

  // -- Usage -----------------------------------------------------------------------

  function syncUsage() {
    var chosen = $('[data-cd-usage]:checked');
    $$('[data-cd-usage-limit]').forEach(function (input) {
      input.disabled = !chosen || input.dataset.cdUsageLimit !== chosen.value;
    });
  }

  // -- Collect / fill ----------------------------------------------------------------

  function collect() {
    var usage = $('[data-cd-usage]:checked');
    var limit = usage ? $('[data-cd-usage-limit="' + usage.value + '"]') : null;
    var promotion = $('[data-cd-promotion]:checked');
    return {
      pk: initial.pk,
      company: company ? company.value : initial.company,
      card_type: cardType.value,
      card_grade: grade.value,
      valid_from: isoOf(validFrom),
      valid_to: isoOf(validTo),
      day_mode: windowsOnly.checked ? 'none' : (all.checked ? 'all' : 'per_day'),
      all_days: all.checked,
      all_days_percent: allPercent.value,
      windows: windows.map(function (w) {
        return { id: w.id, weekdays: w.weekdays, from_time: w.from, to_time: w.to, percent: w.percent };
      }),
      days: windowsOnly.checked || all.checked ? [] : $$('[data-cd-day]').filter(function (b) { return b.checked; }).map(function (b) {
        return { weekday: +b.dataset.cdDay, percent: $('[data-cd-day-percent="' + b.dataset.cdDay + '"]').value };
      }),
      promotion: promotion ? promotion.value : '',
      usage_type: usage ? usage.value : '',
      usage_limit: limit ? limit.value : null,
      is_active: status.value === '1'
    };
  }

  function fill() {
    if (company && initial.company) company.value = initial.company;
    filterOptions();
    if (initial.card_type) cardType.value = initial.card_type;
    filterOptions();
    if (initial.card_grade) grade.value = initial.card_grade;
    setIso(validFrom, initial.valid_from);
    setIso(validTo, initial.valid_to);
    status.value = initial.is_active ? '1' : '0';
    windowsOnly.checked = !!initial.windows_only;
    all.checked = !initial.windows_only && !!initial.all_days;
    allPercent.value = initial.all_days_percent || '';
    (initial.days || []).forEach(function (d) {
      var box = $('[data-cd-day="' + d.weekday + '"]');
      if (box) { box.checked = true; $('[data-cd-day-percent="' + d.weekday + '"]').value = d.percent; }
    });
    var promotion = $('[data-cd-promotion][value="' + initial.promotion + '"]');
    if (promotion) promotion.checked = true;
    var usage = $('[data-cd-usage][value="' + initial.usage_type + '"]');
    if (usage) usage.checked = true;
    var limit = $('[data-cd-usage-limit="' + initial.usage_type + '"]');
    if (limit && initial.usage_limit) limit.value = initial.usage_limit;
    syncDays();
    syncUsage();
    renderWindows();
  }

  // -- Time windows: a list, edited in a dialog ---------------------------------------

  var EDIT_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20h4l10-10a2.1 2.1 0 0 0-3-3L5 17z"></path></svg>';
  var DELETE_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2m3 0-1 13a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1L6 7h12"></path></svg>';
  var SHORT = {};
  WINDOW_DAYS.forEach(function (d) { SHORT[d.value] = d.short; });

  /* Every day / Mon–Fri / Mon · Wed · Sat -- the server's window_days_label. */
  function daysLabel(weekdays) {
    var days = weekdays.slice().sort(function (a, b) { return a - b; });
    if (days.length === 7) return 'Every day';
    var run = days.length >= 3 && days[days.length - 1] - days[0] === days.length - 1;
    if (run) return SHORT[days[0]] + '–' + SHORT[days[days.length - 1]];
    return days.map(function (d) { return SHORT[d]; }).join(' · ');
  }
  function percentLabel(value) { var n = parseFloat(value); return isNaN(n) ? '—' : (+n.toFixed(2)) + '%'; }
  function hhmm(value) { var v = (value || '').trim(); return /^\d:\d\d$/.test(v) ? '0' + v : v; }
  function clash(a, b) {
    return a.from < b.to && b.from < a.to && a.weekdays.some(function (d) { return b.weekdays.indexOf(d) !== -1; });
  }

  function renderWindows() {
    var host = $('[data-cd-windows]');
    $('[data-cd-windows-count]').textContent = windows.length ? String(windows.length) : '';
    if (!windows.length) {
      host.innerHTML = '<div class="scr-fare-empty">No time windows. The discount follows the days above.</div>';
      return;
    }
    var rows = windows.slice().sort(function (a, b) { return a.from < b.from ? -1 : a.from > b.from ? 1 : 0; });
    host.innerHTML = '<div class="scr-table-scroll scr-sb scr-fare-table"><table><thead><tr>' +
      '<th>Days</th><th>From</th><th>To</th><th>Discount</th>' +
      (canSave ? '<th><span class="scr-package-sr">Actions</span></th>' : '') + '</tr></thead><tbody>' +
      rows.map(function (w) {
        var name = esc(daysLabel(w.weekdays) + ' ' + w.from + '–' + w.to);
        return '<tr><td>' + esc(daysLabel(w.weekdays)) + '</td>' +
          '<td class="scr-package-time">' + esc(w.from) + '</td>' +
          '<td class="scr-package-time">' + esc(w.to) + '</td>' +
          '<td>' + esc(percentLabel(w.percent)) + '</td>' +
          (canSave ? '<td><div class="scr-fare-actions">' +
            '<button type="button" class="scr-icon-btn scr-icon-btn-edit" aria-label="Edit ' + name + '" title="Edit" data-window-edit="' + esc(w.key) + '">' + EDIT_ICON + '</button>' +
            '<button type="button" class="scr-icon-btn scr-icon-btn-danger" aria-label="Delete ' + name + '" title="Delete" data-window-delete="' + esc(w.key) + '">' + DELETE_ICON + '</button>' +
            '</div></td>' : '') + '</tr>';
      }).join('') + '</tbody></table></div>';
  }

  var windowBox = document.querySelector('[data-scr-modal="cd-window"]');
  var windowDays = windowBox.querySelector('[data-window-days]');
  var windowDaysWrap = windowBox.querySelector('[data-window-days-wrap]');
  var windowFrom = windowBox.querySelector('[data-window-from]');
  var windowTo = windowBox.querySelector('[data-window-to]');
  var windowPercent = windowBox.querySelector('[data-window-percent]');
  var windowErrors = windowBox.querySelector('[data-window-errors]');
  var editingKey = null;
  windowDays.innerHTML = '<label class="scr-fare-day"><input type="checkbox" data-window-every /><span>Every day</span></label>' +
    WINDOW_DAYS.map(function (d) {
      return '<label class="scr-fare-day"><input type="checkbox" value="' + d.value + '" data-window-day /><span>' + esc(d.short) + '</span></label>';
    }).join('');
  function dayBoxes() { return [].slice.call(windowDays.querySelectorAll('[data-window-day]')); }
  function syncEvery() {
    windowDays.querySelector('[data-window-every]').checked = dayBoxes().every(function (b) { return b.checked; });
  }
  windowDays.addEventListener('change', function (e) {
    if (e.target.hasAttribute('data-window-every')) {
      var on = e.target.checked;
      dayBoxes().forEach(function (b) { b.checked = on; });
    }
    syncEvery();
  });
  function timePicker(el) {
    if (typeof flatpickr === 'undefined' || el._flatpickr) return;
    flatpickr(el, { enableTime: true, noCalendar: true, dateFormat: 'H:i', time_24hr: true,
                    allowInput: true, minuteIncrement: 1, disableMobile: true });
  }
  function setTime(el, value) {
    if (el._flatpickr) { if (value) el._flatpickr.setDate(value, false, 'H:i'); else el._flatpickr.clear(false); }
    el.value = value || '';
  }
  [windowFrom, windowTo].forEach(timePicker);

  function openWindow(key) {
    var existing = key && windows.filter(function (w) { return w.key === key; })[0];
    editingKey = existing ? existing.key : null;
    windowBox.querySelector('[data-window-title]').textContent = (existing ? 'Edit' : 'Add') + ' time window';
    dayBoxes().forEach(function (b) { b.checked = existing ? existing.weekdays.indexOf(+b.value) !== -1 : false; });
    syncEvery();
    setTime(windowFrom, existing ? existing.from : '');
    setTime(windowTo, existing ? existing.to : '');
    windowPercent.value = existing ? existing.percent : '';
    [windowDaysWrap, windowFrom, windowTo, windowPercent].forEach(function (el) { el.classList.remove('is-invalid'); });
    windowErrors.hidden = true;
    windowErrors.innerHTML = '';
    Crud.open('cd-window');
  }

  function saveWindow() {
    var weekdays = dayBoxes().filter(function (b) { return b.checked; }).map(function (b) { return +b.value; });
    var from = hhmm(windowFrom.value), to = hhmm(windowTo.value);
    var percent = windowPercent.value.trim();
    var problems = [];
    var daysBad = !weekdays.length;
    var fromBad = !/^\d\d:\d\d$/.test(from), toBad = !/^\d\d:\d\d$/.test(to);
    var n = parseFloat(percent);
    var percentBad = isNaN(n) || n <= 0 || n > 100 || !/^\d+(\.\d{1,2})?$/.test(percent);
    if (daysBad) problems.push('Choose at least one day.');
    if (fromBad || toBad) problems.push('Enter From and To as HH:MM.');
    else if (to <= from) { toBad = true; problems.push('To must be after From (no window runs past midnight).'); }
    if (percentBad) problems.push('Enter a discount between 0.01 and 100.');
    var existing = editingKey && windows.filter(function (w) { return w.key === editingKey; })[0];
    var row = { key: editingKey || ('w' + (windowCounter += 1)), id: existing ? existing.id : null,
                weekdays: weekdays, from: from, to: to, percent: percent };
    if (!problems.length) {
      windows.forEach(function (other) {
        if (other.key !== row.key && clash(other, row)) {
          var shared = other.weekdays.filter(function (d) { return row.weekdays.indexOf(d) !== -1; });
          problems.push('Overlaps ' + daysLabel(shared) + ' ' + other.from + '–' + other.to + '.');
        }
      });
    }
    windowDaysWrap.classList.toggle('is-invalid', daysBad);
    windowFrom.classList.toggle('is-invalid', fromBad);
    windowTo.classList.toggle('is-invalid', toBad);
    windowPercent.classList.toggle('is-invalid', percentBad);
    if (problems.length) {
      windowErrors.innerHTML = problems.map(function (p) { return '<li class="scr-msg-item">' + esc(p) + '</li>'; }).join('');
      windowErrors.hidden = false;
      return;
    }
    var at = windows.map(function (w) { return w.key; }).indexOf(row.key);
    if (at === -1) windows.push(row); else windows[at] = row;
    Crud.close('cd-window');
    renderWindows();
    changed();
  }
  windowBox.querySelector('[data-window-save]').addEventListener('click', saveWindow);
  windowBox.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && e.target.matches('[data-window-percent]')) { e.preventDefault(); saveWindow(); }
  });

  // -- Banner and save ---------------------------------------------------------------

  function renderBanner() {
    var host = document.querySelector('[data-cd-banner]');
    if (!errors.length) { host.innerHTML = ''; return; }
    host.innerHTML = '<ul class="scr-fare-banner is-error"><li class="scr-fare-banner-title">' +
      (errors.length === 1 ? 'Not saved' : errors.length + ' things to fix') + '</li>' +
      errors.map(function (e) {
        return '<li>' + (e.field ? '<span class="scr-msg-field">' + esc(e.field) + '</span> ' : '') + esc(e.message) + '</li>';
      }).join('') + '</ul>';
  }

  function save(button) {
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
      Crud.showMessages({ title: result.status === 403 ? 'Not allowed' : 'Please fix the following', items: errors });
    });
  }

  function changed() { dirty = true; }

  // -- Events ------------------------------------------------------------------------

  root.addEventListener('change', function (e) {
    var t = e.target;
    if (t === company || t === cardType) filterOptions();
    if (t === all && !all.checked) {
      // Leaving "All Days": start from no days, not seven ticked and empty.
      $$('[data-cd-day]').forEach(function (box) { box.checked = false; });
      $$('[data-cd-day-percent]').forEach(function (input) { input.value = ''; });
    }
    if (t === all || t === windowsOnly || t.hasAttribute('data-cd-day')) syncDays();
    if (t.hasAttribute('data-cd-usage')) syncUsage();
    changed();
  });
  root.addEventListener('input', changed);

  root.addEventListener('click', function (e) {
    var hit;
    if (e.target.closest('[data-cd-add-window]')) { openWindow(null); return; }
    if ((hit = e.target.closest('[data-window-edit]'))) { openWindow(hit.dataset.windowEdit); return; }
    if ((hit = e.target.closest('[data-window-delete]'))) {
      var key = hit.dataset.windowDelete;
      windows = windows.filter(function (w) { return w.key !== key; });
      renderWindows();
      changed();
      return;
    }
    var saveButton = e.target.closest('[data-cd-save]');
    if (saveButton) { save(saveButton); return; }
    var cancel = e.target.closest('[data-cd-cancel]');
    if (cancel && dirty) {
      e.preventDefault();
      Crud.confirmThen({ title: 'Discard your changes?', subtitle: 'Card Discount',
                         body: 'Your changes are not saved.', action: 'Discard' },
        function () { dirty = false; window.location.href = cancel.href; });
    }
  });

  window.addEventListener('beforeunload', function (e) {
    if (dirty) { e.preventDefault(); e.returnValue = ''; }
  });

  [validFrom, validTo].forEach(picker);
  fill();
  if (!canSave) $$('input, select').forEach(function (el) { el.disabled = true; });
  dirty = false;
})();
