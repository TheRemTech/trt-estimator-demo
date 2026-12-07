/* Phone job screen. Queues punch checks and change orders on this phone. Nothing is emailed. */
var PHONE_APP_VERSION = 46;
function hasFirstAndLast(name) {
  return String(name || "").trim().split(/\s+/).filter(Boolean).length >= 2;
}

function phoneQueueStatus(waiting, offline) {
  var count = Number(waiting) || 0;
  if (count < 1 || !offline) {
    return "";
  }
  return (
    count +
    " saved on this phone. They file when the signal is back. Filing twice does not duplicate."
  );
}

/* Miles to tenths, half up. A blank or zero figure is not a distance. */
function phoneMilesTenths(text) {
  var raw = String(text == null ? "" : text).trim();
  if (!/^\d+(\.\d+)?$/.test(raw)) {
    return null;
  }
  var parts = raw.split(".");
  var whole = parseInt(parts[0], 10);
  var frac = (parts[1] || "") + "00";
  var tenth = parseInt(frac.charAt(0), 10);
  if (parseInt(frac.charAt(1), 10) >= 5) {
    tenth += 1;
  }
  return whole * 10 + tenth;
}

function phoneFormatTenths(tenths) {
  var whole = Math.floor(tenths / 10);
  var tenth = tenths % 10;
  return String(whole) + "." + String(tenth);
}

function phoneDoubledMiles(oneWay) {
  var tenths = phoneMilesTenths(oneWay);
  if (tenths == null || tenths <= 0) {
    return "";
  }
  return phoneFormatTenths(tenths * 2);
}

function phoneApplySuggest(model, oneWay) {
  var stored = String(oneWay == null ? "" : oneWay).trim();
  var tenths = phoneMilesTenths(stored);
  if (!stored || tenths == null || tenths <= 0) {
    model.fromSuggest = false;
    return model;
  }
  model.oneWay = stored;
  model.fromSuggest = true;
  model.miles = model.checked ? phoneDoubledMiles(stored) : stored;
  return model;
}

function phoneToggleRoundTrip(model, checked) {
  model.checked = !!checked;
  if (model.fromSuggest && model.oneWay) {
    model.miles = model.checked ? phoneDoubledMiles(model.oneWay) : model.oneWay;
  }
  return model;
}

function phoneTypeMiles(model, text) {
  model.fromSuggest = false;
  model.miles = String(text == null ? "" : text);
  return model;
}

function phoneLogTripNote(model) {
  if (!model || !model.fromSuggest || !model.checked || !model.oneWay) {
    return "";
  }
  var doubled = phoneDoubledMiles(model.oneWay);
  if (doubled && String(model.miles) === doubled) {
    return "round trip";
  }
  return "";
}

