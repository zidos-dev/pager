"""UI icon regression: python3 tests/icon_browser.py (Playwright Chromium)."""
from pathlib import Path
import re
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / 'assets/webapp/layers.css').read_text()
source = (ROOT / 'assets/webapp/index.html').read_text()
sprite = re.search(r'<svg width="0".*?</svg>', source, re.S).group()
symbols = re.findall(r'<symbol id="([^"]+)"', sprite)
assert symbols
HTML = sprite + ''.join(f'<button class="{cls}"><svg><use href="#{symbol}"/></svg></button>'
                        for cls in ('iconbtn', 'cpy', 'slash', 'clip', 'send', 'back') for symbol in symbols)

with sync_playwright() as p:
    browser = p.chromium.launch()
    for width in (390, 1440):
        page = browser.new_page(viewport={"width": width, "height": 900})
        page.set_content(HTML)
        page.add_style_tag(content=CSS + '\nbutton {min-width:44px;min-height:44px}')
        icons = page.locator('button svg')
        assert icons.count() > 0
        for icon in icons.all():
            box = icon.bounding_box()
            assert box and 16 <= box['width'] <= 20 and 16 <= box['height'] <= 20, box
            target = icon.locator('..').bounding_box()
            assert target['width'] >= 44 and target['height'] >= 44, target
            assert icon.evaluate("e => {const r=e.getBoundingClientRect();return [...e.querySelectorAll('use,path,rect,circle,line,polyline,polygon,ellipse')].every(u=>{const b=u.getBoundingClientRect(),s=getComputedStyle(u),pad=s.stroke==='none'?0:0.875;return b.x-pad>=r.x && b.y-pad>=r.y && b.right+pad<=r.right && b.bottom+pad<=r.bottom})}"), 'glyph geometry and stroke must fit'
        # CDP pierces <use> shadow trees, so this checks rendered clones too.
        client = page.context.new_cdp_session(page)
        client.send('DOM.enable')
        client.send('CSS.enable')
        tree = client.send('DOM.getDocument', {'depth': -1, 'pierce': True})
        stroked = filled = 0
        def check(node):
            global stroked, filled
            if node.get('nodeName') in ('path', 'rect', 'circle', 'line', 'polyline', 'polygon', 'ellipse'):
                style = {v['name']: v['value'] for v in client.send('CSS.getComputedStyleForNode', {'nodeId': node['nodeId']})['computedStyle']}
                if style['stroke'] != 'none':
                    assert style['stroke-width'] == '1.75px', style
                    assert style['vector-effect'] == 'non-scaling-stroke', style
                    stroked += 1
                if style['fill'] != 'none':
                    assert style['stroke'] == 'none', 'filled glyphs must remain unoutlined'
                    filled += 1
            for key in ('children', 'shadowRoots'):
                for child in node.get(key, []):
                    check(child)
        check(tree['root'])
        assert stroked > 0
        assert filled > 0
        print(f'PASS {width}px: {icons.count()} icons, {stroked} stroked shapes, {filled} filled shapes')
        page.close()
    browser.close()
