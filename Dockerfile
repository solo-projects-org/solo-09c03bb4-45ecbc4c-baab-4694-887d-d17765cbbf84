FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DB_PATH=/data/sediment.db

WORKDIR /app

# 先装依赖，利用层缓存
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 拷贝应用与运维脚本
COPY app ./app
COPY scripts ./scripts

RUN mkdir -p /data

EXPOSE 8000

# 启动前幂等建表并写入合成试跑种子（已有账面不会被覆盖），随后单 worker 启动 API。
# SQLite + 进程写锁 + 批次事务，单 worker 即可保证批次原子与读快照一致。
CMD ["sh", "-c", "python -m app.seed && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1"]
