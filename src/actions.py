from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional, Union

from playwright.async_api import Frame, Page

from .dom_extractor import FRAME_XPATH_PREFIX

logger = logging.getLogger(__name__)


class ActionType(str, Enum):
    CLICK = "click"
    TYPE = "type"
    CLEAR_AND_TYPE = "clear_and_type"
    WAIT = "wait"
    NAVIGATE = "navigate"
    SCREENSHOT = "screenshot"
    SELECT = "select"
    PRESS_KEY = "press_key"
    DONE = "done"


@dataclass
class Action:
    action_type: ActionType
    xpath: Optional[str] = None
    text: Optional[str] = None
    seconds: Optional[float] = None
    url: Optional[str] = None
    key: Optional[str] = None
    success: Optional[bool] = None
    message: Optional[str] = None
    description: Optional[str] = None

    @property
    def target(self) -> str:
        """Human-readable target label for logging."""
        if self.description:
            return self.description
        if self.xpath:
            return self.xpath
        return ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Action:
        return cls(
            action_type=ActionType(data["action"]),
            xpath=data.get("xpath"),
            text=data.get("text"),
            seconds=data.get("seconds"),
            url=data.get("url"),
            key=data.get("key"),
            success=data.get("success"),
            message=data.get("message"),
            description=data.get("description"),
        )


@dataclass
class ActionResult:
    success: bool
    message: str
    screenshot_path: Optional[str] = None
    extracted_text: Optional[str] = None


class ActionExecutor:
    """Executes actions on a Playwright page.

    XPaths prefixed with ``frame:<name>:`` are automatically routed to the
    matching child frame, so the agent can interact with elements inside
    iframes transparently.
    """

    def __init__(self, page: Page, screenshot_dir: str = "screenshots"):
        self.page = page
        self.screenshot_dir = screenshot_dir
        self._screenshot_counter = 0

    def _resolve_context(self, xpath: str) -> tuple[Union[Page, Frame], str]:
        """Split a possibly frame-prefixed xpath into (context, clean_xpath).

        If *xpath* starts with ``frame:<name>:<path>``, the corresponding
        child frame is looked up and returned together with the real xpath.
        Otherwise the top-level page is returned unchanged.
        """
        if xpath and xpath.startswith(FRAME_XPATH_PREFIX):
            # "frame:<name>:/html/body/..." → name, /html/body/...
            without_prefix = xpath[len(FRAME_XPATH_PREFIX):]
            frame_name, _, actual_xpath = without_prefix.partition(":")
            frame = self.page.frame(name=frame_name)
            if not frame:
                raise ValueError(f"Frame '{frame_name}' not found on page")
            return frame, actual_xpath
        return self.page, xpath

    async def execute(self, action: Action) -> ActionResult:
        handler = {
            ActionType.CLICK: self._click,
            ActionType.TYPE: self._type,
            ActionType.CLEAR_AND_TYPE: self._clear_and_type,
            ActionType.WAIT: self._wait,
            ActionType.NAVIGATE: self._navigate,
            ActionType.SCREENSHOT: self._screenshot,
            ActionType.SELECT: self._select,
            ActionType.PRESS_KEY: self._press_key,
            ActionType.DONE: self._done,
        }.get(action.action_type)

        if not handler:
            return ActionResult(success=False, message=f"Unknown action: {action.action_type}")

        try:
            return await handler(action)
        except Exception as e:
            logger.error(f"Action {action.action_type.value} failed: {e}")
            return ActionResult(success=False, message=f"Action failed: {e}")

    async def _click(self, action: Action) -> ActionResult:
        ctx, xpath = self._resolve_context(action.xpath)
        locator = ctx.locator(f"xpath={xpath}")
        await locator.wait_for(state="visible", timeout=10_000)
        await locator.click()
        await ctx.wait_for_load_state("domcontentloaded")
        return ActionResult(success=True, message=f"Clicked {action.target}")

    async def _type(self, action: Action) -> ActionResult:
        ctx, xpath = self._resolve_context(action.xpath)
        locator = ctx.locator(f"xpath={xpath}")
        await locator.wait_for(state="visible", timeout=10_000)
        await locator.type(action.text, delay=50)
        return ActionResult(success=True, message=f"Typed into {action.target}")

    async def _clear_and_type(self, action: Action) -> ActionResult:
        ctx, xpath = self._resolve_context(action.xpath)
        locator = ctx.locator(f"xpath={xpath}")
        await locator.wait_for(state="visible", timeout=10_000)
        await locator.fill("")
        await locator.type(action.text, delay=50)
        return ActionResult(success=True, message=f"Cleared and typed into {action.target}")

    async def _wait(self, action: Action) -> ActionResult:
        seconds = action.seconds or 2
        await asyncio.sleep(seconds)
        return ActionResult(success=True, message=f"Waited {seconds}s")

    async def _navigate(self, action: Action) -> ActionResult:
        await self.page.goto(action.url, wait_until="domcontentloaded")
        return ActionResult(success=True, message=f"Navigated to {action.url}")

    async def _screenshot(self, action: Action) -> ActionResult:
        import os
        os.makedirs(self.screenshot_dir, exist_ok=True)
        self._screenshot_counter += 1
        path = os.path.join(self.screenshot_dir, f"step_{self._screenshot_counter}.png")
        await self.page.screenshot(path=path, full_page=True)
        return ActionResult(success=True, message=f"Screenshot saved to {path}", screenshot_path=path)

    async def _select(self, action: Action) -> ActionResult:
        ctx, xpath = self._resolve_context(action.xpath)
        locator = ctx.locator(f"xpath={xpath}")
        await locator.wait_for(state="visible", timeout=10_000)
        await locator.select_option(label=action.text)
        return ActionResult(success=True, message=f"Selected '{action.text}' in {action.target}")

    async def _press_key(self, action: Action) -> ActionResult:
        await self.page.keyboard.press(action.key)
        return ActionResult(success=True, message=f"Pressed key: {action.key}")

    async def _done(self, action: Action) -> ActionResult:
        status = "successfully" if action.success else "with failure"
        return ActionResult(
            success=action.success or False,
            message=f"Agent finished {status}: {action.message}",
        )
