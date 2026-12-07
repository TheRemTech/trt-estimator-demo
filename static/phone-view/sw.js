var CACHE = "trt-phone-static-v66";
var FILES = [
  "./index.html",
  "./app.js",
  "./queue.js",
  "./styles.css",
  "./manifest.webmanifest",
];

function isJobData(url) {
  var path = url.pathname;
  if (path === "/phone-view/board" || path.indexOf("/phone-view/board/") === 0) {
    return true;
  }
  if (path === "/phone-view/sync" || path.indexOf("/phone-view/sync/") === 0) {
    return true;
  }
  if (path === "/phone-view/mileage" || path.indexOf("/phone-view/mileage/") === 0) {
    return true;
  }
  if (path.indexOf("/customers") !== -1 || path.indexOf("/jobs/") !== -1) {
    return true;
  }
  return false;
}

function isStaticAsset(url) {
  if (isJobData(url)) {
    return false;
  }
  if (url.pathname.indexOf("/static/phone-view/") === -1) {
    return false;
  }
  var name = url.pathname.split("/").pop();
  var i;
  for (i = 0; i < FILES.length; i++) {
    if (FILES[i] === "./" + name) {
      return true;
    }
  }
  return false;
}

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(CACHE).then(function (cache) {
      return cache.addAll(FILES);
    })
  );
  self.skipWaiting();
});

// Reload open pages onto the new version only after this worker is
// activated. A page navigation is a fetch in this worker's scope, and the
// browser holds every such fetch until activation is done. If activate
// waited on navigate(), each would wait on the other until the browser's
// event timeout (about 5 minutes in Chrome). So activate waits only on cache
// cleanup and claim. The reload starts after that and is not awaited.
// A first install has no older cache: that page just came from the network,
// so it is not reloaded (a half-typed sign-in is not wiped).
function isOldCache(key) {
  return key.indexOf("trt-phone-view") === 0 || (key.indexOf("trt-phone-static") === 0 && key !== CACHE);
}

function cleanCaches() {
  var hadOld = false;
  return caches.keys().then(function (keys) {
    var old = keys.filter(isOldCache);
    hadOld = old.length > 0;
    return Promise.all(
      old.map(function (key) {
        return caches.delete(key);
      })
    );
  }).then(function () {
    return caches.open(CACHE).then(function (cache) {
      return cache.delete("/phone-view/board");
    });
  }).then(function () {
    return hadOld;
  }, function () {
    return hadOld;
  });
}

function claimClients() {
  var clientsApi = self.clients;
  if (!clientsApi || typeof clientsApi.claim !== "function") {
    return Promise.resolve();
  }
  return Promise.resolve(clientsApi.claim()).catch(function () {});
}

function reloadClients() {
  var clientsApi = self.clients;
  if (!clientsApi || typeof clientsApi.matchAll !== "function") {
    return Promise.resolve();
  }
  return clientsApi.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
    var i;
    for (i = 0; i < list.length; i++) {
      if (list[i] && typeof list[i].navigate === "function") {
        Promise.resolve(list[i].navigate(list[i].url)).catch(function () {});
      }
    }
  }).catch(function () {});
}

self.addEventListener("activate", function (event) {
  var upgraded = cleanCaches();
  var ready = upgraded.then(claimClients);
  event.waitUntil(ready);
  Promise.all([upgraded, ready]).then(function (done) {
    if (done[0]) {
      // Next task, so activation has finished before the page reload starts.
      var later = typeof self.setTimeout === "function" ? self.setTimeout.bind(self) :
        (typeof setTimeout === "function" ? setTimeout : function (fn) { Promise.resolve().then(fn); });
      later(reloadClients, 0);
    }
  });
});

self.addEventListener("fetch", function (event) {
  var req = event.request;
  if (req.method !== "GET") {
    return;
  }
  var url = new URL(req.url);
  if (url.origin !== self.location.origin) {
    return;
  }
  if (isJobData(url)) {
    event.respondWith(fetch(req));
    return;
  }
  if (!isStaticAsset(url)) {
    return;
  }
  event.respondWith(
    fetch(req)
      .then(function (res) {
        if (res && res.ok) {
          var copy = res.clone();
          caches.open(CACHE).then(function (cache) {
            cache.put(req, copy);
          });
        }
        return res;
      })
      .catch(function () {
        return caches.match(req).then(function (hit) {
          return hit || caches.match("./index.html");
        });
      })
  );
});
