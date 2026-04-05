from __future__ import annotations

import logging
import secrets
import string
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

DEFAULT_SPECIAL = "!@#$%^&*()-_=+[]{}|;:,.<>?"


@dataclass
class PasswordRequirements:
    min_length: int = 16
    max_length: int = 64
    require_uppercase: bool = True
    require_lowercase: bool = True
    require_digits: bool = True
    require_special: bool = True
    allowed_special_chars: str = DEFAULT_SPECIAL
    disallowed_chars: str = ""
    no_reuse_last: int = 0

    @classmethod
    def from_dict(cls, data: dict) -> PasswordRequirements:
        return cls(
            min_length=data.get("min_length", 16),
            max_length=data.get("max_length", 64),
            require_uppercase=data.get("require_uppercase", True),
            require_lowercase=data.get("require_lowercase", True),
            require_digits=data.get("require_digits", True),
            require_special=data.get("require_special", True),
            allowed_special_chars=data.get("allowed_special_chars", DEFAULT_SPECIAL),
            disallowed_chars=data.get("disallowed_chars", ""),
            no_reuse_last=data.get("no_reuse_last", 0),
        )


class PasswordGenerator:

    def generate(self, requirements: PasswordRequirements) -> str:
        length = max(requirements.min_length, 16)
        length = min(length, requirements.max_length)

        upper = string.ascii_uppercase
        lower = string.ascii_lowercase
        digits = string.digits
        special = requirements.allowed_special_chars

        if requirements.disallowed_chars:
            disallowed = set(requirements.disallowed_chars)
            upper = "".join(c for c in upper if c not in disallowed)
            lower = "".join(c for c in lower if c not in disallowed)
            digits = "".join(c for c in digits if c not in disallowed)
            special = "".join(c for c in special if c not in disallowed)

        guaranteed: list[str] = []
        pool_chars = ""

        if requirements.require_uppercase and upper:
            guaranteed.append(secrets.choice(upper))
            pool_chars += upper
        if requirements.require_lowercase and lower:
            guaranteed.append(secrets.choice(lower))
            pool_chars += lower
        if requirements.require_digits and digits:
            guaranteed.append(secrets.choice(digits))
            pool_chars += digits
        if requirements.require_special and special:
            guaranteed.append(secrets.choice(special))
            pool_chars += special

        if not pool_chars:
            pool_chars = string.ascii_letters + string.digits

        remaining = length - len(guaranteed)
        password_chars = guaranteed + [secrets.choice(pool_chars) for _ in range(remaining)]

        shuffled = list(password_chars)
        secrets.SystemRandom().shuffle(shuffled)
        password = "".join(shuffled)

        if not self.validate(password, requirements):
            logger.warning("Generated password failed validation, retrying...")
            return self.generate(requirements)

        logger.info(f"Generated password of length {len(password)}")
        return password

    def validate(self, password: str, requirements: PasswordRequirements) -> bool:
        if len(password) < requirements.min_length:
            return False
        if len(password) > requirements.max_length:
            return False
        if requirements.require_uppercase and not any(c.isupper() for c in password):
            return False
        if requirements.require_lowercase and not any(c.islower() for c in password):
            return False
        if requirements.require_digits and not any(c.isdigit() for c in password):
            return False
        if requirements.require_special and not any(c in requirements.allowed_special_chars for c in password):
            return False
        if requirements.disallowed_chars and any(c in requirements.disallowed_chars for c in password):
            return False
        return True
