'use strict';

// A single in-flight request per report prevents route changes and map redraws
// from competing for the same station calculation. Successful values expire.
window.MeshReports = (() => {
  const cache = new Map();
  const panels = new WeakMap();
  function get(url, {ttl=30000, timeout=25000}={}) {
    const previous = cache.get(url);
    if (previous?.pending) return previous.pending;
    if (previous && Date.now()-previous.at < ttl) return Promise.resolve(previous.value);
    const item = {};
    item.pending = (async () => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeout);
      try {
        const response = await fetch(url,{cache:'no-store',signal:controller.signal});
        if (!response.ok) {
          if (response.status===403) throw Error('This device lacks access to this report.');
          if (response.status===429) throw Error('A terrain calculation is running. Try again when it finishes.');
          const body = await response.json().catch(()=>({}));
          throw Error(typeof body.detail==='string' ? body.detail : 'Report unavailable (HTTP '+response.status+').');
        }
        const value = await response.json();
        item.value = value; item.at = Date.now(); delete item.pending;
        if (cache.size>64) {
          for (const [key, entry] of cache) {
            if (key!==url && !entry.pending) {cache.delete(key); break;}
          }
        }
        return value;
      } catch (e) {
        cache.delete(url);
        if (e.name==='AbortError') throw Error('The station did not finish this report in time.');
        throw e;
      } finally {clearTimeout(timer);}
    })();
    cache.set(url,item);
    return item.pending;
  }
  function failure(host, error, retry) {
    if (!host) return;
    const message=document.createElement('p'), button=document.createElement('button');
    message.className='caption'; message.textContent=error.message || 'This report could not load.';
    button.type='button'; button.textContent='Retry'; button.onclick=retry;
    host.replaceChildren(message,button);
  }
  async function panel(host,url,render,after) {
    if (!host) return;
    const version=Symbol(); panels.set(host,version);
    host.setAttribute('aria-busy','true');
    try {
      const data=await get(url);
      if (panels.get(host)!==version) return;
      host.innerHTML=render(data);
      host.dataset.reportState='ready';
      after?.(data);
    } catch(e) {
      if (panels.get(host)!==version) return;
      host.dataset.reportState='error';failure(host,e,()=>panel(host,url,render,after));
    } finally {
      if (panels.get(host)===version) host.removeAttribute('aria-busy');
    }
  }
  return {get,panel,failure};
})();