function phoneEscapeApplied(text) {
  return String(text || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function phoneAppliedLines(rows) {
  var lines = [];
  if (!Array.isArray(rows)) {
    return lines;
  }
  for (var i = 0; i < rows.length; i++) {
    var text = String(rows[i] == null ? "" : rows[i]).replace(/^\s+|\s+$/g, "");
    if (text) {
      lines.push(text);
    }
  }
  return lines;
}

var BOARD_FETCH_MS = 10000;
var BOARD_RETRY_MS = 2000;

function boardLoadErrorText() {
  return "Couldn't load jobs. Tap to retry.";
}

function phonePollAllowed(stateName) {
  return stateName === "visible";
}

function runBoardLoad(fetchOnce) {
  function attempt() {
    return Promise.resolve().then(fetchOnce);
  }
  function afterFail() {
    return new Promise(function (resolve) {
      setTimeout(resolve, BOARD_RETRY_MS);
    }).then(attempt);
  }
  function failed() {
    throw new Error(boardLoadErrorText());
  }
  return attempt().then(null, afterFail).then(null, failed);
}

function otherJobTotalLine(total) {
  var text = String(total == null ? "" : total).replace(/[$,]/g, "").trim();
  if (!text || text === "-") {
    return "";
  }
  return "Total $" + text;
}

function notBilledLine(amount) {
  var text = String(amount == null ? "" : amount).replace(/[$,]/g, "").trim();
  if (!text) {
    return "";
  }
  var value = Number(text);
  if (!(value > 0)) {
    return "";
  }
  if (text.slice(-3) === ".00") {
    text = text.slice(0, -3);
  }
  var parts = text.split(".");
  parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return "Not billed $" + parts.join(".");
}

function payingLine(row) {
  if (!row || row.number == null || row.number === "") {
    return "";
  }
  var raw = String(row.label || row.type || "Invoice").trim();
  var type = raw ? raw.charAt(0).toUpperCase() + raw.slice(1) : "Invoice";
  var bal = String(row.balance == null || row.balance === "" ? "0.00" : row.balance);
  if (bal.indexOf(".") < 0) {
    bal += ".00";
  }
  return "Paying #" + row.number + " " + type + " · $" + bal;
}

function tapInvoiceHint(count) {
  return Number(count) >= 2 ? "Tap an invoice to pay it." : "";
}

function phoneAppliedHtml(lines) {
  var rows = phoneAppliedLines(lines);
  var html = "";
  for (var i = 0; i < rows.length; i++) {
    html += '<p class="status-line" data-applied="1">' + phoneEscapeApplied(rows[i]) + "</p>";
  }
  return html;
}

function payLinkBelongs(saved, picked) {
  if (!saved) {
    return false;
  }
  if (saved.invoice == null || saved.invoice === "") {
    return true;
  }
  if (!picked) {
    return true;
  }
  return String(saved.invoice) === String(picked.number);
}

function payLinkSavedLine(saved, picked) {
  if (!saved || saved.paid || !payLinkBelongs(saved, picked)) {
    return "";
  }
  if (saved.invoice == null || saved.invoice === "") {
    return "";
  }
  var amount = String(saved.amount == null ? "" : saved.amount).replace(/[$,]/g, "").trim();
  if (!amount) {
    return "";
  }
  if (amount.slice(-3) === ".00") {
    amount = amount.slice(0, -3);
  }
  return "Pay link for $" + amount + " on #" + saved.invoice;
}

(function () {
  var params = new URLSearchParams(location.search);
  var main = document.getElementById("main");
  var badge = document.getElementById("badge");
  var statusEl = document.getElementById("status");
  var state = {
    screen: "list",
    board: null,
    jobKey: "",
    waiting: 0,
    editing: "",
    note: "",
    overpay: null,
    applied: [],
    appliedJob: "",
    selectedInvoice: "",
    logAmount: "",
    logAmountEdited: false,
    cardAmount: "",
    cardAmountEdited: false,
    cardType: "deposit",
    payLink: null,
    payLinkBusy: false,
    makingNewInvoice: false,
    otherPaidOpen: false,
    contractPaidOpen: false,
    refreshBusy: false,
    pollTimer: null,
    boardError: "",
    mile: {
      ready: false,
      error: "",
      notice: "",
      banner: "",
      pendingDraft: null,
      pendingDate: "",
      today: "",
      homeBase: "",
      serverFrom: "",
      serverFromKnown: false,
      fromTouched: false,
      fromText: "",
      toText: "",
      prefill: false,
      places: [],
      vehicles: [],
      purposes: [],
      lastPurpose: "",
      defaultVehicleId: "",
      vehicleForPurpose: {},
      vehicleTouched: false,
      oneWay: "",
      fromSuggest: false,
      filling: false,
      log: [],
    },
  };

  function clientId() {
    if (window.crypto && crypto.randomUUID) {
      return crypto.randomUUID().replace(/-/g, "");
    }
    return "phone" + Date.now().toString(16) + Math.random().toString(16).slice(2, 10);
  }

  function esc(text) {
    return String(text || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function offlineNow() {
    return params.get("offline") === "1" || !navigator.onLine;
  }

  function paintBadge() {
    var offline = offlineNow();
    badge.textContent = offline ? "Offline" : "Online";
    badge.className = offline ? "badge offline" : "badge";
    var hold = phoneQueueStatus(state.waiting, offline);
    statusEl.textContent = hold || state.note || "";
  }

  function formFieldFocused() {
    var el = document.activeElement;
    if (!el || el === document.body) {
      return false;
    }
    var tag = String(el.tagName || "").toUpperCase();
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
      return true;
    }
    if (el.isContentEditable) {
      return true;
    }
    return false;
  }

  function changeFormInProgress() {
    if (state.screen !== "change") {
      return false;
    }
    var desc = document.getElementById("co-desc");
    var amt = document.getElementById("co-amt");
    var name = document.getElementById("co-name");
    var canvas = document.getElementById("sign");
    if (desc && String(desc.value || "").trim()) {
      return true;
    }
    if (amt && String(amt.value || "").trim()) {
      return true;
    }
    if (name && String(name.value || "").trim()) {
      return true;
    }
    if (canvas && canvas.dataset && canvas.dataset.signed === "1") {
      return true;
    }
    return false;
  }

  function refreshBlocked() {
    if (state.refreshBusy) {
      return true;
    }
    if (state.editing) {
      return true;
    }
    if (formFieldFocused()) {
      return true;
    }
    if (changeFormInProgress()) {
      return true;
    }
    return false;
  }

  function markPaidPayLinks() {
    var jobs = [];
    if (state.board) {
      jobs = (state.board.today || []).concat(state.board.jobs || []);
    }
    for (var i = 0; i < jobs.length; i++) {
      jobHasUnpaidPayLink(jobs[i]);
    }
  }

  function jobHasUnpaidPayLink(job) {
    if (!job || !state.payLink || state.payLink.job !== jobId(job)) {
      return false;
    }
    if (!(state.payLink.card_url || state.payLink.ach_url)) {
      return false;
    }
    if (state.payLink.paid) {
      return false;
    }
    var rows = job.open_invoices || [];
    var want = state.payLink.invoice != null ? String(state.payLink.invoice) : "";
    if (want) {
      for (var i = 0; i < rows.length; i++) {
        if (String(rows[i].number) === want) {
          return true;
        }
      }
      state.payLink.paid = true;
      return false;
    }
    if (boardNewerThanLink() && jobLooksPaid(job)) {
      // No invoice number on the saved link: a paid board with nothing open
      // means the link was used.
      state.payLink.paid = true;
      return false;
    }
    if (state.payLink.openTotalAt == null) {
      state.payLink.openTotalAt = String(job.open_total || "");
      return true;
    }
    if (String(job.open_total || "") !== state.payLink.openTotalAt) {
      state.payLink.paid = true;
      return false;
    }
    return true;
  }

  function boardNewerThanLink() {
    var saved = Number(state.payLink && state.payLink.savedAt || 0);
    var seq = Number(state.boardSeq || 0);
    return !!saved && seq > saved;
  }

  function jobLooksPaid(job) {
    if (!job || (job.open_invoices || []).length) {
      return false;
    }
    if (String(job.status || "") === "Paid") {
      return true;
    }
    var total = String(job.open_total == null ? "" : job.open_total).replace(/[$,]/g, "").trim();
    return total !== "" && Number(total) === 0;
  }

  function blurFormField() {
    var el = document.activeElement;
    if (el && el !== document.body && typeof el.blur === "function") {
      el.blur();
    }
  }

  function boardTimeLabel() {
    var raw = state.board && state.board.saved_at;
    var m = /T(\d{2}):(\d{2})/.exec(String(raw || ""));
    if (!m) {
      return "";
    }
    var h = Number(m[1]);
    var ap = h >= 12 ? "PM" : "AM";
    h = h % 12 || 12;
    return h + ":" + m[2] + " " + ap;
  }

  function boardHasUnpaidPayLink() {
    var picked = findJob();
    if (picked && jobHasUnpaidPayLink(picked)) {
      return true;
    }
    if (!state.board) {
      return false;
    }
    var jobs = (state.board.today || []).concat(state.board.jobs || []);
    for (var i = 0; i < jobs.length; i++) {
      if (jobHasUnpaidPayLink(jobs[i])) {
        return true;
      }
    }
    return false;
  }

  function stopPayPoll() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  var PAY_POLL_CAP_MS = 15 * 60 * 1000;

  function payPollKey() {
    if (state.payLink) {
      return [state.payLink.job, state.payLink.invoice == null ? "" : state.payLink.invoice].join("|");
    }
    var job = findJob();
    return job ? jobId(job) : "";
  }

  function payPollCapped(key) {
    if (!state.pollStarts) {
      state.pollStarts = {};
    }
    if (state.pollStarts[key] == null) {
      state.pollStarts[key] = Date.now();
    }
    return Date.now() - state.pollStarts[key] >= PAY_POLL_CAP_MS;
  }

  function updatePayPoll() {
    var want =
      !offlineNow() &&
      phonePollAllowed(document.visibilityState) &&
      jobWatch(findJob()) &&
      !payPollCapped(payPollKey());
    if (!want) {
      stopPayPoll();
      return;
    }
    if (state.pollTimer) {
      return;
    }
    state.pollTimer = setInterval(function () {
      // Each link polls for 15 minutes at most. Coming back to the app
      // still reloads the board, so the page shows the current state.
      if (
        !phonePollAllowed(document.visibilityState) ||
        !jobWatch(findJob()) ||
        payPollCapped(payPollKey())
      ) {
        stopPayPoll();
        return;
      }
      // A form in use skips this tick only. The poll keeps running so the
      // pay link still clears once the form is done.
      softRefresh("poll");
    }, 30000);
  }

  function rowWatch(row) {
    if (!row) {
      return "";
    }
    var status = String(row.bank_status || "");
    if (status === "failed") {
      return "stop";
    }
    if (status === "processing") {
      return "processing";
    }
    var exp = Number(row.link_expires || 0);
    if (exp) {
      var ms = exp < 1000000000000 ? exp * 1000 : exp;
      if (Date.now() > ms) {
        return "";
      }
    }
    if ((row.card_url || row.ach_url) && row.open !== false) {
      return "link";
    }
    return "";
  }

  function jobWatch(job) {
    var rows = ((job && job.contract_invoices) || []).concat((job && job.open_invoices) || []);
    var link = false;
    var i;
    for (i = 0; i < rows.length; i++) {
      var why = rowWatch(rows[i]);
      if (why === "stop") {
        return "";
      }
      if (why === "processing") {
        return "processing";
      }
      if (why === "link") {
        link = true;
      }
    }
    if (link) {
      return "link";
    }
    if (state.payLink && !state.payLink.paid && (state.payLink.card_url || state.payLink.ach_url)) {
      return "link";
    }
    return "";
  }

  function softRefresh(reason) {
    reason = reason || "";
    if (offlineNow() && reason === "button") {
      state.note = "Offline - refresh needs a signal.";
      paintBadge();
      return Promise.resolve();
    }
    if (reason === "button" && !state.editing && !changeFormInProgress() && formFieldFocused()) {
      // A tap on Refresh means "check now". A field left focused (iOS keeps
      // the amount box focused) should not swallow it.
      blurFormField();
    }
    if (refreshBlocked()) {
      if (reason === "button" || changeFormInProgress()) {
        state.note = changeFormInProgress()
          ? "Refresh is paused: the change order form has text or a signature. Save it or clear it."
          : "Finish editing first, then refresh.";
        paintBadge();
      }
      return Promise.resolve();
    }
    if (state.refreshBusy) {
      return Promise.resolve();
    }
    state.refreshBusy = true;
    var btn = document.getElementById("refresh-btn");
    if (btn) {
      btn.disabled = true;
    }
    if (reason === "button") {
      state.note = "Refreshing…";
      paintBadge();
    }
    return loadBoard()
      .then(function () {
        ensureDefaultJob();
        state.refreshBusy = false;
        if (reason === "button") {
          if (state.boardError) {
            state.note = "Refresh failed. Pay status may be old. Try again.";
          } else {
            var at = boardTimeLabel();
            state.note = at ? "Updated " + at + "." : "Updated.";
          }
        }
        render();
        refreshCount();
        updatePayPoll();
      })
      .catch(function () {
        state.refreshBusy = false;
        if (reason === "button") {
          state.note = "Refresh failed. Try again when online.";
        }
        paintBadge();
        var again = document.getElementById("refresh-btn");
        if (again) {
          again.disabled = false;
        }
        updatePayPoll();
      });
  }

  function jobId(job) {
    return [job.job_key, job.year, job.work || ""].join("|");
  }

  // Prefer board last_activity (ISO). Else newest signed CO / punch created_at.
  // Year alone is a weak floor. The Jobs list order comes from the board
  // (newest last_activity first). This score only picks the default job.
  function jobRecency(job) {
    if (!job) {
      return "";
    }
    if (job.last_activity) {
      return String(job.last_activity);
    }
    var best = "";
    var orders = job.change_orders || [];
    for (var i = 0; i < orders.length; i++) {
      var signed = String((orders[i] && orders[i].signed_at) || "");
      if (signed > best) {
        best = signed;
      }
    }
    var punch = job.punch || [];
    for (var j = 0; j < punch.length; j++) {
      var created = String((punch[j] && punch[j].created_at) || "");
      if (created > best) {
        best = created;
      }
    }
    if (best) {
      return best;
    }
    return String(job.year || "") + "-01-01T00:00:00";
  }

  function mostRecentJob(jobs) {
    var best = null;
    var bestKey = "";
    for (var i = 0; i < (jobs || []).length; i++) {
      var job = jobs[i];
      var key = jobRecency(job) + "\0" + jobId(job);
      if (!best || key > bestKey) {
        best = job;
        bestKey = key;
      }
    }
    return best;
  }

  function findJob() {
    var jobs = (state.board && state.board.jobs) || [];
    for (var i = 0; i < jobs.length; i++) {
      if (jobId(jobs[i]) === state.jobKey) {
        return jobs[i];
      }
    }
    return null;
  }

  function localOps() {
    try {
      var raw = JSON.parse(localStorage.getItem("trt-phone-view-local") || "[]");
      return Array.isArray(raw) ? raw : [];
    } catch (err) {
      return [];
    }
  }

  function saveLocal(ops) {
    localStorage.setItem("trt-phone-view-local", JSON.stringify(ops || []));
  }

  function remember(op) {
    var ops = localOps().filter(function (row) {
      return row.client_id !== op.client_id;
    });
    ops.push(op);
    saveLocal(ops);
  }

  function dropLocal(ids) {
    var skip = {};
    (ids || []).forEach(function (id) {
      skip[id] = true;
    });
    saveLocal(localOps().filter(function (row) {
      return !skip[row.client_id];
    }));
  }

  function visiblePunch(job) {
    var items = (job.punch || []).map(function (item) {
      return {
        id: item.id,
        text: item.text,
        done: !!item.done,
        local: false,
      };
    });
    localOps().forEach(function (op) {
      if (!op || op.job_key !== job.job_key || String(op.year) !== String(job.year) || op.work !== job.work) {
        return;
      }
      if (op.kind === "punch") {
        var localId = "local-" + op.client_id;
        var found = false;
        items.forEach(function (item) {
          if (item.id === localId) {
            found = true;
            item.text = op.text;
            item.done = !!op.done;
          }
        });
        if (!found) {
          items.push({ id: localId, text: op.text, done: !!op.done, local: true, client_id: op.client_id });
        }
      }
      if (op.kind === "punch_done") {
        items.forEach(function (item) {
          if (item.id === op.punch_id) {
            item.done = op.done !== false;
          }
        });
      }
      if (op.kind === "punch_edit") {
        items.forEach(function (item) {
          if (item.id === op.punch_id) {
            item.text = op.text;
          }
        });
      }
    });
    return items;
  }

  function queue(kind, body) {
    var job = findJob();
    if (!job) {
      return Promise.resolve();
    }
    var item = {
      client_id: body.client_id || clientId(),
      job_key: job.job_key,
      year: job.year,
      work: job.work,
      kind: kind,
      created_at: new Date().toISOString(),
    };
    Object.keys(body).forEach(function (key) {
      item[key] = body[key];
    });
    item.client_id = body.client_id || item.client_id;
    item.kind = kind;
    remember(item);
    if (kind === "deposit") {
      state.reloadApp = false;
      item.app_version = PHONE_APP_VERSION;
      item.tapped_at = new Date().toISOString();
      if (offlineNow() || typeof fetch !== "function") {
        state.note = "Link not made, tap again";
        return Promise.reject(new Error("offline"));
      }
      return sendItemDirect(item).catch(function () {
        if (!state.note || String(state.note).indexOf("Link not made, tap again") !== 0) {
          state.note = "Link not made, tap again";
        }
        if (state.reloadApp) {
          setTimeout(function () {
            if (window.location && typeof window.location.reload === "function") {
              window.location.reload();
            }
          }, 1200);
        }
        return Promise.reject(new Error("sync"));
      });
    }
    function filed() {
      return refreshCount().then(function () {
        return syncNow();
      });
    }
    function fallback() {
      return sendItemDirect(item).catch(function () {});
    }
    if (!window.TRTPhoneQueue || typeof TRTPhoneQueue.putItem !== "function") {
      return fallback(new Error("queue"));
    }
    return TRTPhoneQueue.putItem(item).then(filed).catch(fallback);
  }

  function applySyncResult(item, row) {
    if (!item) {
      return false;
    }
    if (row && row.ok) {
      if (row.kind === "deposit" && (row.card_url || row.ach_url)) {
        var cardLines = phoneAppliedLines(row.applied);
        state.payLink = {
          job: [item.job_key, item.year, item.work || ""].join("|"),
          card_url: row.card_url || "",
          ach_url: row.ach_url || "",
          amount: row.amount || "",
          fee: row.fee || "",
          invoice: row.invoice_number != null ? row.invoice_number : (row.number || row.invoice || null),
          invoice_type: row.invoice_type || "",
          applied: cardLines,
          paid: false,
          savedAt: Number(state.boardSeq || 0),
        };
        state.note = "Pay link saved. Open it, or copy it into a text. Nothing was emailed.";
      }
      if (row.kind === "payment") {
        var lines = phoneAppliedLines(row.applied);
        state.appliedJob = [item.job_key, item.year, item.work || ""].join("|");
        state.selectedInvoice = "";
        state.logAmount = "";
        state.logAmountEdited = false;
        if (!lines.length) {
          state.applied = [];
          state.note = "This phone did not get an applied-to line. Check the invoice on the desk.";
        } else {
          state.applied = lines;
          state.note = lines.join("\n");
        }
        if (row.books_warning) {
          state.note = state.note
            ? state.note + "\n" + String(row.books_warning)
            : String(row.books_warning);
        }
      }
      return true;
    }
    if (row && row.needs_confirm) {
      state.overpay = {
        job: [item.job_key, item.year, item.work || ""].join("|"),
        amount_due: String(row.amount_due || ""),
        payment: String(row.payment || ""),
        overpay: String(row.overpay || ""),
        amount: item.amount,
        method: item.method,
        check_number: item.check_number || "",
        apply_to: item.apply_to || "",
      };
      state.applied = [];
      state.appliedJob = "";
      state.note = "Amount due $" + state.overpay.amount_due
        + ". Payment entered $" + state.overpay.payment
        + ". Overpay $" + state.overpay.overpay + ".";
      return true;
    }
    if (row && row.error) {
      if (item.kind === "payment") {
        state.applied = [];
        state.appliedJob = "";
      }
      state.note = String(row.error);
      if (row.app_update) {
        state.note = String(row.error) + "\n" + String(row.app_update);
        state.reloadApp = true;
      }
      return row.retry === false;
    }
    return false;
  }

  function sendItemDirect(item) {
    if (offlineNow() || typeof fetch !== "function") {
      return Promise.reject(new Error("queue"));
    }
    return fetch("/phone-view/sync", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items: [item] }),
    })
      .then(goToSignIn)
      .then(function (res) {
        if (!res || !res.ok) {
          throw new Error("sync");
        }
        return res.json();
      })
      .then(function (body) {
        var row = (body.results || [])[0];
        var drop = applySyncResult(item, row);
        if (drop) {
          dropLocal([item.client_id]);
        }
        if (!row || !row.ok) {
          throw new Error("sync");
        }
        return loadBoard().then(refreshCount).then(function () {
          updatePayPoll();
        });
      });
  }

  function refreshCount() {
    if (!window.TRTPhoneQueue || !window.indexedDB) {
      paintBadge();
      return Promise.resolve();
    }
    return TRTPhoneQueue.allItems()
      .then(function (items) {
        state.waiting = items.length;
        paintBadge();
      })
      .catch(function () {
        paintBadge();
      });
  }

  var MILE_DRAFT_KEY = "trt-phone-mile-draft";
  var MILE_DRAFT_NOTE = "Your trip wasn't saved yet. Check it and tap Save.";

  function mileStorage() {
    try {
      if (typeof localStorage === "undefined" || !localStorage || typeof localStorage.getItem !== "function") {
        return null;
      }
      return localStorage;
    } catch (err) {
      return null;
    }
  }

  function readMileageDraft() {
    var store = mileStorage();
    if (!store) {
      return null;
    }
    try {
      var raw = store.getItem(MILE_DRAFT_KEY);
      if (!raw) {
        return null;
      }
      var data = JSON.parse(raw);
      if (!data || typeof data !== "object") {
        return null;
      }
      return data;
    } catch (err) {
      return null;
    }
  }

  function writeMileageDraft(draft) {
    var store = mileStorage();
    if (!store || typeof store.setItem !== "function") {
      return;
    }
    try {
      store.setItem(MILE_DRAFT_KEY, JSON.stringify(draft));
    } catch (err) {
      return;
    }
  }

  function clearMileageDraft() {
    state.mile.pendingDraft = null;
    state.mile.pendingDate = "";
    var store = mileStorage();
    if (!store || typeof store.removeItem !== "function") {
      return;
    }
    try {
      store.removeItem(MILE_DRAFT_KEY);
    } catch (err) {
      return;
    }
  }

  function draftHasTypedTrip(draft) {
    if (!draft) {
      return false;
    }
    return !!(
      String(draft.fromText || "").trim() ||
      String(draft.fromPlace || "").trim() ||
      String(draft.toText || "").trim() ||
      String(draft.toPlace || "").trim() ||
      String(draft.miles || "").trim() ||
      draft.roundTrip ||
      String(draft.purpose || "").trim() ||
      String(draft.notes || "").trim() ||
      String(draft.truck || "").trim()
    );
  }

  function mileageFormOpen() {
    return !!(document.getElementById("mile-save") || document.getElementById("mile-from-text"));
  }

  function stashMileageDraft() {
    if (!mileageFormOpen()) {
      return;
    }
    var roundEl = document.getElementById("mile-round");
    var draft = {
      fromPlace: fieldValue("mile-from-place"),
      fromText: fieldValue("mile-from-text"),
      toPlace: fieldValue("mile-to-place"),
      toText: fieldValue("mile-to-text"),
      miles: fieldValue("mile-miles"),
      roundTrip: !!(roundEl && roundEl.checked),
      purpose: fieldValue("mile-purpose"),
      truck: fieldValue("mile-vehicle"),
      date: state.mile.pendingDate || state.mile.today || "",
      notes: fieldValue("mile-other"),
      oneWay: state.mile.oneWay || "",
      fromSuggest: !!state.mile.fromSuggest,
    };
    if (!draftHasTypedTrip(draft)) {
      return;
    }
    draft.applied = false;
    writeMileageDraft(draft);
    state.mile.pendingDraft = draft;
  }

  function applyMileageDraft(draft) {
    if (!draft) {
      return;
    }
    draft.applied = false;
    state.mile.pendingDraft = draft;
    state.mile.pendingDate = String(draft.date || "");
    state.mile.fromTouched = true;
    state.mile.fromText = String(draft.fromText || "");
    state.mile.toText = String(draft.toText || "");
    state.mile.oneWay = String(draft.oneWay || "");
    state.mile.fromSuggest = !!draft.fromSuggest;
    state.mile.banner = MILE_DRAFT_NOTE;
    state.mile.notice = MILE_DRAFT_NOTE;
  }

  function fillMileageDraftFields() {
    var draft = state.mile.pendingDraft;
    if (!draft || draft.applied || !document.getElementById("mile-save")) {
      return;
    }
    function setValue(id, value) {
      var el = document.getElementById(id);
      if (el) {
        el.value = value || "";
      }
    }
    setValue("mile-from-place", draft.fromPlace);
    setValue("mile-from-text", draft.fromText);
    setValue("mile-to-place", draft.toPlace);
    setValue("mile-to-text", draft.toText);
    setValue("mile-miles", draft.miles);
    setValue("mile-purpose", draft.purpose);
    setValue("mile-other", draft.notes);
    if (draft.truck) {
      setValue("mile-vehicle", draft.truck);
      state.mile.vehicleTouched = true;
    }
    var roundEl = document.getElementById("mile-round");
    if (roundEl) {
      roundEl.checked = !!draft.roundTrip;
    }
    if (draft.purpose === "Other") {
      var other = document.getElementById("mile-other");
      if (other && other.classList) {
        other.classList.remove("hidden");
      }
    }
    draft.applied = true;
  }

  function showMileProblem(text) {
    var line = text || "That leg did not save.";
    state.mile.banner = line;
    var banner = document.getElementById("mile-banner");
    if (banner) {
      banner.textContent = line;
    }
    var msg = document.getElementById("mile-msg");
    if (msg) {
      msg.textContent = line;
    }
  }

  function clearMileProblem() {
    state.mile.banner = "";
    var banner = document.getElementById("mile-banner");
    if (banner) {
      banner.textContent = "";
    }
  }

  function goToSignIn(res) {
    if (res && res.status === 401) {
      try {
        stashMileageDraft();
      } catch (err) {
        /* the sign-in redirect still has to run */
      }
      var next = window.location.pathname + window.location.search;
      window.location.assign("/app-login?next=" + encodeURIComponent(next));
    }
    return res;
  }

  function cardLinkTap(item) {
    return !!(item && item.kind === "deposit");
  }

  function syncNow() {
    if (offlineNow() || !window.TRTPhoneQueue) {
      return Promise.resolve();
    }
    return TRTPhoneQueue.allItems()
      .then(function (items) {
        var mine = TRTPhoneQueue.dedupe(items);
        var drops = mine.filter(cardLinkTap);
        var rest = mine.filter(function (item) { return !cardLinkTap(item); });
        function syncRest() {
          if (!rest.length) {
            return;
          }
          return fetch("/phone-view/sync", {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ items: rest }),
          })
          .then(goToSignIn)
          .then(function (res) {
            if (!res.ok) {
              throw new Error("sync");
            }
            return res.json();
          })
          .then(function (body) {
            var done = [];
            (body.results || []).forEach(function (row, index) {
              var item = rest[index];
              if (applySyncResult(item, row)) {
                done.push(item.client_id);
              }
            });
            return TRTPhoneQueue.deleteIds(done).then(function () {
              dropLocal(done);
              return loadBoard().then(refreshCount).then(function () {
                updatePayPoll();
              });
            });
          });
        }
        if (!drops.length) {
          return syncRest();
        }
        var payload = drops.map(function (item) {
          var copy = {};
          Object.keys(item).forEach(function (key) { copy[key] = item[key]; });
          copy.kind = "drop_card_link";
          return copy;
        });
        return fetch("/phone-view/sync", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items: payload }),
        })
          .then(goToSignIn)
          .then(function (res) {
            if (!res || !res.ok) {
              throw new Error("sync");
            }
            return res.json();
          })
          .then(function () {
            return TRTPhoneQueue.deleteIds(drops.map(function (item) { return item.client_id; }));
          })
          .then(function () {
            dropLocal(drops.map(function (item) { return item.client_id; }));
            return syncRest();
          });
      })
      .catch(function () {
        paintBadge();
      });
  }

  function fetchBoardOnce() {
    var ctrl = typeof AbortController === "function" ? new AbortController() : null;
    var timer = null;
    if (typeof setTimeout === "function") {
      timer = setTimeout(function () {
        if (ctrl) {
          ctrl.abort();
        }
      }, BOARD_FETCH_MS);
    }
    return fetch("/phone-view/board", {
      cache: "no-store",
      credentials: "same-origin",
      signal: ctrl ? ctrl.signal : undefined,
    }).then(goToSignIn).then(function (res) {
      if (!res || !res.ok) {
        throw new Error("board");
      }
      return res.json();
    }).finally(function () {
      if (timer !== null && typeof clearTimeout === "function") {
        clearTimeout(timer);
      }
    });
  }

  function loadBoard() {
    if (params.get("demo") === "1") {
      state.board = demoBoard();
      state.boardError = "";
      return Promise.resolve(state.board);
    }
    return runBoardLoad(fetchBoardOnce).then(function (data) {
      state.board = data;
      state.boardError = "";
      state.boardSeq = Number(state.boardSeq || 0) + 1;
      return data;
    }).catch(function () {
      state.boardError = boardLoadErrorText();
      return state.board;
    });
  }

  function demoBoard() {
    return {
      today_on: "2026-10-20",
      today: [],
      jobs: [
        {
          job_key: "Sample_100-Example-St",
          year: "2026",
          work: "kitchen",
          customer_name: "Pat Lee",
          status: "Sent",
          address: "123 Main St, Philadelphia, PA",
          phone: "(555) 010-0148",
          tel: "tel:2155550148",
          maps: "https://www.google.com/maps/dir/?api=1&destination=10%20Main%20St",
          scope: "Kitchen remodel. New cabinets and a tile floor.",
          call_blocked: false,
          today: true,
          punch: [],
          photo_href: "",
          receipt_href: "",
          change_orders: [],
          is_test: false,
          paid_to_date: "$200.00",
          cleared_paid: "200.00",
          contract_total: "1200.00",
          leftover: "1000.00",
          open_total: "1000.00",
          open_invoices: [
            { number: 1004, type: "service", balance: "500.00" },
            { number: 1008, type: "final", balance: "500.00" },
          ],
          contract_invoices: [
            {
              number: 1008,
              type: "final",
              label: "Final",
              total: "500.00",
              paid: "0.00",
              balance: "500.00",
              open: true,
              payments: [],
            },
            {
              number: 1009,
              type: "progress",
              label: "Progress",
              total: "40.00",
              paid: "0.00",
              balance: "40.00",
              open: true,
              payments: [],
            },
          ],
          other_work: [
            {
              number: 1004,
              type: "service",
              label: "Service",
              total: "500.00",
              paid: "0.00",
              balance: "500.00",
              open: true,
              payments: [],
            },
          ],
        },
      ],
      deposit_ready: true,
      deposit_reason: "",
      payment_help: "",
    };
  }

  /* phone mileage log: typed miles, one From and one To.
     Saved places are visible selects: placeOptions, mile-from-place,
     mile-to-place, plus mile-from-text and mile-to-text.
     Suggest miles fills a saved one-way figure. When none is saved, the
     server looks up the drive and the phone shows that error text.
     Round trip doubles that figure in the miles field. Typed miles are
     left as typed. From starts as the last To logged today, else Home.
     logTripHtml is the On site Log trip. mile-save is the Mileage Log trip.
     Pay-link chrome (Open, Copy link, Share) stays on Payment. */
  function fillDemoMileage() {
    state.mile.ready = true;
    state.mile.error = "";
    state.mile.today = state.mile.today || "2026-10-20";
    state.mile.places = [
      { id: "home", name: "Home", address: "200 Example St", one_way_miles: "" },
      { id: "shop", name: "Shop", address: "200 Example St", one_way_miles: "2.0" },
      { id: "hd", name: "Home Depot", address: "123 Main St", one_way_miles: "6.2" },
    ];
    state.mile.homeBase = state.mile.homeBase || "200 Example St";
    rememberMileageDefaults(state.mile.homeBase, state.mile.homeBase);
    state.mile.vehicles = [{ id: "main-truck", name: "Main truck", label: "Main truck" }];
    state.mile.purposes = [
      "Estimate trip",
      "Sales & meetings",
      "Job-site day",
      "Supply run",
      "Dump run",
      "Other",
    ];
    state.mile.defaultVehicleId = "main-truck";
    state.mile.vehicleForPurpose = { "Dump run": "main-truck" };
  }

  function refreshOpenMileForm() {
    if (state.screen === "miles" || state.screen === "job") {
      render();
    }
  }

  function loadMileage() {
    if (state.mile.ready) {
      return Promise.resolve(state.mile);
    }
    if (params.get("demo") === "1") {
      fillDemoMileage();
      if (state.mile.pendingDraft) {
        applyMileageDraft(state.mile.pendingDraft);
      }
      refreshOpenMileForm();
      return Promise.resolve(state.mile);
    }
    if (offlineNow()) {
      state.mile.error = "Mileage needs a signal to load.";
      state.mile.ready = false;
      refreshOpenMileForm();
      return Promise.resolve();
    }
    return fetch("/phone-view/mileage", { cache: "no-store", credentials: "same-origin" })
      .then(goToSignIn)
      .then(function (res) {
        if (!res || !res.ok) {
          throw new Error("mileage");
        }
        return res.json();
      })
      .then(function (data) {
        state.mile.ready = true;
        state.mile.error = "";
        state.mile.today = data.today || "";
        state.mile.places = data.places || [];
        rememberMileageDefaults(data.from_text || "", data.home_base || "");
        state.mile.vehicles = data.vehicles || [];
        state.mile.purposes = data.purposes || [];
        state.mile.lastPurpose = data.last_purpose || "";
        state.mile.defaultVehicleId = data.default_vehicle_id || "";
        state.mile.vehicleForPurpose = data.vehicle_for_purpose || {};
        if (state.mile.pendingDraft) {
          applyMileageDraft(state.mile.pendingDraft);
        }
        refreshOpenMileForm();
      })
      .catch(function () {
        if (!state.mile.ready) {
          state.mile.error = "The mileage log did not load.";
        }
        refreshOpenMileForm();
      });
  }

  function placeOptions(blank) {
    var html = '<option value="">' + esc(blank || "Saved place") + "</option>";
    (state.mile.places || []).forEach(function (row) {
      var id = String(row.id || "").trim();
      var name = String(row.name || "").trim();
      if (!id || !name) {
        return;
      }
      html += '<option value="' + esc(id) + '">' + esc(name) + "</option>";
    });
    return html;
  }

  function placeIdFor(text) {
    var want = String(text || "").trim().toLowerCase();
    if (!want) {
      return "";
    }
    var rows = state.mile.places || [];
    var i;
    for (i = 0; i < rows.length; i++) {
      var row = rows[i];
      var name = String(row.name || "").trim().toLowerCase();
      var address = String(row.address || "").trim().toLowerCase();
      if ((name && want === name) || (address && want === address)) {
        return row.id || "";
      }
    }
    return "";
  }

  function placeLabelForId(id) {
    var want = String(id || "").trim();
    if (!want) {
      return "";
    }
    var rows = state.mile.places || [];
    var i;
    for (i = 0; i < rows.length; i++) {
      if (String(rows[i].id || "") === want) {
        return String(rows[i].address || rows[i].name || "").trim();
      }
    }
    return "";
  }

  function mileLogHtml() {
    var html = "";
    (state.mile.log || []).forEach(function (row) {
      html += '<p class="mile-log-row">' + esc(row.from) + " to " + esc(row.to) + ". " + esc(row.miles) + " miles.";
      if (row.note) {
        html += " " + esc(row.note) + ".";
      }
      html += "</p>";
    });
    return html;
  }

  function mileModel() {
    var roundEl = document.getElementById("mile-round");
    return {
      oneWay: state.mile.oneWay || "",
      fromSuggest: !!state.mile.fromSuggest,
      miles: fieldValue("mile-miles"),
      checked: !!(roundEl && roundEl.checked),
    };
  }

  function rememberMileModel(model) {
    state.mile.oneWay = model.oneWay || "";
    state.mile.fromSuggest = !!model.fromSuggest;
  }

  function setMileField(text) {
    var miles = document.getElementById("mile-miles");
    state.mile.filling = true;
    if (miles) {
      miles.value = text || "";
    }
    state.mile.filling = false;
  }

  function paintMileLog() {
    var box = document.getElementById("mile-log");
    if (box) {
      box.innerHTML = mileLogHtml();
    }
  }

  function oneWayOnThisPhone(placeId, text) {
    var rows = state.mile.places || [];
    var i;
    var wantId = String(placeId || "").trim();
    if (wantId) {
      for (i = 0; i < rows.length; i++) {
        if (String(rows[i].id || "").trim() === wantId) {
          return String(rows[i].one_way_miles || "").trim();
        }
      }
    }
    var want = String(text || "").trim().toLowerCase();
    if (!want) {
      return "";
    }
    for (i = 0; i < rows.length; i++) {
      var row = rows[i];
      var name = String(row.name || "").trim().toLowerCase();
      var address = String(row.address || "").trim().toLowerCase();
      if ((name && want === name) || (address && want === address)) {
        return String(row.one_way_miles || "").trim();
      }
    }
    return "";
  }

  function applySuggestedMiles(oneWay) {
    var model = mileModel();
    phoneApplySuggest(model, oneWay);
    rememberMileModel(model);
    var msg = document.getElementById("mile-msg");
    if (!model.fromSuggest) {
      if (msg) {
        msg.textContent = "No saved miles for that stop. Type the miles.";
      }
      return;
    }
    setMileField(model.miles);
    if (msg) {
      msg.textContent = "";
    }
  }

  // Round 16 (e): a fresh form starts on the newest trip's purpose, else the first choice. A stashed draft still wins.
  function defaultMilePurpose() {
    var list = state.mile.purposes || [];
    var last = String(state.mile.lastPurpose || "");
    if (last && list.indexOf(last) >= 0) {
      return last;
    }
    return list.length ? String(list[0]) : "";
  }

  function mileageHtml() {
    var mile = state.mile;
    if (!mile.ready) {
      return '<p class="muted">' + esc(mile.error || "Loading the mileage log.") + "</p>";
    }
    var purposes = '<option value="">Purpose</option>';
    var startPurpose = defaultMilePurpose();
    (mile.purposes || []).forEach(function (name) {
      var on = name === startPurpose ? " selected" : "";
      purposes += '<option value="' + esc(name) + '"' + on + ">" + esc(name) + "</option>";
    });
    var startVehicle = (mile.vehicleForPurpose || {})[startPurpose] || mile.defaultVehicleId;
    var vehicles = "";
    (mile.vehicles || []).forEach(function (row) {
      var selected = row.id === startVehicle ? " selected" : "";
      vehicles += '<option value="' + esc(row.id) + '"' + selected + ">" + esc(row.label || row.name) + "</option>";
    });
    return (
      '<div id="mile-log">' + mileLogHtml() + "</div>" +
      '<p class="muted">One stop. Pick a saved place or type one. Type the miles. This phone does not track the truck.</p>' +
      '<label for="mile-from-place">From</label>' +
      '<select id="mile-from-place">' + placeOptions("Saved place") + "</select>" +
      '<input id="mile-from-text" type="text" maxlength="160" autocomplete="off" placeholder="Or type where you left from" value="' + esc(mile.fromText) + '">' +
      '<label for="mile-to-place">To</label>' +
      '<select id="mile-to-place">' + placeOptions("Saved place") + "</select>" +
      '<input id="mile-to-text" type="text" maxlength="160" autocomplete="off" placeholder="Or type where you stopped" value="' + esc(mile.toText || "") + '">' +
      '<label for="mile-miles">Miles</label>' +
      '<input id="mile-miles" type="text" inputmode="decimal" maxlength="12" autocomplete="off" placeholder="Miles">' +
      '<div class="mile-suggest">' +
      '<button type="button" class="tap" id="mile-suggest">Suggest miles</button>' +
      '<label class="mile-round" for="mile-round"><input id="mile-round" type="checkbox"> Round trip</label>' +
      "</div>" +
      '<label for="mile-purpose">Purpose</label>' +
      '<select id="mile-purpose">' + purposes + "</select>" +
      '<input id="mile-other" class="hidden" type="text" maxlength="240" autocomplete="off" placeholder="Why this drive was for work">' +
      '<div class="mile-dock">' +
      '<label for="mile-vehicle">Truck</label>' +
      '<select id="mile-vehicle">' + vehicles + "</select>" +
      '<p class="mile-banner" id="mile-banner" role="alert">' + esc(mile.banner) + "</p>" +
      '<p class="muted" id="mile-msg">' + esc(mile.notice) + "</p>" +
      '<button type="button" class="primary" id="mile-save">Log trip</button>' +
      "</div>"
    );
  }

  function bindMileage() {
    var purpose = document.getElementById("mile-purpose");
    var other = document.getElementById("mile-other");
    var vehicle = document.getElementById("mile-vehicle");
    var save = document.getElementById("mile-save");
    if (purpose && other) {
      var syncOther = function () {
        if (purpose.value === "Other") {
          other.classList.remove("hidden");
        } else {
          other.classList.add("hidden");
        }
      };
      purpose.addEventListener("change", function () {
        syncOther();
        if (vehicle && !state.mile.vehicleTouched) {
          var next = (state.mile.vehicleForPurpose || {})[purpose.value] || state.mile.defaultVehicleId;
          if (next) {
            vehicle.value = next;
          }
        }
      });
      syncOther();
    }
    if (vehicle) {
      vehicle.addEventListener("change", function () {
        state.mile.vehicleTouched = true;
      });
    }
    var miles = document.getElementById("mile-miles");
    if (miles) {
      miles.addEventListener("input", function () {
        if (state.mile.filling) {
          return;
        }
        var model = mileModel();
        phoneTypeMiles(model, miles.value);
        rememberMileModel(model);
      });
    }
    var roundEl = document.getElementById("mile-round");
    if (roundEl) {
      roundEl.addEventListener("change", function () {
        var model = mileModel();
        phoneToggleRoundTrip(model, roundEl.checked);
        rememberMileModel(model);
        if (model.fromSuggest) {
          setMileField(model.miles);
        }
      });
    }
    var suggest = document.getElementById("mile-suggest");
    if (suggest) {
      suggest.addEventListener("click", suggestMiles);
    }
    if (save) {
      save.addEventListener("click", saveLeg);
    }
    function wirePlaceSelect(placeId, textId) {
      var place = document.getElementById(placeId);
      var typed = document.getElementById(textId);
      if (!place || !typed) {
        return;
      }
      // the place the dropdown held before this change (a pick, or the box's own saved place).
      var before = place.value;
      place.addEventListener("focus", function () {
        before = place.value;
      });
      place.addEventListener("change", function () {
        var label = placeLabelForId(place.value);
        if (label) {
          typed.value = label;
        } else if (!place.value && before) {
          // Back to "Saved place": clear what the last pick put in the box (its street or name), never typed text.
          var row = placeRowFor(before);
          var now = String(typed.value || "").trim();
          if (row && now && (now === String(row.address || "").trim() || now === String(row.name || "").trim())) {
            typed.value = "";
          }
        }
        before = place.value;
        if (textId === "mile-from-text") {
          state.mile.fromTouched = true;
        }
      });
      typed.addEventListener("input", function () {
        if (textId === "mile-from-text") {
          state.mile.fromTouched = true;
        }
      });
    }
    wirePlaceSelect("mile-from-place", "mile-from-text");
    wirePlaceSelect("mile-to-place", "mile-to-text");
    syncPlaceSelect("mile-from-place", "mile-from-text");
    syncPlaceSelect("mile-to-place", "mile-to-text");
    fillMileageDraftFields();
  }

  function rememberMileageDefaults(fromText, homeBase) {
    state.mile.homeBase = homeBase || "";
    state.mile.serverFrom = fromText || "";
    state.mile.serverFromKnown = true;
    if (!state.mile.fromTouched) {
      state.mile.fromText = state.mile.serverFrom;
    }
  }

  function savedHomeAddress() {
    var rows = state.mile.places || [];
    var i;
    for (i = 0; i < rows.length; i++) {
      if (String(rows[i].id || "") === "home") {
        var address = String(rows[i].address || "").trim();
        if (address) {
          return address;
        }
      }
    }
    var base = String(state.mile.homeBase || "").trim();
    if (base) {
      return base;
    }
    if (state.board && state.board.home_base) {
      return String(state.board.home_base).trim();
    }
    return "";
  }

  function syncPlaceSelect(selectId, textId) {
    var place = document.getElementById(selectId);
    var typed = document.getElementById(textId);
    if (!place || !typed) {
      return;
    }
    var id = placeIdFor(typed.value);
    if (id) {
      place.value = id;
    }
  }

  function suggestMiles() {
    var msg = document.getElementById("mile-msg");
    var stop = mileStop("mile-to-place", "mile-to-text");
    if (params.get("demo") === "1") {
      applySuggestedMiles(oneWayOnThisPhone(stop.id, stop.text));
      return;
    }
    if (offlineNow()) {
      if (msg) {
        msg.textContent = "Mileage needs a signal to suggest miles.";
      }
      return;
    }
    if (msg) {
      msg.textContent = "Checking saved miles.";
    }
    var fromStop = mileStop("mile-from-place", "mile-from-text");
    var query = "?suggest=1"
      + "&from_place_id=" + encodeURIComponent(fromStop.id)
      + "&from_text=" + encodeURIComponent(fromStop.text)
      + "&to_place_id=" + encodeURIComponent(stop.id)
      + "&to_text=" + encodeURIComponent(stop.text);
    fetch("/phone-view/mileage" + query, { cache: "no-store", credentials: "same-origin" })
      .then(goToSignIn)
      .then(function (res) {
        if (!res) {
          throw new Error("suggest");
        }
        return res.json().then(function (data) {
          return { ok: res.ok, data: data || {} };
        }, function () {
          return { ok: false, data: {} };
        });
      })
      .then(function (pack) {
        var data = pack.data || {};
        if (!pack.ok || data.ok === false) {
          var model = mileModel();
          phoneApplySuggest(model, "");
          rememberMileModel(model);
          if (msg) {
            msg.textContent = data.error || data.detail || "Saved miles did not load. Type the miles.";
          }
          return;
        }
        applySuggestedMiles(data.one_way);
      })
      .catch(function () {
        if (msg) {
          msg.textContent = "Saved miles did not load. Type the miles.";
        }
      });
  }

  function fieldValue(id) {
    var el = document.getElementById(id);
    return el && el.value ? el.value : "";
  }

  function placeRowFor(id) {
    var want = String(id || "").trim();
    var rows = state.mile.places || [];
    var i;
    for (i = 0; i < rows.length; i++) {
      if (want && String(rows[i].id || "") === want) {
        return rows[i];
      }
    }
    return null;
  }

  function mileStop(selectId, textId) {
    var text = fieldValue(textId);
    var picked = fieldValue(selectId);
    var id = picked || placeIdFor(text);
    // Round 16 (e): a saved place sends its street, never its name.
    var row = placeRowFor(id);
    var street = row ? String(row.address || "").trim() : "";
    var name = row ? String(row.name || "").trim().toLowerCase() : "";
    var typed = String(text || "").trim().toLowerCase();
    if (street && (!typed || typed === name)) {
      text = street;
    }
    return {
      id: id,
      text: text,
    };
  }

  function postMileageLeg(body) {
    return fetch("/phone-view/mileage", {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    })
      .then(goToSignIn)
      .then(function (res) {
        if (!res) {
          throw new Error("save");
        }
        return res.json().then(function (data) {
          return { ok: res.ok, data: data || {} };
        });
      });
  }

  function saveLeg() {
    var msg = document.getElementById("mile-msg");
    if (params.get("demo") === "1") {
      showMileProblem("Sample only. This leg is not saved.");
      return;
    }
    if (offlineNow()) {
      showMileProblem("Mileage needs a signal to save.");
      return;
    }
    var fromStop = mileStop("mile-from-place", "mile-from-text");
    var toStop = mileStop("mile-to-place", "mile-to-text");
    var fromTyped = fromStop.text;
    var toTyped = toStop.text;
    var model = mileModel();
    var note = phoneLogTripNote(model);
    var body = {
      from_place_id: fromStop.id,
      from_text: fromTyped,
      to_place_id: toStop.id,
      to_text: toTyped,
      miles: model.miles,
      one_way_miles: note ? model.oneWay : "",
      round_trip: note === "round trip",
      purpose: fieldValue("mile-purpose"),
      purpose_other: fieldValue("mile-other"),
      vehicle: fieldValue("mile-vehicle"),
      date: state.mile.pendingDate || state.mile.today || "",
    };
    if (msg) {
      msg.textContent = "Saving.";
    }
    clearMileProblem();
    postMileageLeg(body)
      .then(function (pack) {
        var data = pack.data || {};
        if (!pack.ok || data.ok !== true) {
          showMileProblem(data.error || data.detail || "That leg did not save.");
          return;
        }
        clearMileageDraft();
        clearMileProblem();
        state.mile.serverFrom = data.to || "";
        state.mile.serverFromKnown = true;
        if (data.purpose && (state.mile.purposes || []).indexOf(data.purpose) >= 0) {
          state.mile.lastPurpose = data.purpose;
        }
        state.mile.fromTouched = false;
        state.mile.fromText = data.to || "";
        state.mile.toText = "";
        state.mile.prefill = false;
        state.mile.notice = note ? "Leg saved. round trip." : "Leg saved.";
        state.mile.oneWay = "";
        state.mile.fromSuggest = false;
        state.mile.log.push({
          from: data.from || fromTyped,
          to: data.to || toTyped,
          miles: data.miles || model.miles,
          note: note,
        });
        paintMileLog();
        var fromPlace = document.getElementById("mile-from-place");
        var fromText = document.getElementById("mile-from-text");
        var toPlace = document.getElementById("mile-to-place");
        var toText = document.getElementById("mile-to-text");
        var miles = document.getElementById("mile-miles");
        var roundEl = document.getElementById("mile-round");
        if (fromPlace) {
          fromPlace.value = "";
        }
        if (fromText) {
          fromText.value = data.to || "";
        }
        if (toPlace) {
          toPlace.value = "";
        }
        if (toText) {
          toText.value = "";
        }
        if (miles) {
          miles.value = "";
        }
        if (roundEl) {
          roundEl.checked = false;
        }
        if (msg) {
          var line = data.miles ? "Leg saved. " + data.miles + " miles." : "Leg saved.";
          msg.textContent = note ? line + " round trip." : line;
        }
        var route = data.maps_route || "";
        openMapsRoute(route);
      })
      .catch(function () {
        showMileProblem("That leg did not save.");
      });
  }

  function homeForTrip() {
    var fromBoard = state.board && state.board.home_base ? state.board.home_base : "";
    return String(fromBoard || state.mile.homeBase || "").trim();
  }

  function canLogTrip(job) {
    var home = homeForTrip();
    var dest = job && job.address ? String(job.address).trim() : "";
    return !!(home || dest);
  }

  function openLogTrip(job) {
    if (!job || !canLogTrip(job)) {
      return;
    }
    state.jobKey = jobId(job);
    state.mile.prefill = true;
    state.mile.fromTouched = false;
    state.mile.notice = "";
    state.mile.toText = String(job.address || "").trim();
    state.mile.fromText = state.mile.serverFromKnown ? state.mile.serverFrom : savedHomeAddress();
    go("miles", { logTrip: true });
  }

  function logTripHtml(job, half) {
    if (!canLogTrip(job)) {
      return "";
    }
    var klass = half ? "tap half" : "tap";
    return (
      '<button type="button" class="' + klass + '" data-log-trip="' +
      esc(jobId(job)) +
      '">Log trip</button>'
    );
  }
  /* end phone mileage log */

  function go(screen, opts) {
    // Let detailHtml/changeHtml show "Pick a job." when nothing is selected
    // instead of silently bouncing back to the list.
    opts = opts || {};
    var changed = state.screen !== screen;
    state.screen = screen;
    if (screen === "miles") {
      state.mile.vehicleTouched = false;
      var draft = opts.logTrip ? null : (state.mile.pendingDraft || readMileageDraft());
      if (!opts.logTrip && draft && draftHasTypedTrip(draft)) {
        applyMileageDraft(draft);
      } else {
        state.mile.oneWay = "";
        state.mile.fromSuggest = false;
        state.mile.banner = "";
        if (!opts.logTrip) {
          state.mile.prefill = false;
          state.mile.toText = "";
          state.mile.fromTouched = false;
          if (state.mile.serverFromKnown) {
            state.mile.fromText = state.mile.serverFrom;
          }
        }
      }
    }
    render();
    /* (Ed, Nov 22): a new screen starts at its top, not at the list's scroll spot. */
    if (changed && typeof window !== "undefined" && typeof window.scrollTo === "function") {
      window.scrollTo(0, 0);
    }
    if (screen === "miles") {
      loadMileage();
    }
  }

  /* (Ed, Nov 22): Open always lands on On site. A second tap of the same press (a double tap, or a tap
     while the board redraws) used to land on On site's Payment button and look like Open went to Payment. For a
     moment after Open, the in-page screen buttons ignore that tap. The bottom tabs are not held. */
  var OPEN_TAP_HOLD_MS = 500;
  function openTapHeld() {
    return !!(state.openedAt && Date.now() - state.openedAt < OPEN_TAP_HOLD_MS);
  }

  function jobsLoadingHtml() {
    return (
      '<p class="muted" id="jobs-loading">Loading jobs…</p>' +
      '<div class="job-loading" aria-hidden="true"></div>' +
      '<div class="job-loading" aria-hidden="true"></div>'
    );
  }

  function render() {
    if (document.body && document.body.classList) {
      document.body.classList.toggle(
        "show-mile-dock",
        state.screen === "miles" && !!state.mile.ready
      );
    }
    var title = "Jobs";
    if (state.screen === "miles") {
      title = "Mileage";
    } else if (state.screen !== "list") {
      var picked = findJob();
      title = picked ? picked.customer_name : "Jobs";
    }
    document.getElementById("title").textContent = title;
    document.querySelectorAll("nav button").forEach(function (btn) {
      var on = btn.getAttribute("data-screen") === state.screen;
      btn.setAttribute("aria-current", on ? "page" : "false");
    });
    paintBadge();
    var refreshBtn = document.getElementById("refresh-btn");
    if (refreshBtn) {
      refreshBtn.disabled = !!state.refreshBusy;
    }
    if (state.screen === "miles") {
      main.setAttribute("aria-busy", "false");
      main.innerHTML = mileageHtml();
      bindMileage();
      updatePayPoll();
      return;
    }
    if (!state.board) {
      main.setAttribute("aria-busy", state.boardError ? "false" : "true");
      main.innerHTML = state.boardError
        ? '<p class="status-line" id="board-error">' + esc(state.boardError) +
          '</p><button type="button" class="tap" id="board-retry">Retry</button>'
        : jobsLoadingHtml();
      var earlyRetry = document.getElementById("board-retry");
      if (earlyRetry) {
        earlyRetry.addEventListener("click", function () {
          loadBoard().then(function () { render(); });
        });
      }
      updatePayPoll();
      return;
    }
    main.setAttribute("aria-busy", "false");
    markPaidPayLinks();
    if (state.screen === "change") {
      main.innerHTML = changeHtml(findJob());
    } else if (state.screen === "pay") {
      main.innerHTML = paymentHtml(findJob());
    } else if (state.screen === "job") {
      main.innerHTML = detailHtml(findJob());
    } else {
      main.innerHTML = listHtml();
    }
    bind();
    updatePayPoll();
  }

  function listHtml() {
    var today = state.board.today || [];
    var jobs = state.board.jobs || [];
    var sample = params.get("demo") === "1"
      ? '<p class="muted">Sample jobs. These are not your customers.</p>'
      : "";
    var training = state.board && state.board.training
      ? '<p class="muted">' + esc(state.board.training_note || "Training board. Real customers are hidden.") + "</p>"
      : "";
    var problem = state.boardError
      ? '<p class="status-line" id="board-error">' + esc(state.boardError) +
        '</p><button type="button" class="tap" id="board-retry">Retry</button>'
      : "";
    return (
      problem +
      training +
      sample +
      "<h2>Today</h2>" +
      '<p class="muted" id="today-note">' + esc(todayCaption()) + "</p>" +
      (today.length ? today.map(cardHtml).join("") : '<p class="muted">Nothing on today\'s list.</p>') +
      "<h2>All jobs</h2>" +
      (jobs.length ? jobs.map(cardHtml).join("") : '<p class="muted">No jobs for 2026 yet.</p>')
    );
  }

  function openExternalUrl(url) {
    var href = String(url || "").trim();
    if (!/^https:\/\/[^\s"'<>]+$/i.test(href)) {
      return false;
    }
    var a = document.createElement("a");
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    if (document.body) {
      document.body.appendChild(a);
    }
    a.click();
    if (a.parentNode) {
      a.parentNode.removeChild(a);
    }
    return true;
  }

  function openMapsRoute(route) {
    var href = String(route || "").trim();
    if (!href) {
      return;
    }
    if (!openExternalUrl(href)) {
      var msg = document.getElementById("mile-msg");
      if (msg) {
        msg.textContent = "Couldn’t open Maps.";
      }
    }
  }

  function mapsHtml(job, half) {
    var klass = half ? "tap half" : "tap";
    if (job.call_blocked) {
      return '<span class="' + klass + '">No directions</span>';
    }
    if (job.maps) {
      return '<a class="' + klass + '" href="' + esc(job.maps) + '" target="_blank" rel="noopener noreferrer">Directions</a>';
    }
    return half ? '<span class="' + klass + '">No address yet</span>' : "";
  }

  function testBadge(job) {
    if (!job || job.is_test !== true) {
      return "";
    }
    return '<p class="test-badge">TEST</p>';
  }

  function todayCaption() {
    var text = state.board && state.board.today_caption;
    if (text) {
      return String(text);
    }
    return "Jobs scheduled or on site today. Desk Today is leads, money owed, and follow-ups.";
  }

  function paymentHelpText() {
    var text = state.board && state.board.payment_help;
    if (text) {
      return String(text);
    }
    return "Paid to date is what this job has collected. Log payment records that amount. It does not post the monthly books. It does not mark the job Done.";
  }

  function cardLinkHelp() {
    return "This is the card link. It does not log cash, check, or a wallet. Deposit, not ready does not take a payment.";
  }

  function feeLine() {
    return "Credit cards add 3%. Debit, ACH, and check do not. The fee will not exceed the card processing cost.";
  }

  function cardHtml(job) {
    var work = job.work_label || job.work || "Job";
    var selected = jobId(job) === state.jobKey ? " selected" : "";
    return (
      '<article class="card' + selected + '">' +
      '<button type="button" class="job" data-open="' + esc(jobId(job)) + '">' +
      testBadge(job) +
      (job.job_number ? '<span class="job-number">' + esc(job.job_number) + "</span>" : "") +
      "<strong>" + esc(job.customer_name) + "</strong>" +
      "<span>" + esc(work) + " · " + esc(job.status) + "</span>" +
      (job.customer_credit_label
        ? '<p class="credit-owed">' + esc(job.customer_credit_label) + "</p>"
        : "") +
      (job.credit_flag_label
        ? '<p class="credit-owed">' + esc(job.credit_flag_label) + "</p>"
        : "") +
      (job.address ? "<span>" + esc(job.address) + "</span>" : "") +
      '<span class="open-word">Open</span>' +
      "</button>" +
      "</article>"
    );
  }

  function signedLine(job) {
    var count = (job.change_orders || []).length;
    if (!count) {
      return "";
    }
    var word = count === 1 ? "signed change order is" : "signed change orders are";
    return (
      '<p class="muted">' + count + " " + word +
      " in this job. The signature is on the contract.</p>"
    );
  }

  function detailHtml(job) {
    if (!job) {
      return '<p class="muted">Pick a job.</p>';
    }
    var call = job.call_blocked
      ? '<span class="tap">Do not call</span>'
      : job.tel
        ? '<a class="tap" href="' + esc(job.tel) + '">Call ' + esc(job.phone) + "</a>"
        : '<span class="tap">No phone on this job</span>';
    var maps = mapsHtml(job, false);
    var photos = "";
    if (job.photo_href) {
      photos += '<a class="tap" href="' + esc(job.photo_href) + '">Job photos</a>';
    }
    if (job.receipt_href) {
      photos += '<a class="tap" href="' + esc(job.receipt_href) + '">Receipt photos</a>';
    }
    var punch = visiblePunch(job).map(function (item) {
      if (state.editing === item.id) {
        return (
          '<div class="punch">' +
          '<label for="edit-punch">Edit punch item</label>' +
          '<input id="edit-punch" type="text" maxlength="2000" value="' + esc(item.text) + '">' +
          '<button type="button" class="primary" id="save-edit" data-id="' + esc(item.id) + '" data-client="' + esc(item.client_id || "") + '">Save</button>' +
          "</div>"
        );
      }
      var actions = item.done
        ? ""
        : '<button type="button" class="tap" data-done="' + esc(item.id) + '" data-client="' + esc(item.client_id || "") + '">Mark done</button>' +
          '<button type="button" class="ghost" data-edit="' + esc(item.id) + '">Edit</button>';
      return (
        '<div class="punch' + (item.done ? " done" : "") + '">' +
        "<p>" + esc(item.text) + "</p>" +
        actions +
        "</div>"
      );
    }).join("");
    return (
      '<p class="status-line">' + esc(job.status) + "</p>" +
      testBadge(job) +
      "<p>" + esc(job.customer_name) + "</p>" +
      (job.customer_credit_label
        ? '<p class="credit-owed">' + esc(job.customer_credit_label) + "</p>"
        : "") +
      (job.work_label ? '<p class="muted">' + esc(job.work_label) + "</p>" : "") +
      (job.address ? "<p>" + esc(job.address) + "</p>" : "") +
      (job.scope ? '<p class="muted">' + esc(job.scope) + "</p>" : "") +
      '<div class="stack">' + call + maps + logTripHtml(job, false) + photos + "</div>" +
      "<h2>Punch list</h2>" +
      '<div class="card">' +
      (punch || '<p class="muted">No punch items yet.</p>') +
      '<label for="punch">Add a punch item</label>' +
      '<input id="punch" type="text" maxlength="2000" placeholder="Touch up the casing">' +
      '<div class="stack"><button type="button" class="primary" id="add-punch">Add to punch list</button></div>' +
      "</div>" +
      signedLine(job) +
      '<div class="stack">' +
      '<button type="button" class="primary" data-screen-go="change">Change order</button>' +
      '<button type="button" class="primary" data-screen-go="pay">Payment</button>' +
      '<p class="muted">On site is the punch list. Payment is its own tab. Change is the signed change order.</p>' +
      "</div>"
    );
  }

  function depositReady() {
    return !!(state.board && state.board.deposit_ready === true);
  }

  function isZeroBalance(value) {
    var text = String(value == null ? "" : value).replace(/[$,]/g, "").trim();
    if (!/^\d+(\.\d{1,2})?$/.test(text)) {
      return false;
    }
    var parts = text.split(".");
    var frac = (parts[1] || "") + "00";
    var cents = Number(parts[0]) * 100 + Number(frac.slice(0, 2));
    return Number.isFinite(cents) && cents === 0;
  }

  function dollarsToCents(text) {
    var t = String(text || "").trim().replace(/[$,]/g, "");
    if (!/^\d+(\.\d{1,2})?$/.test(t)) {
      return null;
    }
    var parts = t.split(".");
    var frac = (parts[1] || "") + "00";
    var cents = Number(parts[0]) * 100 + Number(frac.slice(0, 2));
    if (!Number.isFinite(cents) || cents <= 0) {
      return null;
    }
    return cents;
  }

  function cardFeeCents(cents) {
    var n = BigInt(cents) * 3n;
    var q = n / 100n;
    var r = n % 100n;
    if (r >= 50n) {
      q += 1n;
    }
    return Number(q);
  }

  function moneyText(cents) {
    var n = Math.abs(cents);
    var d = Math.floor(n / 100);
    var c = String(n % 100).padStart(2, "0");
    return d + "." + c;
  }

  function previewDollars(cents) {
    var text = moneyText(cents);
    if (text.slice(-3) === ".00") {
      return text.slice(0, -3);
    }
    return text;
  }

  function moneyLabel(value, fallback) {
    var text = String(value == null ? "" : value).replace(/[$,]/g, "").trim();
    if (!text) {
      return fallback;
    }
    return text;
  }

  function invoiceTypeLabel(type) {
    var text = String(type || "").trim();
    if (!text) {
      return "Invoice";
    }
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  function chosenOpenInvoice(job) {
    var rows = (job && job.open_invoices) || [];
    var want = String(state.selectedInvoice || "");
    if (!want && job && job.prepick) {
      want = String(job.prepick);
    }
    var i;
    for (i = 0; i < rows.length; i++) {
      if (String(rows[i].number) === want) {
        return rows[i];
      }
    }
    var contracts = openContractRows(job);
    for (i = 0; i < contracts.length; i++) {
      if (String(contracts[i].number) === want) {
        return contracts[i];
      }
    }
    if (want) {
      var others = otherJobRows(job);
      for (i = 0; i < others.length; i++) {
        if (String(others[i].number) === want) {
          return others[i];
        }
      }
    }
    return rows[0] || contracts[0] || null;
  }

  function openContractRows(job) {
    return ((job && job.contract_invoices) || []).filter(function (row) {
      return row.open;
    });
  }

  function chosenContractInvoice(job) {
    var rows = openContractRows(job);
    var want = String(state.selectedInvoice || "");
    var i;
    for (i = 0; i < rows.length; i++) {
      if (String(rows[i].number) === want) {
        return rows[i];
      }
    }
    if (job && job.prepick) {
      want = String(job.prepick);
      for (i = 0; i < rows.length; i++) {
        if (String(rows[i].number) === want) {
          return rows[i];
        }
      }
    }
    return rows[0] || null;
  }

  function focusOpenContract(job) {
    if (!job || job.is_test === true || state.makingNewInvoice || state.cardAmountEdited) {
      return;
    }
    var rows = openContractRows(job);
    if (!rows.length) {
      return;
    }
    var current = String(state.selectedInvoice || "");
    var i;
    var others = otherJobRows(job);
    for (i = 0; i < others.length; i++) {
      if (String(others[i].number) === current) {
        return;
      }
    }
    for (i = 0; i < rows.length; i++) {
      if (String(rows[i].number) === current) {
        return;
      }
    }
    var chosen = chosenContractInvoice(job);
    if (!chosen) {
      return;
    }
    state.selectedInvoice = String(chosen.number);
    state.cardAmount = String(chosen.balance || "");
    if (!state.logAmountEdited) {
      state.logAmount = String(chosen.balance || "");
    }
  }

  function payScheduleHtml(job) {
    // no contract reads "No contract yet", not "Contract $-".
    // Leftover is the open contract invoices, so it says "on invoices" (a job can show
    // $0.00 leftover next to "Not billed $600").
    // a $0.00 leftover still read as "nothing owed", so the line shows only
    // when something is actually open on an invoice. Not billed / credit lines stay.
    var contractRaw = moneyLabel(job.contract_total, "");
    var contractText = contractRaw ? "$" + contractRaw : "No contract yet";
    /* (Ed, Nov 22): the service-invoice stand-in is what was billed, not a contract. */
    var billedService = !!(contractRaw && job.contract_source === "service");
    if (billedService) {
      contractText = "$" + contractRaw + " (service)";
    }
    var paid = moneyLabel(job.cleared_paid || job.paid_to_date, "0.00");
    var leftover = moneyLabel(job.leftover, "0.00");
    var leftoverNum = parseFloat(leftover);
    /* (Ed, Nov 22): with one invoice on the job, its row already shows Paid and Owed. A job line with the
       same figure is not repeated; a different figure still shows. */
    var only = soleInvoiceRow(job);
    var paidHtml = only && sameMoney(paid, only.paid) ? "" : "<p><strong>Paid to date</strong> $" + esc(paid) + "</p>";
    var leftoverHtml = (isFinite(leftoverNum) && leftoverNum !== 0 && !(only && sameMoney(leftover, only.balance)))
      ? "<p><strong>Leftover on invoices</strong> $" + esc(leftover) + "</p>"
      : "";
    var owed = String((job && job.credit_owed_label) || "").trim();
    var held = String((job && job.customer_credit_label) || "").trim();
    var owedLine = (held ? '<p class="credit-owed">' + esc(held) + "</p>" : "")
      + (owed ? '<p class="credit-owed">' + esc(owed) + "</p>" : "");
    var notBilled = notBilledLine(job && job.not_billed);
    var notBilledHtml = notBilled ? "<p>" + esc(notBilled) + "</p>" : "";
    return (
      '<div class="card" id="pay-schedule">' +
      (billedService ? "<p><strong>Billed</strong> " : "<p><strong>Contract</strong> ") + esc(contractText) + "</p>" +
      paidHtml +
      leftoverHtml +
      notBilledHtml +
      owedLine +
      "</div>"
    );
  }

  /* the one invoice on this job (contract, open, other work or another job's), else null. */
  function soleInvoiceRow(job) {
    var seen = {};
    var rows = [];
    var lists = [(job && job.contract_invoices) || [], (job && job.open_invoices) || [], (job && job.other_work) || []];
    ((job && job.other_jobs) || []).forEach(function (group) { lists.push(group.invoices || []); });
    lists.forEach(function (list) {
      list.forEach(function (row) {
        var key = String(row && row.number);
        if (!seen[key]) {
          seen[key] = true;
          rows.push(row);
        }
      });
    });
    return rows.length === 1 ? rows[0] : null;
  }

  function sameMoney(a, b) {
    var x = parseFloat(moneyLabel(a, ""));
    var y = parseFloat(moneyLabel(b, ""));
    return isFinite(x) && isFinite(y) && Math.round(x * 100) === Math.round(y * 100);
  }

  function otherWorkPaymentHtml(payment, owed) {
    /* (Ed, Nov 22): while the invoice still owes, a receipt is an earlier payment, not "Payment received".
       : no "Total charged" when there was no surcharge (it is the Applied figure again). */
    var lines = [
      owed ? "Earlier payment" : "Payment received",
      "Applied $" + moneyLabel(payment.applied, "0.00"),
      "Surcharge $" + moneyLabel(payment.surcharge, "0.00"),
    ];
    if (!isZeroBalance(moneyLabel(payment.surcharge, "0.00"))) {
      lines.push("Total charged $" + moneyLabel(payment.total_charged, "0.00"));
    }
    if (payment.customer_credit) {
      lines.push("Customer credit $" + moneyLabel(payment.customer_credit, "0.00"));
    }
    if (payment.when) {
      lines.push(String(payment.when));
    }
    if (payment.method_line) {
      lines.push(String(payment.method_line));
    }
    /* (Ed, Nov 22): no "Balance left" here. The invoice row's Owed line is the one owed figure; this
       receipt's balance was a snapshot at that payment and repeated it. */
    return lines.map(function (line) {
      return '<p class="muted" data-other-pay="1">' + esc(line) + "</p>";
    }).join("");
  }

  /* (Ed, Nov 22): an invoice row's status follows its balance. Owed $X while anything is left, Paid in full
     only at $0.00. It replaces the bare "Balance $X" line, so the row has one owed figure . */
  function rowOwedHtml(row) {
    var bal = moneyLabel(row && row.balance, "");
    var num = parseFloat(bal);
    if (!bal || !isFinite(num) || num < 0) {
      return "<p>Balance $" + esc(moneyLabel(row && row.balance, "-")) + "</p>";
    }
    if (isZeroBalance(bal)) {
      return '<p class="row-status" data-row-status="paid">Paid in full</p>';
    }
    return '<p class="row-status" data-row-status="owed"><strong>Owed $' + esc(bal) + "</strong></p>";
  }

  function openOtherWorkRow(job, number) {
    var rows = (job && job.other_work) || [];
    for (var i = 0; i < rows.length; i++) {
      if (String(rows[i].number) === String(number) && rows[i].open && !isZeroBalance(rows[i].balance)) {
        return rows[i];
      }
    }
    return null;
  }

  function rowStillOwes(row) {
    var num = parseFloat(moneyLabel(row && row.balance, ""));
    return isFinite(num) && num > 0;
  }

  function otherWorkRowHtml(row, job) {
    var number = String(row.number);
    var owed = rowStillOwes(row);
    var pays = (row.payments || []).map(function (p) { return otherWorkPaymentHtml(p, owed); }).join("");
    var generate = "";
    if (row.open && !isZeroBalance(row.balance) && job.is_test !== true && depositReady()) {
      var cents = dollarsToCents(row.balance);
      var feeNote = "";
      if (cents != null && !row.link_paid) {
        var fee = cardFeeCents(cents);
        feeNote =
          '<p class="muted">$' + previewDollars(cents) + ", $" + previewDollars(cents + fee) +
          " by credit card. 3% added if paid by credit card ($" + previewDollars(fee) + ").</p>";
      }
      generate =
        feeNote +
        '<button type="button" class="tap" id="other-generate-' + esc(number) +
        '" data-other-generate="' + esc(number) + '" data-other-balance="' +
        esc(moneyLabel(row.balance, "")) + '">Generate pay link</button>';
    }
    /* (Ed, Nov 22): an open Other-work invoice with a balance is picked by a tap, like a contract invoice. */
    var canPick = !!(row.open && !isZeroBalance(row.balance));
    var otherSelected = canPick && String(state.selectedInvoice || "") === number ? " selected" : "";
    var otherPick = canPick
      ? ' role="button" tabindex="0" aria-pressed="' + (otherSelected ? "true" : "false") +
        '" data-other-pick="' + esc(number) + '"'
      : "";
    return (
      '<div class="card' + (canPick ? " open-inv" : "") + otherSelected + '" id="other-row-' + esc(number) +
      '" data-other-open="' + (row.open ? "1" : "0") + '"' + otherPick + ">" +
      "<p><strong>#" + esc(number) + "</strong> " + esc(row.label || invoiceTypeLabel(row.type)) + "</p>" +
      "<p>Total $" + esc(moneyLabel(row.total, "-")) + "</p>" +
      "<p>Paid $" + esc(moneyLabel(row.paid, "0.00")) + "</p>" +
      rowOwedHtml(row) +
      pays +
      generate +
      "</div>"
    );
  }

  function bankNoticeHtml(row) {
    var status = String(row && row.bank_status || "");
    var typeName = invoiceTypeLabel(row && row.type);
    if (!typeName || typeName === "Invoice") {
      typeName = "";
    }
    if (status === "processing") {
      return '<p class="status-line" id="bank-processing">Bank payment processing</p>';
    }
    var links = payLinkBlock(row && row.card_url, "card", typeName) + payLinkBlock(row && row.ach_url, "bank", typeName);
    if (status === "failed") {
      return '<p class="status-line" id="bank-failed">Bank payment failed</p>' + links;
    }
    return links;
  }

  function contractRowHtml(row) {
    var number = String(row.number);
    var owed = rowStillOwes(row);
    var pays = (row.payments || []).map(function (p) { return otherWorkPaymentHtml(p, owed); }).join("");
    var selected = row.open && String(state.selectedInvoice || "") === number ? " selected" : "";
    var pick = row.open ? ' data-contract-pick="' + esc(number) + '"' : "";
    var pressed = selected ? "true" : "false";
    return (
      '<div class="card open-inv' + selected + '" role="button" tabindex="0" aria-pressed="' + pressed +
      '" id="contract-row-' + esc(number) + '" data-contract-open="' +
      (row.open ? "1" : "0") + '"' + pick + ">" +
      "<p><strong>#" + esc(number) + "</strong> " + esc(row.label || invoiceTypeLabel(row.type)) + "</p>" +
      (function () {
        var totalText = otherJobTotalLine(row.total);
        return totalText ? "<p>" + esc(totalText) + "</p>" : "";
      })() +
      "<p>Paid $" + esc(moneyLabel(row.paid, "0.00")) + "</p>" +
      rowOwedHtml(row) +
      (String(row.due_label || "").trim()
        ? '<p class="muted" data-due-label="1">' + esc(String(row.due_label)) + "</p>"
        : "") +
      pays +
      bankNoticeHtml(row) +
      "</div>"
    );
  }

  function contractPayChrome(job) {
    var card = depositReady() ? depositFormHtml(job) : depositWaitingHtml();
    var picked = chosenOpenInvoice(job) || chosenContractInvoice(job);
    var header = payingLine(picked) || cardLinkHeading(job);
    return "<h2>" + esc(header) + "</h2>" + card;
  }

  function otherJobRows(job) {
    var rows = [];
    var groups = (job && job.other_jobs) || [];
    var i;
    var j;
    for (i = 0; i < groups.length; i++) {
      var invoices = groups[i].invoices || [];
      for (j = 0; j < invoices.length; j++) {
        rows.push(invoices[j]);
      }
    }
    return rows;
  }

  function otherJobInvoicesHtml(job) {
    var groups = (job && job.other_jobs) || [];
    if (!groups.length) {
      return "";
    }
    var html = "";
    groups.forEach(function (group) {
      var title = [group.job_number, group.name].filter(Boolean).join(" ");
      html += '<div class="card" data-other-job="1"><h2>' + esc(title || "Other job") + "</h2>";
      (group.invoices || []).forEach(function (row) {
        var shown = {};
        var key;
        for (key in row) {
          if (Object.prototype.hasOwnProperty.call(row, key)) {
            shown[key] = row[key];
          }
        }
        shown.open = true;
        delete shown.card_url;
        delete shown.ach_url;
        delete shown.link_expires;
        html += contractRowHtml(shown);
      });
      html += "</div>";
    });
    return html;
  }

  function contractInvoiceHtml(job) {
    var rows = (job && job.contract_invoices) || [];
    if (!rows.length) {
      return "";
    }
    focusOpenContract(job);
    var openRows = rows.filter(function (row) { return row.open; });
    var paidRows = rows.filter(function (row) { return !row.open; });
    var html = '<div class="card" id="contract-invoices">';
    var hint = tapInvoiceHint(openRows.length);
    if (hint) {
      html += '<p class="muted" id="tap-invoice">' + esc(hint) + "</p>";
    }
    openRows.forEach(function (row) {
      html += contractRowHtml(row);
    });
    if (openRows.length && job.is_test !== true) {
      html += contractPayChrome(job);
    }
    if (paidRows.length) {
      html +=
        '<button type="button" class="tap" id="contract-paid-toggle">Paid (' +
        paidRows.length + ")</button>";
      html += '<div id="contract-paid"' + (state.contractPaidOpen ? "" : " hidden") + ">";
      paidRows.forEach(function (row) {
        html += contractRowHtml(row);
      });
      html += "</div>";
    }
    html += "</div>";
    return html;
  }

  function otherWorkHtml(job) {
    var rows = (job && job.other_work) || [];
    if (!rows.length) {
      return "";
    }
    var openRows = rows.filter(function (row) { return row.open; });
    var paidRows = rows.filter(function (row) { return !row.open; });
    var html = '<div class="card" id="other-work"><h2>Other work</h2>';
    openRows.forEach(function (row) {
      html += otherWorkRowHtml(row, job);
    });
    if (paidRows.length) {
      html +=
        '<button type="button" class="tap" id="other-paid-toggle">Paid (' +
        paidRows.length + ")</button>";
      html += '<div id="other-paid"' + (state.otherPaidOpen ? "" : " hidden") + ">";
      paidRows.forEach(function (row) {
        html += otherWorkRowHtml(row, job);
      });
      html += "</div>";
    }
    html += "</div>";
    return html;
  }

  function rememberOpenInvoice(job) {
    var picked = chosenOpenInvoice(job);
    if (!state.logAmountEdited) {
      if (!picked) {
        state.selectedInvoice = "";
        state.logAmount = "";
      } else {
        state.selectedInvoice = String(picked.number);
        state.logAmount = String(picked.balance || "");
      }
    }
    if (!state.cardAmountEdited && picked) {
      state.selectedInvoice = state.selectedInvoice || String(picked.number);
      state.cardAmount = String(picked.balance || "");
    }
  }


  function cardLinkHeading(job) {
    var saved = state.payLink && state.payLink.job === jobId(job) ? state.payLink : null;
    if (saved && saved.invoice_type) {
      var named = invoiceTypeLabel(saved.invoice_type);
      if (named && named !== "Invoice") {
        return "Card pay link (" + named + ")";
      }
    }
    var serverRows = ((job && job.contract_invoices) || []).concat((job && job.open_invoices) || []);
    var s;
    for (s = 0; s < serverRows.length; s++) {
      if (serverRows[s].card_url || serverRows[s].ach_url) {
        var serverName = invoiceTypeLabel(serverRows[s].type);
        if (serverName && serverName !== "Invoice") {
          return "Card pay link (" + serverName + ")";
        }
      }
    }
    if (state.cardType === "service") {
      return "Card pay link (Service)";
    }
    if (state.cardType === "extra") {
      return "Card pay link (Extra)";
    }
    var cents = dollarsToCents(state.cardAmount);
    if (cents == null) {
      return "Card pay link";
    }
    var picked = chosenOpenInvoice(job);
    var zeroInvoice = !!(picked && isZeroBalance(picked.balance));
    var showNew = !picked || zeroInvoice || state.makingNewInvoice;
    if (!showNew && picked) {
      var pickedName = invoiceTypeLabel(picked.type);
      if (pickedName && pickedName !== "Invoice") {
        return "Card pay link (" + pickedName + ")";
      }
    }
    var preview = previewContractType(job, cents);
    if (preview) {
      return "Card pay link (" + preview + ")";
    }
    var kind = "Deposit";
    if (showNew) {
      kind = state.cardType === "service" ? "Service" : "Deposit";
      if (state.cardType === "extra") {
        kind = "Extra";
      }
    } else if (picked) {
      kind = invoiceTypeLabel(picked.type);
      if (!kind || kind === "Invoice") {
        kind = "Deposit";
      }
    }
    return "Card pay link (" + kind + ")";
  }

  function previewContractType(job, cents) {
    var contract = dollarsToCents(job && job.contract_total);
    if (contract == null) {
      return "";
    }
    var paid = dollarsToCents(job && (job.cleared_paid || job.paid_to_date));
    var paidCents = paid == null ? 0 : paid;
    var left = contract - paidCents;
    if (left < 0) {
      left = 0;
    }
    if (cents >= left) {
      return "Final";
    }
    if (paidCents <= 0) {
      return "Deposit";
    }
    return "Progress";
  }

  function paymentHtml(job) {
    if (!job) {
      return '<p class="muted">Pick a job.</p>';
    }
    var back = '<button type="button" class="ghost" data-screen-go="job">Back to On site</button>';
    /* (Ed, Nov 22): a closed job that owes $0.00 shows Nothing owed, not the card link or the Log form.
       The server sets nothing_owed only on the lab switch. */
    if (job.nothing_owed === true) {
      return (
        back +
        (job.is_test === true ? testBadge(job) + "<p>" + esc(job.customer_name) + "</p>" : "") +
        payScheduleHtml(job) +
        contractInvoiceHtml(job) +
        otherWorkHtml(job) +
        '<p class="status-line" id="nothing-owed">Nothing owed</p>'
      );
    }
    if (job.is_test === true) {
      return (
        back +
        testBadge(job) +
        "<p>" + esc(job.customer_name) + "</p>" +
        payScheduleHtml(job) +
        contractInvoiceHtml(job) +
        otherWorkHtml(job) +
        '<p class="muted">A TEST job does not get a card pay link.</p>' +
        logFormHtml(job)
      );
    }
    var loose = openContractRows(job).length === 0;
    if (loose) {
      rememberOpenInvoice(job);
    }
    var card = "";
    if (loose) {
      var body = depositReady() ? depositFormHtml(job) : depositWaitingHtml();
      card = "<h2>" + esc(cardLinkHeading(job)) + "</h2>" + body;
    }
    return (
      back +
      payScheduleHtml(job) +
      contractInvoiceHtml(job) +
      otherJobInvoicesHtml(job) +
      otherWorkHtml(job) +
      card +
      logFormHtml(job)
    );
  }

  function depositWaitingHtml() {
    var why = state.board && state.board.deposit_reason
      ? '<p class="muted" id="deposit-reason">' + esc(state.board.deposit_reason) + "</p>"
      : "";
    return (
      '<p class="status-line" id="deposit">Deposit, not ready</p>' +
      why +
      '<p class="muted" id="deposit-note">' + esc(cardLinkHelp()) + "</p>" +
      '<p class="muted" id="fee-note">' + esc(feeLine()) + "</p>"
    );
  }

  function depositFormHtml(job) {
    var saved = state.payLink && state.payLink.job === jobId(job) ? state.payLink : null;
    var picked = chosenOpenInvoice(job);
    var cap = picked ? moneyLabel(picked.balance, "") : "";
    var shownAmount = state.cardAmount || "";
    var amountAttr = shownAmount ? ' value="' + esc(shownAmount) + '"' : "";
    var payNumber = picked && picked.number;
    var paidSome = invoiceLinkPaid(job, payNumber);
    var belongs = payLinkBelongs(saved, picked);
    var linkLine = payLinkSavedLine(saved, picked);
    var links = "";
    if (saved && saved.paid && belongs) {
      links = '<p class="status-line" id="payment-received">Payment received</p>';
    } else if (saved && !saved.paid && belongs) {
      var savedType = saved.invoice_type ? invoiceTypeLabel(saved.invoice_type) : "";
      var pickedType = picked ? invoiceTypeLabel(picked.type) : "";
      var bankType = savedType && savedType !== "Invoice" ? savedType : pickedType;
      if (!bankType || bankType === "Invoice") {
        bankType = "Deposit";
      }
      links = (linkLine ? '<p class="status-line" id="pay-link-for">' + esc(linkLine) + "</p>" : "") +
        payLinkBlock(saved.card_url, "card") + payLinkBlock(saved.ach_url, "bank", bankType);
      if (links) {
        links = '<div class="pay-made" id="pay-made">' + links + "</div>";
      }
    }
    if (paidSome && !(saved && saved.paid && belongs)) {
      links = '<p class="status-line" id="payment-received">Payment received</p>' + links;
    }
    var zeroInvoice = !!(picked && isZeroBalance(picked.balance));
    var showNew = !picked || zeroInvoice || state.makingNewInvoice;
    var typePick = "";
    if (showNew) {
      var cardKind = state.cardType === "extra" ? "extra" : (state.cardType === "service" ? "service" : "deposit");
      typePick =
        '<label for="card-type" id="new-invoice">New invoice</label>' +
        '<select id="card-type">' +
        '<option value="deposit"' + (cardKind === "deposit" ? " selected" : "") + ">Payment</option>" +
        '<option value="service"' + (cardKind === "service" ? " selected" : "") + ">Service</option>" +
        '<option value="extra"' + (cardKind === "extra" ? " selected" : "") + ">Extra work</option>" +
        "</select>";
    } else {
      typePick = '<div class="stack"><button type="button" class="tap" id="new-invoice">New invoice</button></div>';
    }
    var hideCreate = zeroInvoice && !state.makingNewInvoice;
    var createBtn = hideCreate
      ? ""
      : '<div class="stack"><button type="button" class="primary" id="create-pay" disabled>Create pay link</button></div>';
    var capNote = cap
      ? '<p class="muted" id="card-cap-note">This link cannot be more than $' + esc(cap) + ". A higher amount needs a second link for the next invoice.</p>"
      : "";
    return (
      typePick +
      '<label for="dep-amt">Amount</label>' +
      '<input id="dep-amt" type="text" inputmode="decimal" placeholder="500.00" autocomplete="off"' + amountAttr + ">" +
      capNote +
      (paidSome ? "" : '<div class="fee" id="fee-preview"><p class="muted">Enter the amount. The credit card fee shows here before a pay link.</p></div>') +
      '<p class="muted" id="fee-note">' + esc(feeLine()) + "</p>" +
      '<p class="muted" id="deposit-note">This creates the card link. It does not log cash, check, or a wallet.</p>' +
      createBtn +
      links
    );
  }

  function overpayAskHtml(job) {
    var ask = state.overpay;
    if (!ask || !job || ask.job !== jobId(job)) {
      return "";
    }
    return (
      '<div class="stack" id="overpay-ask">' +
      '<p class="status-line" id="overpay-note">Amount due $' + esc(ask.amount_due) +
      ". Payment entered $" + esc(ask.payment) +
      ". Overpay $" + esc(ask.overpay) + ".</p>" +
      '<button type="button" class="primary" id="overpay-confirm">Confirm</button>' +
      '<button type="button" class="tap" id="overpay-cancel">Cancel</button>' +
      "</div>"
    );
  }

  function logFormHtml(job) {
    /* Same contract count as the card: deposit, progress, final, change.
       The all-invoice caption stays off this Paid to date line. */
    var contractPaid = moneyLabel(job && job.cleared_paid, "");
    var paid = contractPaid
      ? '<p class="status-line">Paid to date $' + esc(contractPaid) + "</p>"
      : '<p class="status-line">Paid to date is on the desk invoice.</p>';
    var applied = state.appliedJob === jobId(job) ? phoneAppliedHtml(state.applied) : "";
    return (
      "<h2>Log cash, check, or wallet</h2>" +
      applied +
      "<p>" + esc(job.customer_name) + "</p>" +
      paid +
      '<label for="log-amt">Amount</label>' +
      /* (Ed, Nov 22): a hint, not a number that reads as a real amount. */
      '<input id="log-amt" type="text" inputmode="decimal" placeholder="Type the amount" autocomplete="off"' +
      (state.logAmount ? ' value="' + esc(state.logAmount) + '"' : "") +
      ">" +
      '<label for="log-method">Method</label>' +
      '<select id="log-method">' +
      '<option value="cash">cash</option>' +
      '<option value="check">check</option>' +
      '<option value="wallet">wallet</option>' +
      "</select>" +
      '<label for="log-check">Check number</label>' +
      '<input id="log-check" type="text" inputmode="text" autocomplete="off" maxlength="12">' +
      '<label for="log-apply">Apply to</label>' +
      '<select id="log-apply">' +
      '<option value="">Open invoices</option>' +
      '<option value="deposit">Payment</option>' +
      '<option value="service">Service</option>' +
      '<option value="extra">Extra work</option>' +
      '<option value="change">Change order</option>' +
      "</select>" +
      '<p class="muted" id="log-apply-note">Service and extra work start their own invoice. A payment stays on this contract. A change order stays on this contract. Open invoices pays the one selected above.</p>' +
      '<p class="muted" id="pay-note">' + esc(paymentHelpText()) + "</p>" +
      '<p class="muted" id="log-note">This records money already collected. It is not a card pay link.</p>' +
      overpayAskHtml(job) +
      '<div class="stack"><button type="button" class="primary" id="log-pay" disabled>Log payment</button></div>'
    );
  }

  function httpsPayUrl(url) {
    var text = String(url || "").trim();
    if (!/^https:\/\/[^\s"'<>]+$/i.test(text)) {
      return "";
    }
    return text;
  }

  function canSharePayLink() {
    return typeof navigator.share === "function";
  }

  function payLinkBlock(url, kind, typeName) {
    var href = httpsPayUrl(url);
    if (!href) {
      return "";
    }
    var bank = kind === "bank";
    var intro = bank
      ? "Bank link. ACH, no fee. Nothing was emailed."
      : "Card link. Open it, or copy it into a text. Nothing was emailed.";
    var openLabel = bank ? "Open bank link" : "Open";
    var safe = esc(href);
    var share = canSharePayLink()
      ? '<button type="button" class="tap" data-pay-share="' + kind + '" data-pay-url="' + safe + '">Share</button>'
      : "";
    var title = bank && typeName ? "<h2>Bank pay link (" + esc(typeName) + ")</h2>" : "";
    return (
      title +
      '<p class="muted">' + intro + "</p>" +
      '<p class="pay-link">' + safe + "</p>" +
      '<div class="stack">' +
      '<a class="primary" data-pay-open="' + kind + '" href="' + safe + '" target="_blank" rel="noopener noreferrer">' + openLabel + "</a>" +
      '<button type="button" class="tap" data-pay-copy="' + kind + '" data-pay-url="' + safe + '">Copy link</button>' +
      share +
      '<p class="muted" id="pay-action-note-' + kind + '"></p>' +
      "</div>"
    );
  }

  function changeHtml(job) {
    if (!job) {
      return '<p class="muted">Pick a job.</p>';
    }
    return (
      '<button type="button" class="ghost" data-screen-go="job">Back to On site</button>' +
      '<div class="card">' +
      '<label for="co-desc">What changed</label>' +
      '<textarea id="co-desc" maxlength="2000" placeholder="Add a valve and an access panel"></textarea>' +
      '<label for="co-amt">Amount, optional</label>' +
      '<input id="co-amt" type="text" inputmode="decimal" placeholder="150.00">' +
      '<label class="tap file-btn">Photo, optional<input id="co-photo" type="file" accept="image/*" capture="environment"></label>' +
      '<p class="muted" id="photo-msg"></p>' +
      "<label>Sign with your finger</label>" +
      '<canvas id="sign" width="1000" height="360"></canvas>' +
      '<label for="co-name">First and last name</label>' +
      '<input id="co-name" type="text" maxlength="80" placeholder="Tilly Tubbs" autocomplete="name">' +
      '<div class="stack">' +
      '<button type="button" class="tap" id="clear-sign">Clear signature</button>' +
      '<p class="muted" id="co-msg"></p>' +
      '<button type="button" class="primary" id="save-co">Save signed change order</button>' +
      '<p class="muted">Saves in this job. The signature is on the contract.</p>' +
      "</div></div>"
    );
  }

  function bind() {
    var retry = document.getElementById("board-retry");
    if (retry) {
      retry.addEventListener("click", function () {
        loadBoard().then(function () { render(); });
      });
    }
    main.querySelectorAll("[data-log-trip]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var key = btn.getAttribute("data-log-trip");
        var job = (state.board.today || []).concat(state.board.jobs || []).find(function (row) {
          return jobId(row) === key;
        });
        openLogTrip(job);
      });
    });
    main.querySelectorAll("[data-open]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var next = btn.getAttribute("data-open");
        state.note = "";
        state.applied = [];
        state.appliedJob = "";
        state.selectedInvoice = "";
        state.logAmount = "";
        state.logAmountEdited = false;
        state.cardAmount = "";
        state.cardAmountEdited = false;
        state.cardType = "deposit";
        state.makingNewInvoice = false;
        state.payLinkBusy = false;
        state.jobKey = next;
        state.openedAt = Date.now; /
        go("job");
      });
    });
    main.querySelectorAll("[data-screen-go]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (openTapHeld()) {
          return; /: the rest of the Open tap
        }
        go(btn.getAttribute("data-screen-go"));
      });
    });
    var add = document.getElementById("add-punch");
    if (add) {
      add.addEventListener("click", onAddPunch);
    }
    main.querySelectorAll("[data-done]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        onDone(btn.getAttribute("data-done"), btn.getAttribute("data-client"));
      });
    });
    main.querySelectorAll("[data-edit]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.editing = btn.getAttribute("data-edit");
        render();
      });
    });
    var saveEdit = document.getElementById("save-edit");
    if (saveEdit) {
      saveEdit.addEventListener("click", onEdit);
    }
    var deposit = document.getElementById("deposit");
    if (deposit && deposit.tagName === "BUTTON") {
      deposit.addEventListener("click", showDepositPlaceholder);
    }
    var depAmt = document.getElementById("dep-amt");
    if (depAmt) {
      depAmt.value = state.cardAmount || "";
      depAmt.addEventListener("input", function () {
        state.cardAmount = depAmt.value;
        state.cardAmountEdited = true;
        var pickedNow = chosenOpenInvoice(findJob());
        if (
          pickedNow &&
          isZeroBalance(pickedNow.balance) &&
          !state.makingNewInvoice &&
          dollarsToCents(depAmt.value) != null
        ) {
          state.makingNewInvoice = true;
          render();
          return;
        }
        paintDepositFee();
        var nextHeading = cardLinkHeading(findJob());
        if (state.lastHeading !== nextHeading) {
          state.lastHeading = nextHeading;
          render();
        }
      });
      paintDepositFee();
    }
    var newInvoice = document.getElementById("new-invoice");
    if (newInvoice && newInvoice.tagName === "BUTTON") {
      newInvoice.addEventListener("click", function () {
        state.makingNewInvoice = true;
        if (isZeroBalance(state.cardAmount)) {
          state.cardAmount = "";
          state.cardAmountEdited = true;
        }
        render();
      });
    }
    var cardType = document.getElementById("card-type");
    if (cardType) {
      cardType.value = state.cardType === "extra" ? "extra" : (state.cardType === "service" ? "service" : "deposit");
      cardType.addEventListener("change", function () {
        state.cardType = cardType.value === "extra" ? "extra" : (cardType.value === "service" ? "service" : "deposit");
        state.makingNewInvoice = true;
        if (isZeroBalance(state.cardAmount)) {
          state.cardAmount = "";
          state.cardAmountEdited = true;
        }
        render();
      });
    }
    var createPay = document.getElementById("create-pay");
    if (createPay) {
      createPay.addEventListener("click", onCreatePay);
    }
    main.querySelectorAll("[data-pay-copy]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        onCopyPay(btn);
      });
    });
    main.querySelectorAll("[data-pay-share]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        onSharePay(btn);
      });
    });
    var logAmt = document.getElementById("log-amt");
    if (logAmt) {
      logAmt.value = state.logAmount || "";
      logAmt.addEventListener("input", function () {
        state.logAmount = logAmt.value;
        state.logAmountEdited = true;
        paintLogPay();
      });
      paintLogPay();
    }
    var payJob = findJob();
    var otherPaid = document.getElementById("other-paid-toggle");
    if (otherPaid) {
      otherPaid.addEventListener("click", function () {
        state.otherPaidOpen = !state.otherPaidOpen;
        render();
      });
    }
    var contractPaid = document.getElementById("contract-paid-toggle");
    if (contractPaid) {
      contractPaid.addEventListener("click", function () {
        state.contractPaidOpen = !state.contractPaidOpen;
        render();
      });
    }
    main.querySelectorAll("[data-other-generate]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        generateOtherPayLink(btn.getAttribute("data-other-generate"), btn.getAttribute("data-other-balance"));
      });
    });
    main.querySelectorAll("[data-other-pick]").forEach(function (card) {
      var number = card.getAttribute("data-other-pick");
      var row = openOtherWorkRow(payJob, number);
      if (!row) {
        return;
      }
      function pickOther(event) {
        if (event && event.target && event.target.closest && event.target.closest("[data-other-generate]")) {
          return;
        }
        state.selectedInvoice = String(row.number);
        state.logAmount = String(row.balance || "");
        state.logAmountEdited = false;
        state.makingNewInvoice = false;
        render();
      }
      card.addEventListener("click", pickOther);
      card.addEventListener("keydown", function (event) {
        if (event.key !== "Enter" && event.key !== " ") {
          return;
        }
        event.preventDefault();
        pickOther(event);
      });
    });
    openContractRows(payJob).concat(otherJobRows(payJob)).forEach(function (row) {
      var btn = document.getElementById("contract-row-" + row.number);
      if (!btn) {
        return;
      }
      function pickRow() {
        state.selectedInvoice = String(row.number);
        state.logAmount = String(row.balance || "");
        state.logAmountEdited = false;
        state.cardAmount = String(row.balance || "");
        state.cardAmountEdited = false;
        state.makingNewInvoice = false;
        render();
      }
      btn.addEventListener("click", pickRow);
      btn.addEventListener("keydown", function (event) {
        if (event.key !== "Enter" && event.key !== " ") {
          return;
        }
        event.preventDefault();
        pickRow();
      });
    });
    var logPay = document.getElementById("log-pay");
    if (logPay) {
      logPay.addEventListener("click", onLogPay);
    }
    var overYes = document.getElementById("overpay-confirm");
    if (overYes) {
      overYes.addEventListener("click", onOverpayConfirm);
    }
    var overNo = document.getElementById("overpay-cancel");
    if (overNo) {
      overNo.addEventListener("click", onOverpayCancel);
    }
    var canvas = document.getElementById("sign");
    if (canvas) {
      hookCanvas(canvas);
    }
    var clear = document.getElementById("clear-sign");
    if (clear) {
      clear.addEventListener("click", function () {
        var c = document.getElementById("sign");
        c.getContext("2d").clearRect(0, 0, c.width, c.height);
        c.dataset.signed = "";
      });
    }
    var co = document.getElementById("save-co");
    if (co) {
      co.addEventListener("click", onChange);
    }
  }

  function showDepositPlaceholder() {
    var note = document.getElementById("deposit-note");
    if (note) {
      note.textContent = cardLinkHelp();
    }
  }

  function invoiceLinkPaid(job, number) {
    var want = String(number == null ? "" : number);
    if (!want || !job) {
      return false;
    }
    var lists = [job.open_invoices || [], job.other_work || []];
    var i;
    var j;
    for (i = 0; i < lists.length; i++) {
      for (j = 0; j < lists[i].length; j++) {
        if (String(lists[i][j].number) === want && lists[i][j].link_paid) {
          return true;
        }
      }
    }
    return false;
  }

  function paintDepositFee() {
    var input = document.getElementById("dep-amt");
    var box = document.getElementById("fee-preview");
    var btn = document.getElementById("create-pay");
    if (!input || !btn) {
      return;
    }
    var cents = dollarsToCents(input.value);
    if (cents == null) {
      if (box) {
        box.innerHTML = "<p class=\"muted\">Enter the amount. The credit card fee shows here before a pay link.</p>";
      }
      btn.disabled = true;
      return;
    }
    var picked = chosenOpenInvoice(findJob());
    var cap = picked ? dollarsToCents(picked.balance) : null;
    if (cap != null && cents > cap) {
      if (box) {
        box.innerHTML = "<p class=\"muted\" id=\"card-cap\">That is more than this invoice. Make a second link for the next invoice.</p>";
      }
      btn.disabled = true;
      return;
    }
    var fee = cardFeeCents(cents);
    if (box) {
      box.innerHTML =
        "<p>$" + previewDollars(cents) + ", $" + previewDollars(cents + fee) + " by credit card</p>" +
        "<p>3% added if paid by credit card ($" + previewDollars(fee) + ")</p>";
    }
    btn.disabled = false;
  }

  function paintLogPay() {
    var input = document.getElementById("log-amt");
    var btn = document.getElementById("log-pay");
    if (!input || !btn) {
      return;
    }
    btn.disabled = dollarsToCents(input.value) == null;
  }

  function copyPayUrlFallback(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    var parent = document.body;
    if (!parent || typeof parent.appendChild !== "function") {
      return false;
    }
    parent.appendChild(area);
    var ok = false;
    try {
      if (typeof area.select === "function") {
        area.select();
      }
      ok = typeof document.execCommand === "function" && document.execCommand("copy");
    } catch (err) {
      ok = false;
    }
    if (typeof parent.removeChild === "function") {
      parent.removeChild(area);
    }
    return !!ok;
  }

  function copyPayUrl(url) {
    var text = httpsPayUrl(url);
    if (!text) {
      return Promise.resolve(false);
    }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      return navigator.clipboard.writeText(text).then(function () {
        return true;
      }).catch(function () {
        return copyPayUrlFallback(text);
      });
    }
    return Promise.resolve(copyPayUrlFallback(text));
  }

  function payActionNote(btn, message) {
    var kind = btn.getAttribute("data-pay-copy") || btn.getAttribute("data-pay-share") || "";
    var note = document.getElementById("pay-action-note-" + kind);
    if (note) {
      note.textContent = message;
    }
  }

  function onCopyPay(btn) {
    return copyPayUrl(btn.getAttribute("data-pay-url")).then(function (ok) {
      payActionNote(btn, ok ? "Link copied." : "Could not copy that link.");
      return ok;
    });
  }

  function onSharePay(btn) {
    var url = httpsPayUrl(btn.getAttribute("data-pay-url"));
    if (!url) {
      payActionNote(btn, "Could not share that link.");
      return Promise.resolve(false);
    }
    if (typeof navigator.share !== "function") {
      return onCopyPay(btn);
    }
    var title = btn.getAttribute("data-pay-share") === "bank" ? "Bank pay link" : "Card pay link";
    return navigator.share({ title: title, text: title, url: url }).then(function () {
      payActionNote(btn, "Ready to share.");
      return true;
    }).catch(function (err) {
      if (err && err.name === "AbortError") {
        return false;
      }
      return copyPayUrl(url).then(function (ok) {
        payActionNote(btn, ok ? "Link copied." : "Could not share that link.");
        return ok;
      });
    });
  }

  function generateOtherPayLink(number, balance) {
    if (state.payLinkBusy || !depositReady()) {
      return;
    }
    var cents = dollarsToCents(balance);
    if (cents == null || !number) {
      return;
    }
    state.selectedInvoice = String(number);
    state.cardAmount = moneyText(cents);
    state.makingNewInvoice = false;
    var body = {
      amount: moneyText(cents),
      fee_shown: true,
      invoice_number: String(number),
    };
    state.payLinkBusy = true;
    queue("deposit", body).then(function () {
      state.payLinkBusy = false;
      render();
    }).catch(function () {
      state.payLinkBusy = false;
      state.note = "Link not made, tap again";
      render();
    });
  }

  function onCreatePay() {
    if (state.payLinkBusy) {
      return;
    }
    if (!depositReady()) {
      return;
    }
    var input = document.getElementById("dep-amt");
    var cents = dollarsToCents(input && input.value);
    if (cents == null) {
      return;
    }
    var body = { amount: moneyText(cents), fee_shown: true };
    var picked = chosenOpenInvoice(findJob());
    var zeroInvoice = picked && isZeroBalance(picked.balance);
    if (picked && !zeroInvoice && !state.makingNewInvoice) {
      var cap = dollarsToCents(picked.balance);
      if (cap != null && cents > cap) {
        return;
      }
      body.invoice_number = String(picked.number);
    } else {
      var typeEl = document.getElementById("card-type");
      var pickedType = typeEl ? typeEl.value : "deposit";
      body.invoice_type = pickedType === "service" || pickedType === "extra" ? pickedType : "deposit";
    }
    var noteBefore = state.note;
    state.payLinkBusy = true;
    var btn = document.getElementById("create-pay");
    if (btn) {
      btn.disabled = true;
    }
    queue("deposit", body).then(function () {
      state.payLinkBusy = false;
      render();
      var fee = document.getElementById("fee-preview");
      var made = document.getElementById("pay-made");
      var target = made && fee ? fee : made;
      if (target && typeof target.scrollIntoView === "function") {
        target.scrollIntoView({ block: "start" });
      }
    }).catch(function () {
      state.payLinkBusy = false;
      if (state.note === noteBefore) {
        state.note = "Link not made, tap again";
      }
      render();
    });
  }

  function onOverpayConfirm() {
    var ask = state.overpay;
    if (!ask) {
      return;
    }
    var body = {
      amount: ask.amount,
      method: ask.method,
      confirm_overpay: true,
    };
    if (ask.check_number) {
      body.check_number = ask.check_number;
    }
    if (ask.apply_to) {
      body.apply_to = ask.apply_to;
    }
    state.overpay = null;
    state.note = "";
    queue("payment", body).then(function () {
      render();
    });
  }

  function onOverpayCancel() {
    state.overpay = null;
    state.note = "";
    render();
  }

  function onLogPay() {
    var input = document.getElementById("log-amt");
    var methodEl = document.getElementById("log-method");
    var cents = dollarsToCents(input && input.value);
    var method = methodEl ? methodEl.value : "";
    if (cents == null) {
      return;
    }
    if (method !== "cash" && method !== "check" && method !== "wallet") {
      return;
    }
    var checkEl = document.getElementById("log-check");
    var applyEl = document.getElementById("log-apply");
    var applyTo = applyEl ? applyEl.value : "";
    var body = { amount: moneyText(cents), method: method };
    if (method === "check" && checkEl && String(checkEl.value || "").trim()) {
      body.check_number = String(checkEl.value).trim();
    }
    if (applyTo === "deposit" || applyTo === "service" || applyTo === "extra" || applyTo === "change") {
      body.apply_to = applyTo;
    } else if (state.selectedInvoice) {
      body.apply_to = String(state.selectedInvoice);
      var other = openOtherWorkRow(findJob(), state.selectedInvoice);
      if (other) {
        body.purpose = String(other.type || "service"); /: pays that exact service / extra invoice
      }
    }
    queue("payment", body).then(function () {
      render();
    });
  }

  function onAddPunch() {
    var input = document.getElementById("punch");
    var text = input.value.trim();
    if (!text) {
      return;
    }
    queue("punch", { text: text, done: false }).then(function () {
      input.value = "";
      render();
    });
  }

  function onDone(punchId, clientId) {
    if (punchId.indexOf("local-") === 0 && clientId) {
      var ops = localOps();
      ops.forEach(function (op) {
        if (op.client_id === clientId) {
          op.done = true;
        }
      });
      saveLocal(ops);
      TRTPhoneQueue.allItems().then(function (items) {
        var mine = items.filter(function (item) {
          return item.client_id === clientId;
        })[0];
        if (!mine) {
          render();
          return;
        }
        mine.done = true;
        return TRTPhoneQueue.putItem(mine).then(function () {
          render();
          syncNow();
        });
      });
      return;
    }
    queue("punch_done", { punch_id: punchId, done: true }).then(function () {
      render();
    });
  }

  function onEdit() {
    var input = document.getElementById("edit-punch");
    var btn = document.getElementById("save-edit");
    var text = input.value.trim();
    var punchId = btn.getAttribute("data-id");
    var clientId = btn.getAttribute("data-client");
    if (!text) {
      return;
    }
    state.editing = "";
    if (punchId.indexOf("local-") === 0 && clientId) {
      var ops = localOps();
      ops.forEach(function (op) {
        if (op.client_id === clientId) {
          op.text = text;
        }
      });
      saveLocal(ops);
      TRTPhoneQueue.allItems().then(function (items) {
        var mine = items.filter(function (item) {
          return item.client_id === clientId;
        })[0];
        if (!mine) {
          render();
          return;
        }
        mine.text = text;
        return TRTPhoneQueue.putItem(mine).then(render);
      });
      return;
    }
    queue("punch_edit", { punch_id: punchId, text: text }).then(render);
  }

  function canvasUsed(canvas) {
    if (canvas.dataset.signed === "1") {
      return true;
    }
    var data = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height).data;
    for (var i = 3; i < data.length; i += 4) {
      if (data[i] !== 0) {
        return true;
      }
    }
    return false;
  }

  function hookCanvas(canvas) {
    var ctx = canvas.getContext("2d");
    ctx.lineWidth = 4;
    ctx.lineCap = "round";
    ctx.strokeStyle = "#1C1B19";
    ctx.fillStyle = "#1C1B19";
    var drawing = false;
    function pos(ev) {
      var rect = canvas.getBoundingClientRect();
      var src = ev.touches ? ev.touches[0] : ev;
      return {
        x: ((src.clientX - rect.left) / rect.width) * canvas.width,
        y: ((src.clientY - rect.top) / rect.height) * canvas.height,
      };
    }
    function mark(p) {
      ctx.beginPath();
      ctx.arc(p.x, p.y, 4, 0, Math.PI * 2);
      ctx.fill();
      canvas.dataset.signed = "1";
    }
    function start(ev) {
      drawing = true;
      var p = pos(ev);
      ctx.beginPath();
      ctx.moveTo(p.x, p.y);
      mark(p);
      ev.preventDefault();
    }
    function move(ev) {
      if (!drawing) {
        return;
      }
      var p = pos(ev);
      ctx.lineTo(p.x, p.y);
      ctx.stroke();
      mark(p);
      ev.preventDefault();
    }
    function end() {
      drawing = false;
    }
    canvas.addEventListener("pointerdown", start);
    canvas.addEventListener("pointermove", move);
    canvas.addEventListener("pointerup", end);
    canvas.addEventListener("pointerleave", end);
    canvas.addEventListener("mousedown", start);
    canvas.addEventListener("mousemove", function (ev) {
      if (ev.buttons !== 1) {
        return;
      }
      move(ev);
    });
    canvas.addEventListener("mouseup", end);
  }

  function fileToJpeg(file) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      var url = URL.createObjectURL(file);
      img.onload = function () {
        var scale = Math.min(1, 1200 / Math.max(img.width, img.height));
        var canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(img.width * scale));
        canvas.height = Math.max(1, Math.round(img.height * scale));
        canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
        URL.revokeObjectURL(url);
        resolve(canvas.toDataURL("image/jpeg", 0.7));
      };
      img.onerror = function () {
        URL.revokeObjectURL(url);
        reject(new Error("photo"));
      };
      img.src = url;
    });
  }

  function clearChangeForm() {
    ["co-desc", "co-amt", "co-name", "co-photo"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) {
        el.value = "";
      }
    });
    var canvas = document.getElementById("sign");
    if (canvas) {
      if (canvas.dataset) {
        canvas.dataset.signed = "";
      }
      var ctx = canvas.getContext && canvas.getContext("2d");
      if (ctx) {
        ctx.clearRect(0, 0, canvas.width, canvas.height);
      }
    }
  }

  function onChange() {
    var description = document.getElementById("co-desc").value.trim();
    var amount = document.getElementById("co-amt").value.trim();
    var name = document.getElementById("co-name").value.trim();
    var canvas = document.getElementById("sign");
    var nameOk = hasFirstAndLast(name);
    if (!description || !nameOk || !canvasUsed(canvas)) {
      var missing = name && !nameOk
        ? "Enter a first and last name."
        : "Enter what changed, a first and last name, and a signature.";
      statusEl.textContent = missing;
      var msg = document.getElementById("co-msg");
      if (msg) {
        msg.textContent = missing;
      }
      return;
    }
    var photoInput = document.getElementById("co-photo");
    var file = photoInput.files && photoInput.files[0];
    var finish = function (image) {
      var body = {
        description: description,
        amount: amount,
        signed_name: name,
        signed_at: new Date().toISOString(),
        signature_png_b64: canvas.toDataURL("image/png"),
      };
      if (image) {
        body.image_b64 = image;
      }
      state.note = "";
      return queue("change_order", body).then(function () {
        if (!state.note) {
          state.note = "Change order saved on this phone.";
        }
        clearChangeForm();
        go("job");
      });
    };
    if (!file) {
      finish("");
      return;
    }
    fileToJpeg(file).then(finish).catch(function () {
      document.getElementById("photo-msg").textContent = "That photo could not be saved on this phone.";
    });
  }

  document.querySelectorAll("nav button").forEach(function (btn) {
    btn.addEventListener("click", function () {
      go(btn.getAttribute("data-screen"));
    });
  });

  var refreshBtnEl = document.getElementById("refresh-btn");
  if (refreshBtnEl) {
    refreshBtnEl.addEventListener("click", function () {
      softRefresh("button");
    });
  }

  if (typeof document.addEventListener === "function") {
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") {
        softRefresh("foreground");
      } else {
        stopPayPoll();
      }
    });
  }
  window.addEventListener("pageshow", function (ev) {
    if (ev.persisted) {
      softRefresh("pageshow");
    }
  });

  window.addEventListener("online", function () {
    paintBadge();
    syncNow();
    updatePayPoll();
  });
  window.addEventListener("offline", function () {
    paintBadge();
    stopPayPoll();
    render();
  });

  if ("serviceWorker" in navigator && location.protocol !== "file:") {
    navigator.serviceWorker.register("./sw.js?v=66", { updateViaCache: "none" }).catch(function () {});
  }

  function ensureDefaultJob() {
    if (!state.board) {
      return;
    }
    if (state.jobKey && findJob()) {
      return;
    }
    var today = state.board.today || [];
    var jobs = state.board.jobs || [];
    // One job on Today wins over "most recent" among All jobs.
    if (today.length === 1) {
      state.jobKey = jobId(today[0]);
      return;
    }
    var recent = mostRecentJob(jobs);
    state.jobKey = recent ? jobId(recent) : "";
  }

  if (main && !String(main.textContent || "").trim()) {
    main.innerHTML = jobsLoadingHtml();
    main.setAttribute("aria-busy", "true");
  }

  function paintAppVersion() {
    var slot = document.getElementById("app-version");
    if (!slot) {
      return;
    }
    try {
      fetch("/phone-view/version", { credentials: "same-origin", cache: "no-store" })
        .then(function (res) {
          if (!res.ok) {
            return null;
          }
          return res.json();
        })
        .then(function (body) {
          if (!body || typeof body.line !== "string" || !body.line) {
            return;
          }
          slot.textContent = body.line;
        })
        .catch(function () {});
    } catch (err) {}
  }

  loadBoard().then(function () {
    ensureDefaultJob();
    var draft = readMileageDraft();
    if (draft && draftHasTypedTrip(draft)) {
      state.mile.pendingDraft = draft;
      go("miles");
    } else {
      render();
    }
    refreshCount();
    syncNow();
    updatePayPoll();
  });
  paintAppVersion();
})();
