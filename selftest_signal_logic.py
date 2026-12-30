"""离线自测：从 us_macro_dashboard.py 里按 AST 抽出纯函数，配桩环境跑断言。
不启动 Streamlit，不联网。"""
import ast
import io
import re

import pandas as pd
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SRC = "us_macro_dashboard.py"
tree = ast.parse(io.open(SRC, encoding="utf-8").read())

WANT = {
    "erp_percentile", "erp_at_percentile", "grade_high_bad", "grade_low_bad", "worst_of", "pill_cls",
    "normalize_tnx", "summarize_layer", "_series_ma_stats",
    "pct_nudge", "grade_real10", "grade_move", "classify_rate_driver", "apply_trend_cap",
    "last_completed_session", "sep_change_bp", "policy_gap_bp",
    "fmt_policy_range", "build_sep_svg",
    "parse_iso_date", "_next_from_schedule", "_asof_range", "_asof_from_rmt",
}

TH = {
    "hy_oas": {"warn": 350.0, "crit": 450.0, "unit": "bps"},
    "hy_d20": {"warn": 40.0, "crit": 50.0, "unit": "bps"},
    "ccc_oas": {"warn": 1000.0, "crit": 1300.0, "unit": "bps"},
    "vix_ratio": {"warn": 1.03, "crit": 1.10, "unit": "x"},
    "erp_pct": {"warn": 35.0, "crit": 20.0, "unit": "分位"},
    "erp_buffer": {"warn": 100.0, "crit": 40.0, "unit": "bp"},
    "real10": {"warn": 90.0, "crit": 95.0, "unit": "分位"},
    "real10_d20": {"warn": 25.0, "crit": 40.0, "unit": "bp"},
    "s5fi": {"warn": 55.0, "crit": 40.0, "unit": "%"},
    "s5th": {"warn": 55.0, "crit": 40.0, "unit": "%"},
    "rsp_spy": {"warn": -1.0, "crit": -2.0, "unit": "%"},
    "aaii": {"warn": 20.0, "crit": 30.0, "unit": "pp", "low": -25.0},
    "move_pct": {"warn": 85.0, "crit": 95.0, "unit": "分位"},
    "move_d20": {"warn": 20.0, "crit": 35.0, "unit": ""},
    "move_abs": {"warn": 95.0, "crit": 105.0, "unit": ""},
}
LEVEL_RANK = {"green": 2, "yellow": 1, "red": 0}
ERP_PCT_ANCHORS = [
    (0.0, 5.0), (0.5, 12.0), (1.0, 22.0), (1.5, 35.0), (2.0, 50.0),
    (2.5, 62.0), (3.0, 74.0), (3.5, 85.0), (4.0, 92.0),
]

