"""运行配置：数据库路径可用环境变量 DB_PATH 覆盖（容器内挂卷到 /data）。"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = str(BASE_DIR / "data" / "sediment.db")


def get_db_path() -> str:
    return os.environ.get("DB_PATH", DEFAULT_DB_PATH)


API_PREFIX = "/api/v1"
SERVICE_TITLE = "泥沙公报主输沙期核对服务"
SERVICE_VERSION = "1.1.0"
