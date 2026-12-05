# 泥沙公报主输沙期核对服务（FastAPI + SQLite + Docker Compose）

水文组核对泥沙公报拟写的**主输沙期**：按测站与自然年保存
**逐日输沙量整吨闭区间**和**独立复核的年总量整吨闭区间**；
填入拟写的起止日，服务判断能否用**同一套整数日量**同时满足：

1. 每个日量落在对应日区间内（日量非负）；
2. 全年日量之和落在复核年总量区间内（年量下限为正）；
3. 累计量在**起日首次**达到或超过年总量的 **5%**；
4. 累计量在**止日首次**达到或超过年总量的 **95%**。

成立则返回一套**可逐日复算**的日量（含每日取值、累计量、比例与逐项校验）；
不成立则返回 `feasible:false` 与中文“重核日期”提示及诊断信息。

日量与年总量支持**同批更正**：整批先做“是否存在符合年总量的日量组合”闸门，
不通过则**整批退回**（只留 rejected 审计，账面一行不改）；通过则在一个
SQLite 事务内提交并递增账面版本。更正期间的查询始终读取某一份**已提交账面**
（快照事务 + 写锁串行化）。

**月合计勘误**：账面更正后，对已刊公报的 12 个整吨月合计做勘误。输入测站、
自然年与已刊月表，服务在现行账面的逐日区间与独立核定年总量区间内，求一套
同一整吨日量，使新月表满足——先**最少改动月份**，改动月数相同时再**最小化
各月改动绝对值之和**（字典序精确最优）。试算落草稿并固化所据账面版号；
只有所据版仍是该站年现行版才能确认，换版则 409 提示按新版重算；草稿落库，
**服务重启后规则不变**。同方案重送（含已确认单）幂等返回原勘误号，凭勘误号
可查当时的原数、新数与依据版号。

> 仓库自带的 SX01/SX02 数据是为试跑构造的**虚构合成数据**，不是真实公报数据。

---

## 1. 用 Docker Compose 启动（推荐）

前置：安装 Docker Engine 与 Docker Compose v2。

```bash
# 在仓库根目录（含 docker-compose.yml 的目录）
docker compose up --build -d

# 查看启动日志（容器内会先幂等播种合成种子，再启动 uvicorn）
docker compose logs -f sediment-api

# 健康检查
curl -s http://127.0.0.1:8000/healthz
```

- 服务地址：http://127.0.0.1:8000
- 交互式 OpenAPI 文档：http://127.0.0.1:8000/docs
- SQLite 数据库放在命名卷 `sediment-data` 的 `/data/sediment.db`，
  容器重建后账面与批次审计保留。
- 停止：`docker compose down`（加 `-v` 会同时删除数据卷）。

### 可试跑的 API 请求

```bash
bash examples/api_requests.sh
```

该脚本按顺序演示：健康检查 → 测站列表 → 读取全年账面 →
**成立的核对**（SX01/2025，2025-06-05 ~ 2025-09-20）→
**不成立的核对**（2025-01-10 ~ 2025-01-20）→
矛盾更正整批退回（422、版本不变）→
合法同批更正（年总量 + 单日量）→ 版本审计 → 自建测站首报与核对 →
**月合计勘误**（试算→幂等重送→确认→重复确认→凭号查询→换版 409→列表）。

也可以逐条复制脚本里的 `curl`。下面是最核心的两个调用：