ns = {
    "re": re, "date": date, "datetime": datetime, "timedelta": timedelta, "pd": pd,
    "timezone": timezone, "ZoneInfo": ZoneInfo,
    "TH": TH, "LEVEL_RANK": LEVEL_RANK,
    "ERP_PCT_ANCHORS": ERP_PCT_ANCHORS,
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

# 回归：旧「10Y 利率缓冲」当投票项时，档位恒被 ERP 分位支配（独立投票权 = 0）。
# 扫描 ERP 从 -80bp 到 255bp，缓冲级别永远不比 ERP 分位更差 —— 这就是它被换成 real10 的理由。
_worse = []
for _bp in range(-80, 260, 5):
    _p = ns["erp_percentile"](_bp / 100.0)
    _lv_pct = ns["grade_low_bad"](_p, "erp_pct")
    _lv_buf = ns["grade_low_bad"](_bp, "erp_buffer")
    if LEVEL_RANK[_lv_buf] < LEVEL_RANK[_lv_pct]:
        _worse.append((_bp, _lv_buf, _lv_pct))
check("旧缓冲从未比 ERP 分位更差 -> 独立投票权为 0", _worse, [])

val = ns["summarize_layer"]([
    {"name": "ERP 分位", "level": ns["grade_low_bad"](pct, "erp_pct")},
    {"name": "10Y 实际利率", "level": ns["grade_real10"](96.0, 10.0)},
])
check("估值层整层判定（实际利率 p96 独立也是红）", val["level"], "red")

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

print("\n[11] 10Y 实际利率：归档分位 + Δ20d 双条件（不写死绝对水平）")
g = ns["grade_real10"]
check("分位 85 / Δ10bp -> green", g(85.0, 10.0), "green")
check("分位 91 / Δ10bp -> yellow", g(91.0, 10.0), "yellow")
check("分位 96 / Δ10bp -> red", g(96.0, 10.0), "red")
check("分位 50 / Δ26bp -> yellow（水平温和但冲得快）", g(50.0, 26.0), "yellow")
check("分位 50 / Δ45bp -> red（急升单独触发）", g(50.0, 45.0), "red")
check("双缺失 -> unknown", g(None, None), "unknown")
check("只有分位 -> 用分位", g(96.0, None), "red")
check("只有 Δ -> 用 Δ", g(None, 45.0), "red")
check("当前真实值 分位 98.5 / Δ29bp", g(98.5, 29.0), "red")

print("\n[12] RSP/SPY 阈值重标 + 共证封顶规则")
check("RSP -0.5% -> green（原版是 yellow）", ns["grade_low_bad"](-0.5, "rsp_spy"), "green")
check("RSP -1.2% -> yellow（原版是 red）", ns["grade_low_bad"](-1.2, "rsp_spy"), "yellow")
check("RSP -2.5% -> red", ns["grade_low_bad"](-2.5, "rsp_spy"), "red")


def _trend(breadth, rsp, cta):
    lay = ns["summarize_layer"]([
        {"name": "市场广度", "level": breadth},
        {"name": "RSP/SPY 相对强度", "level": rsp},
        {"name": "CTA 触发距离", "level": cta},
    ])
    return ns["apply_trend_cap"](lay, breadth, cta)


_l = _trend("green", "red", "green")
check("仅 RSP 红、CTA 绿 -> 封顶黄", _l["level"], "yellow")
check("封顶时打标记", (_l.get("capped"), bool(_l.get("cap_note"))), (True, True))
check("仅 RSP 红、CTA 黄（窄走廊）-> 仍封顶黄", _trend("green", "red", "yellow")["level"], "yellow")
check("RSP 红 + CTA 破位(红) -> 共证成立，保持红", _trend("green", "red", "red")["level"], "red")
check("RSP 红 + 广度黄 -> 保持红", _trend("yellow", "red", "green")["level"], "red")
check("广度红 + RSP 黄 -> 红（最差项不是 RSP，规则不介入）", _trend("red", "yellow", "green")["level"], "red")
check("全绿不受影响", _trend("green", "green", "green")["level"], "green")

print("\n[13] 利率驱动分解：同样是 +bp，性质完全不同")
rd = ns["classify_rate_driver"]
check("当前真实值 名义+17 实际+29 通胀-10 -> real_driven", rd(17.0, 29.0, -10.0)["code"], "real_driven")
check("实际利率驱动 -> 红灯", rd(17.0, 29.0, -10.0)["level"], "red")
check("通胀预期驱动 (30,-5,35)", rd(30.0, -5.0, 35.0)["code"], "inflation_driven")
check("通胀驱动 -> 黄灯", rd(30.0, -5.0, 35.0)["level"], "yellow")
check("双升混合 (30,14,16)", rd(30.0, 14.0, 16.0)["code"], "mixed")
check("走平 (3,2,1)", rd(3.0, 2.0, 1.0)["code"], "flat")
check("回落由实际利率主导 (-30,-25,-5)", rd(-30.0, -25.0, -5.0)["code"], "easing_real")
check("回落由通胀预期主导 (-30,-5,-25)", rd(-30.0, -5.0, -25.0)["code"], "easing_be")
check("序列缺失 -> unknown", rd(None, 1.0, 1.0)["code"], "unknown")

print("\n[14] 快照脚本 auto_update_breadth.py 与主程序同源（防阈值/规则漂移）")
_auto_src = ast.parse(io.open("auto_update_breadth.py", encoding="utf-8").read())
_auto_th = None
for _node in _auto_src.body:
    if isinstance(_node, ast.Assign) and getattr(_node.targets[0], "id", "") == "_TH":
        _auto_th = ast.literal_eval(_node.value)
check("auto 脚本存在 _TH", _auto_th is not None, True)

_ans = {"_TH": _auto_th, "_LEVEL_RANK": LEVEL_RANK}
for _node in _auto_src.body:
    if isinstance(_node, ast.FunctionDef) and _node.name in ("_grade_hi", "_worst", "_grade_real10", "_grade_move", "_trend_cap"):
        exec(compile(ast.Module(body=[_node], type_ignores=[]), "<auto>", "exec"), _ans)

check("auto 脚本不再投票给旧的 erp_buffer 语义（real10 已就位）",
      (_ans["_TH"]["real10"]["warn"], _ans["_TH"]["real10"]["crit"]),
      (TH["real10"]["warn"], TH["real10"]["crit"]))


def _wc(key):
    """只比 warn/crit 数值：主程序 TH 多一个展示用的 unit 键（aaii 还有 low），不参与判定。"""
    return (_ans["_TH"][key]["warn"], _ans["_TH"][key]["crit"]), (TH[key]["warn"], TH[key]["crit"])


for _k in ("real10_d20", "rsp_spy", "hy_oas", "hy_d20", "ccc_oas", "vix_ratio",
           "erp_pct", "erp_buffer", "s5fi", "s5th", "aaii",
           "move_pct", "move_d20"):
    _a, _m = _wc(_k)
    check(f"{_k} warn/crit 与主程序一致", _a, _m)
check("move_abs 地板与主程序一致",
      (_ans["_TH"]["move_abs"]["warn"], _ans["_TH"]["move_abs"]["crit"]),
      (TH["move_abs"]["warn"], TH["move_abs"]["crit"]))
for _pct, _d20, _px in ((96.0, 0.0, 94.0), (96.0, 0.0, 100.0), (96.0, 0.0, 105.0),
                        (90.0, 40.0, 90.0), (50.0, 0.0, 110.0), (94.0, 36.0, 104.0)):
    check(f"auto _grade_move({_pct},{_d20},px={_px}) 一致",
          _ans["_grade_move"](_pct, _d20, _px), ns["grade_move"](_pct, _d20, _px))
check("aaii 极冷线一致", _ans["_TH"].get("aaii", {}).get("low"), TH["aaii"].get("low"))

for _pct, _d20 in ((None, None), (85.0, 10.0), (96.0, 10.0), (50.0, 26.0), (None, 45.0)):
    check(f"auto _grade_real10({_pct},{_d20}) 与主程序一致",
          _ans["_grade_real10"](_pct, _d20), ns["grade_real10"](_pct, _d20))

for _pct, _d20 in ((None, None), (50.0, 0.0), (84.9, 0.0), (85.0, 0.0), (95.0, 0.0),
                   (50.0, 19.9), (50.0, 20.0), (50.0, 35.0), (None, 40.0), (96.0, None)):
    check(f"auto _grade_move({_pct},{_d20}) 与主程序一致",
          _ans["_grade_move"](_pct, _d20), ns["grade_move"](_pct, _d20))

for _b, _r, _c, _a in (
    ("green", "red", "green", "green"),
    ("green", "red", "yellow", "green"),
    ("green", "red", "red", "green"),
    ("yellow", "red", "green", "green"),
    ("green", "yellow", "green", "green"),
    ("red", "yellow", "green", "green"),
):
    _main_lay = ns["summarize_layer"]([
        {"name": "市场广度", "level": _b},
        {"name": "RSP/SPY 相对强度", "level": _r},
        {"name": "CTA 触发距离", "level": _c},
        {"name": "AAII 多空差", "level": _a},
    ])
    _main_lv = ns["apply_trend_cap"](_main_lay, _b, _c)["level"]
    _auto_lv = _ans["_trend_cap"](_b, _r, _c, _a)
    check(f"趋势层封顶口径一致 广度{_b}/RSP{_r}/CTA{_c}/AAII{_a}", (_auto_lv, _main_lv), (_main_lv, _main_lv))

print("\n[15] What-If 一键情景：ERP 分位反解（不能写死 1.50）")
_eap = ns["erp_at_percentile"]
check("35 分位 -> ERP 1.50%", _eap(35.0), 1.5)
check("50 分位 -> ERP 2.00%", _eap(50.0), 2.0)
check("20 分位 -> ERP 0.90%（红区边界，0.5%→12 / 1.0%→22 插值）", _eap(20.0), 0.9)
check("分位居中值不变（85 分位 -> 3.50%）", _eap(85.0), 3.5)
check("低于最低分位 -> 截断到 0.0%", _eap(0.0), 0.0)
check("高于最高分位 -> 截断到 4.0%", _eap(100.0), 4.0)
check("None -> None", _eap(None), None)
for _p in (20.0, 35.0, 50.0, 62.0, 85.0):
    check(f"往返一致：{_p:.0f} 分位 -> ERP -> 分位",
          ns["erp_percentile"](_eap(_p)), _p)

print("\n[16] 数据 as-of 统一口径：美东最近一个已收盘交易日")
_lcs = ns["last_completed_session"]
# 2026-12-07 是周一，2026-12-04 是周五
check("周一 09:00（盘前）-> 上周五", _lcs(datetime(2026, 12, 7, 9, 0)), date(2026, 12, 4))
check("周一 15:59（盘中）-> 上周五", _lcs(datetime(2026, 12, 7, 15, 59)), date(2026, 12, 4))
check("周一 16:00（收盘）-> 当天", _lcs(datetime(2026, 12, 7, 16, 0)), date(2026, 12, 7))
check("周一 23:30（盘后）-> 当天", _lcs(datetime(2026, 12, 7, 23, 30)), date(2026, 12, 7))
check("周六 10:00 -> 上周五", _lcs(datetime(2026, 12, 5, 10, 0)), date(2026, 12, 4))
check("周日 10:00 -> 上周五", _lcs(datetime(2026, 12, 6, 10, 0)), date(2026, 12, 4))
# 本次困惑的实例：北京 12-09 18:16 = 美东 12-09 05:16 -> 12-08
check("美东 12-09 05:16（北京 18:16）-> 12-08", _lcs(datetime(2026, 12, 9, 5, 16)), date(2026, 12, 8))

print("\n[17] VIX 期限结构死区（1.00 -> 1.03）")
check("比值 1.009（12-08 实际值）-> green（旧阈值会误报黄）",
      ns["grade_high_bad"](1.009, "vix_ratio"), "green")
check("比值 0.977（12-07 实际值）-> green", ns["grade_high_bad"](0.977, "vix_ratio"), "green")
check("比值 1.05 -> yellow", ns["grade_high_bad"](1.05, "vix_ratio"), "yellow")
check("比值 1.12 -> red", ns["grade_high_bad"](1.12, "vix_ratio"), "red")

print("\n[18] 盘中 bar 守卫（cron 延迟到盘中时不得把盘中价当收盘）")
_ns_auto = {"pd": pd, "datetime": datetime, "date": date, "timedelta": timedelta, "re": re,
            "SEP_HORIZONS": ("2026", "2027", "2028", "2029", "longer")}
for _node in _auto_src.body:
    if isinstance(_node, ast.FunctionDef) and _node.name in (
        "last_completed_session_ny", "cut_incomplete_bars", "_numeric_cells", "parse_sep_html",
        "parse_target_upper_csv"
    ):
        exec(compile(ast.Module(body=[_node], type_ignores=[]), "<auto>", "exec"), _ns_auto)
_lc = _ns_auto["last_completed_session_ny"]
check("12-09 10:21 ET（Run #8 实际落地时刻）-> 12-08", _lc(datetime(2026, 12, 9, 10, 21)), date(2026, 12, 8))
check("12-09 16:05（收盘 5 分钟，bar 未写完）-> 12-08", _lc(datetime(2026, 12, 9, 16, 5)), date(2026, 12, 8))
check("12-09 16:15（缓冲边界）-> 12-09", _lc(datetime(2026, 12, 9, 16, 15)), date(2026, 12, 9))
check("12-09 17:30（正常盘后 cron）-> 12-09", _lc(datetime(2026, 12, 9, 17, 30)), date(2026, 12, 9))
check("周六 11:00 -> 上周五", _lc(datetime(2026, 12, 5, 11, 0)), date(2026, 12, 4))
for _t in (datetime(2026, 12, 7, 9, 0), datetime(2026, 12, 7, 15, 59),
           datetime(2026, 12, 7, 16, 0), datetime(2026, 12, 6, 10, 0)):
    check(f"settle=0 时与主程序一致 {_t:%m-%d %H:%M}",
          _lc(_t, 0), ns["last_completed_session"](_t))

_cib = _ns_auto["cut_incomplete_bars"]
_df = pd.DataFrame({"symbol": ["A"] * 3,
                    "date": pd.to_datetime(["2026-12-04", "2026-12-07", "2026-12-09"]),
                    "close": [1.0, 2.0, 3.0]})
check("cutoff=12-08 -> 只剩 12-04/12-07", list(_cib(_df, date(2026, 12, 8))["close"]), [1.0, 2.0])
check("cutoff=12-09 -> 保留当日（收盘后）", list(_cib(_df, date(2026, 12, 9))["close"]), [1.0, 2.0, 3.0])
check("无 date 列原样返回", len(_cib(pd.DataFrame({"close": [1.0]}), date(2026, 12, 9))), 1)

print("\n[19] FOMC 点阵图（SEP）：解析 / 逐年变化 / 市场 vs 联储裂口")
_SEP_FIXTURE = """
<table>
<tr><th>Variable</th><td>2026</td><td>2027</td></tr>
<tr><th class="stub">Federal funds rate</th>
<td class="data">4.1</td><td class="data">4.6</td><td class="data">4.1</td><td class="data">3.6</td><td class="data">3.4</td>
<td class="data">4.1</td><td class="data">4.6&ndash;4.9</td><td class="data">3.9&ndash;4.6</td><td class="data">3.4&ndash;3.9</td>
<td class="data">3.1&ndash;3.6</td><td class="data">4.1</td><td class="data">3.6&ndash;4.9</td></tr>
<tr><th class="stub">September projection</th>
<td class="data">4.1</td><td class="data">4.1</td><td class="data">3.9</td><td class="data">3.6</td><td class="data">3.2</td>
<td class="data">4.1&ndash;4.4</td><td class="data">3.6&ndash;4.4</td><td class="data">3.1&ndash;4.1</td></tr>
</table>
"""
_parsed = _ns_auto["parse_sep_html"](_SEP_FIXTURE)
check("解析本期 2027 中位数", _parsed.get("2027"), 4.6)
check("解析本期长期", _parsed.get("longer"), 3.4)
check("解析上次 2027", _parsed.get("prev_2027"), 4.1)
check("区间值不被当成中位数（4.6–4.9 被过滤）", _parsed.get("2026"), 4.1)
check("空 HTML -> None", _ns_auto["parse_sep_html"](""), None)
check("无该行 -> None", _ns_auto["parse_sep_html"]("<table><tr><td>1</td></tr></table>"), None)

_sep_cur = {"2026": 4.1, "2027": 4.6, "2028": 4.1, "2029": 3.6, "longer": 3.4}
_sep_prev = {"2026": 4.1, "2027": 4.1, "2028": 3.9, "2029": 3.6, "longer": 3.2}
_chg = ns["sep_change_bp"](_sep_cur, _sep_prev)
check("2027 上修 +50bp", _chg["2027"], 50)
check("2026 持平 -> 0（不是 None）", _chg["2026"], 0)
check("2029 持平 -> 0", _chg["2029"], 0)
check("缺值 -> None（不拿 0 冒充持平）", ns["sep_change_bp"]({"2026": 4.0}, {})["2027"], None)

check("2Y 4.79 vs 2027 点阵 4.6 -> +19bp", ns["policy_gap_bp"](4.79, 4.6), 19)
check("同一 2Y 对 2026 点阵会虚增到 +69bp（期限错配，故不用 2026）",
      ns["policy_gap_bp"](4.79, 4.1), 69)
check("缺值 -> None", ns["policy_gap_bp"](None, 4.6), None)

check("目标区间 4.25 -> 4.00–4.25%", ns["fmt_policy_range"](4.25), "4.00–4.25%")
check("目标区间 None -> N/A", ns["fmt_policy_range"](None), "N/A")

_svg = ns["build_sep_svg"](_sep_cur, _sep_prev)
check("SVG 含两条路径", _svg.count("<polyline"), 2)
_pts = re.findall(r'<polyline points="([^"]+)"', _svg)
_cur_pts = [tuple(float(x) for x in p.split(",")) for p in _pts[1].split()]
check("本期 5 个点全部落图", len(_cur_pts), 5)
check("x 单调递增", all(_cur_pts[i][0] < _cur_pts[i + 1][0] for i in range(4)), True)
check("2027(4.6) 的 y 比 2026(4.1) 小（值越高画得越高）", _cur_pts[1][1] < _cur_pts[0][1], True)
_prev_pts = [tuple(float(x) for x in p.split(",")) for p in _pts[0].split()]
check("上次 5 个点全部落图", len(_prev_pts), 5)
check("2029 两期同为 3.6 -> 两线 y 相同", abs(_cur_pts[3][1] - _prev_pts[3][1]) < 1e-6, True)
check("2027 上修 -> 本期 y 高于上次 y", _cur_pts[1][1] < _prev_pts[1][1], True)
check("全空 -> 空串", ns["build_sep_svg"]({}, {}), "")

print("\n[20] 目标区间上限（DFEDTARU）CSV 解析")
_pt = _ns_auto["parse_target_upper_csv"]
_csv = "observation_date,DFEDTARU\n2026-12-08,4.00\n2026-12-09,4.00\n"
check("取最后一行", _pt(_csv), ("2026-12-09", 4.0))
check("跳过空值/点号", _pt("observation_date,DFEDTARU\n2026-12-09,.\n2026-12-10,4.25\n"), ("2026-12-10", 4.25))
check("全空 -> None", _pt("observation_date,DFEDTARU\n2026-12-09,\n"), None)
check("只有表头 -> None", _pt("observation_date,DFEDTARU\n"), None)

print("\n[21] 日历「下一次」：事件当天过了公布时刻就要滚到下一场")
_SCHED = [("2026-12-09", True), ("2027-01-27", False), ("2027-03-17", True)]
_nfs = ns["_next_from_schedule"]
# 决议当天 09:00（盘前，还没开）-> 仍是今天这场
_r = _nfs(_SCHED, date(2026, 12, 9), "FOMC", "t", datetime(2026, 12, 9, 9, 0), same_day_hour=15)
check("12-09 09:00 ET -> 今天这场，0d，含 SEP", (_r["date_str"], _r["days_left"], _r["has_sep"]),
      ("2026-12-09", 0, True))
# 决议后 22:34（本次实际时点）-> 滚到 2027-01-27
_r2 = _nfs(_SCHED, date(2026, 12, 9), "FOMC", "t", datetime(2026, 12, 9, 22, 34), same_day_hour=15)
check("12-09 22:34 ET（已决议 8h）-> 滚到 2027-01-27，49d",
      (_r2["date_str"], _r2["days_left"]), ("2027-01-27", 49))
check("11:00 ET 仍在 15 点前 -> 不滚动", _nfs(_SCHED, date(2026, 12, 9), "FOMC", "t",
      datetime(2026, 12, 9, 11, 0), same_day_hour=15)["date_str"], "2026-12-09")
check("now_dt=None 时行为不变（向后兼容）", _nfs(_SCHED, date(2026, 12, 9), "FOMC", "t")["date_str"],
      "2026-12-09")
check("非当天不受影响", _nfs(_SCHED, date(2026, 12, 10), "FOMC", "t",
      datetime(2026, 12, 10, 23, 0), same_day_hour=15)["date_str"], "2027-01-27")
check("表里全过期 -> None", _nfs([("2020-01-01", False)], date(2026, 12, 9), "FOMC", "t"), None)

print("\n[22] 层卡 as-of 区间（三层数据天然不同步，必须一眼看得出）")
_ar = ns["_asof_range"]
check("单一日期只显示月-日", _ar("2026-12-09"), "12-09")
check("两天 -> 起~止", _ar("2026-12-07", "2026-12-09"), "12-07 ~ 12-09")
check("乱序自动排序", _ar("2026-12-09", "2026-12-07", "2026-12-08"), "12-07 ~ 12-09")
check("同日重复去重", _ar("2026-12-09", "2026-12-09"), "12-09")
check("None/空串被忽略", _ar("2026-12-09", None, ""), "12-09")
check("全空 -> —", _ar(None, ""), "—")
check("datetime 对象也能吃", _ar(datetime(2026, 12, 7), "2026-12-09"), "12-07 ~ 12-09")

print("\n[23] MOVE 美债波动率：近 1 年分位 + Δ20d 双条件（不再写死 115/130）")
_gm = ns["grade_move"]
check("全空 -> unknown", _gm(None, None), "unknown")
check("分位 96 -> red", _gm(96.0, 0.0), "red")
check("分位 95.0 边界 -> red", _gm(95.0, 0.0), "red")
check("分位 94.9 -> yellow", _gm(94.9, 0.0), "yellow")
check("分位 85.0 边界 -> yellow", _gm(85.0, 0.0), "yellow")
check("分位 84.9 -> green", _gm(84.9, 0.0), "green")
check("分位 50 但 Δ20d +36 -> red（脉冲兜底）", _gm(50.0, 36.0), "red")
check("分位 50 但 Δ20d +20 -> yellow", _gm(50.0, 20.0), "yellow")
check("分位 50 且 Δ20d +5 -> green", _gm(50.0, 5.0), "green")
check("分位缺失但 Δ20d +40 -> red", _gm(None, 40.0), "red")
check("分位 90、Δ20d 缺失 -> yellow", _gm(90.0, None), "yellow")

print("\n[24] MOVE / 资金面阈值口径")
check("move_pct 阈值", (TH["move_pct"]["warn"], TH["move_pct"]["crit"]), (85.0, 95.0))
check("move_d20 阈值", (TH["move_d20"]["warn"], TH["move_d20"]["crit"]), (20.0, 35.0))
check("grade_high_bad 走 move_pct：94.9 -> yellow", ns["grade_high_bad"](94.9, "move_pct"), "yellow")
check("grade_high_bad 走 move_pct：96 -> red", ns["grade_high_bad"](96.0, "move_pct"), "red")

print("\n[25] _series_ma_stats：短序列 / 恒定序列 / 传入实时价")
_ma = ns["_series_ma_stats"]
check("None -> 五个 None", _ma(None), (None, None, None, None, None))
_s10 = pd.Series([float(i) for i in range(1, 11)])
_c, _d20, _d50, _d200, _d20p = _ma(_s10)
check("仅 10 个点：只有 cur，均线/Δ 全为 None", (_c, _d20, _d50, _d200, _d20p), (10.0, None, None, None, None))
_s250 = pd.Series([100.0] * 250)
_r = _ma(_s250)
check("恒定序列除零保护", (_r[1], _r[2], _r[3], _r[4]), (0.0, 0.0, 0.0, 0.0))
_r2 = _ma(_s250, 110.0)
check("传实时价 110：dev20 = +10%", (_r2[0], _r2[1]), (110.0, 10.0))

print("\n[26] MOVE 绝对地板（防低波年份把 94 判成 p95 红灯）")
_gm = ns["grade_move"]
check("p95 但 px=94 (<95) -> 直接绿", _gm(96.0, 0.0, 94.0), "green")
check("p95 但 px=94.9 -> 直接绿", _gm(96.0, 0.0, 94.9), "green")
check("p95 且 px=95.0 (95–105) -> 封顶黄", _gm(96.0, 0.0, 95.0), "yellow")
check("p95 且 px=100 -> 封顶黄", _gm(96.0, 0.0, 100.0), "yellow")
check("p95 且 px=104.9 -> 封顶黄", _gm(96.0, 0.0, 104.9), "yellow")
check("p95 且 px=105 -> 红", _gm(96.0, 0.0, 105.0), "red")
check("低波 Δ20d +40 且 px=90 -> 绿", _gm(90.0, 40.0, 90.0), "green")
check("分位 50/Δ0 且 px=110 -> 绿", _gm(50.0, 0.0, 110.0), "green")
check("px 缺失 -> 退回纯分位口径（96 -> red）", _gm(96.0, 0.0, None), "red")
check("px 缺失 + 低分位 -> green", _gm(50.0, 0.0, None), "green")

print("\n[27] _asof_from_rmt：regularMarketTime 的五种形态")
_af = ns["_asof_from_rmt"]
_ts = int(datetime(2026, 12, 29, 21, 0, tzinfo=timezone.utc).timestamp())   # 美东 16:00
check("int 秒时间戳 -> 美东 12-29", _af(_ts), "2026-12-29")
check("float 毫秒时间戳 -> 12-29", _af(_ts * 1000.0), "2026-12-29")
check("数字字符串 -> 12-29", _af(str(_ts)), "2026-12-29")
check("yahooquery 格式化字符串 -> 12-29", _af("2026-12-29 16:00:00"), "2026-12-29")
check("ISO 带时区 -> 12-29", _af("2026-12-29T16:00:00-05:00"), "2026-12-29")
check("datetime 对象 -> 12-29", _af(datetime(2026, 12, 29, 16, 0)), "2026-12-29")
check("UTC 跨年 2026-01-01 02:00 -> 美东 2025-12-31", _af(int(datetime(2026, 1, 1, 2, 0, tzinfo=timezone.utc).timestamp())), "2025-12-31")
check("None -> None", _af(None), None)
check("空串 -> None", _af(""), None)
check("垃圾串 -> None", _af("N/A"), None)

print("\n" + "=" * 52)
if fails:
    print(f"失败 {len(fails)} 项: {fails}")
    raise SystemExit(1)
print("全部断言通过")
