# 交付说明：泥沙公报主输沙期核对服务

交付时间：2026-12-05。工作目录 `/workspace`（git 分支 `main`，基线提交
`edf2616 initial: platform archive`；本次新增/修改均在工作区，未代为提交）。

## 一、已实现的功能（对照需求逐条）

| 需求 | 实现位置 | 状态 |
| --- | --- | --- |
| FastAPI 接口 | `app/main.py`（8 个路由，自动 OpenAPI `/docs`） | 已实现并实测 |
| SQLite 按测站+自然年存逐日输沙量与独立复核年总量 | `app/db.py` 表 `stations / annual_ledgers / daily_ledgers`，主键 `(station_code, year, date)` 与 `(station_code, year)` | 已实现 |
| 均为整吨闭区间；日量非负、年量下限为正 | Pydantic `StrictInt` + 区间校验（`app/schemas.py`）；SQLite `CHECK(value_min>=0)`、`total_min>0`、`*_max>=*_min` | 已实现 |
| 首报列全该年日期，缺测日也填范围 | `POST /api/v1/reports` 强制日期集合与 `year_dates()` 完全一致（平年 365/闰年 366，含 2-29）；缺测日 `is_missing=true` 且仍给 `[min,max]`；种子含 8+6 个缺测日（含 2024-02-29） | 已实现并实测 |
| 填入拟写起止日，用同一套日量满足日区间+年总量区间 | `POST /api/v1/verify-main-period` → `app/solver.py`：区间和闸门 + 5 段线性整数约束精确求解 | 已实现并实测 |
| 累计量在起日/止日**首次**达到或超过年总量 5%/95% | 整数不等式 `20·C_{p-1} < S ≤ 20·C_p`、`20·C_{q-1} < 19S ≤ 20·C_q`（同日起止单独 3 段建模）；利用日量非负保证单调，只查跨越点与前一点 | 已实现，300 组穷举对照验证 |
| 成立返回一套可复算日量 | 响应 `solution.daily[]` 含每日 `interval/value/cumulative/ratio`，并附 `recompute` 四条整数检查；测试与冒烟脚本均独立重算 | 已实现并实测 |
| 不成立提示重核日期 | `feasible:false` + 中文 `message/suggestion` + `diagnostics`（逐约束盒域极值），HTTP 200 | 已实现并实测 |
| 日量与年总量同批更正；找不到符合年总量的日量组合则整批退回 | `POST /api/v1/corrections`：`annual_total` 与 `daily[]` 同批；事务内合并→闸门→提交；失败仅写 `batch_submissions(status=rejected)` 审计，账面与版本不变，HTTP 422 `batch_rejected` | 已实现并实测（含版本不变断言） |
| 更正期间也能查询，每次以同一份已提交账面为准 | 读请求显式快照事务；写批次进程 `RLock` + `BEGIN IMMEDIATE` 串行化，合并在事务内基于最新已提交账面；全局单调 `ledger_version` + `ledger_versions` 审计流；16 并发更正 + 4 并发读线程测试 | 已实现并实测 |
| Docker Compose 启动 | `Dockerfile`（python:3.11-slim，固定依赖）、`docker-compose.yml`（命名卷 `/data`、端口 8000、healthcheck、启动自动幂等播种）、`.dockerignore` | 文件已交付；本沙箱无 Docker 守护进程，未实际 `compose up`（见“未完成/限制”） |
| 附可试跑的 API 请求 | `examples/api_requests.sh`（8 段完整序列，可直接 `bash` 运行）；README 含核心 curl；服务自带 `/docs` | 已实测跑通（exit 0） |
| 交付前对照改动自测并写明功能/结果/未完成项 | `tests/`（316 项）、`scripts/smoke_api.py`（21 项 HTTP 断言）、本文件 | 已完成 |

### 关键设计说明

- **求解器是精确算法而非启发式**：年总量/日区间闸门是 O(n) 区间相交；跨越条件归约为 5 个段和变量上的 6 条线性整数不等式，用“界一致性传播 + 定义域二分回溯”求完备解，再贪心分配回逐日值，最后独立复算。小规模随机实例与 `itertools.product` 穷举结论 300 组完全一致（含起日=止日），60 组 365/366 天大区间压力用例全部毫秒级通过。
- **账面一致性**：每次成功批次分配全局自增版本；更正时该年全部逐日行统一盖新版本；`GET /ledger`、`/verify` 响应都带 `ledger_version`。
- **种子数据为虚构合成数据**：SX01/2025 的 2025-06-05、2025-09-20 与 SX02/2024 的 2024-07-02、2024-09-15 是按 5%/95% 跨越点反推构造的，保证试跑“成立”路径有已知见证；另提供 1 月窗口等“不成立”日期用于演示退回提示。

## 二、实测结果（本环境真实执行记录）

环境：Debian 12（Python 3.11.2）、PyPI 可达；用户目录安装
`fastapi==0.115.6 / uvicorn==0.34.0 / pydantic==2.14.4 / httpx==0.28.1 / pytest==8.3.4`。
本机无 docker/podman/容器 socket、无 sudo，故容器未能在此沙箱内启动；
应用以与容器相同的启动命令（`python -m app.seed && uvicorn app.main:app --workers 1`）
在 `127.0.0.1:8000` 真实运行并完成全部 HTTP 验证。

