(() => {
  const viewer = document.querySelector('[data-frame-url]');
  if (!viewer) return;
  const canvas = viewer.querySelector('canvas');
  const context = canvas.getContext('2d');
  const status = viewer.querySelector('[role=status]');
  let pollTimer, expiryTimer, active;

  function state(text) {
    if (status.textContent !== text) status.textContent = text;
  }

  function hide(text) {
    clearTimeout(expiryTimer);
    canvas.hidden = true;
    context.clearRect(0, 0, canvas.width, canvas.height);
    state(text);
  }

  async function poll() {
    if (document.hidden) return;
    const request = new AbortController();
    active = request;
    const started = performance.now();
    const timeout = setTimeout(() => request.abort(), 1800);
    let bitmap;
    try {
      const response = await fetch(viewer.dataset.frameUrl, {cache: 'no-store', signal: request.signal});
      if (response.status !== 200 || response.headers.get('Content-Type') !== 'image/jpeg') throw Error();
      bitmap = await createImageBitmap(await response.blob());
      const remaining = Number(response.headers.get('X-Frame-TTL-Ms')) - (performance.now() - started);
      if (!(remaining > 0) || request.signal.aborted) throw Error();
      if (active !== request) return;
      if (canvas.width !== bitmap.width || canvas.height !== bitmap.height) {
        canvas.width = bitmap.width;
        canvas.height = bitmap.height;
      }
      context.drawImage(bitmap, 0, 0);
      canvas.hidden = false;
      state('配信中');
      clearTimeout(expiryTimer);
      expiryTimer = setTimeout(() => hide('映像を取得できません'), remaining);
    } catch {
      if (active === request) hide('映像を取得できません');
    } finally {
      bitmap?.close();
      clearTimeout(timeout);
      if (active === request) {
        active = null;
        pollTimer = setTimeout(poll, canvas.hidden ? 1000 : 250);
      }
    }
  }

  function reset() {
    clearTimeout(pollTimer);
    active?.abort();
    active = null;
    hide('接続中');
    if (!document.hidden) poll();
  }
  document.addEventListener('visibilitychange', reset);
  window.addEventListener('pageshow', reset);
})();
