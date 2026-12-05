# 交付说明：泥沙公报主输沙期核对服务（含月合计勘误）

交付时间：2026-12-05。工作目录 `/workspace`（git 分支 `main`，基线提交
`f90de7c initial: platform archive`；本次新增/修改均在工作区，未代为提交）。

本次在既有“主输沙期核对 + 同批更正”平台上**新增月合计勘误能力**，
原有 316 项测试全部保持通过，新增 138 项勘误测试（合计 **454 项通过**）。

## 〇、本次新增的勘误需求与实现对照

| 需求 | 实现位置 | 状态 |
| --- | --- | --- |
| 勘误 API：输入测站、自然年、已刊 12 个整吨月合计，返回新月表、需改月份、试算所据账面版号 | `POST /api/v1/errata/trials`（`app/main.py` → `app/errata_service.py`） | 已实现并实测 |
| 新月表须能由**同一套整吨日量**加总得出 | 求解器按月可达闭区间选月合计，再用 `solver.assign_slice` 分配回逐日；响应 `daily_witness` 即同一套日量，`recompute` 独立复算月加总 | 已实现并实测 |
| 日量落在所据账面逐日区间内；全年之和落在独立核定年总量区间内 | `errata_solver.verify_errata` 四条独立检查（逐日区间/月加总/年总量/月可达界） | 已实现，120 组穷举对照 + 40 组全年实例 |
| 先最少改动月份，再最小化各月改动绝对值之和 | `app/errata_solver.py` 字典序精确优化（子集枚举 + 凸分配闭式解） | 已实现，穷举 oracle 对照一致 |
| 首次确认只有所据账面仍是该站年现行版才能生成勘误单，换版提示重算 | `POST /errata/confirmations`：比对 `book.ledger_version` 与单据 `ledger_version`，不符返回 409 `ledger_version_conflict` | 已实现并实测 |
| 试算后即使服务重启也按此规则确认 | 草稿/确认单持久化于 SQLite `errata` 表；真实杀进程重启后草稿仍在且可确认（实测） | 已实现并实测 |
| 凭勘误号查当时原数、新数、依据版号 | `GET /api/v1/errata/{code}` | 已实现并实测 |
| 重送已确认的同一方案仍返回原勘误号 | 唯一索引 `(station_code,year,ledger_version,scheme_hash)` + 试算/确认双侧幂等 | 已实现并实测 |
| Docker Compose 启动 | 沿用既有 `Dockerfile`/`docker-compose.yml`（镜像版本号升到 1.1.0；新表 `CREATE TABLE IF NOT EXISTS` 对旧数据卷幂等迁移） | 文件已交付；沙箱无 Docker，见限制节 |
| 附试算和确认的 API 请求 | `examples/api_requests.sh` 新增第 9~15 段；`scripts/smoke_api.py` 新增 13 项勘误断言 | 已实测跑通 |

### 勘误关键设计

- **精确而非启发式**：每月可达月合计是整数闭区间；“能保持已刊值不改”当且仅当
  `p_k ∈ [L_k,U_k]`。枚举候选固定月的全部子集（≤2^12=4096），用 O(12)
  区间相交判断可行性，取最大固定子集即精确最少改动；二级目标是可分离凸整数
  分配，从 `clamp(p_k,L_k,U_k)` 出发有闭式最小绝对值之和，
  `allocate_closest_to_published` 线性时间构造。小规模随机实例与独立
  `itertools` 穷举 120 组字典序结论完全一致。
- **单据与账面解耦**：勘误只固化“原数/新数/所据版号/见证日量”，**不改账面、
  不递增 ledger_version**；账面修订仍走 `/corrections`。确认规则完全基于
  持久化版号，因此重启后行为不变。
- **幂等指纹**：`scheme_hash = sha256(站,年,所据版号,已刊12月表)`，配合唯一索引，
  同方案重送（草稿或已确认）返回同一勘误号；换版后因版号不同会生成新单据。

---

## 一、已实现的功能（对照原始平台需求逐条）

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

1. **自动化测试：`python3 -m pytest tests/ -q` → `454 passed`**
   - `tests/test_solver.py` 306 项：原始主输沙期求解器穷举对照、理论跨越日、
     同日跨越、闸门、段和分配、大区间性能、种子正反场景（全部保持通过）。
   - `tests/test_api.py` 10 项：原始接口/原子性/16 并发更正一致性（全部保持通过）。
   - `tests/test_errata_solver.py` 126 项：勘误字典序优化的 120 组穷举 oracle
     对照、手算最少改动/二级目标/零改动用例、闭式分配、年闸门、平年 365/
     闰年 366 全年规模与毫秒级性能。
   - `tests/test_errata_api.py` 12 项：试算零改动确认查询、试算/确认双侧幂等、
     换版 409 后按新版重算、草稿跨 TestClient（重启）存活、越界已刊强制改月、
     固定账面唯一月表、不可行透传不落单、严格整数/负数/404 校验。
2. **HTTP 端到端冒烟：`python3 scripts/smoke_api.py` → `共 34 项检查，失败 0 项 / SMOKE OK`**
   （原 21 项 + 勘误全链路 13 项：试算、见证日量复算、幂等重送、确认、重复
   确认、凭号查询、换版 409、被拒草稿保留）。
3. **随附试跑脚本：`bash examples/api_requests.sh` → exit 0**，勘误段实测：
   - 试算把 2 月已刊 200000 t（超该月可达上限 171597）勘误为 171597，
     **只改 1 个月、|Δ|=28403**（字典序最优），全年 17,756,662 ∈
     [17,500,000, 18,500,000]，`recompute.ok=true`，返回勘误号与所据版号。
   - 同方案重送 → HTTP 200 `reused=true` 同一勘误号；确认 → `confirmed`；
     重复确认 → `already_confirmed=true` 原号；凭号可查原数/新数/版号。
   - 换版后确认旧草稿 → **HTTP 409 `ledger_version_conflict`**，明细给出
     试算版号 3 与现行版号 5、`action=retry_trial_on_current_ledger`。
4. **真实进程重启持久化**：建草稿后 `kill` uvicorn 进程再重新启动，
   `GET /errata/{code}` 仍返回该草稿（status=draft、版号不变），随后确认成功；
   证明“试算后即使服务重启也按版号规则确认”。
5. **旧库增量迁移**：对缺 `errata` 表的既有库执行 `init_db`，幂等新建勘误表
   与两个索引，原有 731 行逐日数据与版本号完整保留。
6. **工程检查**：`python3 -m compileall app scripts tests` 通过；
   `bash -n examples/api_requests.sh` 通过；`/openapi.json` 与根索引列出
   全部 4 条勘误路由；454 项测试无回归。
7. 交付前将本地试跑库 `data/sediment.db` 重置为干净种子；临时 uvicorn 进程已停止。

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
   365/366 行，勘误子集枚举上限 4096、求解毫秒级，接口为同步 SQLite 访问，
   满足公报核对的交互场景。
6. **勘误优化的确定性裁决**：字典序只规定到“最少改动月数 + 最小绝对值之和”，
   同级下若存在多个等优月表，求解器再按“改动月份下标集合更小”做确定性选择，
   保证同一输入永远返回同一结果（便于幂等与复核）；该第三裁决键是实现约定，
   不属于需求强制项。
7. 本次工作未创建 git 提交（用户未要求）；所有交付物在工作区未提交状态，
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
