"""Headless guide regression: python3 tests/spotlight_browser.py (Playwright required)."""
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
JS = 'assets/webapp/menu.js'
CSS = 'assets/webapp/layers.css'
PREFIX = 'pg'
TRIGGER = '#list-more'
HTML = '<html lang="ru" data-voice="1"><head></head><body><div class="theme-slot"></div><button class="acct" style="position:absolute;top:20px;right:20px">Account</button><nav id="nav" style="position:absolute;top:70px"><a href="rules.html">Rules</a><a href="inbox.html">Inbox</a><a href="analytics.html">Analytics</a></nav><nav class="tabs"><a data-tab="make">Make</a><a data-tab="works">Works</a><a data-tab="balance">Balance</a><a data-tab="api">API</a><a data-tab="plan">Plan</a></nav><div id="app"><div class="screen" style="padding-top:120px"><section class="hero">Saved: 12</section><section class="block">Privacy</section><button class="row">Module</button><h3 class="cat">Commands</h3><textarea>Reply</textarea></div></div><div class="ux-inline-url">Base URL</div><div id="list"><button class="card perm">Real session</button></div><div id="session-screen" hidden></div><button id="list-more">More</button><button id="s-mic">Voice</button></body></html>'
# Unit fixture adapts the native settings action; pager_guide_browser uses the real menus.
PRE = "document.querySelector('#list-more').addEventListener('click', () => document.dispatchEvent(new Event('pager:guide')));"
POST = ''
MARKER = '(function initPagerSpotlightGuide'


