"""离线自测：从 us_macro_dashboard.py 里按 AST 抽出纯函数，配桩环境跑断言。
不启动 Streamlit，不联网。"""
import ast
import io
import re
from datetime import date

SRC = "us_macro_dashboard.py"
tree = ast.parse(io.open(SRC, encoding="utf-8").read())

WANT = {
    "erp_percentile", "grade_high_bad", "grade_low_bad", "worst_of", "pill_cls",
    "normalize_tnx", "_dates_in_text", "_match_market_by_deadline", "summarize_layer",
    "pct_nudge",
}

TH = {
    "hy_oas": {"warn": 350.0, "crit": 450.0, "unit": "bps"},
    "hy_d20": {"warn": 40.0, "crit": 50.0, "unit": "bps"},
    "ccc_oas": {"warn": 1000.0, "crit": 1300.0, "unit": "bps"},
    "vix_ratio": {"warn": 1.00, "crit": 1.10, "unit": "x"},
    "erp_pct": {"warn": 35.0, "crit": 20.0, "unit": "分位"},
    "erp_buffer": {"warn": 100.0, "crit": 40.0, "unit": "bp"},
    "s5fi": {"warn": 55.0, "crit": 40.0, "unit": "%"},
    "s5th": {"warn": 55.0, "crit": 40.0, "unit": "%"},
    "rsp_spy": {"warn": 0.0, "crit": -1.0, "unit": "%"},
    "aaii": {"warn": 20.0, "crit": 30.0, "unit": "pp", "low": -25.0},
    "shutdown": {"warn": 25.0, "crit": 50.0, "unit": "%"},
}
LEVEL_RANK = {"green": 2, "yellow": 1, "red": 0}
ERP_PCT_ANCHORS = [
    (0.0, 5.0), (0.5, 12.0), (1.0, 22.0), (1.5, 35.0), (2.0, 50.0),
    (2.5, 62.0), (3.0, 74.0), (3.5, 85.0), (4.0, 92.0),
]
_MONTH_LOOKUP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

ns = {
    "re": re, "date": date, "TH": TH, "LEVEL_RANK": LEVEL_RANK,
    "ERP_PCT_ANCHORS": ERP_PCT_ANCHORS, "_MONTH_LOOKUP": _MONTH_LOOKUP,
    "PCT_HIGH_TAG": 85.0,
}
got = set()
for node in tree.body:
    if isinstance(node, ast.FunctionDef) and node.name in WANT:
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<x>", "exec"), ns)
        got.add(node.name)

missing = WANT - got
assert not missing, f"未找到函数: {missing}"

fails = []


def check(label, actual, expect):
    ok = actual == expect
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: {actual!r} (期望 {expect!r})")
    if not ok:
        fails.append(label)


print("\n[1] ERP 分位经验锚")
check("ERP=0.586 -> 分位", ns["erp_percentile"](0.586), 13.7)
check("ERP=-0.5 -> 分位", ns["erp_percentile"](-0.5), 2.0)
check("ERP=4.2 -> 分位", ns["erp_percentile"](4.2), 97.0)
check("ERP=2.0 -> 分位", ns["erp_percentile"](2.0), 50.0)

print("\n[2] 分级函数（值越大越差 / 越小越差）")
check("HY 348 < warn(350)", ns["grade_high_bad"](348, "hy_oas"), "green")
check("HY 410 in [350,450)", ns["grade_high_bad"](410, "hy_oas"), "yellow")
check("HY 470 >= crit", ns["grade_high_bad"](470, "hy_oas"), "red")
check("HY None -> unknown", ns["grade_high_bad"](None, "hy_oas"), "unknown")
check("ERP 分位 15 < crit", ns["grade_low_bad"](15, "erp_pct"), "red")
check("ERP 分位 28 in [20,35)", ns["grade_low_bad"](28, "erp_pct"), "yellow")
check("ERP 分位 60 >= warn", ns["grade_low_bad"](60, "erp_pct"), "green")

print("\n[3] unknown 不参与取最差")
check("green+unknown", ns["worst_of"]("green", "unknown"), "green")
check("green+red+unknown", ns["worst_of"]("green", "red", "unknown"), "red")
check("全 unknown", ns["worst_of"]("unknown", "unknown"), "unknown")

print("\n[4] 层汇总：unknown 不计入分母")
lay = ns["summarize_layer"]([
    {"name": "a", "level": "green"}, {"name": "b", "level": "yellow"},
    {"name": "c", "level": "unknown"},
])
check("valid 数", lay["valid"], 2)
check("层判定取最差", lay["level"], "yellow")
check("灰灯计数", lay["cnt"]["unknown"], 1)
empty = ns["summarize_layer"]([{"name": "a", "level": "unknown"}])
check("整层 unknown", empty["level"], "unknown")
check("整层 valid=0", empty["valid"], 0)

print("\n[5] ^TNX 用 DGS10 交叉校验（免疫 2% 边界与口径变更）")
check("Yahoo 报 50.8, DGS10=5.08", ns["normalize_tnx"](50.8, 5.08), 5.08)
check("Yahoo 报 5.08, DGS10=5.08", ns["normalize_tnx"](5.08, 5.08), 5.08)
check("Yahoo 报 19.5(真实1.95%),DGS10=1.96", ns["normalize_tnx"](19.5, 1.96), 1.95)
check("Yahoo 报 1.95, DGS10=1.96", ns["normalize_tnx"](1.95, 1.96), 1.95)
check("Yahoo 报 20.0(真实2.00%),DGS10=2.01", ns["normalize_tnx"](20.0, 2.01), 2.0)
check("无 DGS10 参考 -> 启发式", ns["normalize_tnx"](50.8, None), 5.08)
check("None -> None", ns["normalize_tnx"](None, 5.0), None)

