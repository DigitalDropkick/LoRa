'use strict';
// Exercise the real UI with the authenticated private origin or a loopback synthetic fixture.
const assert = require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const origin=process.env.MESHDECK_URL || 'http://127.0.0.1:18876';
const fixture=process.env.HOME_SIGNALS_FIXTURE === '1';
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true});
  try{
    for(const [mode,width,height] of [['desktop',1200,850],['phone',393,851]]){
      const page=await browser.newPage({viewport:{width,height},isMobile:mode==='phone',hasTouch:mode==='phone',serviceWorkers:'block'});
      page.setDefaultTimeout(30000);
      const errors=[];page.on('pageerror',e=>errors.push(e.message));
      await page.goto(origin,{waitUntil:'domcontentloaded'});
      if(mode==='phone')await page.locator('#more-nav-btn').click();
      await page.locator('[data-nav="home-signals"]:visible').first().click();
      await page.locator('#hs-main:visible').waitFor();
      if(fixture){
        await page.locator('#hs-end').fill('2026-12-10');
        await page.locator('#hs-end').dispatchEvent('change');
      }
      await page.locator('.hs-day[data-protocol="ble"] svg rect').first().waitFor({state:'attached'});
      const marks=page.locator('.hs-day[data-protocol="wifi"]');
      const day=await marks.evaluateAll(bs=>bs.filter(b=>b.querySelector('rect')).at(-1)?.dataset.day);
      assert.ok(day);
      await marks.and(page.locator('[data-day="'+day+'"]')).click();
      await page.waitForFunction(()=>document.querySelector('#hs-protocol').value==='wifi'&&document.querySelector('#hs-list summary small')?.textContent.includes('Wi-Fi'));
      const count=Number((await page.locator('#hs-counts strong').first().textContent()).replaceAll(',',''));
      assert.ok(count>0);
      await page.locator('#hs-roster>summary').click();
      await page.locator('#hs-roster-body details summary').first().waitFor();
      const rosterFilter=page.getByLabel('Equipment filter');
      await rosterFilter.selectOption('missing');
      if(fixture){
        await page.getByText('No equipment matches this filter.').waitFor();
        await rosterFilter.selectOption('quiet');
        await page.getByText('Quiet asset',{exact:true}).waitFor();
      }
      await rosterFilter.selectOption('all');
      await page.locator('#hs-roster>summary').click();
      if(fixture){
        await page.locator('.hs-day[data-day="2026-12-09"][data-protocol="ble"]').click();
        await page.locator('#hs-group').selectOption('mine');
        const asset=page.locator('#hs-list details').filter({hasText:'Bench sensor'}).first();
        await asset.locator('summary').click();await asset.getByRole('button',{name:'Compare three stops'}).click();
        const select=asset.getByRole('combobox',{name:'Recording and receiver'});
        await select.waitFor();
        const value=await select.locator('option').evaluateAll(opts=>opts.find(o=>o.text.includes('controlled')||o.text.includes('ntrolled'))?.value);
        assert.ok(value);await select.selectOption(value);
        await page.waitForFunction(()=>document.querySelectorAll('.hs-trace circle').length===20);
        await asset.getByRole('button',{name:'Compare across this collection cycle'}).click();
        await asset.getByText('Collection cycle · 2 contributing recording segments').waitFor();
        await page.waitForFunction(()=>document.querySelectorAll('.hs-trace circle').length===30);
        const inputs=asset.locator('.hs-walk-inputs select');
        for(const [i,n] of [1,11,21].entries())await inputs.nth(i).selectOption({index:n});
        await page.getByText('Consistent with your near–away–return test',{exact:true}).waitFor();
        await page.getByRole('link',{name:'Bookmark this comparison'}).click();
        await page.reload({waitUntil:'domcontentloaded'});
        await page.locator('#hs-saved-walk').getByText('Consistent with your near–away–return test',{exact:true}).waitFor();
        await page.locator('#hs-saved-walk').getByText('Collection cycle · 2 contributing recording segments').waitFor();
      }else{
        await page.locator('#hs-list details summary').first().click();
        await page.getByRole('button',{name:'Compare three stops'}).first().click();
        await page.locator('#hs-list select[aria-label="Recording and receiver"]').waitFor();
        await page.locator('#hs-list .hs-trace circle').first().waitFor({state:'attached'});
        assert.ok(await page.locator('#hs-list .hs-walk-inputs select').count()===3);
      }
      const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1);
      assert.equal(overflow,false,'viewport overflow'); assert.deepEqual(errors,[]);
      console.log(mode+' passed, '+count+' Wi-Fi identities on evidence day; '+(fixture?'three-stop comparison and cold bookmark readback':'live source trace and roster'));
      if(process.env.CAPTURE_DIR)await page.screenshot({path:process.env.CAPTURE_DIR+'/'+mode+'-home-signals.png'});
      await page.close();
    }
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