def run():
    source = (ROOT / JS).read_text()
    guide = source[source.index(MARKER):]
    checks = 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
        page.route("**/*", lambda route: route.fulfill(body=HTML, content_type="text/html"))
        def load(query='', prompt=False, list_html=None, lang='ru'):
            page.goto('http://guide.test/' + query)
            page.add_style_tag(content=(ROOT / CSS).read_text() + '\nbody {margin:0} .hero,.block,.row,.cat,textarea,.card {max-width:330px}')
            page.evaluate("""([html, lang]) => {
                document.documentElement.lang = lang;
                if (html !== null) document.querySelector('#list').innerHTML = html;
                window.nativeClicks = 0;
                document.querySelector('#list').addEventListener('click', () => nativeClicks++);
            }""", [list_html, lang])
            if prompt:
                page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div role=dialog id=pending><button id=decision>Pending decision</button></div>')")
            page.add_script_tag(content=PRE + '\n' + guide + '\n' + POST)
        load()
        assert page.locator('.pg-guide-btn, [data-pager-guide-btn]').count() == 0
        layer = page.locator('.' + PREFIX + '-guide-layer')
        layer.wait_for(state='visible')
        for branch in ([None] if PREFIX in ('zd', 'pg') else ['user', 'dev'] if PREFIX == 'ma' else ['studio', 'dev']):
            if branch:
                page.locator('[data-' + ('ma-br' if PREFIX == 'ma' else 'zc-branch') + '="' + branch + '"]').click()
            count = 4 if PREFIX in ('zd','pg') else 3
            previous_copy = None
            for step in range(count):
                page.wait_for_timeout(120)
                card = page.locator('.' + PREFIX + '-guide-card').bounding_box()
                spot = page.locator('.' + PREFIX + '-guide-spot').bounding_box()
                assert card and spot
                # Announce the whole instruction when focus stays on Next.
                live = page.locator('[aria-live="polite"][aria-atomic="true"]')
                assert live.locator('.' + PREFIX + '-guide-tag').count() == 1
                assert live.locator('.' + PREFIX + '-guide-h').inner_text()
                assert live.locator('.' + PREFIX + '-guide-p').inner_text()
                assert live.inner_text() != previous_copy, 'Next must announce a new instruction'
                previous_copy = live.inner_text()
                page.evaluate("""() => {
                    window.copyChanges = 0;
                    window.copyObserver?.disconnect();
                    window.copyObserver = new MutationObserver(records => copyChanges += records.length);
                    copyObserver.observe(document.querySelector('[aria-live="polite"]'), {childList:true, subtree:true});
                    dispatchEvent(new Event('resize'));
                }""")
                page.wait_for_timeout(40)
                assert page.evaluate('copyChanges') == 0, 'layout changes must not repeat announcements'
                assert card['x'] >= 0 and card['x'] + card['width'] <= 390.1, card
                assert card['y'] >= 0 and card['y'] + card['height'] <= 844.1, card
                assert card['y'] >= spot['y'] + spot['height'] or card['y'] + card['height'] <= spot['y'], (card, spot)
                assert page.evaluate("""([x,y]) => !document.elementFromPoint(x,y).closest('[class$="guide-layer"]')""", [spot['x'] + spot['width']/2, spot['y'] + spot['height']/2]), 'cutout must expose the native target'
                assert page.locator(['#list .card', '#list .card.perm', '#s-mic', '#list-more'][step]).evaluate("""el => {const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));}"""), 'native target must receive the hit'
                checks += 1
                if step < count - 1: page.keyboard.press('ArrowRight')
        page.keyboard.press('Tab')
        assert page.evaluate("document.activeElement.matches('a,button,input,textarea,select')"), 'keyboard focus must remain actionable'
        page.keyboard.press('Escape')
        assert layer.is_hidden()
        assert page.locator(TRIGGER).evaluate('(el) => el === document.activeElement')
        page.locator(TRIGGER).click()
        assert layer.is_visible()
        page.keyboard.press('Escape')
        load()
        page.wait_for_timeout(300)
        assert page.locator('.' + PREFIX + '-guide-layer').is_hidden(), 'must only offer once'
        checks += 4
        load('?guide=1')
        page.locator('.' + PREFIX + '-guide-layer').wait_for(state='visible')
        page.keyboard.press('Escape')
        page.evaluate("localStorage.clear()")
        load()
        page.locator('.' + PREFIX + '-guide-layer').wait_for(state='visible')
        page.keyboard.press('Escape')
        checks += 2
        load('?guide=1', prompt=True)
        page.wait_for_timeout(150)
        assert layer.is_hidden(), 'automatic guide must defer to a pending dialog'
        page.locator(TRIGGER).click()
        assert layer.is_hidden(), 'manual replay must also defer'
        assert page.locator('#decision').inner_text() == 'Pending decision'
        page.locator('#pending').evaluate('(el) => el.remove()')
        layer.wait_for(state='visible')
        page.wait_for_function("document.querySelector('.pg-guide-tag').textContent.includes('1 / 4')")
        page.keyboard.press('ArrowRight')
        page.wait_for_function("document.querySelector('.pg-guide-tag').textContent.includes('2 / 4')")
        page.evaluate("document.body.insertAdjacentHTML('beforeend', '<div role=dialog id=pending><button id=decision>Pending decision</button></div>'); document.querySelector('#decision').focus()")
        layer.wait_for(state='hidden')
        assert page.locator('#decision').evaluate('(el) => el === document.activeElement'), 'guide must leave prompt focus intact'
        assert page.locator('#pending').is_visible(), 'guide must preserve the pending question'
        page.locator('#pending').evaluate("el => {el.className='lab-ask-root'; el.dataset.state='pill'; el.style.pointerEvents='none'; el.style.opacity='0'}")
        layer.wait_for(state='visible')
        page.wait_for_function("document.querySelector('.pg-guide-tag').textContent.includes('2 / 4')")
        assert '2 / 4' in page.locator('.pg-guide-tag').inner_text(), 'resume the interrupted step'
        assert page.locator('#decision').count() == 1, 'minimizing the question must preserve its decision'
        checks += 6
        # A phone session is a fixed layer over a list with non-zero layout boxes.
        page.keyboard.press('Escape')
        page.evaluate("""() => {
          const session = document.querySelector('#session-screen');
          session.hidden = false;
          session.style.cssText = 'position:fixed;inset:0;background:white';
          session.innerHTML = '<h2 id="s-name">Session</h2><p id="s-state">Idle</p><div class="perm-card"><p class="q">Read this file?</p></div><button id="s-more">More</button>';
          session.append(document.querySelector('#s-mic'));
          document.documentElement.classList.add('lo-on');
          document.getElementById('s-name').style.transform='translateY(300px)';
        }""")
        page.locator(TRIGGER).evaluate("el => el.click()")
        page.wait_for_timeout(120)
        assert layer.is_hidden(), 'do not measure a session title mid-transition'
        page.evaluate('''() => {
          document.getElementById('s-name').style.transform='';
          document.documentElement.classList.add('lo-rest');
        }''')
        layer.wait_for(state='visible')
        checks += 1
        for selector in ['#s-name', '.perm-card .q', '#s-mic', '#s-more']:
            page.wait_for_function("""selector => {
              const r = document.querySelector('.pg-guide-spot').getBoundingClientRect();
              return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.matches(selector);
            }""", arg=selector, timeout=2500)
            page.keyboard.press('ArrowRight')
            checks += 1
        page.locator('#session-screen .perm-card').evaluate('(el) => el.remove()')
        page.locator(TRIGGER).evaluate('(el) => el.click()')
        page.wait_for_function("document.querySelector('.pg-guide-tag').textContent.includes('1 / 4')")
        page.keyboard.press('ArrowRight')
        page.wait_for_function("""() => {
            const r = document.querySelector('.pg-guide-spot').getBoundingClientRect();
            return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.matches('#s-state');
        }""")
        assert page.locator('.pg-guide-h').inner_text() == 'Нет запроса на разрешение'
        assert page.locator('#s-state').inner_text() == 'Idle'
        page.keyboard.press('Escape')
        checks += 1
        # Match renderList's real card markup: waiting does not imply permission.
        waiting = '<div class="cw"><button class="card lines" data-id="waiting"><span class="sc sc-wait" aria-hidden="true"></span><span class="nm">Waiting session</span><span class="ds">Waiting for your answer</span></button></div>'
        working = '<div class="cw"><button class="card" data-id="working"><span class="sc sc-work" aria-hidden="true"></span><span class="nm">Working session</span></button></div>'
        permission = '<div class="cw"><button class="card perm lines" data-id="permission"><span class="sc sc-wait" aria-hidden="true"></span><span class="nm">Permission session</span></button></div>'
        hidden_permission = '<div hidden>' + permission + '<div class="perm-card"><p class="q">Hidden request</p></div></div>'
        for lang in ['ru', 'en']:
            for markup, target, requested in [
                (hidden_permission + working + waiting, '[data-id=waiting]', False),
                (working, '[data-id=working]', False),
                ('<div class="empty">No sessions</div>', '#list .empty', False),
                (working + waiting + permission, '[data-id=permission]', True),
            ]:
                load('?guide=1&step=1', list_html=markup, lang=lang)
                page.wait_for_function("document.querySelector('.pg-guide-tag').textContent.includes('2 / 4')")
                page.wait_for_function("""selector => {
                    const r = document.querySelector('.pg-guide-spot').getBoundingClientRect();
                    return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest(selector);
                }""", arg=target)
                card = page.locator('.pg-guide-card').bounding_box()
                spot = page.locator('.pg-guide-spot').bounding_box()
                assert card and spot
                assert 0 <= card['x'] and card['x'] + card['width'] <= 390.1
                assert 0 <= card['y'] and card['y'] + card['height'] <= 844.1
                assert card['y'] >= spot['y'] + spot['height'] or card['y'] + card['height'] <= spot['y']
                heading = page.locator('.pg-guide-h').inner_text()
                if requested:
                    assert heading == ('Проверяйте запрос перед подтверждением' if lang == 'ru' else 'Review before approving')
                else:
                    assert heading == ('Нет запроса на разрешение' if lang == 'ru' else 'No pending request here')
                    description = page.locator('.pg-guide-p').inner_text()
                    if target == '#list .empty':
                        assert ('В текущем списке нет сессий' if lang == 'ru' else 'There are no sessions in this list') in description
                    else:
                        assert ('Откройте сессию' if lang == 'ru' else 'Open the session') in description
                assert page.evaluate('nativeClicks') == 0, 'the guide must not open sessions or approve requests'
                page.keyboard.press('Escape')
                # Replay must still select the same real target and state-specific copy.
                page.locator(TRIGGER).click()
                page.wait_for_function("document.querySelector('.pg-guide-tag').textContent.includes('1 / 4')")
                page.keyboard.press('ArrowRight')
                page.wait_for_function("document.querySelector('.pg-guide-tag').textContent.includes('2 / 4')")
                assert page.locator('.pg-guide-h').inner_text() == heading
                assert page.evaluate('nativeClicks') == 0
                page.keyboard.press('Escape')
                checks += 2
        # A forced replay must still respect authentication readiness.
        if PREFIX != 'zd':
            page.goto('http://guide.test/?guide=1')
            page.add_style_tag(content=(ROOT / CSS).read_text())
            if PREFIX == 'pg':
                page.evaluate("document.documentElement.removeAttribute('data-voice')")
                anonymous = PRE
            else:
                anonymous = PRE.replace('let me = {}', 'let me = null')
            page.add_script_tag(content=anonymous + '\n' + guide + '\n' + POST)
            page.wait_for_timeout(300)
            assert page.locator('.' + PREFIX + '-guide-layer').is_hidden()
            page.locator(TRIGGER).click()
            assert page.locator('.pg-guide-layer').is_hidden(), 'settings replay must also respect authentication'
            assert page.locator('.pg-guide-btn, [data-pager-guide-btn]').count() == 0
            checks += 2
        browser.close()
    print(f'PASS {checks} guide checks')


if __name__ == '__main__':
    run()
