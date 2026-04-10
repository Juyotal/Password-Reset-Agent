#!/usr/bin/env python3
"""CLI entry point for the Password Reset Agent."""

from __future__ import annotations

import argparse
import asyncio
import logging
# from msvcrt import kbhit
import os
import sys

from dotenv import load_dotenv

from src.agent import PasswordResetAgent
from src.browser import BrowserManager
from src.credentials import CredentialStore, Credentials
from src.llm_client import LLMClient
from src.prompt_builder import PlatformConfig


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Password Reset Agent — automates password changes across web portals"
    )
    parser.add_argument(
        "--platform",
        required=True,
        help="Path to the platform YAML configuration file",
    )
    parser.add_argument(
        "--bw-item-id",
        required=True,
        help="Bitwarden vault item ID",
    )
    parser.add_argument("--url", help="Override the login URL from the config")
    parser.add_argument("--username", help="Override the username from the config")
    parser.add_argument("--password", help="Override the current password from the config")
    parser.add_argument(
        "--headed",
        action="store_true",
        default=True,
        help="Run browser in headed (visible) mode",
    )
    parser.add_argument(
        "--slow-mo",
        type=int,
        default=0,
        help="Slow down browser actions by N milliseconds (useful for debugging)",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=40,
        help="Maximum number of agent steps before giving up (default: 40)",
    )
    parser.add_argument(
        "--model",
        default="claude-sonnet-4-20250514",
        help="Anthropic model to use (default: claude-sonnet-4-20250514)",
    )
    parser.add_argument(
        "--screenshot-dir",
        default="screenshots",
        help="Directory to save screenshots (default: screenshots/)",
    )
    parser.add_argument(
        "--outlook-bw-item-id",
        help="Bitwarden item ID for O365/Outlook API credentials (required for email OTP)",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        default=False,
        help="Enable verbose (DEBUG) logging",
    )
    return parser.parse_args()


def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)-7s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("anthropic").setLevel(logging.WARNING)


async def main() -> int:
    load_dotenv()
    args = parse_args()
    setup_logging(args.verbose)

    logger = logging.getLogger("main")

    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        logger.error("ANTHROPIC_API_KEY not set. Create a .env file or export it.")
        return 1

    logger.info(f"Loading platform config: {args.platform}")
    config = PlatformConfig.from_yaml(args.platform)

    if args.url:
        config.url = args.url
    if args.username:
        config.credentials_username = args.username
    if args.password:
        config.credentials_password = args.password

    bw_item_id = args.bw_item_id
    credentials_found = False

    if bw_item_id:
        logger.info(f"Fetching credentials from Bitwarden (item: {bw_item_id})")
        config.bitwarden_item_id = bw_item_id
        credential_store = CredentialStore()
        credentials = await credential_store.get_credentials(bw_item_id)
        if not credentials:
            logger.error(f"Failed to retrieve credentials from Bitwarden for item {bw_item_id}")
        else:
            credentials_found = True

        if not config.url:
            config.url = credentials.url

    if not credentials_found:
        if not config.credentials_username or not config.credentials_password:
            logger.error(
                "Credentials not provided. Set bitwarden_item_id in the platform config, "
                "or use --username/--password flags."
            )
            return 1
        credentials = Credentials(
            url=config.url,
            username=config.credentials_username,
            password=config.credentials_password,
        )

    if not config.url:
        logger.error("No URL provided. Use --url flag or set it in the platform config.")
        return 1

    llm_client = LLMClient(api_key=api_key, model=args.model)
    browser = BrowserManager(headless=not args.headed, slow_mo=args.slow_mo)

    agent = PasswordResetAgent(
        llm_client=llm_client,
        browser=browser,
        config=config,
        credentials=credentials,
        max_steps=args.max_steps,
        screenshot_dir=args.screenshot_dir,
        outlook_bw_item_id=args.outlook_bw_item_id,
    )

    logger.info(f"Starting password reset for {config.platform_name}")
    logger.info(f"URL: {config.url}")
    logger.info(f"User: {credentials.username}")
    logger.info(f"Model: {args.model}")
    logger.info(f"Headed: {args.headed}")

    result = await agent.run()

    if result.success:
        logger.info(f"Password reset SUCCEEDED in {result.steps_taken} steps")
        logger.info(f"New password length: {len(result.new_password)}")
        print(f"\n{'='*50}")
        print(f"SUCCESS: Password reset completed!")
        print(f"Platform: {config.platform_name}")
        print(f"Steps taken: {result.steps_taken}")
        print(f"New password: {result.new_password}")
        print(f"{'='*50}\n")
        return 0
    else:
        logger.error(f"Password reset FAILED after {result.steps_taken} steps: {result.message}")
        print(f"\n{'='*50}")
        print(f"FAILED: {result.message}")
        print(f"Steps taken: {result.steps_taken}")
        print(f"{'='*50}\n")
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
