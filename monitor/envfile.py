"""Tiny .env reader (KEY=VALUE lines) so local runs don't need exported variables."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict


def load_env_file(path: Path = Path(".env"), apply: bool = False) -> Dict[str, str]:
    """Return KEY=VALUE pairs from `path` merged over os.environ (environment wins).

    With apply=True, missing keys are also set in os.environ.
    """
    values: Dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            values[key.strip()] = val.strip().strip("'\"")
    merged = {**values, **{k: v for k, v in os.environ.items() if k in values or k.startswith("TELEGRAM_")}}
    if apply:
        for k, v in values.items():
            os.environ.setdefault(k, v)
    return merged
