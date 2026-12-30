"""Optional end-to-end browser smoke test (requires Playwright + Chromium)."""
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

from middlepulse.health import tls_context
from middlepulse.scheduler import MonitorManager
from middlepulse.server import PulseServer
from middlepulse.store import Store


def main():
    with tempfile.TemporaryDirectory(prefix="pulse-test-", dir=Path.cwd()) as directory:
        store = Store(directory)
        manager = MonitorManager(store, tls_context())
        with PulseServer(("127.0.0.1", 0), manager, store) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            manager.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    page = browser.new_page(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(f"http://127.0.0.1:{server.server_port}/")
                    expect(page.locator("#total")).to_have_text("0")
                    page.locator("#demo").click()
                    for id_, value in [("total", "3"), ("up", "1"), ("degraded", "1"), ("down", "1")]:
                        expect(page.locator("#" + id_)).to_have_text(value, timeout=15000)
                    page.get_by_role("button", name="Demo · slow service").click()
                    expect(page.locator("#detail-status")).to_contain_text("Degraded")
                    expect(page.locator("#history-rows")).to_contain_text("Degraded")
                    page.locator("#edit").click()
                    page.locator("#monitor-name").fill("Demo · renamed")
                    page.locator("#save-monitor").click()
                    expect(page.locator("#detail-name")).to_have_text("Demo · renamed")
                    expect(page.locator("#history-rows")).to_contain_text("Degraded")
                    page.locator("#pause").click()
                    expect(page.locator("#detail-status")).to_contain_text("Paused")
                    page.locator("#pause").click()
                    expect(page.locator("#detail-status")).to_contain_text("Degraded")
                    page.locator("#search").fill("renamed")
                    expect(page.locator(".endpoint-button")).to_have_count(1)
                    page.locator("#search").fill("")
                    with page.expect_download() as download:
                        page.locator("#export-selected").click()
                    assert download.value.suggested_filename.endswith(".csv")
                    page.set_viewport_size({"width": 390, "height": 844})
                    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Mobile layout overflows"
                    page.locator("#delete").click()
                    page.locator("#confirm-delete").click()
                    expect(page.locator("#total")).to_have_text("2")
                    assert not errors, errors
                    browser.close()
            finally:
                manager.close()
                server.shutdown()
                thread.join()
    print("Browser smoke test passed")


if __name__ == "__main__":
    main()
