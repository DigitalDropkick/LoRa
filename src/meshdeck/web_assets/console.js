// Output panel: every API call and its result, readable and scrollable.
(() => {
  const MAX = 400;
  const lines = [];
  const panel = document.createElement('section');
  panel.id = 'output-panel';
  panel.innerHTML = '<header><strong>OUTPUT</strong><span id="output-state">0 lines</span>' +
    '<button type="button" id="output-size">bigger</button>' +
    '<button type="button" id="output-copy">copy</button>' +
    '<button type="button" id="output-toggle">hide</button></header>' +
    '<pre id="output-log" tabindex="0"></pre>';
  document.body.appendChild(panel);
  const log = panel.querySelector('#output-log');
  const state = panel.querySelector('#output-state');
  const toggle = panel.querySelector('#output-toggle');
  const size = panel.querySelector('#output-size');
  const copy = panel.querySelector('#output-copy');
  const stamp = () => new Date().toISOString().slice(11, 19);
  const clip = (text, n) => {
    const flat = String(text ?? '').replace(/\s+/g, ' ').trim();
    return flat.length > n ? flat.slice(0, n) + '…' : flat;
  };
  const write = (mark, text) => {
    const line = stamp() + ' ' + mark + ' ' + text;
    if (lines[lines.length - 1] === line) return;
    lines.push(line);
    if (lines.length > MAX) lines.shift();
    const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 24;
    log.textContent = lines.join('\n');
    state.textContent = lines.length + ' lines';
    if (atBottom) log.scrollTop = log.scrollHeight;
  };
  window.ddkLog = write;
  toggle.addEventListener('click', () => {
    const hidden = panel.classList.toggle('collapsed');
    toggle.textContent = hidden ? 'show' : 'hide';
  });
  size.addEventListener('click', () => {
    const big = panel.classList.toggle('tall');
    size.textContent = big ? 'smaller' : 'bigger';
  });
  copy.addEventListener('click', () => {
    navigator.clipboard?.writeText(lines.join('\n'));
    copy.textContent = 'copied';
    setTimeout(() => { copy.textContent = 'copy'; }, 1200);
  });
  const original = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const url = typeof input === 'string' ? input : input.url;
    const method = (init && init.method) || (typeof input === 'object' && input.method) || 'GET';
    const started = performance.now();
    write('$', method + ' ' + url);
    try {
      const response = await original(input, init);
      const ms = Math.round(performance.now() - started);
      let body = '';
      try {
        const text = await response.clone().text();
        body = ' · ' + clip(text, 300);
      } catch (_) { /* body not readable */ }
      write(response.ok ? '>' : '!', response.status + ' ' + ms + 'ms' + body);
      return response;
    } catch (error) {
      if (error && error.name === 'AbortError') {
        write('·', 'aborted ' + url);
      } else {
        write('!', 'fetch failed ' + url + ' · ' + (error && error.message));
      }
      throw error;
    }
  };
  window.addEventListener('error', event => write('!', 'script error · ' + event.message));
  window.addEventListener('unhandledrejection', event => write('!', 'promise rejected · ' + (event.reason && event.reason.message || event.reason)));
  const reserve = () => {
    const height = panel.getBoundingClientRect().height;
    document.documentElement.style.setProperty('--output-h', Math.round(height) + 'px');
  };
  if (window.ResizeObserver) new ResizeObserver(reserve).observe(panel);
  window.addEventListener('resize', reserve);
  reserve();
  write('·', 'output panel ready');
})();