```bash
# 核对拟写主输沙期（成立时返回 365/366 天的可复算日量）
curl -s -X POST http://127.0.0.1:8000/api/v1/verify-main-period \
  -H 'Content-Type: application/json' \
  -d '{"station_code":"SX01","year":2025,"start_date":"2025-06-05","end_date":"2025-09-20"}' \
  | python3 -m json.tool --no-ensure-ascii

# 同批更正（年总量区间 + 若干逐日区间；任一批不满足年总量组合则整批 422 退回）
curl -s -X POST http://127.0.0.1:8000/api/v1/corrections \
  -H 'Content-Type: application/json' \
  -d '{
    "station_code":"SX01","year":2025,
    "note":"复核修订",
    "annual_total":{"min":17500000,"max":18500000},
    "daily":[{"date":"2025-01-15","min":0,"max":20000}]
  }'

# 月合计勘误试算（12 个已刊整吨月合计；返回新月表、改动月份、所据版号、勘误号）
curl -s -X POST http://127.0.0.1:8000/api/v1/errata/trials \
  -H 'Content-Type: application/json' \
  -d '{"station_code":"SX01","year":2025,
       "published_monthly_totals":[196662,200000,120605,146516,212877,2603401,
                                   5632737,5942865,2045139,271951,205084,207228]}'

# 勘误确认（所据账面仍是现行版才出单，换版 409）
curl -s -X POST http://127.0.0.1:8000/api/v1/errata/confirmations \
  -H 'Content-Type: application/json' -d '{"errata_code":"ER-1E0005CA"}'
```

---

## 2. 本地直接运行（不用 Docker）

需要 Python 3.11+：

```bash
python3 -m pip install -r requirements.txt   # 或 pip install --user -r requirements.txt

# 初始化并播种（默认数据库 ./data/sediment.db，可用 DB_PATH 覆盖）
DB_PATH=./data/sediment.db python3 -m scripts.init_db seed

# 启动
DB_PATH=./data/sediment.db python3 -m uvicorn app.main:app \
  --host 0.0.0.0 --port 8000 --workers 1

# 另开终端跑端到端断言（需 pip install -r requirements-dev.txt 中的 httpx）
BASE_URL=http://127.0.0.1:8000 python3 scripts/smoke_api.py
```

重置试跑库：

```bash
DB_PATH=./data/sediment.db python3 -m scripts.init_db reset
```

---

## 3. API 一览（前缀 `/api/v1`）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/healthz` | 健康检查、当前全局账面版本、测站数 |
| GET | `/` | 服务与端点索引 |
| GET | `/docs` | FastAPI 自动生成的交互式文档 |
| GET | `/stations` | 全部测站及其年份、年总量区间、逐日数/缺测数、版本 |
| GET | `/ledger/{station_code}/{year}` | 读取某测站某自然年**整份账面**（全年逐日区间 + 年总量区间 + 版本） |
| POST | `/reports` | **首报**：必须恰好列全该自然年全部日期（平年 365、闰年 366，含 2-29），缺测日也给区间 |
| POST | `/corrections` | **同批更正**：`annual_total` 可选、`daily` 可选（至少一项），按日期合并到已提交账面后整批校验、原子提交或整批退回 |
| POST | `/verify-main-period` | 主输沙期核对（核心） |
| POST | `/errata/trials` | **月合计勘误试算**：输入已刊 12 月合计，返回字典序最优新月表、改动月份、所据版号与见证日量，落 draft 单（新建 201 / 复用或不可行 200） |
| POST | `/errata/confirmations` | **勘误确认**：凭勘误号确认；所据账面仍是现行版才出单，换版返回 409；重复确认幂等 |
| GET | `/errata/{errata_code}` | 凭勘误号查当时的原数、新数、依据版号、状态与见证日量 |
| GET | `/errata?station_code=&year=&limit=` | 勘误单摘要列表 |
| GET | `/versions?station_code=&year=&limit=` | 账面版本/批次审计流（含 committed/rejected 记录） |

### 3.1 首报请求体

```json
{
  "station_code": "SX03",
  "name": "某水文站",
  "region": "某流域",
  "year": 2025,
  "annual_total": {"min": 1000000, "max": 1200000},
  "daily": [
    {"date": "2025-01-01", "min": 12000, "max": 12000, "is_missing": false},
    {"date": "2025-01-02", "min": 0, "max": 30000, "is_missing": true}
  ]
}
```

