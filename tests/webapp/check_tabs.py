"""Вкладки-счётчики: нет «Активных», пустые вкладки сворачиваются и разворачиваются, подложка не выходит за капсулу.
PORT=19341 python3 check_tabs.py   (PW_BROWSER=webkit|chromium, SHOTS=dir — снимки)"""
import copy, json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parent
APP = Path(os.environ.get("APP_DIR", str(ROOT.parents[1] / "assets/webapp"))).resolve()
PORT = int(os.environ.get("PORT", "19341")); URL = f"http://127.0.0.1:{PORT}"
BASE = json.loads((ROOT.parent / "stand/demo2.json").read_text())
SHOTS = os.environ.get("SHOTS")
fails = []


def check(ok, msg):
    print(("PASS " if ok else "FAIL ") + msg)
    if not ok: fails.append(msg)


def dataset(wait, work, limit=0, perm=0):
    d = copy.deepcopy(BASE); src = d["sessions"]["sessions"]
    pick = lambda g, n: [dict(s, id=f"{g}{i}") for i, s in enumerate([x for x in src if x["group"] == g] * 4)][:n]
    done = [s for s in src if s["group"] == "done"]
    ss = pick("wait", wait) + pick("work", work) + done
    for i, s in enumerate(pick("work", limit)): ss.append(dict(s, id=f"lim{i}", group="wait", limited=True, name=f"Limited {i}"))
    d["sessions"]["sessions"] = ss
    return d


def visible(page):
    return page.evaluate("""()=>[...document.querySelectorAll('#lab-fcap .lf-item')].filter(i=>!i.classList.contains('lf-gone')).map(i=>i.dataset.f)""")


def inside(page, label):
    r = page.evaluate("""()=>{const c=document.getElementById('lab-fcap').getBoundingClientRect(),i=document.querySelector('#lab-fcap .lf-ind').getBoundingClientRect();return {c:[c.left,c.top,c.right,c.bottom],i:[i.left,i.top,i.right,i.bottom]}}""")
    c, i = r["c"], r["i"]
    check(i[0] >= c[0] - .5 and i[2] <= c[2] + .5 and i[1] >= c[1] - .5 and i[3] <= c[3] + .5, f"{label}: подложка внутри капсулы {i} в {c}")


