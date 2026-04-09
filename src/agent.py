from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Optional

import pyotp

from .actions import Action, ActionExecutor, ActionType
from .browser import BrowserManager
from .credentials import CredentialStore, Credentials
from .dom_extractor import DOMExtractor
from .email_service import EmailOTPRetriever, Outlook
from .llm_client import LLMClient
from .password_gen import PasswordGenerator, PasswordRequirements
from .prompt_builder import PlatformConfig, PromptBuilder

logger = logging.getLogger(__name__)

PLACEHOLDER_CURRENT_PASSWORD = "{{CURRENT_PASSWORD}}"
PLACEHOLDER_NEW_PASSWORD = "{{NEW_PASSWORD}}"
PLACEHOLDER_USERNAME = "{{CURRENT_USERNAME}}"
PLACEHOLDER_TOTP_CODE = "{{TOTP_CODE}}"
PLACEHOLDER_EMAIL_OTP = "{{EMAIL_OTP_CODE}}"

MAX_AGENT_STEPS = 40
HISTORY_TRIM_THRESHOLD = 20


class EmailOTPNotConfiguredError(Exception):
    """Raised when email-based OTP is required at runtime but the necessary
    configuration is missing.

    This can happen when:
    - The platform YAML does not have an ``email_otp`` section (or it is disabled)
    - The ``--outlook-bw-item-id`` CLI argument was not provided
    """


@dataclass
class AgentResult:
    success: bool
    message: str
    new_password: Optional[str] = None
    steps_taken: int = 0


