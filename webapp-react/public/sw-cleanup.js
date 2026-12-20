// Kill service workers + omnicee caches on every load so deploys open.
(function () {
  try {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.getRegistrations().then(function (regs) {
        regs.forEach(function (r) { r.unregister(); });
      }).catch(function () {});
    }
    if (window.caches && caches.keys) {
      caches.keys().then(function (keys) {
        keys.forEach(function (k) {
          if (String(k).indexOf('omnicee') !== -1) caches.delete(k);
        });
      }).catch(function () {});
    }
  } catch (_) {}
})();
