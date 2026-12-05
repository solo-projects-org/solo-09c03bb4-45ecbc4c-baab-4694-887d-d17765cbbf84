#!/usr/bin/env bash
# 泥沙公报主输沙期核对 —— 可试跑 API 请求序列
#
# 用法：
#   1) 先用 Docker Compose 启动：  docker compose up --build
#      或本地直接启动：            DB_PATH=./data/sediment.db \
#                                   python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
#   2) 运行本脚本：                bash examples/api_requests.sh
#
# 也可以把下面的 curl 逐条复制到终端。默认地址 http://127.0.0.1:8000，
# 可用 BASE_URL=http://host:port bash examples/api_requests.sh 覆盖。
set -u

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
API="${BASE_URL}/api/v1"
PY="${PYTHON:-python3}"

echo "=============================================================="
echo " 泥沙公报主输沙期核对 API 试跑  ->  ${BASE_URL}"
echo "=============================================================="

echo; echo "### 0. 健康检查"
curl -sS "${BASE_URL}/healthz" | "${PY}" -m json.tool --no-ensure-ascii

echo; echo "### 1. 列出测站与已建年份（种子含 SX01/2025 平年、SX02/2024 闰年）"
curl -sS "${API}/stations" | "${PY}" -m json.tool --no-ensure-ascii

echo; echo "### 2. 读取 SX01 / 2025 整份账面（全年 365 个日期，缺测日也有范围）"
curl -sS "${API}/ledger/SX01/2025" \
  | "${PY}" -c 'import sys,json; b=json.load(sys.stdin)["book"]; print("station:",b["station_code"],b["name"]); print("year:",b["year"],"days:",len(b["daily"]),"version:",b["ledger_version"]); print("annual:",b["annual_total"]); print("first 3 days:",b["daily"][:3]); print("missing days:",[d["date"] for d in b["daily"] if d["is_missing"]])'

echo; echo "### 3. 核对【成立】的拟写主输沙期：2025-06-05 ~ 2025-09-20"
echo "    （种子按 5% 首次跨越落在 06-05、95% 首次跨越落在 09-20 构造）"
curl -sS -X POST "${API}/verify-main-period" \
  -H 'Content-Type: application/json' \
  -d '{
    "station_code": "SX01",
    "year": 2025,
    "start_date": "2025-06-05",
    "end_date": "2025-09-20"
  }' > /tmp/verify_ok.json
"${PY}" - <<'PY'
import json
b = json.load(open("/tmp/verify_ok.json"))
print("feasible:", b["feasible"], "| reason:", b.get("reason_code"))
print("message:", b.get("message"))
if b.get("feasible"):
    s = b["solution"]
    print("chosen annual total S =", s["annual_total"], "t")
    print("thresholds:", s["thresholds"])
    for c in s["checkpoints"]:
        print(f"  {c['point']}: {c['date']} (DOY {c['day_index']}) "
              f"C_before={c['cumulative_before_day']} C_at={c['cumulative_at_day']} "
              f"ratio_at={c['ratio_at_day']:.4%}")
    print("daily rows returned:", len(s["daily"]),
          "| first:", s["daily"][0], "| last:", s["daily"][-1])
    print("recompute all passed:", b["recompute"]["all_checks_passed"])
    print("完整可复算日量已保存到 /tmp/verify_ok.json（含每日 value 与 cumulative）")
PY

echo; echo "### 4. 核对【不成立】的拟写日期：2025-01-10 ~ 2025-01-20（1 月不可能承载 5%→95%）"
curl -sS -X POST "${API}/verify-main-period" \
  -H 'Content-Type: application/json' \
  -d '{
    "station_code": "SX01",
    "year": 2025,
    "start_date": "2025-01-10",
    "end_date": "2025-01-20"
  }' | "${PY}" -c 'import sys,json; b=json.load(sys.stdin); print("feasible:",b["feasible"]); print("reason:",b.get("reason_code")); print("message:",b.get("message")); print("suggestion:",b.get("suggestion"))'