class PasswordResetAgent:
    """Orchestrates the full password-reset flow:
    extract DOM -> reason with LLM -> execute action -> repeat.
    """

    def __init__(
        self,
        llm_client: LLMClient,
        browser: BrowserManager,
        config: PlatformConfig,
        credentials: Credentials,
        max_steps: int = MAX_AGENT_STEPS,
        screenshot_dir: str = "screenshots",
        outlook_bw_item_id: Optional[str] = None,
    ):
        self.llm = llm_client
        self.browser = browser
        self.config = config
        self.credentials = credentials
        self.max_steps = max_steps
        self.screenshot_dir = screenshot_dir

        self.dom_extractor = DOMExtractor()
        self.prompt_builder = PromptBuilder()
        self.password_generator = PasswordGenerator()
        self.credential_store = CredentialStore()

        reqs_dict = config.password_requirements
        self.password_requirements = PasswordRequirements.from_dict(reqs_dict)
        self.new_password: Optional[str] = None

        self.email_otp_retriever: Optional[EmailOTPRetriever] = None
        if config.email_otp.enabled and outlook_bw_item_id:
            otp_cfg = config.email_otp
            try:
                outlook = Outlook(outlook_bw_item_id)
                self.email_otp_retriever = EmailOTPRetriever(
                    outlook=outlook,
                    sender=otp_cfg.sender,
                    code_regex=otp_cfg.code_regex,
                    timeout=otp_cfg.timeout,
                    poll_interval=otp_cfg.poll_interval,
                )
                logger.info(f"Email OTP enabled (sender: {otp_cfg.sender})")
            except Exception as e:
                logger.exception(f"Failed to initialise email OTP retriever: {e}")

    async def run(self) -> AgentResult:
        """Execute the password reset flow end-to-end."""
        self.new_password = self.password_generator.generate(self.password_requirements)
        logger.info(f"Generated new password ({len(self.new_password)} chars)")

        if self.email_otp_retriever:
            self.email_otp_retriever.mark_start()

        system_prompt = self.prompt_builder.build_system_prompt(self.config)
        self.llm.reset_conversation()

        page = await self.browser.start()
        executor = ActionExecutor(page, screenshot_dir=self.screenshot_dir)

        try:
            await self.browser.navigate(self.config.url)
            await asyncio.sleep(2)

            snapshot = await self.dom_extractor.extract(page)
            user_msg = self.prompt_builder.build_user_message(
                dom_snapshot=snapshot.simplified_html,
                page_url=snapshot.url,
                page_title=snapshot.title,
                step_context="Starting password reset flow. Begin by logging in.",
            )

            steps = 0
            while steps < self.max_steps:
                steps += 1
                logger.info(f"--- Step {steps}/{self.max_steps} ---")

                if steps > HISTORY_TRIM_THRESHOLD:
                    self.llm.trim_history(keep_last=10)

                try:
                    response = self.llm.query(
                        system_prompt=system_prompt,
                        user_message=user_msg,
                        expect_json=True,
                    )
                except ValueError as e:
                    logger.error(f"LLM response parsing failed: {e}")
                    user_msg = self._error_followup(
                        "Your last response was not valid JSON. Please respond with a single JSON object.",
                        page,
                    )
                    user_msg = await user_msg
                    continue

                reasoning = response.get("reasoning", "No reasoning provided")
                logger.info(f"LLM reasoning: {reasoning}")

                raw_actions = response.get("actions", [])
                if not raw_actions:
                    # Backwards compat: support single-action response with "action" key
                    if "action" in response:
                        raw_actions = [response]
                    else:
                        logger.warning("LLM returned no actions, requesting retry")
                        user_msg = await self._error_followup(
                            "Your response contained no actions. Respond with a JSON object containing an 'actions' array.",
                            page,
                        )
                        continue

                action_results: list[str] = []
                done_action: Action | None = None

                for i, raw_action in enumerate(raw_actions, 1):
                    action = Action.from_dict(raw_action)
                    await self._substitute_secrets(action)

                    logger.info(
                        f"Executing action {i}/{len(raw_actions)}: "
                        f"{action.action_type.value}"
                        + (f" on {action.target}" if action.target else "")
                    )
                    result = await executor.execute(action)
                    logger.info(f"Result: {result.message}")
                    action_results.append(f"[{i}] {action.action_type.value}: {result.message}")

                    if action.action_type == ActionType.DONE:
                        done_action = action
                        break

                    if not result.success:
                        action_results.append(f"[{i}] FAILED — stopping batch, remaining actions skipped")
                        break

                    if i < len(raw_actions):
                        await asyncio.sleep(0.3)

                if done_action:
                    success = done_action.success or False
                    if success and self.config.bitwarden_item_id:
                        save_ok = await self.credential_store.update_password(
                            self.config.bitwarden_item_id, self.new_password
                        )
                        if not save_ok:
                            logger.warning("Password was NOT saved to credential store")

                    return AgentResult(
                        success=success,
                        message=done_action.message or result.message,
                        new_password=self.new_password if success else None,
                        steps_taken=steps,
                    )

                await asyncio.sleep(1)

                snapshot = await self.dom_extractor.extract(page)
                combined_results = "\n".join(action_results)
                user_msg = self.prompt_builder.build_followup_message(
                    dom_snapshot=snapshot.simplified_html,
                    page_url=snapshot.url,
                    page_title=snapshot.title,
                    last_action_result=combined_results,
                )

            return AgentResult(
                success=False,
                message=f"Exceeded maximum steps ({self.max_steps})",
                steps_taken=steps,
            )

        except Exception as e:
            logger.exception(f"Agent failed with error: {e}")
            return AgentResult(success=False, message=f"Agent error: {e}")

        finally:
            await self.browser.close()

    async def _substitute_secrets(self, action: Action) -> None:
        """Replace placeholders with actual credential values before execution.

        TOTP and email OTP codes are generated/retrieved fresh on every
        substitution.
        """
        if action.text:
            action.text = (
                action.text
                .replace(PLACEHOLDER_USERNAME, self.credentials.username)
                .replace(PLACEHOLDER_CURRENT_PASSWORD, self.credentials.password)
                .replace(PLACEHOLDER_NEW_PASSWORD, self.new_password or "")
            )
            if PLACEHOLDER_TOTP_CODE in action.text:
                totp_code = self._generate_totp()
                action.text = action.text.replace(PLACEHOLDER_TOTP_CODE, totp_code)
            if PLACEHOLDER_EMAIL_OTP in action.text:
                email_code = await self._retrieve_email_otp()
                action.text = action.text.replace(PLACEHOLDER_EMAIL_OTP, email_code)

    def _generate_totp(self) -> str:
        secret = self.credentials.totp_secret
        if not secret:
            logger.warning("TOTP placeholder used but no totp_secret in credentials")
            return ""
        totp = pyotp.TOTP(secret)
        code = totp.now()
        import time
        remaining = totp.interval - int(time.time()) % totp.interval
        logger.info(f"Generated TOTP code (expires in ~{remaining}s)")
        return code

    async def _retrieve_email_otp(self) -> str:
        if not self.email_otp_retriever:
            missing = []
            if not self.config.email_otp.enabled:
                missing.append(
                    "email_otp section is missing or disabled in the platform YAML"
                )
            else:
                missing.append(
                    "--outlook-bw-item-id CLI argument was not provided"
                )
            raise EmailOTPNotConfiguredError(
                f"Email OTP is required but not configured: {'; '.join(missing)}"
            )
        try:
            return await self.email_otp_retriever.retrieve_otp()
        except TimeoutError as e:
            logger.error(f"Email OTP retrieval timed out: {e}")
            return ""

    async def _error_followup(self, error_message: str, page) -> str:
        snapshot = await self.dom_extractor.extract(page)
        return self.prompt_builder.build_followup_message(
            dom_snapshot=snapshot.simplified_html,
            page_url=snapshot.url,
            page_title=snapshot.title,
            last_action_result=f"ERROR: {error_message}",
        )
