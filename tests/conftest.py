import gzip
from datetime import datetime
from pathlib import Path

import pytest

from monitor.config import IST, load_config

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def cfg():
    return load_config(ROOT / "config.yaml")


@pytest.fixture
def fixture_html():
    def _read(name: str) -> str:
        with gzip.open(FIXTURES / name, "rt", encoding="utf-8") as fh:
            return fh.read()

    return _read


def ist(y, mo, d, h=12, mi=0, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=IST)