echo; echo "### 5. 同批更正【被整批退回】：年总量与日量之和完全矛盾（HTTP 422，账面不变）"
echo "    提交前版本："
curl -sS "${API}/ledger/SX01/2025" | "${PY}" -c 'import sys,json; print("  ledger_version =", json.load(sys.stdin)["book"]["ledger_version"])'
curl -sS -o /tmp/corr_bad.json -w '    HTTP status = %{http_code}\n' -X POST "${API}/corrections" \
  -H 'Content-Type: application/json' \
  -d '{
    "station_code": "SX01",
    "year": 2025,
    "note": "试跑：故意把年总量改成 9.99 亿吨，与日量区间之和矛盾",
    "annual_total": {"min": 999000000, "max": 999000000},
    "daily": [{"date": "2025-07-15", "min": 50000, "max": 80000}]
  }'
"${PY}" -c 'import json; b=json.load(open("/tmp/corr_bad.json")); print("    error:",b.get("error"),"| message:",b.get("message"))'
echo "    退回后版本（应不变）："
curl -sS "${API}/ledger/SX01/2025" | "${PY}" -c 'import sys,json; print("  ledger_version =", json.load(sys.stdin)["book"]["ledger_version"])'

echo; echo "### 6. 同批更正【提交成功】：年总量区间与 2025-01-15 日量区间一起更正"
curl -sS -X POST "${API}/corrections" \
  -H 'Content-Type: application/json' \
  -d '{
    "station_code": "SX01",
    "year": 2025,
    "note": "试跑：复核年总量区间并放宽 1 月 15 日区间",
    "annual_total": {"min": 17500000, "max": 18500000},
    "daily": [{"date": "2025-01-15", "min": 0, "max": 20000, "is_missing": false}]
  }' | "${PY}" -c 'import sys,json; b=json.load(sys.stdin); print("committed:",b.get("committed"),"| new ledger_version:",b.get("ledger_version"),"| applied:",b.get("applied"))'

echo; echo "### 7. 更正期间/之后查询：版本审计流（每次查询都以同一份已提交账面为准）"
curl -sS "${API}/versions?station_code=SX01&year=2025&limit=10" | "${PY}" -c '
import sys, json
b = json.load(sys.stdin)
print("current_version:", b["current_version"])
for v in b["versions"]:
    print("  v%s %-15s %s %s" % (v["version"], v["kind"], v["created_at"], v["note"]))
'

echo; echo "### 8. 自定义首报示例（新测站 SXDEMO，全年 365 天，每天 100 t）"
"${PY}" - <<'PY' > /tmp/report_demo.json
import json
from datetime import date, timedelta
dates=[(date(2025,1,1)+timedelta(days=i)).isoformat() for i in range(365)]
print(json.dumps({
  "station_code":"SXDEMO","name":"演示站（curl 自建）","region":"试跑",
  "year":2025,
  "annual_total":{"min":36500,"max":36500},
  "daily":[{"date":d,"min":100,"max":100} for d in dates]
}, ensure_ascii=False))
PY
curl -sS -o /tmp/report_resp.json -w '    POST /reports HTTP status = %{http_code}\n' \
  -X POST "${API}/reports" -H 'Content-Type: application/json' --data @/tmp/report_demo.json
"${PY}" -c '
import json
b = json.load(open("/tmp/report_resp.json"))
if b.get("ok"):
    print("    created SXDEMO version", b.get("ledger_version"))
else:
    print("    SXDEMO 已存在或未创建：", b.get("error"), b.get("message"))
'
echo "    均匀日量的理论跨越日为 2025-01-19（5%）与 2025-12-13（95%）："
curl -sS -X POST "${API}/verify-main-period" -H 'Content-Type: application/json' \
  -d '{"station_code":"SXDEMO","year":2025,"start_date":"2025-01-19","end_date":"2025-12-13"}' \
  | "${PY}" -c 'import sys,json; b=json.load(sys.stdin); print("    feasible:",b["feasible"],"| S =",b.get("solution",{}).get("annual_total"))'

echo; echo "=============================================================="
echo " 试跑序列结束。完整交互文档见 http://127.0.0.1:8000/docs"
echo "=============================================================="
