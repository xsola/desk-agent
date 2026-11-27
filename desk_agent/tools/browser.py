import asyncio
import base64
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from desk_agent.contracts import ToolResult
from desk_agent.tools.registry import Registry, object_schema, string

ELEMENTS = (
    "a[href],button,input:not([type=hidden]),textarea,select,summary,"
    "[contenteditable=true],[role=button],[role=link],[role=checkbox],[role=combobox]"
)
SNAPSHOT = """
selector => Array.from(document.querySelectorAll(selector)).slice(0, 500)
    .filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden')
"""
LABELS = """
el => ({
    tag: el.tagName.toLowerCase(),
    text: (el.getAttribute('aria-label') || (el.labels?.[0]?.innerText) ||
           el.innerText || el.getAttribute('placeholder') ||
           el.getAttribute('name') || '').trim().slice(0, 64)
})
"""


@asynccontextmanager
async def connect_browser(endpoint: str):
    try:
        from playwright.async_api import Error, async_playwright
    except ImportError:
        raise ValueError("Install desk-agent[browser] to enable browser tools.") from None

    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.connect_over_cdp(endpoint, timeout=8000)
        except Error:
            raise ValueError("Could not connect to the configured Chromium CDP endpoint.") from None
        if not browser.contexts:
            raise ValueError("The configured browser has no usable context.")
        adapter = Browser(browser.contexts[0], Error)
        try:
            yield adapter
        finally:
            await adapter.clear_refs()


