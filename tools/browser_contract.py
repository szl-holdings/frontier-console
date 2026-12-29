"""Run from the checkout root with Playwright on an isolated Linux test host.

Route all page requests through the actual ASGI app without opening a listener.
Only the external inventory providers are replaced. Never use production credentials.
"""
import asyncio
import hashlib
import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect

import app
from tools.review_contract import projection

BASE = "https://console.invalid/"
RAW = Path("static/public-review.json").read_bytes()
EXPECTED = projection(RAW)
ROUTES = {"/", "/szl-space-hologram.js", "/szl-space-hologram.css"}
ROUTES.update("/api/" + name for name in ("health", "estate", "hf", "fleet", "governance", "mesh"))


async def get(path):
    replies = []

    async def receive():
        await asyncio.Event().wait()

    async def send(event):
        replies.append(event)

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "method": "GET",
             "path": path, "query_string": b"", "scheme": "https", "headers": [],
             "http_version": "1.1", "server": ("console.invalid", 443), "client": ("test", 1)}
    await asyncio.wait_for(app.app(scope, receive, send), timeout=5)
    assert replies[0]["status"] == 200, path
    headers = {k.decode(): v.decode() for k, v in replies[0]["headers"] if k != b"content-length"}
    return headers, b"".join(r.get("body", b"") for r in replies)


async def run():
    if not __debug__:
        raise RuntimeError("browser checks require assertions")
    # This process imports a fresh app and never touches an existing server or its cache.
    with patch.object(app, "_gh_stats", return_value={"source": "fixture"}), \
            patch.object(app, "_hf_inventory", return_value={"source": "fixture", "models": []}), \
            patch.dict(app.os.environ, {"SALAD_API_KEY": ""}), \
            patch.object(app.urllib.request, "urlopen", side_effect=AssertionError("external request")):
        responses = {path: await get(path) for path in sorted(ROUTES)}
        with patch.object(app, "REVIEW_PATH", "static/no-such-review.fixture"):
            unavailable = await get("/api/mesh")
    assert responses["/"][1] == Path("static/index.html").read_bytes()
    mode = "verified"
    seen, errors = set(), []

    async def route(request):
        url = request.request.url
        path = urlsplit(url).path
        if not url.startswith(BASE) or path not in ROUTES or request.request.method != "GET":
            return await request.abort()
        seen.add(path)
        headers, body = responses[path]
        headers = dict(headers)
        status = 200
        if path == "/api/mesh":
            if mode == "changed_body":
                body += b" "
            elif mode == "no_receipt":
                headers.pop("x-szl-receipt")
            elif mode == "outage":
                status = 503
            elif mode == "missing":
                headers, body = unavailable
            elif mode in ("stale", "changed_vote", "older_review"):
                data = json.loads(body)
                review = data["data"]["public_review"]
                if mode == "stale":
                    data["ts"] = "2000-01-01T00:00:00Z"
                elif mode == "older_review":
                    review["reviewed_utc"] = "2000-01-01T00:00:00Z"
                else:
                    first = review["claims"][0]
                    first["kimi"] = "SUPPORTED" if first["kimi"] == "UNPROVEN" else "UNPROVEN"
                body = json.dumps(data).encode()
                headers["x-szl-receipt"] = "sha256:" + hashlib.sha256(body).hexdigest()
        await request.fulfill(status=status, headers=headers, body=body)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 1440, "height": 980}, service_workers="block")
            page.on("pageerror", lambda exc: errors.append(str(exc)[:120]))
            await page.route("**/*", route)
            await page.goto(BASE)
            await expect(page.locator("#updated")).to_contain_text("last refresh")
            await page.locator("#tabs button", has_text="MODELS").click()
            view = page.locator("#view")
            cards = view.locator(".review-card")
            await expect(cards).to_have_count(3)
            await expect(view).to_contain_text(EXPECTED["reviewed_utc"])
            for index, claim in enumerate(EXPECTED["claims"]):
                card = cards.nth(index)
                await expect(card).to_contain_text(claim["claim"])
                for row, key in enumerate(("kimi", "nemotron")):
                    label = "Supports" if claim[key] == "SUPPORTED" else "Unproven"
                    await expect(card.locator(".ev .tag").nth(row)).to_have_text(label)
                source = json.loads(RAW)["sources"][index]
                url = "https://github.com/szl-holdings/{repo}/blob/{commit}/{path}#L{start}-L{end}"
                await expect(card.locator("a")).to_have_attribute("href", url.format(**source))
            await view.locator("summary").click()
            await expect(view.locator("details")).to_contain_text(EXPECTED["input_sha256"])
            await page.set_viewport_size({"width": 390, "height": 844})
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "mobile overflow"
            print("PASS desktop and mobile, claims, votes, links and digest")
            for mode in ("changed_body", "no_receipt", "outage", "stale", "missing", "changed_vote", "older_review"):
                await page.evaluate("pull()")
                await expect(cards).to_have_count(0)
                if mode in ("missing", "changed_vote", "older_review"):
                    await expect(view).to_contain_text("Review data is missing")
                    await expect(view).to_contain_text("HUGGING FACE")
                else:
                    await expect(view).to_contain_text("PROOF-CRITICAL FEEDS UNAVAILABLE")
                print("PASS", mode)
                mode = "verified"
                await page.evaluate("pull()")
                await expect(cards).to_have_count(3)
            await page.locator("#tabs button", has_text="FLEET").click()
            await expect(view).to_contain_text("SNAPSHOT")
            assert seen == ROUTES, ROUTES - seen
            assert not errors, errors
            print("PASS recovery, snapshot fleet, all page routes and no page errors")
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(run())