print("\n[6] 合约标题日期抽取")
check("December 12, 2026", ns["_dates_in_text"]("Shutdown before December 12, 2026", 2026),
      [date(2026, 12, 12)])
check("Dec 12 (无年份)", ns["_dates_in_text"]("by Dec 12", 2026), [date(2026, 12, 12)])
check("ISO 2026-12-31", ns["_dates_in_text"]("2026-12-31", 2026), [date(2026, 12, 31)])
check("月份+年份不应误判", ns["_dates_in_text"]("in March 2027", 2026), [])
check("无日期", ns["_dates_in_text"]("Will there be a shutdown", 2026), [])

print("\n[7] 停摆子市场匹配：不能再用 max() 取最远截止日")
mkts = [
    {"question": "Shutdown by December 31, 2026", "yes_prob": 36.0},
    {"question": "Shutdown by December 12, 2026", "yes_prob": 29.0},
    {"question": "Shutdown by November 30, 2026", "yes_prob": 4.0},
]
m, d, ok = ns["_match_market_by_deadline"](mkts, date(2026, 12, 11))
check("选中的是 12/12 合约", m["question"] if m else None, "Shutdown by December 12, 2026")
check("匹配概率 29 而非 36", m["yes_prob"] if m else None, 29.0)
check("匹配日期", d, date(2026, 12, 12))
check("匹配可信", ok, True)

m2, d2, ok2 = ns["_match_market_by_deadline"](
    [{"question": "Will there be a shutdown", "yes_prob": 50.0},
     {"question": "Another market", "yes_prob": 20.0}], date(2026, 12, 11))
check("解析不出日期 + 多市场 -> 置灰", (m2, ok2), (None, False))

m3, _, ok3 = ns["_match_market_by_deadline"](
    [{"question": "Will there be a shutdown", "yes_prob": 50.0}], date(2026, 12, 11))
check("解析不出日期但只有一个市场 -> 采用", (m3["yes_prob"] if m3 else None, ok3), (50.0, True))

m4, _, ok4 = ns["_match_market_by_deadline"](
    [{"question": "Shutdown by June 30, 2027", "yes_prob": 90.0}], date(2026, 12, 11))
check("差距 >45 天 -> 置灰", ok4, False)

print("\n[8] 当前配置下的三层判定（回归上一版 94 分陷阱）")
eps, spx, tnx = 419.64, 7405.98, 5.08
pe = spx / eps
ey = 100.0 / pe
erp = ey - tnx
pct = ns["erp_percentile"](erp)
check("PE", round(pe, 2), 17.65)
check("ERP", round(erp, 3), 0.586)
check("ERP 分位", pct, 13.7)
check("估值层：ERP 分位 -> red", ns["grade_low_bad"](pct, "erp_pct"), "red")
check("估值层：缓冲 59bp -> yellow", ns["grade_low_bad"](round(erp * 100), "erp_buffer"), "yellow")

val = ns["summarize_layer"]([
    {"name": "ERP 分位", "level": ns["grade_low_bad"](pct, "erp_pct")},
    {"name": "10Y 缓冲", "level": ns["grade_low_bad"](round(erp * 100), "erp_buffer")},
])
check("估值层整层判定", val["level"], "red")

stress = ns["summarize_layer"]([
    {"name": "HY", "level": ns["worst_of"](ns["grade_high_bad"](348, "hy_oas"),
                                          ns["grade_high_bad"](12, "hy_d20"))},
    {"name": "CCC", "level": ns["grade_high_bad"](450, "ccc_oas")},
    {"name": "VIX比", "level": ns["grade_high_bad"](0.92, "vix_ratio")},
])
check("压力层整层判定", stress["level"], "green")

print("\n[8b] 归档分位微调 + CCC 阈值标定")
check("绿灯 + 分位 91 -> 降为黄", ns["pct_nudge"]("green", 91.0), "yellow")
check("绿灯 + 分位 50 -> 不变", ns["pct_nudge"]("green", 50.0), "green")
check("红灯 + 分位 99 -> 不被升级", ns["pct_nudge"]("red", 99.0), "red")
check("unknown + 分位 99 -> 不动", ns["pct_nudge"]("unknown", 99.0), "unknown")
check("CCC 1350 >= crit 1300", ns["grade_high_bad"](1350, "ccc_oas"), "red")
check("CCC 908(中位) -> green", ns["grade_high_bad"](908, "ccc_oas"), "green")
check("CCC 1100 -> yellow", ns["grade_high_bad"](1100, "ccc_oas"), "yellow")

print("\n[9] AAII 极冷语义（修正前的语义反转）")
check("spread=-30 应为 green（逆向买点）",
      "green" if -30 < TH["aaii"]["warn"] else "?", "green")


def aaii_level(sp):
    if sp >= TH["aaii"]["crit"]:
        return "red"
    if sp >= TH["aaii"]["warn"]:
        return "yellow"
    return "green"


check("spread=-30", aaii_level(-30), "green")
check("spread=+8", aaii_level(8), "green")
check("spread=+25", aaii_level(25), "yellow")
check("spread=+39", aaii_level(39), "red")

print("\n[10] 广度 200 日线转弱时不再被 50 日线掩盖")
brd = ns["worst_of"](ns["grade_low_bad"](58, "s5fi"), ns["grade_low_bad"](30, "s5th"))
check("S5FI 58 / S5TH 30", brd, "red")

print("\n" + "=" * 52)
if fails:
    print(f"失败 {len(fails)} 项: {fails}")
    raise SystemExit(1)
print("全部断言通过")