class Browser:
    def __init__(self, context, error_type):
        self.context = context
        self.error_type = error_type
        self.page = None
        self.refs = {}
        self._pages = {}
        self._tab_count = 0
        self._revision = 0

    async def clear_refs(self) -> None:
        refs, self.refs = self.refs, {}
        await asyncio.gather(
            *(element.dispose() for element in refs.values()), return_exceptions=True
        )

    async def current(self):
        if self.page is None or self.page.is_closed():
            await self.clear_refs()
            self.page = (
                self.context.pages[0] if self.context.pages else await self.context.new_page()
            )
        return self.page

    @staticmethod
    def public_page(page) -> bool:
        return urlsplit(page.url).scheme in {"http", "https"} or page.url == "about:blank"

    async def snapshot(self, offset: int = 0) -> dict:
        page = await self.current()
        if not self.public_page(page):
            return {"error": "unsupported_page"}
        await self.clear_refs()
        self._revision += 1
        elements = await page.evaluate_handle(
            f"([selector, offset]) => ({SNAPSHOT})(selector).slice(offset, offset + 21)",
            [ELEMENTS, offset],
        )
        try:
            handles = [item.as_element() for item in (await elements.get_properties()).values()]
            handles = [element for element in handles if element is not None]
            for element in handles[20:]:
                await element.dispose()
            for index, element in enumerate(handles[:20], offset + 1):
                self.refs[f"p{self._revision}e{index}"] = element
            labels = await asyncio.gather(
                *(element.evaluate(LABELS) for element in self.refs.values())
            )
        finally:
            await elements.dispose()
        return {
            "url": page.url,
            "title": (await page.title())[:160],
            "next_element_offset": offset + 20 if len(handles) > 20 else None,
            "elements": [
                {"ref": ref, **label} for ref, label in zip(self.refs, labels, strict=True)
            ],
            "text": await page.evaluate("() => (document.body?.innerText || '').slice(0, 2400)"),
        }

    async def navigate(self, url: str) -> dict:
        if urlsplit(url).scheme not in {"http", "https"} or not urlsplit(url).hostname:
            return {"error": "provide_http_url"}
        page = await self.current()
        await self.clear_refs()
        await page.goto(url, wait_until="domcontentloaded", timeout=12000)
        return await self.snapshot()

    async def read(self, offset: int = 0) -> dict:
        page = await self.current()
        if not self.public_page(page):
            return {"error": "unsupported_page"}
        content = await page.evaluate(
            "offset => (document.body?.innerText || '').slice(offset, offset + 8000)", offset
        )
        return {"url": page.url, "text": content, "offset": offset}

    async def interact(self, operation: str, ref: str, **args) -> dict:
        page = await self.current()
        if not self.public_page(page):
            return {"error": "unsupported_page"}
        element = self.refs.get(ref)
        if element is None or not await element.is_visible():
            return {"error": "stale_browser_ref", "next": "browser_snapshot"}
        try:
            if operation == "click":
                await element.click(timeout=5000)
            elif operation == "type":
                await element.fill(args["text"], timeout=5000)
            elif operation == "select":
                await element.select_option(label=args["label"], timeout=5000)
            else:
                await element.press(args["key"], timeout=5000)
        except self.error_type:
            await self.clear_refs()
            return {"error": "browser_action_outcome_unknown", "next": "browser_snapshot"}
        try:
            observation = await self.snapshot()
        except self.error_type:
            await self.clear_refs()
            return {
                "status": "executed",
                "error": "observation_unavailable",
                "next": "browser_snapshot",
            }
        return {"status": "executed", **observation}

    async def tabs(self, action: str = "list", tab: str = "") -> dict:
        self._pages = {key: page for key, page in self._pages.items() if not page.is_closed()}
        if action == "new":
            self.page = await self.context.new_page()
            await self.clear_refs()
        elif action == "select":
            if tab not in self._pages:
                return {"error": "unknown_tab"}
            self.page = self._pages[tab]
            await self.clear_refs()
            return await self.snapshot()
        for page in self.context.pages[:50]:
            if page not in self._pages.values():
                self._tab_count += 1
                self._pages[str(self._tab_count)] = page
        return {
            "tabs": [
                {"id": key, "url": page.url, "active": page == self.page}
                for key, page in self._pages.items()
            ]
        }

    async def screenshot(self) -> ToolResult:
        page = await self.current()
        if not self.public_page(page):
            return ToolResult({"error": "unsupported_page"})
        data = await page.screenshot(type="jpeg", quality=75, scale="css", timeout=5000)
        if len(data) > 2_000_000:
            return ToolResult({"error": "screenshot_too_large"})
        url = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
        return ToolResult({"url": page.url}, url)

    def register(self, registry: Registry) -> None:
        def add(name, description, schema, handler):
            async def guarded(**args):
                try:
                    async with asyncio.timeout(18):
                        return await handler(**args)
                except (self.error_type, TimeoutError):
                    await self.clear_refs()
                    return {"error": "browser_unavailable", "next": "browser_snapshot"}

            registry.add(f"browser_{name}", description, schema, guarded)

        add(
            "navigate",
            "Navigate to an HTTP URL and observe the page.",
            object_schema({"url": string(2000)}, "url"),
            self.navigate,
        )
        add(
            "snapshot",
            "Read visible text and current element refs, optionally at an offset.",
            object_schema({"offset": {"type": "integer", "minimum": 0, "maximum": 499}}),
            self.snapshot,
        )
        add(
            "read",
            "Read a window of visible page text.",
            object_schema({"offset": {"type": "integer", "minimum": 0, "maximum": 1000000}}),
            self.read,
        )
        add(
            "tabs",
            "List tabs, open a new tab, or select a listed tab ID.",
            object_schema({"action": {"enum": ["list", "new", "select"]}, "tab": string(32)}),
            self.tabs,
        )
        add(
            "screenshot",
            "Capture the browser viewport as a visual attachment.",
            object_schema({}),
            self.screenshot,
        )
        for name, fields in [
            ("click", {}),
            ("type", {"text": {"type": "string", "maxLength": 5000}}),
            ("select", {"label": string(300)}),
            ("press", {"key": string(80)}),
        ]:

            async def action(operation=name, **arguments):
                return await self.interact(operation, **arguments)

            add(
                name,
                f"{name.capitalize()} a current page element and return its observation.",
                object_schema({"ref": string(32), **fields}, "ref", *fields),
                action,
            )
