/*
 * The Tracking screens (design 07 section 7). One small script, driven by data
 * attributes:
 *
 *   data-tracking-filter        a select that reloads the page with ?<name>=value
 *   data-modal-open="name"      opens a modal, filling its fields from data-fill-*
 *   data-tracking-form          a form posted as JSON to its data-url
 *   data-post="url"             a button that posts; data-confirm asks first
 *   data-tracking-toggle        a switch posting {enabled: true|false}
 *   data-tracking-direction     an antenna direction select
 *   data-tracking-settings      the settings table, saved whole
 *   data-tracking-live          swapped from a fresh copy of the page on a change
 *   data-test-connection        Test connection (Readers)
 *   data-bike-picker            search and pick bikes (calibration)
 *   data-calibration-status     polls a running calibration
 *
 * Posting and messages are byky-crud.js's (window.BykyCrud).
 */
(function () {
  'use strict';

  var Crud = window.BykyCrud || {};

  function fail(result) {
    if (!Crud.showMessages) return;
    Crud.showMessages({
      title: result.status === 403 ? 'Not allowed' : 'Not saved',
      items: result.body.errors || [{ field: '', message: 'Something went wrong.' }],
    });
  }

  function send(url, payload, button) {
    if (button) button.disabled = true;
    return Crud.post(url, payload).then(function (result) {
      if (button) button.disabled = false;
      if (result.body.ok) {
        if (Crud.toastAfterReload) Crud.toastAfterReload(result.body.message);
        window.location.reload();
      } else {
        fail(result);
      }
      return result;
    });
  }

  function modal(name, show) {
    var box = document.querySelector('[data-scr-modal="' + name + '"]');
    var veil = document.querySelector('[data-scr-modal-veil="' + name + '"]');
    if (!box) return null;
    box.hidden = !show;
    if (veil) veil.hidden = !show;
    return box;
  }

  function toPayload(form) {
    var payload = {};
    new FormData(form).forEach(function (value, key) { payload[key] = value; });
    var chips = form.querySelectorAll('[data-bike-chip]');
    if (chips.length || form.querySelector('[data-bike-picker]')) {
      payload.vehicles = Array.prototype.map.call(chips, function (chip) { return chip.dataset.bikeChip; });
    }
    return payload;
  }

  /* -- Test connection: we cannot dial a reader, so this shows what we have
     heard from it, asking again every 5 s for a minute so someone at the
     station can restart the reader and watch it turn green. ---------------- */
  var TEST_EVERY_MS = 5000;
  var TEST_TRIES = 12;
  var testRun = 0;

  function testUrl(device) {
    var holder = document.querySelector('[data-test-url]');
    return holder.dataset.testUrl + '?device_id=' + encodeURIComponent(device);
  }

  function check(box, good, label, text) {
    var row = document.createElement('div');
    row.className = 'scr-track-check';
    var badge = document.createElement('span');
    badge.className = 'scr-badge ' + (good === null ? 'scr-badge-pending' : good ? 'scr-badge-active' : 'scr-badge-missing');
    badge.textContent = label;
    var detail = document.createElement('span');
    detail.textContent = text;
    row.appendChild(badge);
    row.appendChild(detail);
    box.appendChild(row);
  }

  function ago(seconds) {
    return seconds === null || seconds === undefined ? 'never' : seconds + ' s ago';
  }

  function showReport(box, data, trying) {
    box.hidden = false;
    box.innerHTML = '';
    var head = document.createElement('div');
    head.className = 'scr-track-headline';
    head.textContent = data.healthy ? 'Healthy: this reader is connected and sending tags.'
      : trying ? 'Not healthy yet. Checking again...' : 'Not healthy.';
    box.appendChild(head);

    var gateway = data.gateway;
    check(box, gateway.ok, 'Gateway', gateway.ok ? 'Running, in ' + gateway.mode + ' mode.'
      : gateway.running ? 'Running, but switched off or its database is not answering.'
      : 'Not running on this server, so the problem is on our side.');

    var reader = data.reader;
    check(box, data.connected, 'Reader', data.connected
      ? 'Heard ' + ago(Math.min.apply(null, [reader.heartbeat_age, reader.data_age].filter(function (a) { return a !== null; })))
        + (reader.ip ? ' from ' + reader.ip : '') + (reader.firmware ? ', firmware ' + reader.firmware : '') + '.'
      : reader.known ? 'Last heard: heartbeat ' + ago(reader.heartbeat_age) + '. Check its power, SIM, IP and port.'
      : 'Never heard from this device ID. Check the ID, the SIM, and the IP and port set on the reader.');

    check(box, data.sending, 'Tag data', data.sending ? 'Last upload ' + ago(reader.data_age) + '.'
      : 'No recent tag uploads (' + ago(reader.data_age) + '). Check the antennas and that tagged bikes are nearby.');
  }

  function runTest(device, box) {
    var run = ++testRun;
    var tries = 0;
    box.hidden = false;
    box.textContent = 'Checking...';

    function once() {
      if (run !== testRun) return;
      tries++;
      fetch(testUrl(device), { credentials: 'same-origin' }).then(function (r) {
        return r.ok ? r.json() : null;
      }).then(function (data) {
        if (run !== testRun) return;
        if (!data) {
          box.textContent = 'You do not have permission to test this reader.';
          return;
        }
        var again = !data.healthy && tries < TEST_TRIES;
        showReport(box, data, again);
        if (again) setTimeout(once, TEST_EVERY_MS);
      }).catch(function () {
        if (run === testRun) box.textContent = 'Could not reach the server.';
      });
    }
    once();
  }

  /* -- pick the bikes for a calibration --------------------------------------- */
  var picker = document.querySelector('[data-bike-picker]');
  if (picker) {
    var source = document.getElementById('bike-options');
    var options = source ? JSON.parse(source.textContent) : [];
    var input = picker.querySelector('input');
    var list = picker.querySelector('.scr-combo-list');
    var chips = document.querySelector('[data-bike-chips]');

    var chosen = function () {
      return Array.prototype.map.call(chips.querySelectorAll('[data-bike-chip]'), function (c) { return c.dataset.bikeChip; });
    };

    var add = function (bike) {
      var chip = document.createElement('span');
      chip.className = 'scr-track-chip';
      chip.dataset.bikeChip = bike.id;
      chip.appendChild(document.createTextNode(bike.name + ' '));
      var tag = document.createElement('small');
      tag.textContent = bike.tag;
      chip.appendChild(tag);
      var remove = document.createElement('button');
      remove.type = 'button';
      remove.setAttribute('aria-label', 'Remove ' + bike.name);
      remove.textContent = '×';
      remove.addEventListener('click', function () { chip.remove(); });
      chip.appendChild(remove);
      chips.appendChild(chip);
      input.value = '';
      list.hidden = true;
      input.focus();
    };

    var matches = function () {
      var q = input.value.trim().toLowerCase();
      var taken = chosen();
      return options.filter(function (b) {
        return taken.indexOf(String(b.id)) === -1
          && (!q || b.name.toLowerCase().indexOf(q) !== -1 || b.tag.toLowerCase().indexOf(q) !== -1);
      }).slice(0, 30);
    };

    var draw = function () {
      list.innerHTML = '';
      matches().forEach(function (bike) {
        var item = document.createElement('div');
        item.className = 'scr-combo-item';
        var main = document.createElement('span');
        main.className = 'scr-combo-item-main';
        main.textContent = bike.name;
        var sub = document.createElement('span');
        sub.className = 'scr-combo-item-sub';
        sub.textContent = bike.tag;
        item.appendChild(main);
        item.appendChild(sub);
        item.addEventListener('mousedown', function (e) { e.preventDefault(); add(bike); });
        list.appendChild(item);
      });
      list.hidden = !list.children.length;
    };

    input.addEventListener('input', draw);
    input.addEventListener('focus', draw);
    input.addEventListener('blur', function () { list.hidden = true; });
    input.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter') return;
      e.preventDefault();                  // Enter picks; only Start starts
      var first = matches()[0];
      if (first) add(first);
    });
  }

  /* -- a running calibration ---------------------------------------------------- */
  var running = document.querySelector('[data-calibration-status]');
  if (running) {
    setInterval(function () {
      if (document.hidden) return;
      fetch(running.dataset.url, { credentials: 'same-origin' }).then(function (r) {
        return r.ok ? r.json() : null;
      }).then(function (data) {
        if (!data) return;
        if (data.closed) { window.location.reload(); return; }
        running.querySelector('[data-cal-elapsed]').textContent = data.elapsed;
        data.bikes.forEach(function (bike) {
          var row = running.querySelector('[data-tag="' + bike.tag + '"]');
          if (!row) return;
          row.querySelector('[data-uploads]').textContent = bike.uploads;
          var badge = row.querySelector('[data-enough] .scr-badge');
          badge.className = 'scr-badge ' + (bike.enough ? 'scr-badge-active' : 'scr-badge-pending');
          badge.lastChild.textContent = bike.enough ? 'Enough' : 'Listening';
        });
        var finish = running.querySelector('[data-cal-finish]');
        if (finish) finish.disabled = !data.ready;
      }).catch(function () { /* the next poll tries again */ });
    }, 10000);
  }

  /* a whole table row opens what it names */
  document.addEventListener('click', function (e) {
    var row = e.target.closest('tr[data-href]');
    if (!row || e.target.closest('a, button, input, select, label')) return;
    window.location.href = row.dataset.href;
  });

  /* Status Tracking: a station's row (or its name) opens its vehicles in a
     dialog, missing first (client, 20 Nov 2026); the star still opens just the
     missing ones. */
  var openStation = null;
  function loadStation() {
    var box = document.querySelector('[data-scr-modal="status-station"]');
    if (!box || box.hidden || !openStation) return;
    var body = box.querySelector('[data-station-body]');
    fetch(openStation.url, { credentials: 'same-origin' }).then(function (r) {
      return r.ok ? r.text() : Promise.reject(r.status);
    }).then(function (html) { body.innerHTML = html; }).catch(function () {
      body.innerHTML = '<p class="scr-x-note">Could not load the vehicles. Try again.</p>';
    });
  }
  /* A count in the row (client, 4 Dec 2026) opens the same dialog with only that
     column's vehicles; the row itself still opens them all. */
  var SHOWN = { vehicles: '', tags_read: 'Tags read by its reader', available: 'Available',
                rent: 'On rent', test: 'On test', alert: 'On alert' };
  document.addEventListener('click', function (e) {
    var row = e.target.closest('tr[data-station-url]');
    if (!row) return;
    var count = e.target.closest('[data-count-show]');
    if (!count && e.target.closest('button, [data-missing-url]')) return;
    if (e.target.closest('a') && !e.target.closest('[data-station-open]')) return;
    if (!count && (e.ctrlKey || e.metaKey || e.shiftKey)) return;   // a new tab keeps the page link
    e.preventDefault();
    var show = count ? count.dataset.countShow : '';
    var label = SHOWN[show] || '';
    openStation = { url: row.dataset.stationUrl + (label ? '?show=' + encodeURIComponent(show) : '') };
    var box = modal('status-station', true);
    if (!box) return;
    box.querySelector('[data-station-title]').textContent =
      (row.dataset.stationName || 'Station') + (label ? ' · ' + label : '');
    var sub = box.querySelector('[data-station-sub]');
    if (sub) sub.textContent = label ? 'Only these vehicles, as counted now' : 'Its tagged vehicles, missing first';
    box.querySelector('[data-station-body]').innerHTML = '<p class="scr-x-note">Loading…</p>';
    loadStation();
  });

  /* Status Tracking: the missing star opens the station's missing vehicles */
  document.addEventListener('click', function (e) {
    var star = e.target.closest('[data-missing-url]');
    if (!star) return;
    var box = modal('status-missing', true);
    if (!box) return;
    var body = box.querySelector('[data-missing-body]');
    box.querySelector('[data-missing-station]').textContent = star.dataset.missingName || '';
    body.innerHTML = '<p class="scr-x-note">Loading…</p>';
    fetch(star.dataset.missingUrl, { credentials: 'same-origin' }).then(function (r) {
      return r.ok ? r.text() : Promise.reject(r.status);
    }).then(function (html) { body.innerHTML = html; }).catch(function () {
      body.innerHTML = '<p class="scr-x-note">Could not load the missing vehicles. Try again.</p>';
    });
  });

  /* Status Tracking search: State narrows Branch; picking a Branch takes its
     State; either applies at once. */
  var search = document.querySelector('[data-status-search]');
  if (search) {
    var state = search.querySelector('[data-status-state]');
    var station = search.querySelector('[data-status-station]');
    var narrow = function () {
      Array.prototype.forEach.call(station.options, function (o) {
        if (!o.value) return;
        o.hidden = !!state.value && o.dataset.state !== state.value;
        if (o.hidden && o.selected) station.value = '';
      });
    };
    state.addEventListener('change', function () { narrow(); search.submit(); });
    station.addEventListener('change', function () {
      var picked = station.options[station.selectedIndex];
      if (picked && picked.value && picked.dataset.state) state.value = picked.dataset.state;
      search.submit();
    });
    narrow();
  }

  document.addEventListener('change', function (e) {
    var filter = e.target.closest('[data-tracking-filter]');
    if (filter) {
      var query = new URLSearchParams(window.location.search);
      if (filter.value) query.set(filter.name, filter.value); else query.delete(filter.name);
      query.delete('page');
      window.location.search = '?' + query.toString();
      return;
    }
    var direction = e.target.closest('[data-tracking-direction]');
    if (direction) send(direction.dataset.url, { port: direction.dataset.port, direction: direction.value });
  });

  document.addEventListener('click', function (e) {
    var opener = e.target.closest('[data-modal-open]');
    if (opener) {
      var box = modal(opener.dataset.modalOpen, true);
      if (box) {
        var form = box.querySelector('form');
        if (form) form.reset();
        if (form && opener.dataset.url) form.dataset.url = opener.dataset.url;
        var result = box.querySelector('[data-test-result]');
        if (result) { result.hidden = true; result.innerHTML = ''; }
        Object.keys(opener.dataset).forEach(function (key) {
          if (key.indexOf('fill') !== 0) return;
          var name = key.slice(4).toLowerCase();
          var target = box.querySelector('[data-show="' + name + '"]');
          if (target) target.textContent = opener.dataset[key];
          var field = box.querySelector('[name="' + name + '"]');
          if (field) field.value = opener.dataset[key];
        });
        if (box.hasAttribute('data-auto-test')) runTest(opener.dataset.fillDevice, box.querySelector('[data-test-result]'));
      }
      return;
    }

    var tester = e.target.closest('[data-test-connection]');
    if (tester) {
      var testForm = tester.closest('form');
      var device = testForm.querySelector('[name="device_id"]').value.trim();
      var testBox = testForm.querySelector('[data-test-result]');
      if (!device) {
        testBox.hidden = false;
        testBox.textContent = 'Enter the device ID first.';
        return;
      }
      runTest(device, testBox);
      return;
    }

    var closer = e.target.closest('[data-tracking-close]');
    if (closer) {
      testRun++;                           // stop any test still repeating
      modal(closer.closest('[data-scr-modal]').dataset.scrModal, false);
      return;
    }

    var poster = e.target.closest('[data-post]');
    if (poster) {
      if (poster.dataset.confirm && !window.confirm(poster.dataset.confirm)) return;
      send(poster.dataset.post, {}, poster);
      return;
    }

    var toggle = e.target.closest('[data-tracking-toggle]');
    if (toggle && !toggle.disabled) {
      // The server-rendered state, not the class: byky-screen.js has already
      // flipped .is-on on this click, so reading it sent the old value back and
      // a switch could never be turned off (client, 20 Nov 2026).
      send(toggle.dataset.url, { enabled: toggle.getAttribute('aria-checked') !== 'true' }, toggle);
      return;
    }

    var alertsSwitch = e.target.closest('[data-alerts-switch]');
    if (alertsSwitch && !alertsSwitch.disabled) {
      // byky-screen.js flips every .scr-toggle on this page; only say what it did
      setTimeout(function () {
        alertsSwitch.setAttribute('aria-checked', alertsSwitch.classList.contains('is-on') ? 'true' : 'false');
      }, 0);
      return;
    }

    var save = e.target.closest('[data-settings-save]');
    if (save) {
      var root = document.querySelector('[data-tracking-settings]');
      var read = function (row, name) {
        var input = row.querySelector('[name="' + name + '"]');
        return input ? input.value : '';
      };
      var fields = ['missing_after_s', 'offline_after_s'];
      var pick = function (row) {
        var out = {};
        fields.forEach(function (f) { out[f] = read(row, f); });
        return out;
      };
      var payload = {
        retention_days: read(root, 'retention_days'),
        allowance_out_db: read(root, 'allowance_out_db'),
        default: pick(root.querySelector('[data-default-row]')),
        branches: Array.prototype.map.call(root.querySelectorAll('[data-branch-row]'), function (row) {
          var values = pick(row);
          values.branch = row.dataset.branchRow;
          values.alerts_on = row.querySelector('[data-alerts-switch]').classList.contains('is-on');
          return values;
        }),
      };
      send(root.dataset.saveUrl, payload, save);
    }
  });

  document.addEventListener('submit', function (e) {
    var form = e.target.closest('[data-tracking-form]');
    if (!form) return;
    e.preventDefault();
    send(form.dataset.url, toPayload(form), form.querySelector('[type="submit"]'));
  });

  /* -- pages that keep themselves current ---------------------------------- */
  var live = document.querySelector('[data-tracking-live]');
  if (!live) return;

  /* Status Tracking, live like Live Monitoring (client, 20 Nov 2026): a
     station whose figures changed since the last look glows; its missing star
     pulses when the count went up; a total that changed bumps. Rows keep fixed
     groups (client, 14 Dec 2026): Missing, On alert, Normal, Antenna offline
     (data-group, views.status_group). A changed station moves to the top of
     its own group only, most recent first, kept for the visit; so a rent
     change never lifts a station above missing or alert ones. */
  var grid = live.hasAttribute('data-status-grid');
  var raised = [];                              // station ids, most recently changed first
  function snapshot() {
    var rows = {};
    live.querySelectorAll('tr[data-station]').forEach(function (tr) {
      rows[tr.dataset.station] = { sig: tr.dataset.sig, missing: +tr.dataset.missing || 0 };
    });
    var totals = {};
    live.querySelectorAll('[data-status-total]').forEach(function (el) {
      totals[el.dataset.statusTotal] = el.querySelector('dd').textContent.trim();
    });
    return { rows: rows, totals: totals };
  }
  function settle(before) {
    var body = live.querySelector('table.scr-trk-grid tbody');
    if (!body) return;
    var changed = [];
    body.querySelectorAll('tr[data-station]').forEach(function (tr) {
      var was = before.rows[tr.dataset.station];
      if (was && was.sig !== tr.dataset.sig) {
        changed.push(tr.dataset.station);
        tr.classList.add('is-changed');
        var star = tr.querySelector('.scr-trk-star');
        if (star && (+tr.dataset.missing || 0) > was.missing) star.classList.add('is-pulse');
      }
    });
    changed.forEach(function (id) {
      var at = raised.indexOf(id);
      if (at > -1) raised.splice(at, 1);
      raised.unshift(id);
    });
    // by group; within it raised stations first, in the order they changed; the rest keep the server's order
    var rows = Array.prototype.slice.call(body.querySelectorAll('tr[data-station]'));
    var server = new Map(rows.map(function (tr, n) { return [tr, n]; }));
    function rank(tr) {
      var at = raised.indexOf(tr.dataset.station);
      return at > -1 ? at : raised.length;
    }
    rows.sort(function (a, b) {
      return ((+a.dataset.group || 9) - (+b.dataset.group || 9)) || (rank(a) - rank(b)) || (server.get(a) - server.get(b));
    });
    rows.forEach(function (tr) { body.appendChild(tr); });
    live.querySelectorAll('[data-status-total]').forEach(function (el) {
      var key = el.dataset.statusTotal;
      if (before.totals[key] !== undefined && before.totals[key] !== el.querySelector('dd').textContent.trim()) {
        el.classList.add('is-bump');
      }
    });
  }

  function refresh() {
    if (document.hidden) return;
    fetch(window.location.href, { credentials: 'same-origin' }).then(function (r) {
      return r.ok ? r.text() : null;
    }).then(function (html) {
      if (!html) return;
      var fresh = new DOMParser().parseFromString(html, 'text/html').querySelector('[data-tracking-live]');
      if (!fresh) return;
      // Don't swap under an open menu or dialog, and keep what was typed in a search box.
      if (live.querySelector('.scr-menu:not([hidden])') || document.querySelector('.scr-menu-layer .scr-menu:not([hidden])')) return;
      var before = grid ? snapshot() : null;
      var typed = Array.prototype.map.call(live.querySelectorAll('.scr-search input'), function (i) { return i.value; });
      live.innerHTML = fresh.innerHTML;
      Array.prototype.forEach.call(live.querySelectorAll('.scr-search input'), function (input, n) {
        if (typed[n]) input.value = typed[n];
      });
      if (before) settle(before);
      loadStation();                          // an open station dialog stays current too
      // Its "..." menus and paged lists need byky-screen.js again (Reader CPU Approval).
      if (window.BykyScreen) window.BykyScreen.rewire(live);
    }).catch(function () { /* the next tick tries again */ });
  }
  if (grid) settle({ rows: {}, totals: {} });

  var pending = null;
  function soon() {
    clearTimeout(pending);
    pending = setTimeout(refresh, 500);
  }

  function listen(delay) {
    try {
      var socket = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/tracking/');
      socket.onmessage = soon;
      socket.onopen = function () { delay = 2000; };
      socket.onclose = function () { setTimeout(function () { listen(Math.min(delay * 2, 60000)); }, delay); };
    } catch (e) { /* the poll below carries on */ }
  }
  listen(2000);
  // Status Tracking looks again every 30 s: "in alert" (over a minute unheard)
  // is not an engine event, so only a look catches it.
  setInterval(refresh, grid ? 30000 : 60000);
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) refresh();          // catch up on what a hidden tab skipped
  });
})();