1. **自动化测试：`python3 -m pytest tests/ -q` → `316 passed`**
   - `tests/test_solver.py` 306 项：300 组随机小实例与穷举 oracle 对照、
     均匀年理论跨越日（2025-01-19 / 2025-12-13）、同日跨越、年总量闸门、
     段和分配完备性、60 组大区间性能/可靠性、种子日期正反场景。
   - `tests/test_api.py` 10 项：健康检查、种子全年日期/缺测/闰年、
     成功核对并在测试内独立重算全部不等式、错误日期提示、404/422 分支、
     首报全日期与严格整数校验、更正批次“坏批 422 且版本不变 → 好批提交版本+1
     → 更正后新旧日期核对结论翻转”、空批次/未知站/跨年日期、
     16 并发更正 + 4 并发读的一致性与不丢更新。
2. **HTTP 端到端冒烟：`python3 scripts/smoke_api.py` → `共 21 项检查，失败 0 项 / SMOKE OK`**
   （在干净种子库与被 curl 示例更正过的库上各跑一次，均 21/21）。
3. **随附试跑脚本：`bash examples/api_requests.sh` → exit 0**，关键真实输出：
   - 健康：`{"status":"ok","ledger_version":2,"station_count":2}`（全新库播种后）。
   - 成立核对 SX01/2025 `2025-06-05~2025-09-20`：
     `feasible=True`，返回 365 日；求解见证 `S=17,756,296 t`；
     起日累计 `912,643`（5.1398%，前一日 `872,643` 对应 `20·C_prev=17,452,860 < S`）；
     止日累计 `16,962,411`（95.5290%，前一日 `16,662,411` 满足
     `20·C_prev=333,248,220 < 19S=337,369,624 ≤ 20·C_at=339,248,220`）；
     `recompute.all_checks_passed=True`。
   - 不成立核对 `2025-01-10~2025-01-20`：`feasible=False /
     crossing_constraints_infeasible`，返回中文重核提示与约束诊断。
   - 矛盾更正（年总量 999,000,000 且 7-15 改 5–8 万）：
     `HTTP 422 error=batch_rejected`，提示日区间和 `[17,638,191, 18,290,990]`
     与年区间无交集；提交前后 `ledger_version` 均为 1，账面未变。
   - 合法同批更正（年区间改 `[17,500,000,18,500,000]` + 2025-01-15 改 `[0,20000]`）：
     `committed=True, new ledger_version=3`（全局版本序列：SX01 首报 v1、
     SX02 首报 v2、本批 v3），`GET /versions` 可见 committed 审计。
   - 自建 `SXDEMO` 均匀 100 t/日首报 `201`（v4），核对
     `2025-01-19~2025-12-13`：`feasible=True, S=36500`。
   - 闰年站 SX02/2024 `2024-07-02~2024-09-15` 经 HTTP 核对：
     `feasible=True, S=9,457,875, daily=366, all_passed=True`。
4. **工程检查**：`python3 -m compileall app scripts tests` 通过；
   `docker-compose.yml` 经 PyYAML 解析且服务/卷/健康检查结构正确；
   `bash -n examples/api_requests.sh` 通过；`/openapi.json` 列出全部 8 条路由。
5. 交付前已将本地试跑库 `data/sediment.db` 重置为干净种子（仅 SX01/SX02，v1/v2）；
   临时启动的 uvicorn 进程已停止。

## 三、未完成项 / 限制（如实说明）

1. **未在本机实际执行 `docker compose build/up`**：该沙箱没有 Docker/Compose
   二进制、没有容器守护进程与 `/var/run/docker.sock`，且当前用户无 sudo。
   因此容器路径只做了静态核对（Dockerfile 指令、Compose YAML、依赖版本均与
   本地实测一致；所用依赖在 Python 3.11 均有 manylinux wheel，无需编译）。
   请在有 Docker 的环境按 README 第 1 节执行 `docker compose up --build`，
   然后 `bash examples/api_requests.sh` 复验；如构建环境无法访问 PyPI/Docker Hub，
   需配置内网镜像或预先拉取 `python:3.11-slim` 与依赖。
2. **未接入真实水文数据**：种子是按跨越点反推的虚构数据，仅用于试跑与自测；
   真实使用时由 `POST /api/v1/reports` 导入首报（或由上游系统直接写库/加导入端点）。
   当前没有批量文件导入（CSV/Excel）端点，也没有鉴权/多用户与操作权限体系
   ——按内网工具定位，未在需求范围内。
3. **部署形态限定单 worker**：SQLite + 进程写锁的一致性设计对应
   `uvicorn --workers 1`（Compose CMD 已固定）。如需多副本/高并发写入，
   应换 PostgreSQL 并把 `db.py` 的连接与锁策略迁移过去；读快照逻辑可保留。
4. **核对结论依赖所提交区间的真实性**：服务保证“在已提交账面的区间内存在
   可复算组合”，但不验证区间本身与原始测验资料的一致性；独立复核年总量由
   录入/更正环节负责（需求中“独立复核”体现为独立的年总量区间字段与同批闸门）。
5. 未做 CI 配置与性能压测（如千级测站/多年份批量）；当前规模为单站单年
   365/366 行，求解为毫秒级，接口为同步 SQLite 访问，满足公报核对的交互场景。
6. 本次工作未创建 git 提交（用户未要求）；所有交付物在工作区未提交状态，
   可按需 `git add` 后提交。

## 四、建议的验收动作（评审方）

```bash
docker compose up --build -d
curl -s http://127.0.0.1:8000/healthz
bash examples/api_requests.sh
# 或不依赖 Docker：
python3 -m pip install -r requirements-dev.txt
python3 -m pytest tests/ -q
DB_PATH=./data/sediment.db python3 -m uvicorn app.main:app --port 8000 &
python3 scripts/smoke_api.py
```
