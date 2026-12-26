"""Exercise all twelve watches on the single deployable page."""
import hashlib
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright


def check(browser, url, sha, width):
    ctx = browser.new_context(viewport={"width": width, "height": 900}, timezone_id="Asia/Shanghai",
                              service_workers="block", reduced_motion="reduce")
    page = ctx.new_page()
    failures = []
    page.on("pageerror", lambda ex: failures.append(ex.name))
    ctx.route("**/*", lambda r: r.continue_() if r.request.url == url and r.request.method == "GET" else r.abort())
    response = page.goto(url)
    if not url.startswith("file:"):
        assert response.status == 200 and hashlib.sha256(response.body()).hexdigest() == sha
    assert not page.locator("script[src],link[rel=stylesheet],img[src]").count()
    stamp = page.inner_text(".second-seal")
    progress = page.locator(".clock").get_attribute("style")
    page.wait_for_timeout(1200)
    assert stamp != page.inner_text(".second-seal")
    assert progress != page.locator(".clock").get_attribute("style")
    for hour in [23, *range(0, 24, 2), 1]:
        index = ((hour + 1) // 2) % 12
        page.clock.set_fixed_time(page.evaluate("h=>new Date(2026,10,12,h,30,10).toISOString()", hour))
        page.wait_for_function('h=>document.querySelector(".digital").textContent.startsWith(h)',
                               arg=f"{hour:02}:30", timeout=4000)
        assert page.locator(".seal-card.past").count() == index, (hour, width)
        assert page.locator(".seal-card").count() == 12
        assert page.evaluate("""()=>[...document.querySelectorAll('.seal-card')].every(c=>{
          const r=s=>c.querySelector(s).getBoundingClientRect(), a=r('.seal-animal'),m=r('.seal-meta'),
                b=c.getBoundingClientRect();
          return b.left>=-1 && b.right<=innerWidth+1 && a.top>=b.top-1 && a.bottom<=m.top+1 &&
            m.bottom<=b.bottom+1 && (getComputedStyle(c.querySelector('.completion-stamp')).opacity>0)
            ===c.classList.contains('past')
        })"""), (hour, width)
        assert page.evaluate("""()=>{const r=s=>document.querySelector(s).getBoundingClientRect();
          return r('.main-animal').top>=r('.current-kicker').bottom-1 &&
            r('.animal-name').bottom<=r('.current-meta').top+1}"""), (hour, width)
    assert not failures
    ctx.close()
    print(width, "all watches, midnight, stamp boundaries and ticking OK", flush=True)


if __name__ == "__main__":
    url, sha = sys.argv[1:]
    if url == "local":
        file = Path(__file__).resolve().parents[1] / "zodiac-seal-almanac.html"
        assert hashlib.sha256(file.read_bytes()).hexdigest() == sha
        url = file.as_uri()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        for width in (320, 1366):
            check(browser, url, sha, width)
        browser.close()
