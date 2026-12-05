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
  | "${PY}" -c 'import sys,json; b=json.load(sys.stdin); print("    feasible:",b.get("feasible"),"| S =",b.get("solution",{}).get("annual_total"))'

echo; echo "### 9. 月合计勘误【试算】：先用核对接口的见证日量按月加总，造一份可实现的已刊 12 月合计"
# 取 SX01/2025 一套见证日量，按月汇总成 12 个整吨月合计作为“已刊数”。
curl -sS -X POST "${API}/verify-main-period" -H 'Content-Type: application/json' \
  -d '{"station_code":"SX01","year":2025,"start_date":"2025-06-05","end_date":"2025-09-20"}' \
  > /tmp/verify_for_errata.json
"${PY}" - <<'PY' > /tmp/errata_trial_req.json
import json
b = json.load(open("/tmp/verify_for_errata.json"))
monthly = [0] * 12
for d in b["solution"]["daily"]:
    monthly[int(d["date"][5:7]) - 1] += d["value"]
# 故意把 2 月已刊值抬高到超过该月可达上限，制造一个必须勘误的月份
# （2 月可达上限约 17.16 万吨，取 20 万吨必然越界，求解器须改回区间内）。
monthly[1] = 200000
print(json.dumps({"station_code": "SX01", "year": 2025,
                  "published_monthly_totals": monthly}, ensure_ascii=False))
PY
echo "    试算请求（已刊 12 月合计，2 月设为 20 万吨、超出其可达上限）："
"${PY}" -c 'import json;print("   ", json.load(open("/tmp/errata_trial_req.json"))["published_monthly_totals"])'
curl -sS -o /tmp/errata_trial_resp.json -w '    POST /errata/trials HTTP status = %{http_code}\n' \
  -X POST "${API}/errata/trials" -H 'Content-Type: application/json' \
  --data @/tmp/errata_trial_req.json
"${PY}" - <<'PY'
import json
b = json.load(open("/tmp/errata_trial_resp.json"))
print("    feasible:", b.get("feasible"), "| reused:", b.get("reused"))
print("    勘误号:", b.get("errata_code"), "| 状态:", b.get("status"))
print("    所据账面版号:", b.get("ledger_version"),
      "| 现行版号:", b.get("current_ledger_version"),
      "| 仍现行:", b.get("ledger_still_current"))
print("    目标:", b.get("objective"))
print("    改动月份(1基):", b.get("changed_months"),
      "| 改动月数:", b.get("changed_count"),
      "| |Δ|合计(吨):", b.get("total_abs_delta"))
for m in b.get("months", []):
    if m["changed"]:
        print(f"      {m['month']}月: 已刊 {m['published_total']} -> 新 {m['new_total']} "
              f"(Δ={m['delta']}, 可达 {m['reachable_interval']})")
print("    全年合计:", b.get("annual_total"), "| 年区间:", b.get("annual_interval"))
print("    复算通过:", b.get("recompute", {}).get("ok"))
PY

echo; echo "### 10. 同一方案重送试算（幂等：返回原勘误号，HTTP 200）"
curl -sS -o /tmp/errata_trial_resp2.json -w '    HTTP status = %{http_code}\n' \
  -X POST "${API}/errata/trials" -H 'Content-Type: application/json' \
  --data @/tmp/errata_trial_req.json
"${PY}" -c 'import json;b=json.load(open("/tmp/errata_trial_resp2.json"));print("    reused:",b.get("reused"),"| 同一勘误号:",b.get("errata_code"))'

echo; echo "### 11. 月合计勘误【确认】：所据账面仍是现行版才出勘误单"
ERRATA_CODE="$("${PY}" -c 'import json;print(json.load(open("/tmp/errata_trial_resp.json"))["errata_code"])')"
echo "    确认勘误号: ${ERRATA_CODE}"
curl -sS -o /tmp/errata_confirm_resp.json -w '    POST /errata/confirmations HTTP status = %{http_code}\n' \
  -X POST "${API}/errata/confirmations" -H 'Content-Type: application/json' \
  -d "{\"errata_code\":\"${ERRATA_CODE}\"}"