- 所有吨值必须是**整数**（严格 `StrictInt`，小数/布尔返回 422）；
- 日区间满足 `0 <= min <= max`；年区间满足 `1 <= min <= max`；
- `daily` 必须与该年日历日期集合**完全一致**（不多、不少、不重复、不跨年）；
- 首报同样过“日量区间之和能否与年总量区间相交”的闸门，否则整批退回；
- 测站+年份已存在时返回 409，后续修改请走 `/corrections`。

### 3.2 核对响应（成立时的关键字段）

```json
{
  "feasible": true,
  "station_code": "SX01", "year": 2025,
  "start_date": "2025-06-05", "end_date": "2025-09-20",
  "ledger_version": 1,
  "solution": {
    "annual_total": 17756296,
    "thresholds": {"ceil_5pct_tons": 887815, "ceil_95pct_tons": 16868482},
    "checkpoints": [
      {"point": "start_5pct", "date": "2025-06-05", "day_index": 156,
       "cumulative_before_day": 872643, "cumulative_at_day": 912643,
       "ratio_at_day": 0.051398, "first_crossing_confirmed": true},
      {"point": "end_95pct", "date": "2025-09-20", "day_index": 263,
       "cumulative_before_day": 16662411, "cumulative_at_day": 16962411,
       "ratio_at_day": 0.95529, "first_crossing_confirmed": true}
    ],
    "daily": [
      {"date": "2025-01-01", "day_index": 1, "is_missing": false,
       "interval": [5609, 5609], "value": 5609,
       "cumulative": 5609, "ratio_of_annual": 0.000316, "unit": "t"}
    ]
  },
  "recompute": {
    "sum_of_daily_values": 17756296,
    "all_daily_within_intervals": true,
    "annual_interval_satisfied": true,
    "crossing_checks": [ /* 4 条整数不等式逐项结果与数值 */ ],
    "all_checks_passed": true
  }
}
```

把 `solution.daily[*].value` 按日期相加、累加，即可独立复算
`recompute.crossing_checks` 中的全部条件。

不成立时 HTTP 仍为 200（这是一次“核对结论”而非请求错误）：

```json
{
  "feasible": false,
  "reason_code": "crossing_constraints_infeasible",
  "message": "……不存在一套日量能使……请重核拟写的起止日……",
  "suggestion": "……或通过 /api/v1/corrections 同批更正……",
  "diagnostics": {"segment_domains": [], "constraints": []}
}
```

`reason_code` 取值：`annual_sum_mismatch`（日区间之和与年区间无交集）、
`crossing_constraints_infeasible`（日期跨越条件无可行组合）、
`bad_date_index` 等；书不存在为 HTTP 404，日期格式/顺序/跨年为 422。

### 3.3 更正批次的原子性

- 成功：HTTP 200，`committed:true`、新 `ledger_version`、`applied` 摘要；
  该年全部逐日行统一盖新版本。
- 退回：HTTP 422，`error:"batch_rejected"`，`details` 给出
  `daily_sum_range` 与 `annual_interval`；`batch_submissions` 表留
  `status:"rejected"` 审计，账面与版本不变（可用 `GET /versions` 与
  `GET /ledger/...` 对照）。

### 3.4 月合计勘误（试算 / 确认 / 查询）

**试算请求** `POST /api/v1/errata/trials`：

```json
{
  "station_code": "SX01",
  "year": 2025,
  "published_monthly_totals": [196662, 200000, 120605, 146516, 212877,
                               2603401, 5632737, 5942865, 2045139, 271951,
                               205084, 207228]
}
```

- 必须恰好 12 个**非负整吨**月合计（1~12 月顺序，严格整数，小数/布尔/负数 422）。
- 服务读取该站年**现行账面**，求字典序最优新月表：
  1. 一级目标 `minimize_changed_month_count`（改动月份最少）；
  2. 二级目标 `minimize_sum_of_absolute_monthly_deltas`（改动月数相同时，
     各月改动吨数绝对值之和最小）。
- 新建草稿返回 **201**；同方案重送返回 **200** 且 `reused:true`、原勘误号；
  找不到满足日区间+年总量的月表时返回 **200** + `feasible:false` 与原因
  （这是核对结论而非请求错误，不落勘误单）。

