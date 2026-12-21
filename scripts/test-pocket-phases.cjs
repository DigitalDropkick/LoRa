'use strict';
// Exercise the real Pocket view with only synthetic, local response bodies.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assets = path.join(__dirname, '..', 'src', 'meshdeck', 'web_assets');
const markup = fs.readFileSync(path.join(assets, 'index.html'), 'utf8')
  .match(/<section id="pocket-history"[\s\S]*?<\/section>/)[0];
const at = 1700000000000;
const fixed = '02:00:5E:00:53:02';
const target = {
  role:'target', label:'Test receiver', address:'02:00:5E:00:53:01',
  n:5, median:-70, min:-88, max:-50, delta:-12, bins:2, lag_ms:500,
  max_gap_ms:59000, supported:false, points:[[0,-61.25,4],[59,-88,1]],
};
const reference = {
  ...target, role:'reference', label:fixed, address:fixed, points:[],
  n:0, missing:true, median:null, delta:null, lag_ms:null, max_gap_ms:null,
};
const phase = {
  label:'Away', at, planned_at:at-1000, actual_at:at, cue_at:at+455,
  basis:'operator', end_ms:at+60000, samples:5, series:[target, reference],
  receiver_moved:true, references_incomplete:true,
};
const api = {
  equipment:{rows:[{title:'Reviewed <device>',lines:['Last confirmed on a private report']}]},
  record:{original:{},broadcast_fields:['ID 238 · 3 bytes · 0007ff','<field>','FF'.repeat(680)],signal_trend:{window:10,end:at,span:360000,total:{low:-90,high:-59},
    lines:['Range unavailable'],points:[[at-4000,-90,null,true],[at,-59,-63,true]],marks:[[at-2000,'gap',true]]}},
  options:{coverage:[], refresh:[], sites:{}, receivers:[], sync:{outcome:'test'}},
  explore:{total:0, usb_packets:0, counts:[], timeline:[], rows:[],
    isolation:[{timed:true, method:'Synthetic trial.', phases:[phase]}]},
};
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_BIN, headless:true});
  try {
    for (const width of [360,1080]) {
      const page=await browser.newPage({viewport:{width,height:820},serviceWorkers:'block'});
      const errors=[];
      page.on('pageerror',e=>errors.push(e.message));
      await page.route('**/*',r=>{
        const url=new URL(r.request().url());
        const item=url.pathname.split('/').pop();
        if(url.host==='station.invalid' && Object.hasOwn(api,item)){
          if(item==='equipment' && url.searchParams.get('view')==='claims')
            return r.fulfill({json:{incomplete:1,rows:[
              {title:'Self-report only',lines:['No ownership inferred.'],record:17}]}});
          if(item==='record' && url.searchParams.get('signal_window')==='60')
            return r.fulfill({json:{signal_trend:{...api.record.signal_trend,window:60,lines:['60 second window']}}});
          return r.fulfill({json:api[item]});
        }
        errors.push('unexpected request');
        return r.abort();
      });
      await page.setContent('<!doctype html><base href="https://station.invalid/"><main>'+markup+'</main>');
      for(const css of ['style','controls','station'])await page.addStyleTag({path:path.join(assets,css+'.css')});
      await page.addScriptTag({path:path.join(assets,'pocket-history.js')});
      await page.evaluate(async()=>{
        document.getElementById('pocket-history').classList.remove('hidden');
        await window.PocketHistoryView.open('explore');
      });
      const panel=page.locator('.ph-phase');
      await panel.locator('summary').click({timeout:3000});
      const text=await panel.textContent();
      for(const label of ['Scheduled','Actual','Cue','Receiver moved','Reference coverage incomplete',
        'limited support','raw median -70 dBm'])assert(text.includes(label),label);
      assert(!text.includes(fixed+' · '+fixed));
      const svg=panel.locator('svg');
      assert.equal(await svg.locator('g circle').count(),2);
      assert.equal(await svg.locator('g line').count(),0,'no link through a missing interval');
      assert(await svg.evaluate(s=>parseFloat(getComputedStyle(s).fontSize)*s.getScreenCTM().a>=12));
      const slider=panel.getByRole('slider');
      const output=panel.locator('output');
      assert((await output.textContent()).includes('-61.3 dBm · n=4'));
      await slider.press('ArrowRight');
      assert.equal((await output.textContent()).match(/no sample/g).length,2);
      await slider.press('End');
      assert((await output.textContent()).includes('-88.0 dBm · n=1'));
      const choose=panel.getByRole('checkbox').first();
      await choose.uncheck();
      assert(!(await output.textContent()).includes('Test receiver'));
      assert.equal(await svg.locator('g').first().getAttribute('visibility'),'hidden');
      await choose.check();
      await svg.click();
      assert(Number(await slider.inputValue())>0 && Number(await slider.inputValue())<59);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await page.locator('#ph-equipment').click({timeout:3000});
      const records=page.locator('#ph-records');
      await records.getByText('Reviewed <device>').waitFor({timeout:3000});
      assert.equal(await records.locator('device').count(),0);
      await records.locator('select').selectOption('claims');
      await records.getByText('Incomplete evidence withheld. Check sync coverage.').waitFor({timeout:3000});
      await records.locator('summary').click();
      await records.getByText('Original observation').click();
      const fields=records.getByText('Other broadcast fields',{exact:true});
      await fields.click({timeout:3000});
      assert.equal(await records.locator('field').count(),0);
      assert(await records.getByText(/ID 238 · 3 bytes · 0007ff/).isVisible());
      assert(await records.evaluate(root=>root.scrollWidth<=root.clientWidth+1));
      await fields.click();
      const trend=records.locator('.ph-trend');
      await trend.getByText('Range unavailable').waitFor({timeout:3000});
      assert(await trend.locator('canvas').isVisible());
      const point=trend.getByRole('slider');
      assert((await trend.locator('output').textContent()).includes('after gap'));
      await point.press('Home');
      assert((await trend.locator('output').textContent()).includes('-90 dBm · median pending'));
      await trend.locator('select').selectOption('60');
      await trend.getByText('60 second window').waitFor({timeout:3000});
      assert.equal(await trend.locator('select').inputValue(),'60');
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      assert.deepEqual(errors,[]);
      await page.close();
    }
    console.log('Pocket phases, equipment and signal history passed on phone and desktop layouts');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
