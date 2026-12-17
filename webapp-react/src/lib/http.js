// The error for a failed HTTP response, keeping what a caller needs to react to it.
// `status` and the server's `detail` survive (e.g. "already recorded as LOSS"); the message stays
// "HTTP <status>" so existing code that matches on it keeps working. 409 and 429 stay `soft`,
// which the app treats as expected, quiet conditions.

async function readDetail(res) {
  try {
    return (await res.json())?.detail ?? null;
  } catch (_) {
    return null; // no body, or not JSON
  }
}

export async function errorForResponse(res) {
  const err = new Error(`HTTP ${res.status}`);
  err.status = res.status;
  err.detail = await readDetail(res);
  if (res.status === 409 || res.status === 429) err.soft = true;
  return err;
}