**试算响应（可行）关键字段**：

```json
{
  "feasible": true,
  "errata_code": "ER-1E0005CA",
  "status": "draft",
  "ledger_version": 3,
  "current_ledger_version": 3,
  "ledger_still_current": true,
  "changed_count": 1,
  "total_abs_delta": 28403,
  "annual_total": 17756662,
  "annual_interval": [17500000, 18500000],
  "changed_months": [2],
  "months": [
    {"month": 2, "published_total": 200000, "new_total": 171597,
     "delta": -28403, "changed": true, "reachable_interval": [164403, 171597], "unit": "t"}
  ],
  "new_monthly_totals": [ /* 12 个新月合计 */ ],
  "month_deltas": [ /* 12 个月差 */ ],
  "daily_witness": [ /* 365/366 套同一日量：date/interval/value */ ],
  "objective": {"primary": "minimize_changed_month_count",
                "secondary": "minimize_sum_of_absolute_monthly_deltas",
                "changed_month_count": 1, "sum_abs_delta_tons": 28403},
  "recompute": { "ok": true, "checks": [ /* 逐日区间/月加总/年总量逐项复算 */ ] }
}
```

`daily_witness` 的逐日 `value` 都在所据账面的逐日闭区间内，按月加总恰为
`new_monthly_totals`，全年之和落在核定年总量区间——即**新月表可由同一套整吨
日量加总得出**，可独立复算。

**确认** `POST /api/v1/errata/confirmations`，体 `{"errata_code": "ER-..."}`：

- 仅当勘误单的 `ledger_version` 仍是该站年账面现行版时确认，状态转
  `confirmed`，返回 200；
- 期间该站年发生过同批更正（换版）→ **409 `ledger_version_conflict`**，
  `details` 给出试算版号与现行版号，提示 `retry_trial_on_current_ledger`，
  草稿保留不删；
- 对已确认单重复确认 → 200，`already_confirmed:true`，返回原勘误号。
- 草稿与确认单都持久化在 SQLite，**服务重启后**仍可凭号查询并按同一规则确认。

**查询** `GET /api/v1/errata/{errata_code}` 返回当时的原数
（`published_monthly_totals`）、新数（`new_monthly_totals`）、月差、依据版号
`ledger_version`、现行版号与 `ledger_still_current`、状态及全套见证日量。

> 勘误只固化“原数/新数/所据版号”的单据，**不改动账面本身、不递增
> ledger_version**；账面的修订仍走 `/corrections`。

---

## 4. 数据模型（SQLite）

- `stations(station_code PK, name, region, created_at)`
- `annual_ledgers(station_code, year, total_min>0, total_max>=min, ledger_version,
  committed_at, PK(station_code,year))`
- `daily_ledgers(station_code, year, date, day_index 1..366, is_missing,
  value_min>=0, value_max>=min, ledger_version, PK(station_code,year,date))`
- `ledger_versions(version AUTOINCREMENT, station_code, year,
  kind in initial_report|correction, note, detail, created_at)`
- `batch_submissions(...)`：每次提交（含被退回批次）的原始请求与状态审计。
- `errata(errata_code PK, station_code, year, status in draft|confirmed,
  ledger_version, current_version_at_trial/confirm, scheme_hash,
  published_months, new_months, month_deltas, changed_months, daily_values,
  annual_total/min/max, changed_count, total_abs_delta, request_json,
  created_at, confirmed_at)`：月合计勘误单；唯一索引
  `(station_code, year, ledger_version, scheme_hash)` 保证同方案幂等。
- `meta(current_version)`：全局单调账面版本。

开启 WAL 与 `busy_timeout`；读请求在显式快照事务中读取；写批次在
进程内 `RLock` + `BEGIN IMMEDIATE` 事务中完成合并、闸门与落账。
因此**单 worker** 部署即可保证“每次查询同一份已提交账面”。

