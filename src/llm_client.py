from __future__ import annotations

import json
import logging
from typing import Any, Optional

from anthropic import Anthropic

logger = logging.getLogger(__name__)


class LLMClient:
    """Wrapper around the Anthropic API for the password reset agent."""

    def __init__(
        self,
        api_key: str,
        model: str = "claude-sonnet-4-20250514",
        max_tokens: int = 4096,
    ):
        self.client = Anthropic(api_key=api_key)
        self.model = model
        self.max_tokens = max_tokens
        self._conversation_history: list[dict[str, Any]] = []

    def reset_conversation(self) -> None:
        self._conversation_history = []

    def query(
        self,
        system_prompt: str,
        user_message: str,
        expect_json: bool = True,
    ) -> dict[str, Any] | str:
        """Send a message and get a response, maintaining conversation history."""
        self._conversation_history.append({
            "role": "user",
            "content": user_message,
        })

        response = self.client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system_prompt,
            messages=self._conversation_history,
        )

        assistant_text = response.content[0].text

        self._conversation_history.append({
            "role": "assistant",
            "content": assistant_text,
        })

        logger.debug(f"LLM response ({response.usage.input_tokens}in/{response.usage.output_tokens}out): {assistant_text[:200]}...")

        if expect_json:
            return self._extract_json(assistant_text)

        return assistant_text

    def _extract_json(self, text: str) -> dict[str, Any]:
        """Extract JSON from the LLM response, handling markdown code fences."""
        cleaned = text.strip()

        if cleaned.startswith("```"):
            lines = cleaned.split("\n")
            lines = lines[1:]  # remove opening fence
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            cleaned = "\n".join(lines)

        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass

        # Try to find JSON object in the text
        start = cleaned.find("{")
        end = cleaned.rfind("}") + 1
        if start != -1 and end > start:
            try:
                return json.loads(cleaned[start:end])
            except json.JSONDecodeError:
                pass

        # Try to find JSON array — wrap it in the expected dict format
        start = cleaned.find("[")
        end = cleaned.rfind("]") + 1
        if start != -1 and end > start:
            try:
                arr = json.loads(cleaned[start:end])
                if isinstance(arr, list):
                    logger.warning("LLM returned a bare JSON array, wrapping in expected format")
                    return {"reasoning": "No reasoning provided", "actions": arr}
                return arr
            except json.JSONDecodeError:
                pass

        logger.error(f"Failed to parse JSON from LLM response: {text[:300]}")
        raise ValueError(f"Could not extract valid JSON from LLM response")

    def trim_history(self, keep_last: int = 10) -> None:
        """Keep conversation history manageable to avoid token limits."""
        if len(self._conversation_history) > keep_last * 2:
            self._conversation_history = self._conversation_history[-(keep_last * 2):]
            logger.info(f"Trimmed conversation history to last {keep_last} exchanges")
