// If the JS bundle never mounts (404 / crash), show recovery after 8s.
setTimeout(function () {
  var root = document.getElementById('root');
  var boot = document.getElementById('omni-boot');
  if (!boot || !root || root.children.length !== 1 || root.firstElementChild !== boot) return;
  var hint = document.getElementById('omni-boot-hint');
  if (hint) {
    hint.style.display = 'block';
    hint.innerHTML = 'Shell did not start. Hard-refresh (Ctrl+Shift+R). If it keeps spinning, the deploy may be missing webapp-react/dist — check Render build logs for vite.';
  }
}, 8000);
