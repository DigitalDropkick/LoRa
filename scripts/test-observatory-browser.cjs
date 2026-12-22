'use strict';
// Built-in Node assertions. Dependencies are only for the operator's test machine.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const origin = new URL(process.env.MESHDECK_URL || 'http://127.0.0.1:8876');
const screenshots = process.env.CAPTURE_DIR || '';
const local = ['localhost','127.0.0.1'].includes(origin.hostname);
const browserErrors=[], totals={};
async function inspect(browser, device, width, height) {
  const context=await browser.newContext({viewport:{width,height},isMobile:device==='phone',hasTouch:device!=='desktop',serviceWorkers:'block',reducedMotion:'reduce'});
  const p=await context.newPage();
  p.setDefaultTimeout(35000);
  p.on('pageerror',error=>browserErrors.push(error.message));
  p.on('console',m=>{if(m.type()==='error' && /Content Security Policy|violates the following/i.test(m.text())) browserErrors.push(m.text().slice(0,130));});
  await p.route('**/*',r=>{
    if (!['GET','HEAD'].includes(r.request().method())) return r.abort();
    return r.continue();
  });
  const ready=fn=>p.waitForFunction(fn,undefined,{timeout:40000});
  const go=async (hash,fn)=>{
    await p.evaluate(h=>{location.hash=h;},hash);
    await ready(fn);
    await ready(()=>document.querySelector('main > section.view:not(.hidden)')?.getClientRects().length>0);
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2),'viewport overflows on '+hash+' '+device);
  };
  const capture=async name=>{if(screenshots)await p.screenshot({path:screenshots+'/'+device+'-'+name+'.png',timeout:10000});};
  try {
    await p.goto(new URL('/#/overview',origin).href,{waitUntil:'domcontentloaded',timeout:45000});
    await ready(()=>document.querySelector('#metrics .metric-tile')&&document.querySelector('#do-next-list .skeleton-line')===null);
    if(device==='phone')assert.ok(await p.locator('#bottom-bar').evaluate(el=>el.getBoundingClientRect().width>=innerWidth-2),'mobile navigation spans screen');
    await capture('overview');
    let bad=await p.locator('#notice').innerText().catch(()=> '');assert.ok(!bad.includes('dashboard will retry'));
    const split=await p.locator('#reception-distribution .reception-key b').allTextContents();assert.equal(split.length,4);
    await go('#/network/links',()=>document.querySelector('#net-links-content')?.dataset.reportState==='ready');
    await p.locator('#net-include-gw').check();
    await ready(()=>!document.querySelector('#net-links-content').hasAttribute('aria-busy'));
    await go('#/network/reach',()=>document.querySelector('#reach-section .compass-grid'));
    await go('#/network/hours',()=>document.querySelectorAll('#hours-strip .hour-bin').length===24);
    await go('#/network/stations',()=>['net-posts-content','net-gateways-content'].every(id=>document.getElementById(id).dataset.reportState==='ready'));
    await go('#/tests/routes',()=>document.querySelector('#comparisons tbody tr') && !document.querySelector('#history').classList.contains('hidden'));
    await go('#/tests/testers',()=>document.querySelector('#testers-section p.caption')?.textContent.includes('No responder')||document.querySelector('#testers-section table'));
    await go('#/power',()=>document.querySelector('#power-count')?.textContent.includes('retained') && !document.querySelector('#power').classList.contains('hidden'));
    await go('#/readiness',()=>document.querySelector('#readiness-cards')?.childElementCount>0 && !document.querySelector('#readiness').classList.contains('hidden'));
    await go('#/nodes',()=>document.querySelector('#nodes tbody button') && !document.querySelector('#explorer').classList.contains('hidden'));
    await p.locator('#search').fill('unlikely-name-for-browser-smoke');
    await ready(()=>document.querySelector('#nodes .empty'));
    await p.locator('#search').fill('');
    await p.locator('#nodes tbody button').first().click();
    await ready(()=>document.querySelector('#deep-dossier-box #copy-raw-pkts-btn'));
    assert.equal(await p.locator('#act-trace-btn,#act-send-btn').count(),0);
    await p.locator('#inspect-node').click();
    await ready(()=>location.hash==='#/tests/routes');
    await go('#/planning/gaps',()=>document.querySelector('#planning-gaps-content')?.dataset.reportState==='ready');
    await go('#/planning/census',()=>document.querySelector('#planning-census-content')?.dataset.reportState==='ready');
    await go('#/planning/sites',()=>document.querySelector('#planning-sites-content')?.dataset.reportState==='ready' && document.querySelector('#plan-target')?.options.length>1);
    await ready(()=>['plan-links-count','plan-frontier-count','plan-gaps-count'].every(id=>/^\d+$/.test(document.getElementById(id).textContent)));
    const counts=await p.locator('#plan-evidence strong').allTextContents();
    let resultClasses=[];
    if (device==='desktop' || local) {
      // Choose a recorded target near the station so both modeled legs stay in the local data region.
      const pts=await p.evaluate(()=>{
        const s=state.nodes.find(n=>n.id===state.local_id)?.position;
        const nodes=state.nodes.filter(n=>n.id!==state.local_id && n.position && Number.isFinite(n.position.latitude) && Number.isFinite(n.position.longitude));
        if(!s||!nodes.length)return null;
        const sq=n=>(s.latitude-n.position.latitude)**2+(s.longitude-n.position.longitude)**2;
        const n=nodes.filter(n=>sq(n)>.000001).sort((a,b)=>sq(a)-sq(b))[0]||nodes[0];
        return {id:n.id,lat:(s.latitude+n.position.latitude)/2,lon:(s.longitude+n.position.longitude)/2};
      });
      if(!pts)throw Error('No positioned endpoints available to test site comparison.');
      await p.locator('#plan-target').selectOption(pts.id);
      await p.locator('[data-pick="1"]').click();
      await ready(()=>location.hash==='#/map' && !document.querySelector('#map-tool-banner').classList.contains('hidden'));
      const area=await p.locator('#map').boundingBox();
      await p.locator('#map').click({position:{x:Math.round(area.width*.46),y:Math.round(area.height*.58)}});
      await ready(()=>location.hash==='#/planning/sites'&&document.querySelectorAll('.plan-lat')[1].value!=='');
      for (const [i,box] of (await p.locator('[data-candidate]').all()).entries()){
        await box.locator('.plan-lat').fill((pts.lat+i*.001).toFixed(6));
        await box.locator('.plan-lon').fill(pts.lon.toFixed(6));
      }
      await p.locator('#link-plan [type=submit]').click();
      await p.waitForFunction(()=>document.querySelectorAll('.model-result').length===2,undefined,{timeout:125000});
      assert.equal(await p.locator('.path-leg').count(),4,'both models must return both endpoint states');
      resultClasses=await p.locator('.path-leg strong').allTextContents();
      const profileCount=await p.locator('.mini-profile svg .ground-line').count();
      assert.equal(profileCount,resultClasses.filter(v=>v!=='unknown').length,'each modeled leg with terrain gets a profile');
      await p.locator('#plan-outcome').scrollIntoViewIfNeeded();
      await capture('comparison');
    }
    await go('#/map',()=>document.querySelector('#map .leaflet-overlay-pane svg') && !document.querySelector('[data-view=map]').classList.contains('hidden'));
    await p.locator('#map-layers-btn').click();await p.locator('#map-sites-layer').uncheck();await p.locator('#map-sites-layer').check();
    await ready(()=>document.querySelector('#map-report-status').textContent.includes('saved candidate sites mapped'));
    await p.evaluate(()=>{window.originalMap=window.meshCoverage.map;});
    const precision=await p.locator('#map-precise').isChecked();
    await p.locator('a[data-nav=planning]:visible').first().click();
    await ready(()=>location.hash==='#/planning' && document.querySelector('#bridge:not(.hidden)') &&
      document.querySelector('#bridge-evidence').textContent.includes('mapped radio'));
    assert.ok(await p.evaluate(()=>window.meshCoverage.map===window.originalMap &&
      document.querySelector('main [data-view=map]:not(.hidden)') &&
      document.querySelector('[data-nav=planning][aria-current=page]') &&
      !document.querySelector('[data-nav=map][aria-current=page]')));
    assert.equal(await p.locator('#map-precise').isChecked(),precision);
    assert.ok(await p.locator('#map-layers-panel').isHidden());
    if(local){
      assert.ok(await p.locator('#bridge-form').isHidden());
      await ready(()=>document.querySelector('#bridge-evidence').textContent.includes('observed link'));
      await p.evaluate(()=>{
        const map=window.meshCoverage.map;
        let edge;
        map.eachLayer(line=>{
          if(line instanceof L.Polyline && line.getTooltip()?.getContent()?.textContent?.includes('median SNR'))edge=line;
        });
        if(!edge)throw Error('Expected a plotted link');
        edge.fire('click',{latlng:edge.getCenter()});
      });
      assert.match(await p.locator('#map .leaflet-popup-content').textContent(),/last heard .*median SNR/);
      await p.evaluate(()=>window.meshCoverage.map.closePopup());
      await p.locator('#map-layers-btn').click();
      await p.locator('#map-link-layer').selectOption('none');
      assert.match(await p.locator('#bridge-evidence').textContent(),/Links hidden/);
      await p.locator('#map-link-layer').selectOption('all');
      await p.locator('#map-layers-btn').click();
      await p.locator('#bridge-precise').click();
      await p.locator('#bridge-start').fill('8');
      await p.evaluate(()=>window.meshCoverage.render());
      assert.equal(await p.locator('#bridge-start').inputValue(),'8');
      await p.locator('#bridge-pick').click();
      assert.equal(await p.locator('#bridge-fold').getAttribute('aria-expanded'),'false');
    }
    await p.locator('#bridge-close').click();
    await ready(()=>location.hash==='#/map' && document.querySelector('#bridge.hidden'));
    assert.ok(await p.evaluate(()=>!document.querySelector('.bridge-picking')));
    await p.locator('[data-nav=planning]:visible').first().click();
    await p.locator('#bridge a[href="#/planning/sites"]').click();
    await ready(()=>location.hash==='#/planning/sites' && document.querySelector('#planning:not(.hidden)'));
    await p.goBack();
    await ready(()=>location.hash==='#/planning' && document.querySelector('#bridge:not(.hidden)'));
    await p.locator('[data-nav=map]:visible').first().click();
    await ready(()=>location.hash==='#/map' && document.querySelector('#bridge.hidden'));
    if(local){
      await go('#/home-signals',()=>document.querySelector('#home-signals:not(.hidden)'));
      await p.getByRole('button',{name:'Export ZIP'}).click();
      assert.equal(new URL(p.url()).hash,'#/home-signals');
      assert.ok(await p.locator('#hs-export[open]').isVisible());
      const form=p.locator('#hs-export-form'), modes=form.locator('[name=mode]');
      const history=form.locator('[name=scope]');
      await ready(()=>!document.querySelector('#hs-export-form [name=scope]').disabled);
      assert.equal(await history.inputValue(),'all');
      assert.deepEqual(await modes.locator('option').allTextContents(),
        ['Complete','Incremental','Diagnostic','Time window']);
      assert.ok(await p.locator('#hs-export-hours').isHidden());
      assert.ok(!await form.locator('[name=originals]').isChecked());
      await modes.selectOption('incremental');
      assert.ok(await form.locator('[type=submit]').isDisabled());
      assert.equal(await history.inputValue(),'');
      await modes.selectOption('period');
      assert.equal(await history.inputValue(),'all');
      assert.equal(await form.locator('[name=hours]').inputValue(),'24');
      assert.ok(await form.locator('[type=submit]').isEnabled());
      assert.ok(await p.locator('#hs-export-hours').isVisible());
      await modes.selectOption('diagnostic');
      assert.ok(await p.locator('#hs-export-hours').isHidden());
      assert.ok(await p.locator('#hs-export-originals').isHidden());
      assert.ok(await form.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
      await p.locator('#hs-export-close').click();
      await p.getByRole('link',{name:'Browse history',exact:true}).click();
      await ready(()=>location.hash==='#/pocket/explore' && document.querySelector('#pocket-history:not(.hidden)'));
      const field=p.locator('#pocket-history');
      assert.ok(await field.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'field actions fit');
      await field.getByRole('button',{name:'Export ZIP'}).click();
      assert.ok(await p.locator('#hs-export[open]').isVisible());
      assert.equal(new URL(p.url()).hash,'#/pocket/explore');
      await ready(()=>!document.querySelector('#hs-export-form [name=scope]').disabled);
      assert.equal(await history.inputValue(),'all');
      assert.equal(await modes.inputValue(),'complete');
      await history.selectOption('home');
      assert.ok(await form.locator('[type=submit]').isEnabled());
      assert.ok(!await form.locator('[name=originals]').isChecked());
      await p.locator('#hs-export-close').click();
      assert.ok(await field.isVisible());
      // A receiver no longer in the export index must never fall back to Home.
      await p.evaluate(()=>{
        const store=document.getElementById('ph-store');
        document.getElementById('ph-stations').hidden=false;
        store.add(new Option('Unavailable','unavailable',false,true));
      });
      await field.getByRole('button',{name:'Export ZIP'}).click();
      await ready(()=>document.getElementById('hs-export-status').textContent.includes('unavailable'));
      assert.equal(await form.locator('[name=scope]').inputValue(),'');
      assert.ok(await form.locator('[type=submit]').isDisabled());
      await p.locator('#hs-export-close').click();
    }
    if(local && device==='desktop'){
      // A bookmarked Plan can open before the first station state arrives.
      const cold=await context.newPage();
      let release;
      const gate=new Promise(done=>{release=done;});
      await cold.route('**/api/state?*',async r=>{await gate;await r.continue();});
      await cold.goto(new URL('/#/planning',origin).href,{waitUntil:'domcontentloaded'});
      await cold.locator('#bridge-wait').waitFor({state:'visible'});
      release();
      await cold.locator('#bridge-precise').waitFor({state:'visible'});
      assert.ok(await cold.locator('#bridge-origin option').count()>0);
      await cold.close();
      // Isolated failure and recovery using the same panel renderer and a clean browser cache.
      const c=await browser.newContext({serviceWorkers:'block'}),q=await c.newPage();
      await q.route('**/api/sites',route=>route.fulfill({status:503,contentType:'application/json',body:'{"detail":"Synthetic station unavailable"}'}));
      await q.goto(new URL('/#/planning/sites',origin).href,{waitUntil:'domcontentloaded'});
      await q.locator('#planning-sites-content button',{hasText:'Retry'}).waitFor();
      await q.unroute('**/api/sites');
      await q.getByRole('button',{name:'Retry'}).first().click();
      await q.waitForFunction(()=>document.querySelector('#planning-sites-content').dataset.reportState==='ready');await c.close();
    }
    totals[device]={primaryViews:8,networkTabs:4,planningTabs:4,testTabs:2,observedLinks:Number(counts[0]),frontier:Number(counts[1]),confirmedSurveyGaps:Number(counts[2]),terrainVerdicts:resultClasses};
    console.log(device,JSON.stringify(totals[device]));
  }finally{await context.close();}
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_BIN||undefined,headless:true,args:['--disable-dev-shm-usage']});
  try {
    if(screenshots)fs.mkdirSync(screenshots,{recursive:true,mode:0o700});
    const sizes={desktop:[1440,950],phone:[390,844],tablet:[834,1112]};
    for (const name of (process.env.BROWSER_SIZES||'desktop,phone,tablet').split(',')) await inspect(browser,name,...sizes[name]);
    assert.deepEqual([...new Set(browserErrors)],[],'browser errors');
  }finally{await browser.close();}
})().catch(e=>{console.error(e.message);process.exitCode=1;});
