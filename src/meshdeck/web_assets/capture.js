(() => {
  const feed = document.getElementById('capture-feed');
  const detailWrap = document.getElementById('capture-detail-wrap');
  const detail = document.getElementById('capture-detail');
  const state = document.getElementById('capture-state');
  const filters = document.getElementById('capture-filters');
  const clear = document.getElementById('capture-clear');
  const back = document.getElementById('capture-back');
  const pages = document.getElementById('capture-pages');
  let controller = null;
  let cards = [];
  let page = 0;
  let more = false;
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const when = value => Number.isFinite(Number(value)) && Number(value) > 0 ? new Date(Number(value)).toLocaleString() : 'Time not recorded';
  const query = () => {
    const params = new URLSearchParams(Object.fromEntries(new FormData(filters).entries()));
    params.set('page', String(page));
    return params;
  };
  const request = async url => {
    controller?.abort();
    controller = new AbortController();
    const response = await fetch(url, {signal:controller.signal,headers:{accept:'application/json'}});
    if(!response.ok) throw new Error(response.status === 404 ? 'Capture is no longer available.' : 'Capture data could not be read.');
    return response.json();
  };
  const showOriginal = async (card, item) => {
    const view = document.getElementById('capture-original-view');
    try {
      view.textContent = 'Reading verified original…';
      const data = await request('/api/capture/original?source=' + encodeURIComponent(card.source) + '&installation=' + encodeURIComponent(card.installation) + '&capture=' + encodeURIComponent(card.capture) + '&digest=' + encodeURIComponent(item.digest));
      view.innerHTML = '<h4>Original · ' + esc(data.name) + '</h4><pre>' + esc(data.original) + '</pre>';
    } catch(error){if(error.name !== 'AbortError') view.innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
  };
  const showDetail = async card => {
    try {
      const summary = await request('/api/capture/summary?source=' + encodeURIComponent(card.source) + '&installation=' + encodeURIComponent(card.installation) + '&capture=' + encodeURIComponent(card.capture));
      detailWrap.classList.remove('hidden');
      detail.innerHTML = '<h3>' + esc(summary.title || summary.capture || 'Capture evidence') + '</h3>' +
        '<dl><dt>Source</dt><dd>' + esc(summary.source) + '</dd><dt>Installation</dt><dd>' + esc(summary.installation) + '</dd><dt>Capture</dt><dd>' + esc(summary.capture) + '</dd><dt>Type</dt><dd>' + esc(summary.kind) + '</dd><dt>Result</dt><dd>' + esc(summary.state) + '</dd><dt>Collected</dt><dd>' + esc(when(summary.collected_at)) + '</dd><dt>Summary</dt><dd>' + esc(summary.summary) + '</dd><dt>Provenance</dt><dd>' + esc(summary.provenance) + '</dd></dl><h4>Dwell</h4>' +
        (summary.dwell || []).map(row => '<p>' + esc(row.mhz ?? 'unknown') + ' MHz · requested ' + esc(row.requested_seconds ?? '?') + 's · listening ' + esc(row.listening_ms ?? '?') + ' ms · ' + esc(row.state || 'partial') + '</p>').join('') +
        '<h4>Attached evidence</h4>' + (summary.artifacts || []).map(item => '<div class="capture-artifact"><strong>' + esc(item.name) + '</strong><span>' + esc(item.kind || 'file') + ' · ' + esc(item.availability) + ' · ' + esc(item.bytes ?? '?') + ' bytes</span><code>' + esc(item.digest || 'digest unavailable') + '</code>' + (item.availability === 'attached' ? '<button type="button" data-original="' + esc(item.digest) + '" data-name="' + esc(item.name) + '">Original</button>' : '') + '</div>').join('') + '<div id="capture-original-view"></div>';
      detail.querySelectorAll('[data-original]').forEach(button => button.addEventListener('click', () => showOriginal(card, {digest:button.dataset.original,name:button.dataset.name})));
      detail.scrollIntoView({block:'start',behavior:'smooth'});
    } catch(error){if(error.name !== 'AbortError') detail.innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
  };
  const render = () => {
    feed.innerHTML = cards.map((card,index) => '<button class="capture-card" type="button" data-capture="' + index + '"><strong>' + esc(card.title || card.capture || 'Capture evidence') + '</strong><span>' + esc(card.source) + ' · ' + esc(card.installation) + ' · ' + esc(card.kind || 'capture') + '</span><span>' + esc(when(card.collected_at)) + ' · ' + esc(card.state || 'partial') + '</span><span>' + esc(card.summary || '') + '</span></button>').join('') || '<p>No retained captures match these filters.</p>';
    feed.querySelectorAll('[data-capture]').forEach(button => button.addEventListener('click', () => showDetail(cards[Number(button.dataset.capture)])));
    pages.innerHTML = '<button type="button" id="capture-prev">← Previous</button><span>Page ' + (page + 1) + '</span><button type="button" id="capture-next">Next →</button>';
    const previous = document.getElementById('capture-prev');
    const next = document.getElementById('capture-next');
    previous.disabled = page === 0;
    next.disabled = !more;
    previous.addEventListener('click', () => {if(page > 0){page -= 1;open();}});
    next.addEventListener('click', () => {if(more){page += 1;open();}});
  };
  const open = async () => {
    try {
      detailWrap.classList.add('hidden');
      state.textContent = 'Loading readable captures…';
      const data = await request('/api/capture/index?' + query());
      cards = data.cards || [];
      more = data.more === true;
      render();
      state.textContent = cards.length + ' capture' + (cards.length === 1 ? '' : 's') + ' shown. Historical results do not mean listening now.';
    } catch(error){if(error.name !== 'AbortError'){feed.innerHTML = '';state.textContent = error.message;}}
  };
  filters.addEventListener('submit', event => {event.preventDefault();page = 0;open();});
  clear.addEventListener('click', () => {filters.reset();page = 0;open();});
  back.addEventListener('click', () => {detailWrap.classList.add('hidden');feed.scrollIntoView({block:'start',behavior:'smooth'});});
  window.MeshCapture = {open,close(){controller?.abort();}};
})();
