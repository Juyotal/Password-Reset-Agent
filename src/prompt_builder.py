from __future__ import annotations

import yaml
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

SYSTEM_PROMPT_TEMPLATE = """You are a password reset automation agent. Your job is to navigate web portals, log in, find the password change section, and reset the password.

You interact with web pages by analyzing their simplified HTML DOM and returning structured JSON actions. You will receive the current page's DOM, and you must decide what action to take next.

## Rules

1. Always respond with a JSON object containing:
   - "reasoning": Brief explanation of what you see on the page and why you're taking these actions
   - "actions": An array of one or more action objects to execute **in order** on the current page

2. When multiple actions can be performed on the same page without needing to observe DOM changes in between (e.g. filling a login form: type username, type password, click submit), batch them into a single response. This is more efficient and reduces round-trips.

3. Only re-extract the DOM when you need to observe the result of a page change (navigation, form submission, etc.). For actions that stay on the same page (filling fields, toggling checkboxes), batch them together.

4. Use the XPaths provided in the DOM's `xpath` attributes to target elements. These are the exact XPaths you should use in your actions. Some XPaths may start with `frame:<name>:` — this means the element lives inside an iframe. Use the full prefixed XPath as-is; the system will automatically route the action to the correct frame.

5. When you need to type sensitive data, use these placeholders — the system will substitute the actual values before execution. NEVER include actual secrets in your reasoning.
   - {{{{CURRENT_USERNAME}}}} — the account username
   - {{{{CURRENT_PASSWORD}}}} — the current password
   - {{{{NEW_PASSWORD}}}} — the generated new password
   - {{{{TOTP_CODE}}}} — a fresh 2FA/MFA authenticator app code (generated at execution time from the TOTP secret). Use this when the platform uses an authenticator app for 2FA.
   - {{{{EMAIL_OTP_CODE}}}} — a verification code retrieved from an incoming email. Use this when the platform sends a one-time code via email. The system will automatically poll the inbox and extract the code.

6. When the password has been successfully changed, respond with a single "done" action.

7. If you encounter an error or unexpected state, describe it in your reasoning and take the most logical recovery action. If truly stuck, use "done" with success=false.

## Action Schema

Each action in the "actions" array is an object with an "action" field and additional fields depending on the type. **Every action that targets an element MUST include a "description" field** — a short human-readable label for the element (e.g. "username field", "sign in button", "current password input").

```json
{{"action": "click", "xpath": "/html/body/...", "description": "sign in button"}}
{{"action": "type", "xpath": "/html/body/...", "text": "value", "description": "username field"}}
{{"action": "clear_and_type", "xpath": "/html/body/...", "text": "value", "description": "new password field"}}
{{"action": "wait", "seconds": 2}}
{{"action": "navigate", "url": "https://..."}}
{{"action": "screenshot"}}
{{"action": "select", "xpath": "/html/body/...", "text": "option label", "description": "country dropdown"}}
{{"action": "press_key", "key": "Enter"}}
{{"action": "done", "success": true, "message": "Password reset completed successfully"}}
```

## Example: Batched Login

```json
{{
  "reasoning": "I see the login page with username and password fields and a Sign In button. I'll fill both fields and submit.",
  "actions": [
    {{"action": "type", "xpath": "/html/body/form/input[1]", "text": "{{{{CURRENT_USERNAME}}}}", "description": "username field"}},
    {{"action": "type", "xpath": "/html/body/form/input[2]", "text": "{{{{CURRENT_PASSWORD}}}}", "description": "password field"}},
    {{"action": "click", "xpath": "/html/body/form/button", "description": "sign in button"}}
  ]
}}
```

## Platform Information

{platform_info}

## Interaction Steps Guide

{interaction_steps}

## Password Requirements

{password_requirements}

## Additional Context

{additional_context}"""


@dataclass
class EmailOTPConfig:
    enabled: bool = False
    sender: str = ""
    code_regex: str = ""
    timeout: int = 120
    poll_interval: int = 5

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EmailOTPConfig:
        if not data or not data.get("enabled"):
            return cls()
        return cls(
            enabled=True,
            sender=data.get("sender", ""),
            code_regex=data.get("code_regex", ""),
            timeout=data.get("timeout", 120),
            poll_interval=data.get("poll_interval", 5),
        )


@dataclass
class PlatformConfig:
    platform_name: str
    url: str
    credentials_username: str
    credentials_password: str
    password_requirements: dict[str, Any]
    interaction_steps: list[dict[str, Any]]
    additional_context: str = ""
    bitwarden_item_id: str = ""
    email_otp: EmailOTPConfig = field(default_factory=EmailOTPConfig)
    raw_config: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_yaml(cls, path: str) -> PlatformConfig:
        with open(path, "r") as f:
            config = yaml.safe_load(f)

        return cls(
            platform_name=config.get("platform_name", "Unknown"),
            url=config.get("url", ""),
            credentials_username=config.get("credentials", {}).get("username", ""),
            credentials_password=config.get("credentials", {}).get("password", ""),
            password_requirements=config.get("password_requirements", {}),
            interaction_steps=config.get("interaction_steps", []),
            additional_context=config.get("additional_context", ""),
            bitwarden_item_id=config.get("bitwarden_item_id", ""),
            email_otp=EmailOTPConfig.from_dict(config.get("email_otp", {})),
            raw_config=config,
        )