"${PY}" -c 'import json;b=json.load(open("/tmp/errata_confirm_resp.json"));print("    状态:",b.get("status"),"| 确认时间:",b.get("confirmed_at"),"| 仍现行:",b.get("ledger_still_current"))'

echo; echo "### 12. 重复确认同一勘误号（幂等：返回原勘误号）"
curl -sS -X POST "${API}/errata/confirmations" -H 'Content-Type: application/json' \
  -d "{\"errata_code\":\"${ERRATA_CODE}\"}" \
  | "${PY}" -c 'import sys,json;b=json.load(sys.stdin);print("    already_confirmed:",b.get("already_confirmed"),"| 勘误号:",b.get("errata_code"))'

echo; echo "### 13. 凭勘误号查询：当时的原数、新数与依据版号"
curl -sS "${API}/errata/${ERRATA_CODE}" > /tmp/errata_detail.json
"${PY}" - <<'PY'
import json
b = json.load(open("/tmp/errata_detail.json"))
print("    勘误号:", b["errata_code"], "| 状态:", b["status"])
print("    依据版号:", b["ledger_version"], "| 现行版号:", b["current_ledger_version"])
print("    原数月表:", b["published_monthly_totals"])
print("    新月表  :", b["new_monthly_totals"])
print("    月差    :", b["month_deltas"])
print("    见证日量条数:", len(b["daily_witness"]), "（逐日 value 与账面区间）")
PY

echo; echo "### 14. 换版后确认旧草稿会被拒（409，提示按新版重算）"
# 先造一张草稿（用一份新的已刊月表），再用同批更正让 SX01/2025 换版。
"${PY}" - <<'PY' > /tmp/errata_draft_req.json
import json
monthly = json.load(open("/tmp/errata_trial_req.json"))["published_monthly_totals"]
monthly = list(monthly); monthly[0] += 1200  # 改变方案，得到一张新草稿
print(json.dumps({"station_code": "SX01", "year": 2025,
                  "published_monthly_totals": monthly}, ensure_ascii=False))
PY
DRAFT_CODE="$(curl -sS -X POST "${API}/errata/trials" -H 'Content-Type: application/json' \
  --data @/tmp/errata_draft_req.json | "${PY}" -c 'import sys,json;print(json.load(sys.stdin)["errata_code"])')"
echo "    新草稿勘误号: ${DRAFT_CODE}（所据换版前的账面）"
curl -sS -o /dev/null -X POST "${API}/corrections" -H 'Content-Type: application/json' \
  -d '{"station_code":"SX01","year":2025,"note":"勘误示例：触发账面换版",
       "daily":[{"date":"2025-04-01","min":0,"max":30000,"is_missing":true}]}'
echo "    已提交同批更正，账面换版；现在确认旧草稿："
curl -sS -o /tmp/errata_stale_resp.json -w '    HTTP status = %{http_code}\n' \
  -X POST "${API}/errata/confirmations" -H 'Content-Type: application/json' \
  -d "{\"errata_code\":\"${DRAFT_CODE}\"}"
"${PY}" -c 'import json;b=json.load(open("/tmp/errata_stale_resp.json"));print("    error:",b.get("error"));print("   ",b.get("message"));print("    details:",b.get("details"))'

echo; echo "### 15. 勘误单列表"
curl -sS "${API}/errata?station_code=SX01&year=2025&limit=10" \
  | "${PY}" -c 'import sys,json;b=json.load(sys.stdin);print("    共",b["count"],"张:");[print("     ",e["errata_code"],e["status"],"改",e["changed_count"],"月") for e in b["errata"]]'

echo; echo "=============================================================="
echo " 试跑序列结束。完整交互文档见 http://127.0.0.1:8000/docs"
echo "=============================================================="
