/* Phone queue. No network. The same client id is kept once. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.TRTPhoneQueue = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  var DB_NAME = "trt-phone-view";
  var STORE = "outbox";
  var OPEN_TRIES = 2;
  var openTimeoutMs = 2500;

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

  function openDb() {
    return new Promise(function (resolve, reject) {
      if (typeof indexedDB === "undefined" || typeof indexedDB.open !== "function") {
        reject(new Error("no indexedDB"));
        return;
      }
      var settled = false;
      var req;
      var timer = null;
      function finish(err, db) {
        if (settled) {
          if (db && typeof db.close === "function") {
            try {
              db.close();
            } catch (ignore) {
              /* the timed-out open is not used */
            }
          }
          return;
        }
        settled = true;
        clearTimeout(timer);
        if (err) {
          reject(err);
          return;
        }
        resolve(db);
      }
      try {
        req = indexedDB.open(DB_NAME, 1);
      } catch (err) {
        finish(err || new Error("queue open failed"));
        return;
      }
      if (!req) {
        finish(new Error("queue open failed"));
        return;
      }
      try {
        timer = setTimeout(function () {
          finish(new Error("queue timeout"));
        }, openTimeoutMs);
      } catch (err) {
        finish(new Error("queue timeout"));
        return;
      }
      if (timer && typeof timer.unref === "function") {
        timer.unref();
      }
      req.onupgradeneeded = function () {
        var db = req.result;
        if (db && db.objectStoreNames && !db.objectStoreNames.contains(STORE)) {
          db.createObjectStore(STORE, { keyPath: "client_id" });
        }
      };
      req.onsuccess = function () {
        finish(null, req.result);
      };
      req.onerror = function () {
        finish(req.error || new Error("queue open failed"));
      };
      req.onblocked = function () {
        finish(new Error("queue blocked"));
      };
    });
  }

  function openDbWithRetry() {
    function attempt(left) {
      return openDb().catch(function (err) {
        if (left > 1) {
          return attempt(left - 1);
        }
        throw err || new Error("queue timeout");
      });
    }
    return attempt(OPEN_TRIES);
  }

  function allItems() {
    return openDbWithRetry().then(function (db) {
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
    return openDbWithRetry().then(function (db) {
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
    return openDbWithRetry().then(function (db) {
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
    allItems: allItems,
    putItem: putItem,
    deleteIds: deleteIds,
    setOpenTimeout: function (ms) {
      var next = Number(ms);
      if (Number.isFinite(next) && next > 0) {
        openTimeoutMs = next;
      }
    },
  };
});