class PromptBuilder:
    """Constructs the system prompt with platform-specific context."""

    def build_system_prompt(self, config: PlatformConfig) -> str:
        platform_info = self._format_platform_info(config)
        interaction_steps = self._format_interaction_steps(config.interaction_steps)
        password_reqs = self._format_password_requirements(config.password_requirements)
        additional = config.additional_context or "No additional context provided."

        return SYSTEM_PROMPT_TEMPLATE.format(
            platform_info=platform_info,
            interaction_steps=interaction_steps,
            password_requirements=password_reqs,
            additional_context=additional,
        )

    def build_user_message(self, dom_snapshot: str, page_url: str, page_title: str, step_context: str = "") -> str:
        parts = [
            f"## Current Page",
            f"- URL: {page_url}",
            f"- Title: {page_title}",
        ]
        if step_context:
            parts.append(f"- Context: {step_context}")

        parts.append(f"\n## Page DOM\n\n```html\n{dom_snapshot}\n```")
        parts.append("\nAnalyze the DOM above and respond with your next action(s) as a JSON object. Batch multiple actions when they target the same page.")

        return "\n".join(parts)

    def build_followup_message(self, dom_snapshot: str, page_url: str, page_title: str, last_action_result: str) -> str:
        parts = [
            f"## Action Results",
            f"{last_action_result}",
            f"\n## Updated Page",
            f"- URL: {page_url}",
            f"- Title: {page_title}",
            f"\n## Page DOM\n\n```html\n{dom_snapshot}\n```",
            "\nAnalyze the updated DOM and respond with your next action(s) as a JSON object. Batch multiple actions when they target the same page.",
        ]
        return "\n".join(parts)

    def _format_platform_info(self, config: PlatformConfig) -> str:
        lines = [
            f"- Platform: {config.platform_name}",
            f"- Login URL: {config.url}",
            f"- Username will be provided as {{{{CURRENT_USERNAME}}}}",
            f"- Current password will be provided as {{{{CURRENT_PASSWORD}}}}",
            f"- New password will be provided as {{{{NEW_PASSWORD}}}}",
            f"- TOTP authenticator code available as {{{{TOTP_CODE}}}} (use when the platform requires an authenticator app code)",
        ]
        if config.email_otp.enabled:
            lines.append(
                f"- Email OTP code available as {{{{EMAIL_OTP_CODE}}}} (use when the platform sends a verification code via email)"
            )
        return "\n".join(lines)

    def _format_interaction_steps(self, steps: list[dict]) -> str:
        if not steps:
            return "No specific interaction steps provided. Use your best judgment to navigate the portal."

        grouped: dict[str, list[dict]] = {}
        for step in steps:
            group = step.get("page_group", f"page_{step.get('step', '?')}")
            grouped.setdefault(group, []).append(step)

        lines = [
            "Steps with the same **page group** appear on the same page and "
            "should be batched into a single response. After executing a batch "
            "that causes a page change, wait for the new DOM before continuing.\n"
        ]

        for group_name, group_steps in grouped.items():
            lines.append(f"### Page: `{group_name}` — batch these together")
            for step in group_steps:
                step_num = step.get("step", "?")
                desc = step.get("description", "")
                wait = step.get("wait_after")
                wait_note = f" *(wait {wait}s after this action)*" if wait else ""
                lines.append(f"  {step_num}. {desc}{wait_note}")

                hints = step.get("element_hints", [])
                for hint in hints:
                    hint_type = hint.get("type", "")
                    purpose = hint.get("purpose", "")
                    attrs = hint.get("likely_attributes", [])
                    text = hint.get("likely_text", [])
                    lines.append(f"     - Look for: `<{hint_type}>` ({purpose})")
                    if attrs:
                        lines.append(f"       Likely attributes: {', '.join(attrs)}")
                    if text:
                        lines.append(f"       Likely text: {', '.join(text)}")

                constraints = step.get("constraints", [])
                for constraint in constraints:
                    lines.append(f"     - **CONSTRAINT: {constraint}**")
            lines.append("")

        return "\n".join(lines)

    def _format_password_requirements(self, reqs: dict) -> str:
        if not reqs:
            return "No specific password requirements provided. Generate a strong 16+ character password."

        lines = [
            f"- Minimum length: {reqs.get('min_length', 12)}",
            f"- Maximum length: {reqs.get('max_length', 64)}",
            f"- Requires uppercase: {reqs.get('require_uppercase', True)}",
            f"- Requires lowercase: {reqs.get('require_lowercase', True)}",
            f"- Requires digits: {reqs.get('require_digits', True)}",
            f"- Requires special characters: {reqs.get('require_special', True)}",
        ]
        if reqs.get("allowed_special_chars"):
            lines.append(f"- Allowed special characters: {reqs['allowed_special_chars']}")
        if reqs.get("disallowed_chars"):
            lines.append(f"- Disallowed characters: {reqs['disallowed_chars']}")
        return "\n".join(lines)
