/* Phone queue helpers. No network. Same client_id is kept once. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.TRTQueue = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  var DB_NAME = "trt-phone-job";
  var STORE = "outbox";

  function dedupe(items) {
    var seen = {};
    var out = [];
    (items || []).forEach(function (item) {
      if (!item || !item.client_id || seen[item.client_id]) {
        return;
      }
      seen[item.client_id] = true;
      out.push(item);
    });
    return out;
  }

  /* Half-up 3% of integer cents. Credit card only; the server is the record. */
  function cardFeeCents(cents) {
    var n = BigInt(cents) * 3n;
    var q = n / 100n;
    var r = n % 100n;
    if (r >= 50n) {
      q += 1n;
    }
    return Number(q);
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

  function money(cents) {
    var sign = cents < 0 ? "-" : "";
    var n = Math.abs(cents);
    var d = Math.floor(n / 100);
    var c = String(n % 100).padStart(2, "0");
    return sign + d + "." + c;
  }

  function openDb() {
    return new Promise(function (resolve, reject) {
      var req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = function () {
        var db = req.result;
        if (!db.objectStoreNames.contains(STORE)) {
          db.createObjectStore(STORE, { keyPath: "client_id" });
        }
      };
      req.onsuccess = function () {
        resolve(req.result);
      };
      req.onerror = function () {
        reject(req.error);
      };
    });
  }

  function allItems() {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE, "readonly");
        var req = tx.objectStore(STORE).getAll();
        req.onsuccess = function () {
          resolve(dedupe(req.result || []));
        };
        req.onerror = function () {
          reject(req.error);
        };
      });
    });
  }

  function putItem(item) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE, "readwrite");
        tx.objectStore(STORE).put(item);
        tx.oncomplete = function () {
          resolve(item);
        };
        tx.onerror = function () {
          reject(tx.error);
        };
      });
    });
  }

  function deleteIds(ids) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE, "readwrite");
        var store = tx.objectStore(STORE);
        (ids || []).forEach(function (id) {
          if (id) {
            store.delete(id);
          }
        });
        tx.oncomplete = function () {
          resolve();
        };
        tx.onerror = function () {
          reject(tx.error);
        };
      });
    });
  }

  return {
    DB_NAME: DB_NAME,
    STORE: STORE,
    dedupe: dedupe,
    cardFeeCents: cardFeeCents,
    dollarsToCents: dollarsToCents,
    money: money,
    allItems: allItems,
    putItem: putItem,
    deleteIds: deleteIds,
  };
});
