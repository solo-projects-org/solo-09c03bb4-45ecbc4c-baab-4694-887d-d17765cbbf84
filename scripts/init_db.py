#!/usr/bin/env python3
"""数据库初始化 / 播种 / 重置命令行工具。

用法（在仓库根目录）：
    python -m scripts.init_db init      # 建表（幂等）
    python -m scripts.init_db seed     # 建表并写入合成试跑种子（已存在则跳过）
    python -m scripts.init_db reset    # 删除数据库后重建并播种（危险，仅试跑）
环境变量 DB_PATH 可指定数据库文件，默认 ./data/sediment.db。
"""
from __future__ import annotations

import sys

from app import db, seed
from app.config import get_db_path


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "seed"
    if cmd == "init":
        db.init_db()
        print(f"schema ready at {get_db_path()}")
    elif cmd == "seed":
        done = seed.ensure_seed()
        print(f"seed done at {get_db_path()}; newly seeded: {done or 'none (already present)'}")
    elif cmd == "reset":
        path = get_db_path()
        db.reset_db(path)
        done = seed.ensure_seed(path)
        print(f"reset and seeded {path}; stations: {done}")
    else:
        print(f"unknown command: {cmd} (use init|seed|reset)", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
