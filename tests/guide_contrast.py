"""Guide contrast and keyboard regression: python3 tests/guide_contrast.py."""
import re
from playwright.sync_api import sync_playwright
import spotlight_browser as guide

# Composite transparent buttons against their actual parent backgrounds.
MEASURE = """el => {
  const ctx = document.createElement('canvas').getContext('2d');
  function rgb(color) {
    ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = color; ctx.fillRect(0, 0, 1, 1);
    return [...ctx.getImageData(0, 0, 1, 1).data].map((v,i) => i === 3 ? v/255 : v);
  }
  const over = (a,b) => a.slice(0,3).map((v,i) => v*a[3]+b[i]*(1-a[3])).concat(1);
  function background(node) {
    if (!node) return [255,255,255,1];
    return over(rgb(getComputedStyle(node).backgroundColor), background(node.parentElement));
  }
  function luminance(c) {
    return c.slice(0,3).map(v => v/255).map(v => v <= .04045 ? v/12.92 : ((v+.055)/1.055)**2.4)
      .reduce((s,v,i) => s+v*[.2126,.7152,.0722][i],0);
  }
  function ratio(a,b) {
    const x=luminance(a), y=luminance(b); return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);
  }
  const s=getComputedStyle(el), bg=background(el);
  return {text:ratio(over(rgb(s.color),bg),bg),
    focus:ratio(rgb(s.outlineColor),background(el.parentElement)),
    outline:s.outlineStyle, width:parseFloat(s.outlineWidth), visible:el.matches(':focus-visible')};
}"""


def run():
    css = (guide.ROOT / guide.CSS).read_text()
    if guide.PREFIX == 'pg':
        css = '\n'.join(re.findall(r'<style[^>]*>(.*?)</style>',
                                  (guide.ROOT / 'assets/webapp/index.html').read_text(), re.S)) + css
    source = (guide.ROOT / guide.JS).read_text()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for theme in ('light', 'dark'):
            for telegram in (False, True):
                page = browser.new_page(viewport={'width':390, 'height':844}, color_scheme=theme,
                                        reduced_motion='reduce')
                page.route('**/*', lambda route: route.fulfill(body=guide.HTML, content_type='text/html'))
                page.goto('http://guide.test/?guide=1')
                page.add_style_tag(content=css)
                if telegram:
                    page.evaluate("""dark => {
                      const r=document.documentElement; r.classList.add('in-tg');
                      r.dataset.theme=dark?'dark':'light'; r.dataset.labTheme=r.dataset.theme;
                      for (const [key,value] of Object.entries({
                        '--tg-theme-section-bg-color':dark?'#232e3c':'#fff8ed',
                        '--tg-theme-text-color':dark?'#f5f5f5':'#202020',
                        '--surface':dark?'#232e3c':'#fff8ed', '--ink':dark?'#f5f5f5':'#202020',
                        '--accent':'#f0ad4e', '--on-accent':'#ffffff'})) r.style.setProperty(key,value);
                    }""", theme == 'dark')
                page.add_script_tag(content=guide.PRE+'\n'+source[source.index(guide.MARKER):]+'\n'+guide.POST)
                card = page.locator('.'+guide.PREFIX+'-guide-card')
                card.wait_for(state='visible')
                page.keyboard.press('ArrowRight')
                page.wait_for_timeout(150)
                values=[]
                for el in card.locator('button:visible, [class$="guide-tag"]').all():
                    if el.evaluate("el => el.tagName === 'BUTTON'"):
                        page.keyboard.press('Tab')
                        el.focus()
                    result = el.evaluate(MEASURE)
                    assert result['text'] >= 4.5, (theme, telegram, el.get_attribute('class'), result)
                    if el.evaluate("el => el.tagName === 'BUTTON'"):
                        assert result['visible'] and result['outline']=='solid' and result['width']>=2, result
                        assert result['focus'] >= 3, result
                    values.append(round(result['text'],2))
                box=card.bounding_box()
                assert 0 <= box['x'] and box['x']+box['width'] <= 390.1, box
                assert 0 <= box['y'] and box['y']+box['height'] <= 844.1, box
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                print(f'PASS {guide.PREFIX} {theme} telegram={telegram} text contrasts={values}')
                page.close()
        browser.close()


if __name__ == '__main__':
    run()
