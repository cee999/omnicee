// Browser registration for VAPID web-push signal alerts.
// Safe to call repeatedly: re-subscribing an existing subscription is a no-op server-side.

function urlBase64ToUint8Array(b64) {
  const pad = '='.repeat((4 - (b64.length % 4)) % 4);
  const raw = atob((b64 + pad).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from([...raw].map((c) => c.charCodeAt(0)));
}

export async function enablePushAlerts(authHeaders) {
  try {
    if (!('serviceWorker' in navigator) || !('PushManager' in window)) return false;
    const reg = await navigator.serviceWorker.ready;
    const keyRes = await fetch('/api/push/public-key', { headers: authHeaders() });
    if (!keyRes.ok) return false; // server has no VAPID keys configured
    const { publicKey } = await keyRes.json();
    const sub = (await reg.pushManager.getSubscription())
      || (await reg.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: urlBase64ToUint8Array(publicKey),
      }));
    const res = await fetch('/api/push/subscribe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeaders() },
      body: JSON.stringify({ subscription: sub.toJSON() }),
    });
    return res.ok;
  } catch (_) {
    return false;
  }
}
