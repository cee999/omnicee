import React from 'react';

const FLAG = 'omnicee_chunk_reload';

/** React.lazy for a screen. A tab left open across a deploy asks for a file that no longer
 *  exists, so reload once to pick up the new build; a second failure reaches the error boundary. */
export default function lazyScreen(load) {
  return React.lazy(() => load().then((mod) => {
    try { sessionStorage.removeItem(FLAG); } catch (_) { /* storage blocked */ }
    return mod;
  }).catch((err) => {
    try {
      if (!sessionStorage.getItem(FLAG)) {
        sessionStorage.setItem(FLAG, '1');
        window.location.reload();
        return new Promise(() => {});
      }
    } catch (_) { /* storage blocked: fall through to the error */ }
    throw err;
  }));
}