def main():
    tmp = tempfile.mkdtemp(); data = Path(tmp) / "d.json"; data.write_text(json.dumps(dataset(2, 3)))
    env = dict(os.environ, APP_DIR=str(APP), DATA_FILE=str(data), PORT=str(PORT)); env.pop("FAIL_SESSIONS", None)
    srv = subprocess.Popen([sys.executable, str(ROOT / "stand_server.py")], env=env, stdout=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try: urllib.request.urlopen(URL + "/api/sessions", timeout=.3); break
            except OSError: time.sleep(.1)
        def put(d): data.write_text(json.dumps(d))
        def refresh(page):  # на ≥1000 открыта сессия (список не обновляется по visibilitychange) — перезагрузка
            if page.viewport_size["width"] >= 1000: page.reload(wait_until="load")
            else: page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            page.wait_for_timeout(1000)
        with sync_playwright() as p:
            for bn in os.environ.get("PW_BROWSER", "chromium,webkit").split(","):
                b = getattr(p, bn).launch()
                for w, h in ((390, 800), (1440, 900)):
                    for theme in ("light", "dark"):
                        tag = f"{bn} {w} {theme}"
                        put(dataset(2, 3))
                        ctx = b.new_context(viewport={"width": w, "height": h}, is_mobile=w < 768, has_touch=w < 768, color_scheme=theme, locale="ru-RU")
                        ctx.route("https://telegram.org/**", lambda r: r.fulfill(body=""))
                        page = ctx.new_page(); errs = []; page.on("pageerror", lambda e: errs.append(str(e)))
                        page.goto(URL + "/app/", wait_until="load"); page.wait_for_timeout(900)
                        shot = lambda n: SHOTS and page.screenshot(path=f"{SHOTS}/{bn}-{w}-{theme}-{n}.png")
                        # а: ждут>0 — нет «Активных», выбрана «Ждут»
                        check("act" not in visible(page) and visible(page) == ["wait", "work", "done", "arch"], f"{tag}: ждут>0 вкладки {visible(page)}")
                        check(page.locator('.lf-item[aria-pressed=true]').get_attribute("data-f") == "wait", f"{tag}: по умолчанию «Ждут»"); inside(page, tag + " а"); shot("wait")
                        # б: ждут 0 — «Ждут» сворачивается, выбор уходит на «В работе»
                        put(dataset(0, 3)); refresh(page); page.wait_for_timeout(700)
                        check(visible(page) == ["work", "done", "arch"], f"{tag}: ждут=0 вкладки {visible(page)}")
                        check(page.locator('.lf-item[aria-pressed=true]').get_attribute("data-f") == "work", f"{tag}: выбор ушёл на «В работе»"); inside(page, tag + " б"); shot("work")
                        # в: сессии на лимите — вкладка есть, сессии видны
                        put(dataset(0, 3, 2)); refresh(page); page.wait_for_timeout(700)
                        check(visible(page) == ["work", "limit", "done", "arch"], f"{tag}: лимит вкладки {visible(page)}")
                        page.locator('.lf-item[data-f=limit]').click(); page.wait_for_timeout(900)
                        check(page.locator("#list .card").count() == 2, f"{tag}: на лимите 2 карточки, а {page.locator('#list .card').count()}"); inside(page, tag + " в"); shot("limit")
                        # г: ждут 0→1→0, подложка внутри капсулы на каждом кадре
                        page.locator('.lf-item[data-f=work]').click(); page.wait_for_timeout(700)
                        put(dataset(1, 3)); page.evaluate("document.dispatchEvent(new Event('visibilitychange'))") if w < 1000 else page.reload(wait_until="load")
                        worst = page.evaluate("""async()=>{const out=[];const c=document.getElementById('lab-fcap'),i=c.querySelector('.lf-ind');
                          for(let k=0;k<50;k++){await new Promise(r=>requestAnimationFrame(r));const a=c.getBoundingClientRect(),b=i.getBoundingClientRect();out.push([b.left-a.left,a.right-b.right,b.top-a.top,a.bottom-b.bottom]);}
                          return out.reduce((m,r)=>Math.min(m,...r),99)}""")
                        check(worst >= -.5, f"{tag}: подложка не вылезает при развороте ({worst:.2f})")
                        page.wait_for_timeout(500); check(visible(page)[0] == "wait", f"{tag}: «Ждут» вернулась {visible(page)}")
                        check(page.locator('.lf-item[aria-pressed=true]').get_attribute("data-f") == "work", f"{tag}: выбор пользователя не отнят"); shot("regrow")
                        page.locator('.lf-item[data-f=wait]').click(); page.wait_for_timeout(700)
                        put(dataset(0, 3)); refresh(page); page.wait_for_timeout(500)
                        check(visible(page)[0] == "work" and page.locator('.lf-item[aria-pressed=true]').get_attribute("data-f") == "work", f"{tag}: 1→0 свернулась, выбор на «В работе»"); inside(page, tag + " г")
                        # без активных: «Готово» по умолчанию
                        put(dataset(0, 0)); refresh(page); page.wait_for_timeout(500)
                        check(visible(page) == ["done", "arch"] and page.locator('.lf-item[aria-pressed=true]').get_attribute("data-f") == "done", f"{tag}: пусто → «Готово» {visible(page)}"); shot("none")
                        check(not errs, f"{tag}: ошибок JS нет {errs}")
                        ctx.close()
                # reduced motion: без анимации
                ctx = b.new_context(viewport={"width": 390, "height": 800}, reduced_motion="reduce"); ctx.route("https://telegram.org/**", lambda r: r.fulfill(body=""))
                page = ctx.new_page(); put(dataset(2, 3)); page.goto(URL + "/app/"); page.wait_for_timeout(900)
                put(dataset(0, 3)); refresh(page); page.wait_for_timeout(100)
                check(visible(page) == ["work", "done", "arch"] and page.evaluate("document.getAnimations().filter(a=>a.effect&&a.effect.target&&a.effect.target.classList.contains('lf-item')).length") == 0, f"{bn}: reduced-motion без анимации вкладок")
                ctx.close(); b.close()
    finally:
        srv.terminate()
    print("FAILS:", len(fails)); sys.exit(1 if fails else 0)


main()
