from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import subprocess
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


class BitwardenCLIError(RuntimeError):
    pass


def _run_bw(
    args: list[str],
    session: Optional[str] = None,
    input_data: Optional[str] = None,
) -> str:
    env = os.environ.copy()
    if session:
        env["BW_SESSION"] = session
    result = subprocess.run(
        ["bw", *args],
        capture_output=True,
        text=True,
        env=env,
        input=input_data,
    )
    if result.returncode != 0:
        raise BitwardenCLIError(
            f"bw {' '.join(args)} failed: {result.stderr.strip()}"
        )
    return result.stdout


def _login_from_env() -> str:
    """Authenticate via API key and unlock the vault using env vars.

    Expects BW_CLIENTID, BW_CLIENTSECRET, and BW_PASSWORD to be set.
    Returns a session key suitable for BW_SESSION.
    """
    status = json.loads(_run_bw(["status"]))
    if status.get("status") == "unauthenticated":
        _run_bw(["login", "--apikey"])
    if "BW_PASSWORD" not in os.environ:
        raise BitwardenCLIError("BW_PASSWORD must be set to unlock the vault")
    return _run_bw(["unlock", "--passwordenv", "BW_PASSWORD", "--raw"]).strip()


_SESSION: str = os.environ.get("BW_SESSION") or _login_from_env()


@dataclass
class Credentials:
    url: str
    username: str
    password: str
    totp_secret: Optional[str] = None
    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    tenant_id: Optional[str] = None


class CredentialStore:
    """Bitwarden CLI-backed credential store."""

    def get_credentials_sync(self, bw_item_id: str) -> Optional[Credentials]:
        output = _run_bw(["get", "item", bw_item_id], _SESSION)
        item = json.loads(output)
        login = item.get("login") or {}
        uris = login.get("uris") or []
        url = uris[0].get("uri", "") if uris else ""
        fields = {
            f.get("name"): f.get("value")
            for f in (item.get("fields") or [])
            if f.get("name")
        }
        return Credentials(
            url=url,
            username=login.get("username") or "",
            password=login.get("password") or "",
            totp_secret=login.get("totp"),
            client_id=fields.get("client_id"),
            client_secret=fields.get("client_secret"),
            tenant_id=fields.get("tenant_id"),
        )

    async def get_credentials(self, bw_item_id: str) -> Optional[Credentials]:
        return await asyncio.to_thread(self.get_credentials_sync, bw_item_id)

    async def update_password(self, bw_item_id: str, new_password: str) -> bool:
        try:
            output = await asyncio.to_thread(
                _run_bw, ["get", "item", bw_item_id], _SESSION
            )
            item = json.loads(output)
            login = item.get("login") or {}
            login["password"] = new_password
            item["login"] = login
            encoded = base64.b64encode(json.dumps(item).encode()).decode()
            await asyncio.to_thread(
                _run_bw, ["edit", "item", bw_item_id, encoded], _SESSION
            )
            return True
        except Exception as e:
            logger.exception(f"Failed to update password for {bw_item_id}: {e}")
            return False


if __name__ == "__main__":
    credential = asyncio.run(
        CredentialStore().get_credentials("e03155dd-eae2-4843-99d3-b156014d69f1")
    )
    print(credential)
