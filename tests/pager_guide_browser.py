"""Real Pager DOM on synthetic loopback API: python3 tests/pager_guide_browser.py."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from playwright.sync_api import sync_playwright
from guide_contrast import MEASURE

ROOT = Path(__file__).resolve().parents[1]


def run():
    with tempfile.TemporaryDirectory(prefix='pager-guide-') as tmp:
        out = Path(os.environ.get('PAGER_GUIDE_OUTPUT', tmp))
        out.mkdir(parents=True, exist_ok=True)
        fixture = Path(tmp) / 'synthetic.json'
        original = json.loads((ROOT / 'tests/stand/demo2.json').read_text())
        sid = original['sessions']['sessions'][0]['id']
        permission = {'kind': 'sdk', 'title': 'Bash', 'summary': 'Check repository status',
                      'body': 'git -C /tmp/synthetic-project status --short -- ' + 'long-path-' * 24, 'path': '/tmp/synthetic-project',
                      'internal': 'PRIVATE-METADATA-NOT-IN-UI',
                      'options': [{'n': 1, 'label': 'Allow once'}, {'n': 2, 'label': 'Deny'}]}
        original['sessions']['voice'] = True
        original['sessions']['sessions'] = [dict(original['sessions']['sessions'][0],
                                                perm=True, perm_title='Bash', perm_body=permission['body'])]
        original['session'][sid].update(perm=permission, question=None)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        url = f'http://127.0.0.1:{port}'
        fixture.write_text(json.dumps(original))
        server = subprocess.Popen([sys.executable, str(ROOT / 'tests/webapp/stand_server.py')],
                                  env=dict(os.environ, PORT=str(port), DATA_FILE=str(fixture), STAND_LANG='ru'),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(50):
                try:
                    urllib.request.urlopen(url + '/api/sessions', timeout=.3).close()
                    break
                except OSError:
                    time.sleep(.1)
            with sync_playwright() as pw:
                for engine in ('chromium', 'webkit'):
                    browser = getattr(pw, engine).launch()
                    for width, height, theme in [(w, h, t) for w, h in ((390, 844), (1440, 900)) for t in ('light', 'dark')]:
                        # Use server fixtures so a poll cannot undo a temporary path while it is being read.
                        permission['path'] = '/tmp/synthetic-project' if theme == 'light' else '/tmp/other-scope'
                        fixture.write_text(json.dumps(original))
                        ctx = browser.new_context(viewport={'width': width, 'height': height},
                                                  device_scale_factor=2, reduced_motion='reduce', color_scheme=theme)
                        posts, errors = [], []
                        def route(r):
                            if not r.request.url.startswith(url + '/'):
                                r.fulfill(body='')  # Telegram SDK is never requested externally.
                            elif r.request.method == 'POST':
                                posts.append(r.request.url)
                                r.fulfill(json={'ok': True})
                            else:
                                r.continue_()
                        ctx.route('**/*', route)
                        ctx.add_init_script("""localStorage.setItem('cc-lang','ru'); window.micCalls=0; window.micAllowed=true;
                          window.MediaRecorder ||= class {};
                          Object.defineProperty(navigator,'mediaDevices',{value:{getUserMedia:async()=>{
                            micCalls++; if (micAllowed) return new MediaStream();
                            throw new DOMException('Synthetic denial','NotAllowedError')}}});""")
                        page = ctx.new_page()
                        page.on('pageerror', lambda e: errors.append(str(e)))
                        page.goto(url + '/app/?noguide=1#s=' + sid)
                        assert page.evaluate("navigator.mediaDevices.getUserMedia.toString().includes('Synthetic denial')"), 'microphone must stay mocked'
                        page.locator('.lab-ask-root[data-state="open"]').wait_for()
                        page.keyboard.press('Escape')
                        page.locator('.lab-ask-root[data-state="pill"]').wait_for()
                        page.locator('#s-text').focus()
                        assert page.locator('.pg-guide-btn, [data-pager-guide-btn]').count() == 0
                        page.locator('#s-more').click()
                        assert page.locator('#session-menu').get_attribute('aria-label') == 'Настройки'
                        if engine == 'chromium' and width == 390 and theme == 'light':
                            page.locator('#session-menu').evaluate('el => Promise.all(el.getAnimations({subtree:true}).map(a => a.finished.catch(() => {})))')
                            page.screenshot(path=str(out / 'settings-session.png'))
                        page.locator('.mn-row[data-k=guide]').click()
                        page.locator('.pg-guide-layer').wait_for(state='visible')
                        page.wait_for_function("document.querySelector('.pg-guide-tag').textContent.includes('1 / 4')")
                        page.keyboard.press('ArrowRight')
                        page.wait_for_function("document.querySelector('.pg-guide-p').textContent.includes('git -C')")
                        assert 'PRIVATE-METADATA' not in page.locator('.pg-guide-p').inner_text()
                        expected = [permission['body']]
                        if permission['path'] not in permission['body']:
                            expected.append(permission['path'])
                        assert page.locator('.pg-guide-p code').all_text_contents() == expected
                        assert page.locator('.pg-guide-p').inner_text().count(permission['path']) == 1
                        assert original['session'][sid]['name'] in page.locator('.pg-guide-p').inner_text()
                        assert page.locator('.pg-guide-tag').evaluate('el => getComputedStyle(el).backgroundColor') == 'rgba(0, 0, 0, 0)'
                        assert page.locator('.pg-guide-h').evaluate('el => getComputedStyle(el).fontSize') == '21px'
                        assert page.locator('.pg-guide-p').evaluate('el => getComputedStyle(el).fontSize') == '15px'
                        assert page.locator('.pg-guide-next').evaluate('el => getComputedStyle(el).backgroundColor') != 'rgba(0, 0, 0, 0)'
                        for text in page.locator('.pg-guide-tag, .pg-guide-h, .pg-guide-p code, .pg-guide-context').all():
                            assert text.evaluate(MEASURE)['text'] >= 4.5
                        for button in page.locator('.pg-guide-card button:visible').all():
                            box = button.bounding_box()
                            assert box and box['height'] >= 44
                            assert button.evaluate('el => getComputedStyle(el).borderRadius') == '10px'
                            assert button.evaluate(MEASURE)['text'] >= 4.5
                        page.keyboard.press('Shift+Tab')
                        focus = page.locator('.pg-guide-card button:focus')
                        assert focus.evaluate(MEASURE)['focus'] >= 3
                        assert focus.evaluate('el => getComputedStyle(el).outlineWidth') == '3px'
                        page.screenshot(path=str(out / f'permission-{engine}-{width}-{theme}.png'))
                        # A stale card from a different session must not describe this permission pill.
                        page.locator('#list .card.cur').evaluate("el => {el.dataset.original=el.dataset.id;el.dataset.id='other-session'}")
                        page.wait_for_function("!document.querySelector('.pg-guide-p').textContent.includes('git -C')")
                        page.locator('#list .card.cur').evaluate('el => el.dataset.id=el.dataset.original')
                        page.wait_for_function("document.querySelector('.pg-guide-p').textContent.includes('git -C')")
                        if width == 390:
                            page.set_viewport_size({'width': 390, 'height': 360})
                            page.wait_for_timeout(200)
                            box = page.locator('.pg-guide-card').bounding_box()
                            assert box and 0 <= box['y'] and box['y'] + box['height'] <= 360
                            assert page.locator('.pg-guide-card').evaluate('el => el.scrollWidth <= el.clientWidth')
                            assert page.evaluate('''() => {
                              const r=document.activeElement.getBoundingClientRect(), c=document.querySelector('.pg-guide-card').getBoundingClientRect();
                              return r.top >= c.top && r.bottom <= c.bottom;
                            }'''), 'compact guide must keep keyboard focus visible'
                            page.screenshot(path=str(out / f'permission-compact-{engine}-{theme}.png'))
                        page.keyboard.press('ArrowRight')
                        if width == 390:
                            page.set_viewport_size({'width': 390, 'height': 360})
                        page.wait_for_timeout(200)
                        card = page.locator('.pg-guide-card').bounding_box()
                        spot = page.locator('.pg-guide-spot').bounding_box()
                        vh = 360 if width == 390 else height
                        assert card and spot and 0 <= card['y'] and card['y'] + card['height'] <= vh
                        assert card['y'] >= spot['y'] + spot['height'] or card['y'] + card['height'] <= spot['y']
                        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                        assert page.locator('.pg-guide-card').evaluate('el => el.scrollWidth <= el.clientWidth')
                        page.screenshot(path=str(out / f'compact-{engine}-{width}-{theme}.png'))
                        mic = page.locator('#s-mic')
                        mic.click()
                        mic.focus()
                        page.keyboard.press('Enter')
                        page.keyboard.press('Space')
                        assert page.evaluate('micCalls') == 0, 'guide must never start recording'
                        page.keyboard.press('Escape')
                        assert page.locator('#s-more').evaluate('el => el === document.activeElement')
                        page.evaluate('micAllowed = false')
                        mic.click()
                        page.wait_for_function('micCalls === 1')
                        page.wait_for_function("document.querySelector('#toast').textContent.includes('Нет доступа')")
                        page.set_viewport_size({'width': width, 'height': height})
                        draft = 'Не отправлять во время гайда'
                        page.locator('#s-text').fill(draft)
                        assert page.locator('.pg-guide-btn, [data-pager-guide-btn]').count() == 0
                        page.locator('#s-more').click()
                        assert page.locator('#session-menu').get_attribute('aria-label') == 'Настройки'
                        page.locator('.mn-row[data-k=guide]').click()
                        page.locator('.pg-guide-layer').wait_for(state='visible')
                        page.wait_for_function("document.querySelector('.pg-guide-tag').textContent.includes('1 / 4')")
                        page.keyboard.press('ArrowRight')
                        page.wait_for_function("document.querySelector('.pg-guide-p').textContent.includes('git -C')")
                        for shortcut in ('Control+Enter', 'Meta+Enter'):
                            page.keyboard.press(shortcut)
                            assert page.locator('#s-text').input_value() == draft
                            assert page.locator('.pg-guide-layer').is_visible()
                            assert not posts, posts
                        # Polling delivers expiry after a connection has been restored.
                        ctx.set_offline(True)
                        expired = json.loads(json.dumps(original))
                        expired['sessions']['sessions'][0]['perm'] = None
                        expired['session'][sid]['perm'] = None
                        fixture.write_text(json.dumps(expired))
                        page.wait_for_timeout(2200)
                        ctx.set_offline(False)
                        page.wait_for_function("document.querySelector('.pg-guide-h').textContent === 'Нет запроса на разрешение'", timeout=15000)
                        page.screenshot(path=str(out / f'expired-{engine}-{width}-{theme}.png'))
                        page.keyboard.press('Escape')
                        assert page.locator('#s-text').input_value() == draft
                        if width == 390:
                            page.goto(url + '/app/?noguide=1')
                            page.locator('#list-more').click()
                            page.locator('.mn-row[data-k=guide]').click()
                            page.locator('.pg-guide-layer').wait_for(state='visible')
                            page.keyboard.press('Escape')
                            assert page.locator('#list-more').evaluate('el => el === document.activeElement')
                        expired['sessions']['sessions'] = []
                        fixture.write_text(json.dumps(expired))
                        page.goto(url + '/app/?noguide=1')
                        page.locator('#list .empty').wait_for()
                        assert page.locator('.pg-guide-btn, [data-pager-guide-btn]').count() == 0
                        page.locator('#list-more').click()
                        assert page.locator('#session-menu').get_attribute('aria-label') == 'Настройки'
                        page.locator('.mn-row[data-k=guide]').click()
                        page.locator('.pg-guide-layer').wait_for(state='visible')
                        page.keyboard.press('ArrowRight')
                        page.wait_for_function("document.querySelector('.pg-guide-p').textContent.includes('В текущем списке нет сессий')")
                        if width == 390:
                            page.set_viewport_size({'width': 844, 'height': 390})
                            page.wait_for_timeout(300)
                            card = page.locator('.pg-guide-card').bounding_box()
                            spot = page.locator('.pg-guide-spot').bounding_box()
                            assert 0 <= card['y'] and card['y'] + card['height'] <= 391
                            assert card['y'] >= spot['y'] + spot['height'] or card['y'] + card['height'] <= spot['y']
                            page.screenshot(path=str(out / f'empty-rotated-{engine}-{theme}.png'))
                        page.keyboard.press('Escape')
                        assert page.locator('#list-more').evaluate('el => el === document.activeElement')
                        page.locator('#lab-fcap .lf-item[data-f=arch]').click()
                        page.locator('#list-more').click()
                        if engine == 'chromium' and width == 390 and theme == 'light':
                            page.locator('#session-menu').evaluate('el => Promise.all(el.getAnimations({subtree:true}).map(a => a.finished.catch(() => {})))')
                            page.screenshot(path=str(out / 'settings-list.png'))
                        page.locator('.mn-row[data-k=guide]').focus()
                        page.keyboard.press('Enter')
                        page.locator('.pg-guide-layer').wait_for(state='visible')
                        page.keyboard.press('Escape')
                        assert page.locator('.chip[data-f=arch]').get_attribute('aria-pressed') == 'true', 'replay must preserve filtering'
                        assert page.locator('#lab-fcap .lf-item[data-f=arch]').get_attribute('aria-pressed') == 'true'
                        assert page.locator('#list-more').evaluate('el => el === document.activeElement')
                        # Menu names follow the product locale when reopened.
                        page.evaluate("document.documentElement.lang='en'")
                        page.locator('#list-more').click()
                        assert page.locator('#session-menu').get_attribute('aria-label') == 'Settings'
                        assert page.locator('.mn-row[data-k=guide]').inner_text() == 'Guide'
                        page.keyboard.press('Escape')
                        assert page.locator('.pg-guide-btn, [data-pager-guide-btn]').count() == 0
                        assert not posts, posts
                        assert not errors, errors
                        print(f'PASS {engine} {width} {theme}: permission details, session ownership, compact layout, focus, microphone guard/denial, expiry/reconnect, Ctrl+Enter and Meta+Enter draft preserved; POST=0')
                        ctx.close()
                    browser.close()
        finally:
            server.terminate()
            server.wait()


if __name__ == '__main__':
    run()
