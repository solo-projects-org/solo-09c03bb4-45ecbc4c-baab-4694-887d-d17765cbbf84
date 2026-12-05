"""pytest 公共夹具：每个测试会话使用独立临时 SQLite 库。"""
import os
import pathlib
import tempfile

_TMP_DIR = pathlib.Path(tempfile.mkdtemp(prefix="sediment-pytest-"))
os.environ["DB_PATH"] = str(_TMP_DIR / "test_sediment.db")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c