---

## 5. 核对算法（`app/solver.py`，纯标准库、精确）

1. 年总量闸门：整数区间之和覆盖 `[Σl_i, Σu_i]`，与 `[A,B]` 相交当且仅当
   `Σl_i <= B 且 Σu_i >= A`。
2. 把全年按检查点切成 5 个连续段（起日=止日时为 3 段）：
   起日前 / 起日当天 / 起止之间 / 止日当天 / 止日后。每段段和仍是整数闭区间。
3. 5%/95% 的“首次跨越”写成 6 条线性整数不等式（系数仅 ±1、±19、±20），
   例如 `20*C_{p-1} < S` 等价于 `S >= 20*X0 + 1`。
4. 用**界一致性传播 + 定义域二分回溯**求精确整数解（二分对定义域完备，
   无解即确无组合）；再把段和用贪心分配回各日。
5. 对返回的完整日量做一次**独立复算**（区间、年总量、四条跨越不等式），
   全部通过才返回。

测试中用 `itertools.product` 穷举小规模实例，与求解器结论 300 组随机对照
（含 p=q 同日情形），结论完全一致；另有 60 组大区间（365/366 天、
单日上限达数百万吨）压力用例，单次求解均为毫秒级。

### 5.1 月合计勘误的字典序优化（`app/errata_solver.py`，纯标准库、精确）

1. 每月可达月合计是整数闭区间 `[L_k, U_k]`（月内日区间之和，区间内每个
   整数都可由日量组合得到）。第 k 月能保持已刊值不改当且仅当
   `p_k ∈ [L_k, U_k]`，这些月份构成候选固定集 F（至多 12 个）。
2. 枚举 F 的全部子集 `2^|F| ≤ 4096`：选定保持不改的月份 T 后，其余月份在
   各自闭区间内自由取值，存在可行月表当且仅当可调月总量区间与年总量区间
   相交（O(12) 区间判断）。取 |T| 最大者即**精确**得到最少改动月份数，
   完备枚举、无启发式。
3. 二级目标在固定 T 后是可分离凸整数分配：从各月离已刊值最近的可行点
   `base_k = clamp(p_k, L_k, U_k)` 出发，把可调月总量补到离无约束最优最近的
   可行点，最小绝对值之和有闭式结论
   `Σ|base−p| + |clamp(Σbase) − Σbase|`，由 `allocate_closest_to_published`
   线性时间构造。枚举所有达到最大 |T| 的子集取二级成本最小者。
4. 月合计用 `solver.assign_slice` 分配回逐日整吨日量，再对完整日量做一次
   **独立复算**（逐日区间、月合计加总、年总量区间、月可达界），全过才返回。

小规模随机实例与独立 `itertools` 穷举 120 组字典序结论完全一致；另含 40 组
365/366 天、百万吨级全年实例，单次求解均在 1 秒内且复算通过。

---

## 6. 自测

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m pytest tests/ -q          # 454 项：求解器穷举对照 + 勘误字典序优化 + API/事务/并发
python3 scripts/smoke_api.py         # 需先启动服务；34 项 HTTP 端到端断言（含勘误全链路）
bash examples/api_requests.sh        # 人工试跑序列（第 9~15 段为勘误试算/确认/查询/换版）
```

实测结果与未完成项见 [DELIVERY.md](DELIVERY.md)。

## 7. 目录

```
app/            FastAPI 应用、SQLite 层、Pydantic 模型、求解器、勘误求解器/服务、合成种子
scripts/        init_db.py（建库/播种/重置）、smoke_api.py（HTTP 自测）
tests/          test_solver.py、test_errata_solver.py（勘误字典序优化）、
                test_api.py、test_errata_api.py（勘误试算/确认/幂等/换版/重启）
examples/       api_requests.sh（可试跑 curl 序列，第 9~15 段为勘误）
Dockerfile      python:3.11-slim + 固定依赖版本，启动前自动播种
docker-compose.yml
requirements.txt / requirements-dev.txt
```
