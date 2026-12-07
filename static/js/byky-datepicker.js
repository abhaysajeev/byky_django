/**
 * Date pickers for every date field, through one factory: window.BykyDate.
 *
 * byky/partials/drawer.html renders kind "date" and kind "datetime" as text
 * inputs carrying .byky-date / .byky-datetime, on the assumption that something
 * upgrades them. This is that something. Without it a date field is a box the
 * user has to type a date into, in whatever format they guess -- which is what
 * every drawer in this project did until 19 Sep 2026, because neither this file
 * nor flatpickr came across in the port.
 *
 * Any screen whose drawer has a date field must load flatpickr and then this
 * file in its vendor_js / page_js blocks. Per-page rather than global, per the
 * rule in layout/partials/scripts.html -- and apps/portal/tests/test_date_
 * fields.py fails the build if a screen declares a date field and forgets them,
 * so the omission cannot go quiet again.
 *
 * How every picker opens (QA, 7 Dec 2026 -- "the previous date popup shows
 * above the calendar"):
 *  - autocomplete="off": the field stays typeable, and without this the
 *    browser drew its list of earlier typed dates over the calendar;
 *  - static: the calendar sits directly under its own field, inside the same
 *    container -- it scrolls with a drawer or dialog body instead of staying
 *    behind, never flips above the field, and stays inside a Bootstrap
 *    drawer's focus trap so the month and year controls work;
 *  - disableMobile: the same calendar on phones, not the native one, so the
 *    'd M Y' format and the limits below hold everywhere.
 * A field may carry data-min-date="YYYY-MM-DD" (earlier days are greyed out).
 * Page scripts call BykyDate.attach(el) instead of flatpickr(el, ...) so every
 * picker behaves the same.
 */

'use strict';

(function () {
  var DATE = { dateFormat: 'd M Y', allowInput: true };
  var DATETIME = { dateFormat: 'd M Y, H:i', allowInput: true, enableTime: true, time_24hr: true };
  var COMMON = { static: true, disableMobile: true, position: 'below' };

  function assign(target) {
    for (var i = 1; i < arguments.length; i += 1) {
      var source = arguments[i] || {};
      Object.keys(source).forEach(function (key) { target[key] = source[key]; });
    }
    return target;
  }

  /* Upgrade one field (idempotent: a field already upgraded is returned as is). */
  function attach(el, extra) {
    if (!el || typeof flatpickr === 'undefined') return null;
    if (el._flatpickr) return el._flatpickr;
    el.setAttribute('autocomplete', 'off');
    var base = el.classList.contains('byky-datetime') ? DATETIME : DATE;
    var options = assign({}, base, COMMON, extra);
    // In a drawer the calendar opens inside the scrolling body: bring all of it
    // into view, so one under a low field is never cut off by the footer.
    var scroller = el.closest('.byky-drawer-body');
    if (scroller) {
      options.onOpen = [].concat(options.onOpen || [], function (dates, text, fp) {
        setTimeout(function () {
          var cal = fp.calendarContainer.getBoundingClientRect();
          var box = scroller.getBoundingClientRect();
          if (cal.bottom > box.bottom) scroller.scrollTop += cal.bottom - box.bottom + 12;
        }, 0);
      });
    }
    // A Date, not the ISO text: flatpickr reads text in the field's 'd M Y' format.
    var min = /^(\d{4})-(\d{2})-(\d{2})$/.exec(el.dataset.minDate || '');
    if (min && !options.minDate) options.minDate = new Date(+min[1], +min[2] - 1, +min[3]);
    return flatpickr(el, options);
  }

  /* Put a value into a field: through its picker when it has one, so the
     calendar opens on that date. Accepts ISO or the shown 'd M Y'. */
  function setValue(el, value) {
    if (!el) return;
    var fp = el._flatpickr;
    if (!fp) { el.value = value || ''; return; }
    if (!value) { fp.clear(false); return; }
    var iso = /^\d{4}-\d{2}-\d{2}/.test(String(value));
    fp.setDate(value, false, iso ? (fp.config.enableTime ? 'Y-m-d H:i' : 'Y-m-d') : fp.config.dateFormat);
    if (!fp.selectedDates.length) el.value = value;   // unparseable: keep what was there
  }

  window.BykyDate = { attach: attach, setValue: setValue };

  // No flatpickr on the page is not an error worth breaking a screen over: the
  // field still accepts typing. It is a defect the test catches, not a crash.
  if (typeof flatpickr === 'undefined') return;
  document.querySelectorAll('.byky-date, .byky-datetime').forEach(function (el) { attach(el); });
})();
