from playwright.async_api import async_playwright
import sys,asyncio,shutil
from urllib.parse import urlsplit
from pathlib import Path
sys.path.insert(0,str(Path("tests").resolve()))
import test_generation_relay as test
async def main():
 fixture=test.GenerationRelay()
 await fixture.asyncSetUp()
 try:
  async with async_playwright() as pw:
   browser=await pw.chromium.launch(executable_path=shutil.which('google-chrome') or shutil.which('chromium'))
   for width,app in [(393, True),(350,False),(1280,False)]:
    async def handle(r):
     u=urlsplit(r.request.url)
     if u.path.startswith('/nebula/'):
      f=Path('site/web')/(u.path.split('/')[-1] or 'index.html')
      if f.parent==Path('site/web') and f.is_file():return await r.fulfill(path=str(f),content_type=__import__('mimetypes').guess_type(str(f))[0] or 'application/octet-stream')
     if u.path.startswith('/api/nebula/summary'):return await r.fulfill(json=await fixture.summary())
     if u.path.startswith('/api/nebula/ops/'):
      resp=await fixture.op(u.path.split('/')[-1],**r.request.post_data_json)
      return await r.fulfill(json=resp)
     await r.fulfill(status=404,body='')
    page=await browser.new_page(viewport={'width':width,'height':816},reduced_motion='reduce')
    page.set_default_timeout(12000)
    errors=[]
    page.on("pageerror",lambda ex: (errors.append(str(ex)),print("web err",ex)))
    await page.route('**/*',handle)
    await page.goto('https://demo.invalid/nebula/')
    if app:await page.evaluate("document.documentElement.dataset.yunduApp='1'")
    await page.wait_for_function("document.body.dataset.page==='0'")
    await page.click('nav [data-do=tab8]')
    await page.wait_for_selector('[data-do=conversationSettings]')
    await page.screenshot(path=f'web{width}.png')
    await page.click('[data-do=conversationSettings]')
    await page.click('[data-do=genMax]')
    await page.locator('[data-single]').first.check()
    await page.screenshot(path=f'modal{width}.png')
    assert await page.evaluate("document.querySelector('#pop').scrollWidth<=document.querySelector('#pop').clientWidth+2")
    await page.click('[data-do=genSave]')
    await page.wait_for_selector('dialog[open]',state='hidden')
    await page.wait_for_function("data.generation.default==='max' && data.generation.single.length===1")
    await page.click('[data-do=conversationSettings]')
    await page.locator('.ydGenModels summary').first.click()
    await page.locator('[data-model-id]').first.select_option('medium')
    await page.click('[data-do^=genClear]')
    await page.click('[data-do^=genClear]')
    await page.click('[data-do=genSave]')
    await page.wait_for_function("Object.values(data.generation.models).includes('medium')")
    print("Passed",width,"mode",app)
    assert not errors
    await page.close()
   await browser.close()
 finally:
  await fixture.client.aclose()
asyncio.run(main())
