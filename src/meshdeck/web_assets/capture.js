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
  let selectedCard = null;
  let selectedSource = null;
  let selectedFrames = [];
  let decryptJob = null;
  let decryptTimer = null;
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
      const params = new URLSearchParams({source:card.source,installation:card.installation,capture:card.capture,digest:item.digest});
      const segment = item.segment || card.segment;
      if(segment) params.set('segment', segment);
      const data = await request('/api/capture/original?' + params);
      if(data.download){
        view.innerHTML = '<a download="' + esc(data.name) + '" href="/api/capture/download?' + params + '">Download original · ' + esc(data.name) + '</a>';
      } else if(data.content_base64){
        view.innerHTML = '<a download="' + esc(data.name) + '" href="data:' + esc(data.mime || 'application/octet-stream') + ';base64,' + data.content_base64 + '">Download original · ' + esc(data.name) + '</a>';
      } else if(data.availability && data.availability !== 'attached') {
        view.textContent = data.availability === 'remote' ? 'Original retained on X750; fetch privately on demand.' : 'Original no longer available.';
      } else {
        view.innerHTML = '<h4>Original · ' + esc(data.name) + '</h4><pre>' + esc(data.original) + '</pre>';
      }
    } catch(error){if(error.name !== 'AbortError') view.innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
  };
  const pollDecrypt = async job => {
    const view = document.getElementById('capture-original-view');
    if(!view || decryptJob !== job) return;
    try {
      const data = await request('/api/capture/decrypt?job=' + encodeURIComponent(job));
      if(data.state === 'running'){
        const progress = data.progress === undefined ? '' : ' · ' + data.progress + '%';
        const eta = data.eta_seconds === null || data.eta_seconds === undefined ? '' : ' · ETA ' + data.eta_seconds + 's';
        const left = data.wordlists_left === null || data.wordlists_left === undefined ? '' : ' · ' + data.wordlists_left + ' wordlists left';
        const names = (data.wordlists || []).join(', ');
        const log = (data.log || []).slice(-12).map(line => esc(line)).join('\n');
        view.innerHTML = '<p>Cracking WPA password' + esc(progress + eta + left) + '…</p>' +
          (names ? '<p>Wordlists: ' + esc(names) + '</p>' : '') +
          '<pre id="capture-decrypt-log">' + (log || 'waiting for the cracker to report…') + '</pre>';
        decryptTimer = setTimeout(() => pollDecrypt(job), 2000);
      } else if(data.state === 'done'){
        const password = data.password ? '<p>WPA password: <code>' + esc(data.password) + '</code></p>' : '';
        view.innerHTML = password + '<a download="decrypted.pcap" href="/api/capture/decrypted?job=' + encodeURIComponent(job) + '">Download decrypted PCAP</a>';
        decryptJob = null;
      } else {
        view.textContent = data.need || data.error || (data.state === 'exhausted' ? 'No wordlist recovered the WPA password.' : 'Decryption ended: ' + data.state);
        decryptJob = null;
      }
    } catch(error){if(error.name !== 'AbortError') view.innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
  };
  const showDecrypt = async (card, item) => {
    const view = document.getElementById('capture-original-view');
    clearTimeout(decryptTimer);
    decryptJob = null;
    try {
      view.textContent = 'Checking the capture for a WPA handshake…';
      const params = new URLSearchParams({source:card.source,installation:card.installation,capture:card.capture,digest:item.digest,segment:item.segment || card.segment || item.name});
      const data = await request('/api/capture/decrypt?' + params);
      decryptJob = data.job;
      await pollDecrypt(decryptJob);
    } catch(error){if(error.name !== 'AbortError') view.innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
  };
  const showDecryptAll = async card => {
    const view = document.getElementById('capture-original-view');
    clearTimeout(decryptTimer);
    decryptJob = null;
    try {
      view.textContent = 'Combining all capture segments for cracking…';
      const params = new URLSearchParams({source:card.source,installation:card.installation,capture:card.capture});
      const data = await request('/api/capture/decrypt?' + params);
      decryptJob = data.job;
      await pollDecrypt(decryptJob);
    } catch(error){if(error.name !== 'AbortError') view.innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
  };
  const showMac = async () => {
    const input = document.getElementById('capture-mac-input');
    const mac = input ? input.value.trim() : '';
    if(!mac) return;
    clearTimeout(decryptTimer);
    decryptJob = null;
    detailWrap.classList.remove('hidden');
    detail.innerHTML = '<p>Reading every capture for ' + esc(mac) + '…</p>';
    try {
      const data = await request('/api/capture/mac?mac=' + encodeURIComponent(mac));
      const rows = (data.captures || []).map(row => '<div class="capture-artifact"><strong>' + esc(row.capture) + ' · ' + esc(row.action) + '</strong><span>' + esc(when(row.at)) + ' · ' + esc(row.frames) + ' frames · EAPOL ' + esc(row.eapol) + ' · deauth ' + esc(row.deauth) + '</span><span>' + esc(row.segment) + ' · ' + esc(row.state) + (row.decrypt.password ? ' · password ' + esc(row.decrypt.password) : '') + '</span></div>').join('');
      const totals = data.totals || {};
      detail.innerHTML = '<h3>MAC ' + esc(data.mac) + '</h3><p>' + esc(totals.captures || 0) + ' capture(s) · ' + esc(totals.frames || 0) + ' frames · EAPOL ' + esc(totals.eapol || 0) + ' · ' + esc(when(totals.first_at)) + ' → ' + esc(when(totals.last_at)) + (totals.networks && totals.networks.length ? ' · networks ' + esc(totals.networks.join(', ')) : '') + '</p>' + (rows || '<p>No capture contains this MAC.</p>') + '<button type="button" id="capture-mac-decrypt">Crack &amp; decrypt all captures for this MAC</button><div id="capture-original-view"></div>';
      const button = document.getElementById('capture-mac-decrypt');
      if(button) button.addEventListener('click', async () => {
        const view = document.getElementById('capture-original-view');
        try {
          view.textContent = 'Combining every capture for ' + mac + '…';
          const job = await request('/api/capture/macdecrypt?mac=' + encodeURIComponent(mac));
          decryptJob = job.job;
          await pollDecrypt(decryptJob);
        } catch(error){if(error.name !== 'AbortError') view.innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
      });
      detail.scrollIntoView({block:'start',behavior:'smooth'});
    } catch(error){if(error.name !== 'AbortError') detail.innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
  };
  const showFrame = async (index, elementStart = 0) => {
    const row = selectedFrames[index];
    if(!row) return;
    const params = new URLSearchParams(selectedSource);
    params.set('offset', String(row.offset));
    params.set('sha256', row.sha256);
    params.set('element_start', String(elementStart));
    try {
      const data = await request('/api/capture/frame?' + params);
      const view = document.getElementById('capture-frame-original');
      const receiver = ['receiver', 'ethernet', 'network', 'transport'].flatMap(group => Object.entries(data[group] || {})).map(([key,value]) => '<dt>' + esc(key) + '</dt><dd>' + esc(value) + '</dd>').join('');
      const wifiFields = data.sequence !== undefined ? '<dt>sequence</dt><dd>' + esc(data.sequence) + '</dd><dt>fragment</dt><dd>' + esc(data.fragment) + '</dd>' : '';
      view.innerHTML = '<h4>Original frame · offset ' + esc(data.offset) + '</h4><p>' + esc(data.frame_kind) + ' · ' + esc(data.transmitter || 'transmitter unavailable') + ' · stored ' + esc(data.stored_bytes) + ' / original ' + esc(data.original_bytes) + ' bytes</p><p>Member ' + esc(data.member) + '<br>Frame SHA-256 ' + esc(data.sha256) + '<br>PCAP SHA-256 ' + esc(data.pcap_sha256) + '</p><dl>' + receiver + wifiFields + '</dl><div class="capture-frame-nav"></div>' + (data.packet_hex ? '<details><summary>Packet hex</summary><pre>' + esc(data.packet_hex) + '</pre></details>' : '') + '<h5>Information elements</h5>' +
        (data.fields || []).map(field => '<div class="capture-artifact"><strong>' + esc(field.id) + ' · ' + esc(field.label) + '</strong><span>declared ' + esc(field.declared_bytes) + ' bytes · offset ' + esc(field.offset) + ' · ' + (field.complete ? 'complete' : 'truncated') + '</span><code>' + esc(field.value_hex) + '</code></div>').join('') +
        (data.next_element_start !== undefined ? '<button type="button" id="capture-more-elements">Next information elements</button>' : '');
      const nav = view.querySelector('.capture-frame-nav');
      if(index > 0){const button = document.createElement('button');button.textContent = '← Previous frame';button.addEventListener('click', () => showFrame(index - 1));nav.append(button);}
      if(index + 1 < selectedFrames.length){const button = document.createElement('button');button.textContent = 'Next frame →';button.addEventListener('click', () => showFrame(index + 1));nav.append(button);}
      document.getElementById('capture-more-elements')?.addEventListener('click', () => showFrame(index, data.next_element_start));
    } catch(error){if(error.name !== 'AbortError') document.getElementById('capture-frame-original').innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
  };
  const showFrames = async (card, source, offset = 0) => {
    const params = new URLSearchParams(source);
    params.set('limit', '100');
    if(offset) params.set('offset', String(offset));
    try {
      const data = await request('/api/capture/frames?' + params);
      selectedCard = card;
      selectedSource = source;
      selectedFrames = data.frames || [];
      detailWrap.classList.remove('hidden');
      detail.innerHTML = '<button type="button" id="capture-summary-return">← Summary</button><h3>Frames · ' + esc(source.mhz) + ' MHz</h3><p>Bounded original frame headers. Select one for receiver fields and information elements.</p><div id="capture-frame-list">' +
        selectedFrames.map((row,index) => '<button type="button" class="capture-card" data-frame-index="' + index + '"><strong>' + esc(row.frame_kind) + ' · ' + esc(row.transmitter || row.bssid || 'address unavailable') + '</strong><span>' + esc(when(Number(row.at) * 1000)) + ' · offset ' + esc(row.offset) + '</span><span>signal ' + esc(row.receiver?.signal ?? 'unreported') + ' dBm · ' + esc(row.stored_bytes) + ' / ' + esc(row.original_bytes) + ' bytes' + (row.truncated ? ' · truncated' : '') + '</span></button>').join('') + '</div><nav id="capture-frame-pages"></nav><div id="capture-frame-original"></div>';
      document.getElementById('capture-summary-return').addEventListener('click', () => showDetail(card));
      detail.querySelectorAll('[data-frame-index]').forEach(button => button.addEventListener('click', () => showFrame(Number(button.dataset.frameIndex))));
      if(data.next_offset !== undefined){const button = document.getElementById('capture-frame-pages');const next = document.createElement('button');next.textContent = 'Next 100 frames';next.addEventListener('click', () => showFrames(card, source, data.next_offset));button.append(next);}
    } catch(error){if(error.name !== 'AbortError') detail.innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
  };
  const showDetail = async card => {
    clearTimeout(decryptTimer);
    decryptJob = null;
    try {
      const summary = await request('/api/capture/summary?source=' + encodeURIComponent(card.source) + '&installation=' + encodeURIComponent(card.installation) + '&capture=' + encodeURIComponent(card.capture) + (card.segment ? '&segment=' + encodeURIComponent(card.segment) : ''));
      detailWrap.classList.remove('hidden');
      detail.innerHTML = '<h3>' + esc(summary.title || summary.capture || 'Capture evidence') + '</h3>' +
        '<dl><dt>What this is</dt><dd>' + esc(summary.description || 'Capture evidence exported by a field device.') + '</dd><dt>Source</dt><dd>' + esc(summary.source) + '</dd><dt>Installation</dt><dd>' + esc(summary.installation) + '</dd><dt>Capture</dt><dd>' + esc(summary.capture) + '</dd><dt>Type</dt><dd>' + esc(summary.kind) + '</dd><dt>Result</dt><dd>' + esc(summary.state) + '</dd><dt>Collected</dt><dd>' + esc(when(summary.collected_at)) + '</dd><dt>Summary</dt><dd>' + esc(summary.summary) + '</dd><dt>Provenance</dt><dd>' + esc(summary.provenance) + '</dd></dl><h4>Dwell</h4>' +
        (summary.dwell || []).map(row => '<p>' + esc(row.mhz ?? 'unknown') + ' MHz · requested ' + esc(row.requested_seconds ?? '?') + 's · listening ' + esc(row.listening_ms ?? '?') + ' ms · ' + esc(row.state || 'partial') + '</p>').join('') +
        (summary.frame_sources || []).map((source,index) => '<button type="button" data-frame-source="' + index + '">Frames · ' + esc(source.segment || source.mhz) + '</button>').join('') +
        '<h4>Attached evidence</h4>' + (card.source === 'x750' ? '<button type="button" data-decrypt-all>Crack all segments</button>' : '') + (summary.artifacts || []).map(item => '<div class="capture-artifact"><strong>' + esc(item.name) + '</strong><span>' + esc(when(item.collected_at)) + ' · ' + esc(item.segment || 'aggregate export') + '</span><span>' + esc(item.kind || 'file') + ' · ' + esc(item.availability) + ' · ' + esc(item.bytes ?? '?') + ' bytes</span><code>' + esc(item.digest || 'digest unavailable') + '</code>' + (item.availability === 'attached' ? '<button type="button" data-original="' + esc(item.digest) + '" data-segment="' + esc(item.segment || '') + '" data-name="' + esc(item.name) + '">Original</button>' : '') + (card.source === 'x750' && item.availability === 'attached' && item.name.toLowerCase().endsWith('.pcap') ? '<button type="button" data-decrypt="' + esc(item.digest) + '" data-segment="' + esc(item.segment || '') + '" data-name="' + esc(item.name) + '">Crack &amp; decrypt</button>' : '') + '</div>').join('') + '<div id="capture-original-view"></div>';
      detail.querySelectorAll('[data-original]').forEach(button => button.addEventListener('click', () => showOriginal(card, {digest:button.dataset.original,name:button.dataset.name,segment:button.dataset.segment})));
      detail.querySelectorAll('[data-decrypt]').forEach(button => button.addEventListener('click', () => showDecrypt(card, {digest:button.dataset.decrypt,name:button.dataset.name,segment:button.dataset.segment})));
      detail.querySelectorAll('[data-decrypt-all]').forEach(button => button.addEventListener('click', () => showDecryptAll(card)));
      detail.querySelectorAll('[data-frame-source]').forEach(button => button.addEventListener('click', () => showFrames(card, summary.frame_sources[Number(button.dataset.frameSource)])));
      detail.scrollIntoView({block:'start',behavior:'smooth'});
    } catch(error){if(error.name !== 'AbortError') detail.innerHTML = '<p role="alert">' + esc(error.message) + '</p>';}
  };
  const render = () => {
    feed.innerHTML = cards.map((card,index) => '<button class="capture-card" type="button" data-capture="' + index + '"><strong>' + esc(card.title || card.capture || 'Capture evidence') + '</strong>' + (card.decrypted ? '<span>DECRYPTED</span>' : '') + '<span>' + esc(card.description || 'Capture evidence exported by a field device.') + '</span><span>' + esc(card.source) + ' · ' + esc(card.installation) + ' · ' + esc(card.kind || 'capture') + '</span><span>' + esc(when(card.collected_at)) + ' · ' + esc(card.state || 'partial') + '</span><span>' + esc(card.summary || '') + '</span></button>').join('') || '<p>No retained captures match these filters.</p>';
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
      state.textContent = cards.length + ' capture' + (cards.length === 1 ? '' : 's') + ' shown. Historical results do not mean listening now.' + (data.nas_error ? ' · NAS unreachable — showing router-local captures.' : '');
    } catch(error){if(error.name !== 'AbortError'){feed.innerHTML = '';state.textContent = error.message;}}
  };
  filters.addEventListener('submit', event => {event.preventDefault();page = 0;open();});
  clear.addEventListener('click', () => {filters.reset();page = 0;open();});
  back.addEventListener('click', () => {detailWrap.classList.add('hidden');feed.scrollIntoView({block:'start',behavior:'smooth'});});
  const macRow = document.createElement('div');
  macRow.className = 'capture-mac';
  macRow.innerHTML = '<input id="capture-mac-input" type="search" placeholder="MAC address aa:bb:cc:dd:ee:ff" aria-label="MAC address"><button type="button" id="capture-mac-go">History for MAC</button>';
  filters.append(macRow);
  document.getElementById('capture-mac-go').addEventListener('click', showMac);
  document.getElementById('capture-mac-input').addEventListener('keydown', event => {if(event.key === 'Enter'){event.preventDefault();showMac();}});
  window.MeshCapture = {open,close(){controller?.abort();clearTimeout(decryptTimer);decryptJob = null;}};
})();
