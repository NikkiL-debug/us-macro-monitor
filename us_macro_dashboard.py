from __future__ import annotations

import base64
import csv
import hmac
import io
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
try:
    from yahooquery import Ticker
except Exception as _yq_exc:  # 例如 yahooquery 3.x 重写后不再导出 Ticker；第 2 层只是兜底，不能让整站起不来
    Ticker = None
    _YQ_IMPORT_ERR = repr(_yq_exc)
else:
    _YQ_IMPORT_ERR = ""

# =========================================================
# 1. 基础配置与路径
# =========================================================
st.set_page_config(
    page_title="US Macro & Market Regime Monitor",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "macro_config.json"
FRED_ARCHIVE_CSV = BASE_DIR / "fred_macro_archive.csv"
STATE_HISTORY_FILE = BASE_DIR / "state_history.json"
ENV_FILE = BASE_DIR / ".env"

FRED_SERIES = {
    "HY_OAS": "BAMLH0A0HYM2",   # 高收益债 OAS (%)
    "IG_OAS": "BAMLC0A0CM",     # 投资级企业债 OAS (%)
    "CCC_OAS": "BAMLH0A3HYC",   # CCC及以下垃圾债 OAS (%)
    "DGS10": "DGS10",           # 10Y 美债收盘定盘价 (%)
    "DGS2": "DGS2",             # 2Y 美债收盘定盘价（货币政策预期锚，%）
    "T10YIE": "T10YIE",         # 10Y 盈亏平衡通胀 (%)
    "DFII10": "DFII10",         # 10Y TIPS 实际利率 (%)
    "VIXCLS": "VIXCLS",         # VIX 收盘价
    "SP500": "SP500",           # S&P 500 官方收盘价（云端行情终极兜底）
    "T10Y2Y": "T10Y2Y",         # 10Y−2Y 期限利差（宏观周期领先量，%）
    "VIX3M": "VXVCLS",          # 3M VIX（期限结构分母）
    "SOFR": "SOFR",             # 有担保隔夜融资利率（美元资金面，%）
    "IORB": "IORB",             # 准备金余额利率（美联储政策利率地板，%）；⚠️ 按自然日发布（含周末），合并后见 _CALENDAR_ONLY_COLS 过滤
    "DTWEXBGS": "DTWEXBGS",     # 广义贸易加权美元指数（DXY 云端兜底）
    "DEXCHUS": "DEXCHUS",       # 美元兑人民币参考汇率（CNH 云端兜底）
}

# 按自然日发布（含周末）的序列：并集合并会让归档凭空多出 ~370 条「只有它自己」的周末行
# （DFEDTARU 踩过一次，IORB 是第二次）。合并后把「除这些列之外整行皆空」的日期剔掉。
_CALENDAR_ONLY_COLS = {"IORB"}

DEFAULT_CONFIG = {
    "proxy_enabled": False,
    "proxy_url": "",
    "forward_eps": 419.64,
    "pe_5y_avg": 19.8,
    "pe_10y_avg": 19.1,
    "eps_updated": "2026-11-20",
    "s5fi_50d": 62.82,
    "s5th_200d": 60.83,
    "breadth_updated": "2026-12-03",
    "breadth_updated_ts": "2026-12-03 06:30",
    "breadth_as_of": "2026-12-03",
    "breadth_sample_size": "基准初始化",
    "breadth_missing": "—",
    "fomc_poly_slug": "",
    "aaii_bullish": 42.7,
    "aaii_neutral": 22.6,
    "aaii_bearish": 34.7,
    "aaii_updated": "2026-12-03",
    "cta_exposure_pct": 15.0,
    "cta_neutral_lvl": 7517.0,
    "cta_sell_lvl": 7141.0,
    "cta_heavy_sell_lvl": 6910.0,
    "cta_updated": "2026-12-01",
}

MANUAL_SOURCES = {
    "aaii": {
        "title": "AAII 个人投资者情绪（3 个数）",
        "schedule_text": "每周四 22:00（北京时间）更新",
        "links": [
            ("AAII 官网首页", "https://www.aaii.com/sentimentsurvey"),
            ("AAII 历史表", "https://www.aaii.com/sentimentsurvey/sent_results"),
        ],
    },
    "eps": {
        "title": "FactSet Forward EPS（1 个数）",
        "schedule_text": "每周五晚 / 周六早更新",
        "links": [
            ("FactSet 报告页", "https://www.factset.com/earningsinsight"),
            ("FactSet 专题列表", "https://insight.factset.com/topic/earnings"),
            ("Yardeni 备选", "https://yardeni.com/charts/sp-500-earnings/"),
        ],
    },
    "cta": {
        "title": "高盛 CTA 触发位",
        "schedule_text": "每周一（周末券商报告）更新",
        "links": [
            ("X 实时搜高盛 CTA", "https://x.com/search?q=%22Goldman%22%20%22CTA%22%20SPX&f=live"),
            ("ZeroHedge 市场流", "https://www.zerohedge.com/markets"),
            ("法兴 SG CTA 基准", "https://wholesale.banking.societegenerale.com/en/prime-services-indices/"),
        ],
    },
}

# =========================================================
# 2. 金融终端级深色高对比度 UI 样式
# =========================================================
st.markdown(
    """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600;700&display=swap');

:root {
    --bg-canvas: #060913;
    --bg-surface: #0d1322;
    --bg-elevated: #131c31;
    --border-subtle: rgba(148, 163, 184, 0.14);
    --border-strong: rgba(148, 163, 184, 0.25);
    --text-primary: #f1f5f9;
    --text-secondary: #94a3b8;
    --text-muted: #64748b;
    --green: #10b981;
    --amber: #f59e0b;
    --red: #ef4444;
    --blue: #3b82f6;
    --cyan: #06b6d4;
    --purple: #a855f7;
}

html, body, .stApp {
    background-color: var(--bg-canvas) !important;
    color: var(--text-primary) !important;
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif !important;
}

header[data-testid="stHeader"] {
    background: rgba(6, 9, 19, 0.72) !important;
    backdrop-filter: blur(10px);
}
.block-container {
    padding-top: 1.4rem !important;
    padding-bottom: 2.2rem !important;
    max-width: 1520px !important;
}

/* 侧边栏深色高对比度终端风 */
section[data-testid="stSidebar"] {
    background-color: #0b1120 !important;
    border-right: 1px solid rgba(148, 163, 184, 0.24) !important;
    color: #f1f5f9 !important;
}
section[data-testid="stSidebar"] * { --text-color: #f1f5f9; }
section[data-testid="stSidebar"] h1,
section[data-testid="stSidebar"] h2,
section[data-testid="stSidebar"] h3,
section[data-testid="stSidebar"] h4,
section[data-testid="stSidebar"] p,
section[data-testid="stSidebar"] li,
section[data-testid="stSidebar"] strong,
section[data-testid="stSidebar"] label,
section[data-testid="stSidebar"] [data-testid="stMarkdownContainer"],
section[data-testid="stSidebar"] [data-testid="stWidgetLabel"] p {
    color: #f1f5f9 !important;
}
section[data-testid="stSidebar"] [data-testid="stCaptionContainer"],
section[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p,
section[data-testid="stSidebar"] small {
    color: #cbd5e1 !important;
    opacity: 1 !important;
}
section[data-testid="stSidebar"] code {
    background-color: #1e293b !important;
    color: #7dd3fc !important;
    border: 1px solid rgba(125, 211, 252, 0.25);
    padding: 1px 5px;
    border-radius: 4px;
}
section[data-testid="stSidebar"] hr {
    border-color: rgba(148, 163, 184, 0.24) !important;
}
section[data-testid="stSidebar"] [data-testid="stVerticalBlockBorderWrapper"] {
    background: #111b2e !important;
    border: 1px solid rgba(148, 163, 184, 0.28) !important;
    border-radius: 11px !important;
    padding: 10px 12px !important;
    box-shadow: none !important;
}
section[data-testid="stSidebar"] input,
section[data-testid="stSidebar"] textarea,
section[data-testid="stSidebar"] [data-baseweb="input"],
section[data-testid="stSidebar"] [data-baseweb="base-input"] {
    background-color: #070d19 !important;
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
    caret-color: #60a5fa !important;
}
section[data-testid="stSidebar"] [data-baseweb="input"] {
    border: 1px solid rgba(148, 163, 184, 0.38) !important;
    border-radius: 7px !important;
}
section[data-testid="stSidebar"] [data-baseweb="input"]:focus-within {
    border-color: #38bdf8 !important;
    box-shadow: 0 0 0 1px #38bdf8 !important;
}
section[data-testid="stSidebar"] button[data-testid="stNumberInputStepDown"],
section[data-testid="stSidebar"] button[data-testid="stNumberInputStepUp"] {
    background-color: #1e293b !important;
    color: #f8fafc !important;
    border-left: 1px solid rgba(148, 163, 184, 0.28) !important;
}
section[data-testid="stSidebar"] button[data-testid="stNumberInputStepDown"] svg,
section[data-testid="stSidebar"] button[data-testid="stNumberInputStepUp"] svg {
    fill: #f8fafc !important;
    color: #f8fafc !important;
}
section[data-testid="stSidebar"] button[data-testid="stNumberInputStepDown"]:hover,
section[data-testid="stSidebar"] button[data-testid="stNumberInputStepUp"]:hover {
    background-color: #334155 !important;
}
section[data-testid="stSidebar"] .stButton > button,
section[data-testid="stSidebar"] .stFormSubmitButton > button,
section[data-testid="stSidebar"] button[kind="secondary"],
section[data-testid="stSidebar"] button[kind="secondaryFormSubmit"] {
    background-color: #1d3254 !important;
    color: #ffffff !important;
    border: 1px solid rgba(96, 165, 250, 0.55) !important;
    border-radius: 8px !important;
    font-weight: 600 !important;
}
section[data-testid="stSidebar"] .stButton > button:hover,
section[data-testid="stSidebar"] .stFormSubmitButton > button:hover,
section[data-testid="stSidebar"] button[kind="secondary"]:hover,
section[data-testid="stSidebar"] button[kind="secondaryFormSubmit"]:hover {
    background-color: #2563eb !important;
    border-color: #60a5fa !important;
    color: #ffffff !important;
}
section[data-testid="stSidebar"] .stButton > button p,
section[data-testid="stSidebar"] .stFormSubmitButton > button p {
    color: #ffffff !important;
}
/* 主区表单输入框与提交按钮高对比度（用于 ?admin=1 管理员登录卡片） */
.stApp [data-baseweb="input"],
.stApp [data-baseweb="base-input"],
.stApp input[type="password"],
.stApp input[type="text"] {
    background-color: #070d19 !important;
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
    caret-color: #60a5fa !important;
}
.stApp [data-baseweb="input"] {
    border: 1px solid rgba(148, 163, 184, 0.38) !important;
    border-radius: 7px !important;
}
.stApp [data-testid="stFormSubmitButton"] > button,
.stApp .stButton > button {
    background-color: #1d3254 !important;
    color: #ffffff !important;
    border: 1px solid rgba(96, 165, 250, 0.55) !important;
    border-radius: 8px !important;
    font-weight: 600 !important;
}
.stApp [data-testid="stFormSubmitButton"] > button:hover,
.stApp .stButton > button:hover {
    background-color: #2563eb !important;
    border-color: #60a5fa !important;
}
.stApp [data-testid="stFormSubmitButton"] > button p,
.stApp .stButton > button p,
.stApp [data-testid="stWidgetLabel"] p {
    color: #f1f5f9 !important;
}
section[data-testid="stSidebar"] [data-testid="stExpander"],
.stApp [data-testid="stExpander"] {
    background-color: #111b2e !important;
    border: 1px solid rgba(148, 163, 184, 0.28) !important;
    border-radius: 10px !important;
}
section[data-testid="stSidebar"] [data-testid="stExpander"] summary,
section[data-testid="stSidebar"] [data-testid="stExpander"] summary p,
.stApp [data-testid="stExpander"] summary,
.stApp [data-testid="stExpander"] summary p {
    color: #f8fafc !important;
    font-weight: 600 !important;
}
section[data-testid="stSidebar"] [data-testid="stExpander"] summary svg,
.stApp [data-testid="stExpander"] summary svg {
    fill: #e2e8f0 !important;
    color: #e2e8f0 !important;
}
section[data-testid="stSidebar"] [data-testid="stSlider"] div,
.stApp [data-testid="stSlider"] [data-testid="stWidgetLabel"] p,
.stApp [data-testid="stSlider"] [data-testid="stThumbValue"],
.stApp [data-testid="stSlider"] [data-testid="stTickBarMin"],
.stApp [data-testid="stSlider"] [data-testid="stTickBarMax"] {
    color: #f1f5f9 !important;
}
.stApp [data-testid="stCaptionContainer"],
.stApp [data-testid="stCaptionContainer"] p {
    color: #cbd5e1 !important;
    opacity: 1 !important;
}
section[data-testid="stSidebar"] [data-testid="stAlert"],
.stApp [data-testid="stAlert"] {
    color: #f8fafc !important;
    border-radius: 10px !important;
}
section[data-testid="stSidebar"] [data-testid="stAlert"] p,
section[data-testid="stSidebar"] [data-testid="stAlert"] li,
.stApp [data-testid="stAlert"] p,
.stApp [data-testid="stAlert"] li {
    color: #f8fafc !important;
}
[data-testid="stSidebarCollapseButton"] svg,
[data-testid="collapsedControl"] svg {
    fill: #e2e8f0 !important;
    color: #e2e8f0 !important;
}

/* 主区模块卡片统一玻璃质感 */
section[data-testid="stMain"] [data-testid="stVerticalBlockBorderWrapper"],
.main [data-testid="stVerticalBlockBorderWrapper"] {
    background: linear-gradient(180deg, rgba(16, 24, 42, 0.96) 0%, rgba(11, 17, 32, 0.98) 100%) !important;
    border: 1px solid rgba(148, 163, 184, 0.16) !important;
    border-radius: 14px !important;
    padding: 16px 18px !important;
    box-shadow: 0 10px 30px rgba(0, 0, 0, 0.35) !important;
}

.mono {
    font-family: 'JetBrains Mono', 'Consolas', monospace !important;
    font-variant-numeric: tabular-nums;
}

/* 顶部终端标题条 */
.term-topbar {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
    background: linear-gradient(90deg, rgba(15, 23, 42, 0.95) 0%, rgba(19, 28, 49, 0.9) 100%);
    border: 1px solid rgba(59, 130, 246, 0.25);
    border-radius: 14px;
    padding: 14px 20px;
    margin-bottom: 14px;
    box-shadow: 0 8px 28px rgba(0, 0, 0, 0.4);
}
.term-title-wrap { display: flex; align-items: center; gap: 12px; }
.live-pulse {
    width: 10px; height: 10px; border-radius: 50%;
    background: #10b981;
    box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.7);
    animation: pulse-green 2s infinite;
    flex-shrink: 0;
}
@keyframes pulse-green {
    0% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.7); }
    70% { box-shadow: 0 0 0 9px rgba(16, 185, 129, 0); }
    100% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0); }
}
.term-title {
    font-size: 1.28rem; font-weight: 800; letter-spacing: 0.02em; color: #f8fafc; line-height: 1.2;
}
.term-sub {
    font-size: 0.76rem; color: #94a3b8; letter-spacing: 0.04em; text-transform: uppercase; margin-top: 2px;
}
.term-clocks { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.clock-chip {
    background: rgba(6, 9, 19, 0.65);
    border: 1px solid var(--border-subtle);
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 0.76rem;
    color: #cbd5e1;
}
.clock-chip span { color: #64748b; margin-right: 5px; font-weight: 600; }

/* 顶部 Hero 指标行 */
.hero-grid {
    display: grid;
    grid-template-columns: 1.45fr repeat(5, 1fr);
    gap: 12px;
    margin-bottom: 12px;
}
@media (max-width: 1180px) {
    .hero-grid { grid-template-columns: repeat(3, 1fr); }
}
.kpi-card {
    background: linear-gradient(180deg, #10182b 0%, #0b1120 100%);
    border: 1px solid var(--border-subtle);
    border-radius: 12px;
    padding: 13px 15px;
    position: relative;
    overflow: hidden;
}
.kpi-card::before {
    content: "";
    position: absolute; top: 0; left: 0; right: 0; height: 2px;
    background: var(--accent, #3b82f6);
    opacity: 0.85;
}
.kpi-label {
    font-size: 0.72rem; font-weight: 600; color: #94a3b8;
    letter-spacing: 0.05em; text-transform: uppercase; margin-bottom: 6px;
}
.kpi-val { font-size: 1.48rem; font-weight: 700; color: #f8fafc; line-height: 1.15; }
.kpi-sub {
    font-size: 0.74rem; margin-top: 7px;
    display: flex; flex-direction: column; gap: 3px; color: #94a3b8;
}
.kpi-sub-row {
    display: flex; align-items: center; justify-content: space-between;
    gap: 8px; flex-wrap: nowrap;
}
.kpi-sub-meta {
    font-size: 0.70rem; color: #94a3b8; line-height: 1.3;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.kpi-src {
    font-size: 0.70rem; color: #94a3b8; white-space: nowrap; flex-shrink: 0;
}
.delta-up { color: #10b981; font-weight: 600; white-space: nowrap; flex-shrink: 0; }
.delta-down { color: #ef4444; font-weight: 600; white-space: nowrap; flex-shrink: 0; }
.delta-neutral { color: #94a3b8; font-weight: 600; white-space: nowrap; flex-shrink: 0; }

.regime-bar-bg {
    width: 100%; height: 6px; background: rgba(148, 163, 184, 0.14);
    border-radius: 99px; overflow: hidden; margin-top: 8px;
}
.regime-bar-fill { height: 100%; border-radius: 99px; }
.signal-strip {
    display: grid; grid-template-columns: repeat(7, 1fr); gap: 8px; margin-bottom: 16px;
}
@media (max-width: 1180px) {
    .signal-strip { grid-template-columns: repeat(4, 1fr); }
}
.sig-pill {
    display: flex; align-items: center; justify-content: space-between;
    background: rgba(13, 19, 34, 0.92);
    border: 1px solid var(--border-subtle);
    border-radius: 9px;
    padding: 7px 11px;
    font-size: 0.76rem;
}
.sig-left { display: flex; align-items: center; gap: 7px; color: #cbd5e1; font-weight: 600; }
.led { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }
.led-green { background: #10b981; box-shadow: 0 0 8px rgba(16, 185, 129, 0.85); }
.led-yellow { background: #f59e0b; box-shadow: 0 0 8px rgba(245, 158, 11, 0.85); }
.led-red { background: #ef4444; box-shadow: 0 0 8px rgba(239, 68, 68, 0.85); }
.sig-val { color: #f8fafc; font-weight: 700; font-size: 0.78rem; }

.mod-head {
    display: flex; justify-content: space-between; align-items: flex-start;
    border-bottom: 1px solid rgba(148, 163, 184, 0.11);
    padding-bottom: 10px; margin-bottom: 12px; gap: 8px;
}
.mod-kicker {
    font-size: 0.67rem; font-weight: 700; letter-spacing: 0.1em;
    color: #38bdf8; text-transform: uppercase; margin-bottom: 2px;
}
.mod-title { font-size: 1.04rem; font-weight: 700; color: #f8fafc; line-height: 1.25; }
.mod-meta { font-size: 0.74rem; color: #94a3b8; margin-top: 2px; }

.pill {
    display: inline-flex; align-items: center; gap: 5px;
    border-radius: 999px; padding: 3px 9px;
    font-size: 0.71rem; font-weight: 700; white-space: nowrap;
}
.pill-green { background: rgba(16, 185, 129, 0.15); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.35); }
.pill-yellow { background: rgba(245, 158, 11, 0.15); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.35); }
.pill-red { background: rgba(239, 68, 68, 0.16); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.4); }

.mini-grid-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 9px; margin-bottom: 12px; }
.mini-grid-4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-bottom: 10px; }
@media (max-width: 1180px) { .mini-grid-4 { grid-template-columns: repeat(2, 1fr); } }
.stTabs [data-baseweb="tab-list"] {
    gap: 6px;
    background: rgba(6, 9, 19, 0.45);
    padding: 4px;
    border-radius: 8px;
    border: 1px solid rgba(148, 163, 184, 0.14);
}
.stTabs [data-baseweb="tab"] {
    height: 30px;
    padding: 0 12px;
    border-radius: 6px;
    color: #94a3b8 !important;
    font-size: 0.76rem;
    font-weight: 600;
}
.stTabs [aria-selected="true"] {
    background: rgba(59, 130, 246, 0.22) !important;
    color: #f8fafc !important;
}
.mini-box {
    background: rgba(6, 9, 19, 0.55);
    border: 1px solid rgba(148, 163, 184, 0.12);
    border-radius: 9px;
    padding: 9px 11px;
}
.mini-lbl { font-size: 0.70rem; color: #94a3b8; font-weight: 600; margin-bottom: 3px; }
.mini-num { font-size: 1.18rem; font-weight: 700; color: #f8fafc; }
.mini-note { font-size: 0.70rem; color: #94a3b8; margin-top: 2px; }

/* 利率驱动分解条：名义 10Y = 实际利率(DFII10) + 盈亏平衡通胀(T10YIE) */
.rate-decomp {
    margin: 0 0 12px; padding: 9px 11px;
    background: rgba(6, 9, 19, 0.55);
    border: 1px solid rgba(148, 163, 184, 0.12);
    border-left: 3px solid var(--rd-color, #64748b);
    border-radius: 9px;
}
.rd-head { font-size: 0.70rem; color: #94a3b8; font-weight: 600; margin-bottom: 5px; }
.rd-lbl { font-size: 0.68rem; color: #94a3b8; }
.rd-eq { font-size: 0.92rem; font-weight: 700; }
.rd-op { color: #64748b; margin: 0 5px; font-weight: 700; }
.rd-d20 { font-size: 0.68rem; color: #94a3b8; margin-left: 8px; }
.rd-verdict { font-size: 0.74rem; color: #e2e8f0; line-height: 1.45; margin-top: 6px; }

/* 政策路径 / 点阵图：点阵 → 2Y/10Y → 折现率 → 估值，和利率驱动分解同一条链 */
.policy-path {
    margin: 0 0 12px; padding: 9px 11px;
    background: rgba(6, 9, 19, 0.55);
    border: 1px solid rgba(148, 163, 184, 0.12);
    border-left: 3px solid #f59e0b;
    border-radius: 9px;
}
.pp-head {
    font-size: 0.70rem; color: #94a3b8; font-weight: 600; margin-bottom: 6px;
    display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap;
}
.pp-meta { color: #cbd5e1; }
.pp-body { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
.pp-cells { display: flex; gap: 6px; flex: 0 0 auto; }
.pp-cell {
    min-width: 52px; padding: 4px 6px; text-align: center;
    background: rgba(148, 163, 184, 0.06); border-radius: 6px;
}
.pp-yr { font-size: 0.62rem; color: #94a3b8; }
.pp-val { font-size: 0.88rem; font-weight: 700; color: #e2e8f0; }
.pp-chg { font-size: 0.60rem; }
.pp-chg.up { color: #f87171; }
.pp-chg.down { color: #34d399; }
.pp-chg.flat { color: #94a3b8; }
.pp-chart { flex: 1 1 220px; min-width: 200px; }
.pp-verdict { font-size: 0.74rem; color: #e2e8f0; line-height: 1.45; margin-top: 6px; }

/* 政策路径卡：合并 FOMC 倒计时 + 点阵 + 2Y + 2s10s，跨两列占满雷达区宽度。
   点阵直接定价的是短端 2Y，2s10s = 10Y − 2Y 是短端到长端的接口，所以它们是一组。 */
.policy-strip {
    grid-column: 1 / -1;
    background: linear-gradient(90deg, rgba(168, 85, 247, 0.10) 0%, rgba(15, 23, 42, 0.78) 100%);
    border: 1px solid rgba(168, 85, 247, 0.28);
    border-left: 3px solid var(--cyc-color, #a855f7);
    border-radius: 10px;
    padding: 11px 14px;
}
.policy-strip .pp-head { margin-bottom: 7px; }
.pp-fomc {
    display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
    font-size: 0.80rem; color: #e2e8f0; margin-bottom: 8px;
}
.pp-fomc-num { font-size: 1.15rem; font-weight: 800; line-height: 1; }
.pp-unit { font-size: 0.62rem; font-weight: 600; color: #94a3b8; margin-left: 1px; }
.pp-curve { font-size: 0.72rem; color: #94a3b8; margin-top: 5px; }

.trading-box {
    background: rgba(15, 23, 42, 0.78);
    border: 1px solid rgba(148, 163, 184, 0.14);
    border-left: 3px solid var(--tb-color, #3b82f6);
    border-radius: 9px;
    padding: 10px 13px;
    margin-top: 10px;
    font-size: 0.80rem;
    line-height: 1.55;
    color: #e2e8f0;
}
.tb-row { margin-bottom: 4px; }
.tb-row:last-child { margin-bottom: 0; }
.tb-tag {
    display: inline-block; font-size: 0.70rem; font-weight: 700;
    padding: 1px 6px; border-radius: 4px; margin-right: 6px; letter-spacing: 0.03em;
}
.tb-logic { background: rgba(59, 130, 246, 0.22); color: #93c5fd; }
.tb-signal-green { background: rgba(16, 185, 129, 0.20); color: #6ee7b7; }
.tb-signal-yellow { background: rgba(245, 158, 11, 0.20); color: #fcd34d; }
.tb-signal-red { background: rgba(239, 68, 68, 0.22); color: #fca5a5; }
.tb-signal-unknown { background: rgba(148, 163, 184, 0.22); color: #cbd5e1; }

.prog-row { margin-bottom: 10px; }
.prog-head { display: flex; justify-content: space-between; font-size: 0.80rem; margin-bottom: 4px; color: #e2e8f0; }
.prog-track { width: 100%; height: 8px; background: rgba(148, 163, 184, 0.14); border-radius: 99px; overflow: hidden; }
.prog-fill { height: 100%; border-radius: 99px; }

.countdown-box {
    display: flex; align-items: center; justify-content: space-between;
    background: linear-gradient(90deg, rgba(245, 158, 11, 0.12) 0%, rgba(15, 23, 42, 0.7) 100%);
    border: 1px solid rgba(245, 158, 11, 0.28);
    border-radius: 10px;
    padding: 10px 14px;
    margin-bottom: 12px;
}
.cd-num { font-size: 1.55rem; font-weight: 800; color: #fbbf24; line-height: 1; }
.cd-lbl { font-size: 0.74rem; color: #cbd5e1; }

.aaii-stack {
    display: flex; width: 100%; height: 14px; border-radius: 99px; overflow: hidden;
    margin: 8px 0 12px 0; border: 1px solid rgba(148, 163, 184, 0.18);
}

.cta-table { width: 100%; border-collapse: collapse; font-size: 0.80rem; margin-top: 6px; }
.cta-table th {
    text-align: left; color: #94a3b8; font-weight: 600; font-size: 0.72rem;
    text-transform: uppercase; letter-spacing: 0.04em;
    padding: 7px 10px; border-bottom: 1px solid rgba(148, 163, 184, 0.18);
}
.cta-table td {
    padding: 9px 10px; border-bottom: 1px solid rgba(148, 163, 184, 0.08); color: #e2e8f0;
}
.cta-table tr:last-child td { border-bottom: none; }

.whatif-result {
    background: rgba(59, 130, 246, 0.10);
    border: 1px solid rgba(59, 130, 246, 0.28);
    border-radius: 9px;
    padding: 9px 12px;
    font-size: 0.82rem;
    color: #e2e8f0;
    margin-top: 6px;
}

.due-badge {
    display: inline-block; background-color: rgba(239, 68, 68, 0.28); color: #fecaca;
    border: 1px solid #f87171; border-radius: 6px;
    padding: 2px 8px; font-size: 0.75rem; font-weight: 700; margin-bottom: 4px;
}
.ok-badge {
    display: inline-block; background-color: rgba(16, 185, 129, 0.24); color: #a7f3d0;
    border: 1px solid #34d399; border-radius: 6px;
    padding: 2px 8px; font-size: 0.75rem; font-weight: 600; margin-bottom: 4px;
}
.sync-pill {
    display: flex; align-items: center; justify-content: space-between;
    background: rgba(15, 23, 42, 0.85);
    border: 1px solid rgba(56, 189, 248, 0.35);
    border-radius: 8px;
    padding: 7px 10px;
    font-size: 0.76rem;
    color: #e2e8f0;
    margin-bottom: 10px;
}
.src-links { font-size: 0.79rem; margin: 4px 0 8px 0; line-height: 1.6; color: #94a3b8; }
.src-links a { color: #7dd3fc !important; text-decoration: none; font-weight: 600; }
.src-links a:hover { color: #bae6fd !important; text-decoration: underline; }

.footer-grid { display: grid; grid-template-columns: repeat(7, 1fr); gap: 8px; margin-top: 10px; }
@media (max-width: 1180px) {
    .footer-grid { grid-template-columns: repeat(3, 1fr); }
}
.src-card {
    background: rgba(13, 19, 34, 0.75);
    border: 1px solid var(--border-subtle);
    border-radius: 9px;
    padding: 9px 11px;
    font-size: 0.73rem;
}
.src-card-title { font-weight: 700; color: #e2e8f0; margin-bottom: 3px; }
.src-card-sub { color: #94a3b8; line-height: 1.35; }
.src-card a { color: #7dd3fc !important; text-decoration: none; font-weight: 600; }
.src-card a:hover { text-decoration: underline; }

/* ============ v3 新增：unknown 灰灯 / 三层状态 / 事件条 / 缓冲表 ============ */
.led-grey, .led-unknown { background: #64748b; box-shadow: 0 0 8px rgba(100, 116, 139, 0.55); }
.pill-grey { background: rgba(100, 116, 139, 0.18); color: #cbd5e1; border: 1px solid rgba(148, 163, 184, 0.45); }

.layer-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-bottom: 12px; overflow: visible; }
/* 预防性放开：Streamlit 的 markdown 容器可能因表格横向滚动而形成裁剪盒，
   会把绝对定位的气泡切掉。凡是装了 .layer-grid 的容器一律放行（无害）。 */
div[data-testid="stMarkdownContainer"]:has(.layer-grid),
div[data-testid="stMarkdown"]:has(.layer-grid),
div[data-testid="stVerticalBlock"] > div:has(.layer-grid) {
    overflow: visible !important;
}
@media (max-width: 1180px) { .layer-grid { grid-template-columns: 1fr; } }
.layer-card {
    background: linear-gradient(180deg, #10182b 0%, #0b1120 100%);
    border: 1px solid var(--border-subtle);
    border-radius: 12px;
    padding: 12px 14px;
    position: relative;
    /* 原来是 hidden —— 会把 .tip 的悬停气泡整块裁掉。改为 visible，
       顶部高光条（::before）补圆角，避免在卡片圆角处露出直角。 */
    overflow: visible;
}
.layer-card:hover { z-index: 30; }
.layer-card::before {
    content: ""; position: absolute; top: 0; left: 0; right: 0; height: 2px;
    background: var(--layer-accent, #3b82f6); opacity: 0.9;
    border-radius: 12px 12px 0 0;
}
.layer-name {
    font-size: 0.73rem; font-weight: 700; color: #94a3b8;
    letter-spacing: 0.06em; text-transform: uppercase; margin-bottom: 2px;
}
.layer-verdict { font-size: 1.02rem; font-weight: 700; line-height: 1.25; }
.layer-count { font-size: 0.72rem; color: #94a3b8; margin-top: 3px; }
.layer-asof {
    float: right; font-family: 'JetBrains Mono', monospace;
    font-size: 0.66rem; color: #64748b;
}
.layer-items { margin-top: 10px; display: flex; flex-direction: column; gap: 8px; }
.layer-item {
    display: flex; flex-direction: column; gap: 2px;
    padding-top: 6px; border-top: 1px solid rgba(148, 163, 184, 0.08);
    font-size: 0.78rem; color: #e2e8f0;
}
.layer-item:first-child { padding-top: 0; border-top: none; }
.layer-item .li-top {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
}
.layer-item .li-name {
    display: flex; align-items: center; gap: 7px;
    white-space: nowrap; flex-shrink: 0; font-weight: 600; color: #e2e8f0;
}
.layer-item .li-val {
    font-weight: 700; color: #f8fafc; white-space: nowrap; flex-shrink: 0;
}
.layer-item .li-note {
    color: #94a3b8; font-size: 0.70rem; font-weight: 400;
    padding-left: 15px; line-height: 1.35;
}
/* 指标专属标记（如 AAII 极冷买点）：只在特定区间出现，不改变灯色语义 */
.li-flag {
    font-size: 0.62rem; font-weight: 700; letter-spacing: 0.02em;
    padding: 1px 5px; border-radius: 4px; white-space: nowrap;
    background: rgba(16, 185, 129, 0.16); color: #6ee7b7;
    border: 1px solid rgba(16, 185, 129, 0.42);
}
/* 层色被规则封顶时的提示（如 RSP/SPY 未共证） */
.layer-cap {
    font-size: 0.68rem; font-weight: 600; color: #fbbf24;
    background: rgba(245, 158, 11, 0.12);
    border: 1px solid rgba(245, 158, 11, 0.34);
    border-radius: 5px; padding: 2px 7px; margin-top: 5px; line-height: 1.3;
}
/* ---- 指标悬停释义（纯 CSS，零 JS，0 延迟）----
   结构：<span class="tip"><span class="tip-i">?</span><span class="tip-b">富文本</span></span>
   用真实子元素而非 ::after + attr()：可以加粗关键词、写多行，且不受伪元素渲染差异影响。
   依赖 .layer-card{overflow:visible}（气泡要溢出卡片边界）。 */
.tip { position: relative; display: inline-flex; align-items: center; flex-shrink: 0; }
.tip-i {
    display: inline-flex; align-items: center; justify-content: center;
    width: 13px; height: 13px; border-radius: 50%;
    border: 1px solid rgba(148, 163, 184, 0.42);
    color: #94a3b8; font-size: 0.56rem; font-weight: 700; line-height: 1;
    cursor: help;
    transition: border-color 0.12s ease, color 0.12s ease, background 0.12s ease;
}
.li-name:hover .tip-i {
    border-color: #60a5fa; color: #bfdbfe; background: rgba(59, 130, 246, 0.20);
}
.tip-b {
    /* 向下展开：指标行多在卡片上部，向上展开时卡片一贴到视口顶部就会被裁掉标题行；
       向下展开则在"贴顶"场景下始终完整，代价是遮住同卡片后续行（点击无关，可接受）。 */
    position: absolute; left: -12px; top: calc(100% + 9px);
    width: 274px; z-index: 70;
    background: #070d18; color: #e2e8f0;
    border: 1px solid rgba(148, 163, 184, 0.38);
    border-radius: 8px; padding: 9px 11px;
    font-size: 0.72rem; font-weight: 500; line-height: 1.56;
    text-align: left; letter-spacing: 0;
    white-space: normal; word-break: break-word;
    box-shadow: 0 14px 34px rgba(0, 0, 0, 0.66);
    /* 用 display 切换而不是 opacity：深色气泡 + 深色页面，0.13s 过渡期内几乎不可见，
       且截图/快速扫视都会漏掉；display 切换零延迟必定可见，入场动画交给 keyframes。 */
    display: none;
    pointer-events: none;
}
.tip-b b { color: #f8fafc; font-weight: 700; }
.tip-b .tb-k { color: #93c5fd; font-weight: 700; }
.li-name:hover .tip-b,
.tip:hover .tip-b { display: block; animation: tipIn 0.13s ease-out; }
@keyframes tipIn {
    from { opacity: 0; transform: translateY(4px); }
    to   { opacity: 1; transform: translateY(0); }
}

.event-strip {
    display: flex; align-items: center; justify-content: space-between; gap: 16px;
    background: linear-gradient(90deg, rgba(245, 158, 11, 0.10) 0%, rgba(15, 23, 42, 0.75) 100%);
    border: 1px solid rgba(245, 158, 11, 0.26);
    border-left: 3px solid #f59e0b;
    border-radius: 10px;
    padding: 12px 16px;
    margin-bottom: 12px;
    flex-wrap: nowrap;
}
.event-strip .ev-tag {
    font-size: 0.68rem; font-weight: 700; letter-spacing: 0.06em;
    background: rgba(245, 158, 11, 0.22); color: #fcd34d;
    padding: 1px 7px; border-radius: 4px;
}
.event-strip .ev-main { font-size: 0.84rem; color: #e2e8f0; }
.event-strip .ev-q { font-size: 0.72rem; color: #94a3b8; }
.event-strip .ev-num { font-size: 1.35rem; font-weight: 800; color: #fbbf24; line-height: 1; }

.data-warn {
    display: flex; align-items: center; gap: 10px;
    background: rgba(100, 116, 139, 0.16);
    border: 1px solid rgba(148, 163, 184, 0.40);
    border-left: 3px solid #94a3b8;
    border-radius: 9px; padding: 9px 14px; margin-bottom: 12px;
    font-size: 0.80rem; color: #e2e8f0;
}
.data-warn .dw-tag {
    font-size: 0.68rem; font-weight: 700; letter-spacing: 0.06em;
    background: rgba(148, 163, 184, 0.25); color: #e2e8f0;
    padding: 1px 7px; border-radius: 4px; white-space: nowrap;
}

.buffer-table { width: 100%; border-collapse: collapse; font-size: 0.80rem; }
.buffer-table th {
    text-align: left; color: #94a3b8; font-weight: 600; font-size: 0.71rem;
    text-transform: uppercase; letter-spacing: 0.04em;
    padding: 7px 10px; border-bottom: 1px solid rgba(148, 163, 184, 0.18);
}
.buffer-table td {
    padding: 7px 10px; border-bottom: 1px solid rgba(148, 163, 184, 0.07); color: #e2e8f0;
}
.buffer-table tr:last-child td { border-bottom: none; }
.buffer-table td.buf { font-weight: 700; text-align: right; white-space: nowrap; }
.buffer-table td.buf-wide { color: #34d399; }
.buffer-table td.buf-tight { color: #fbbf24; }
.buffer-table td.buf-crit { color: #f87171; }

.div-alert {
    display: flex; align-items: center; gap: 9px;
    background: rgba(239, 68, 68, 0.12);
    border: 1px solid rgba(239, 68, 68, 0.40);
    border-left: 3px solid #ef4444;
    border-radius: 8px; padding: 8px 12px; margin-top: 10px;
    font-size: 0.78rem; color: #fca5a5;
}
.div-alert .da-tag {
    font-size: 0.67rem; font-weight: 700; letter-spacing: 0.05em;
    background: rgba(239, 68, 68, 0.26); color: #fecaca;
    padding: 1px 6px; border-radius: 4px; white-space: nowrap;
}
.layer-mini { display: flex; flex-direction: column; gap: 5px; margin-top: 7px; }
.layer-mini .lm-row { display: flex; align-items: center; gap: 7px; font-size: 0.72rem; color: #cbd5e1; }
.layer-mini .lm-bar { flex: 1; height: 5px; background: rgba(148, 163, 184, 0.16); border-radius: 99px; overflow: hidden; display: flex; }

/* ============ v3.1 新增：交易行动条 / 事件+周期双栏 / 滞后态 ============ */
.action-bar {
    /* 视觉容器。真正的 sticky 挂在它的 Streamlit 外层 element-container 上（见下条），
       因为 markdown 容器高度 = 内容高度，元素自身 sticky 没有活动空间。
       紧凑化：detail 折叠成「依据」气泡（absolute 浮层，不撑高 sticky 条），
       常驻高度压到单行 ≈ 44px，避免在矮窗口里吃掉 20% 屏高。 */
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    /* 不透明背景：sticky 时下方内容会从半透明背景里透出来，必须做实 */
    background: linear-gradient(90deg, #0d1626 0%, #0c1422 100%);
    border: 1px solid rgba(148, 163, 184, 0.22);
    border-left: 4px solid var(--act-color, #f59e0b);
    border-radius: 10px;
    padding: 6px 12px;
    margin-bottom: 8px;
    box-shadow: 0 6px 20px rgba(0, 0, 0, 0.30);
}
.act-left { display: flex; align-items: center; gap: 9px; flex-wrap: wrap; min-width: 0; }
.act-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.act-tag {
    font-size: 0.60rem; font-weight: 800; letter-spacing: 0.06em; text-transform: uppercase;
    padding: 2px 6px; border-radius: 4px;
    background: rgba(59, 130, 246, 0.22); color: #93c5fd; white-space: nowrap;
}
.act-title { font-size: 0.92rem; font-weight: 800; color: #f8fafc; line-height: 1.3; }
.act-chips { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
.act-chip {
    font-size: 0.70rem; font-weight: 700; padding: 2px 8px; border-radius: 999px;
    background: rgba(6, 9, 19, 0.65); border: 1px solid rgba(148, 163, 184, 0.28); color: #e2e8f0;
    white-space: nowrap;
}
/* 「依据 / 提示」可折叠浮层：默认收起，展开时 absolute 悬浮，不改变 sticky 条高度 */
.act-more { position: relative; display: inline-flex; }
.act-more > summary {
    list-style: none; cursor: pointer; white-space: nowrap;
    font-size: 0.70rem; font-weight: 700; padding: 2px 9px; border-radius: 999px;
    background: rgba(59, 130, 246, 0.16); border: 1px solid rgba(59, 130, 246, 0.42); color: #93c5fd;
    transition: background 0.12s ease;
}
.act-more > summary::-webkit-details-marker { display: none; }
.act-more > summary::marker { content: ""; }
.act-more > summary:hover { background: rgba(59, 130, 246, 0.30); }
.act-more[open] > summary { background: rgba(59, 130, 246, 0.34); color: #bfdbfe; }
.act-sub {
    position: absolute; right: 0; top: calc(100% + 7px);
    width: min(460px, 80vw); z-index: 965;
    background: #0a1220; border: 1px solid rgba(148, 163, 184, 0.34);
    border-radius: 8px; padding: 9px 11px;
    font-size: 0.74rem; color: #cbd5e1; line-height: 1.55;
    box-shadow: 0 14px 34px rgba(0, 0, 0, 0.60);
}
.act-chip-red { border-color: rgba(239, 68, 68, 0.55); color: #fca5a5; background: rgba(239, 68, 68, 0.14); }
.act-chip-amber { border-color: rgba(245, 158, 11, 0.55); color: #fcd34d; background: rgba(245, 158, 11, 0.14); }
.act-chip-green { border-color: rgba(16, 185, 129, 0.55); color: #6ee7b7; background: rgba(16, 185, 129, 0.14); }

/* 粘性行动条：必须挂在外层 element-container 上——它的父级 stVerticalBlock 才是整页高度，
   元素自身 sticky 会被"等高父容器"锁死（实测无效）。:has() 需要 Chrome 105+/Safari 15.4+。 */
div[data-testid="stVerticalBlock"] > div:has(> div > div > .action-bar),
div[data-testid="stVerticalBlock"] > div:has(.action-bar) {
    position: sticky;
    top: 3.6rem;
    z-index: 940;
    border-radius: 12px;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.45);
}

/* ============ 首屏紧凑化：事件 chip 横带 / 折叠区 / 层脚注 ============ */
.layer-foot {
    display: flex; gap: 8px; align-items: center; flex-wrap: wrap;
    font-size: 0.71rem; color: #94a3b8; margin: -4px 2px 12px;
}
.layer-foot b { color: #cbd5e1; font-weight: 700; }

.chip-rail {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 8px; margin-bottom: 10px;
}
.ev-chip {
    display: flex; align-items: center; gap: 9px; min-width: 0;
    padding: 8px 11px; border-radius: 9px;
    background: linear-gradient(90deg, rgba(15, 23, 42, 0.88) 0%, rgba(15, 23, 42, 0.70) 100%);
    border: 1px solid rgba(148, 163, 184, 0.20);
    border-left: 3px solid var(--c, #64748b);
}
.ev-chip .ec-lbl {
    font-size: 0.64rem; font-weight: 800; letter-spacing: 0.05em;
    color: #94a3b8; text-transform: uppercase; white-space: nowrap;
}
.ev-chip .ec-val {
    font-family: 'JetBrains Mono', Consolas, monospace;
    font-size: 1.02rem; font-weight: 800; color: #f8fafc;
    white-space: nowrap; line-height: 1;
}
.ev-chip .ec-sub {
    font-size: 0.67rem; color: #94a3b8;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0;
}
@media (max-width: 1180px) { .chip-rail { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 680px)  { .chip-rail { grid-template-columns: 1fr; } }

details.more-fold { margin: 0 0 12px; }
details.more-fold > summary {
    cursor: pointer; user-select: none; list-style: none;
    font-size: 0.72rem; color: #7dd3fc; padding: 3px 2px;
}
details.more-fold > summary::-webkit-details-marker { display: none; }
details.more-fold > summary:hover { color: #bae6fd; }
details.more-fold[open] > summary { color: #94a3b8; margin-bottom: 8px; }
details.more-fold > summary::before { content: "▸ "; }
details.more-fold[open] > summary::before { content: "▾ "; }

.buffer-wrap { margin-bottom: 12px; }
.buffer-head {
    display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap;
    font-size: 0.76rem; color: #94a3b8; margin-bottom: 3px;
}
.buffer-head b { color: #cbd5e1; }

.event-cycle-grid {
    display: grid; grid-template-columns: repeat(2, 1fr); gap: 12px; margin-bottom: 12px;
}
.fomc-strip {
    display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: nowrap;
    background: linear-gradient(90deg, rgba(168, 85, 247, 0.10) 0%, rgba(15, 23, 42, 0.78) 100%);
    border: 1px solid rgba(168, 85, 247, 0.28);
    border-left: 3px solid #a855f7;
    border-radius: 10px;
    padding: 12px 16px;
    height: 100%;
}
.fomc-strip .fm-tag {
    font-size: 0.68rem; font-weight: 700; letter-spacing: 0.06em;
    background: rgba(168, 85, 247, 0.22); color: #d8b4fe;
    padding: 1px 7px; border-radius: 4px;
}
.cat-strip {
    display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: nowrap;
    background: linear-gradient(90deg, rgba(59, 130, 246, 0.10) 0%, rgba(15, 23, 42, 0.78) 100%);
    border: 1px solid rgba(59, 130, 246, 0.28);
    border-left: 3px solid #3b82f6;
    border-radius: 10px;
    padding: 12px 16px;
    height: 100%;
}
.cat-strip .ct-tag {
    font-size: 0.68rem; font-weight: 700; letter-spacing: 0.06em;
    background: rgba(59, 130, 246, 0.22); color: #93c5fd;
    padding: 1px 7px; border-radius: 4px;
}
.mini-prob-row {
    display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px;
}
.mini-prob-pill {
    display: inline-flex; align-items: center; gap: 5px;
    font-size: 0.71rem; padding: 2px 8px; border-radius: 6px;
    background: rgba(6, 9, 19, 0.65); border: 1px solid rgba(148, 163, 184, 0.22);
    color: #e2e8f0; white-space: nowrap;
}
.mini-prob-pill b { font-family: 'JetBrains Mono', Consolas, monospace; color: #f8fafc; }
.mini-prob-pill.hot { border-color: rgba(168, 85, 247, 0.55); background: rgba(168, 85, 247, 0.16); }
.mini-prob-pill.soon { border-color: rgba(245, 158, 11, 0.55); background: rgba(245, 158, 11, 0.14); color: #fcd34d; }
.mini-prob-pill.urgent { border-color: rgba(239, 68, 68, 0.55); background: rgba(239, 68, 68, 0.15); color: #fca5a5; }
.mini-prob-pill.cool { border-color: rgba(56, 189, 248, 0.50); background: rgba(56, 189, 248, 0.14); color: #7dd3fc; }
.fomc-strip .ev-main, .cat-strip .ev-main, .cycle-strip .ev-main { font-size: 0.84rem; color: #e2e8f0; }
.fomc-strip .ev-q, .cat-strip .ev-q, .cycle-strip .ev-q { font-size: 0.72rem; color: #94a3b8; }
.fomc-strip .ev-num, .cat-strip .ev-num, .cycle-strip .ev-num { font-size: 1.35rem; font-weight: 800; line-height: 1; }
@media (max-width: 1180px) { .event-cycle-grid { grid-template-columns: 1fr; } }
.event-cycle-grid .event-strip { margin-bottom: 0; height: 100%; }
.cycle-strip {
    display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: nowrap;
    background: linear-gradient(90deg, rgba(56, 189, 248, 0.08) 0%, rgba(15, 23, 42, 0.78) 100%);
    border: 1px solid rgba(148, 163, 184, 0.22);
    border-left: 3px solid var(--cyc-color, #38bdf8);
    border-radius: 10px;
    padding: 12px 16px;
    height: 100%;
}
.strip-body { flex: 1; min-width: 0; }
.strip-metrics { display: flex; gap: 18px; align-items: center; flex-shrink: 0; }
.strip-metric-box { text-align: right; white-space: nowrap; }
@media (max-width: 680px) {
    .event-strip, .cycle-strip, .fomc-strip, .cat-strip { flex-wrap: wrap; }
}
.cycle-strip .cy-tag {
    font-size: 0.68rem; font-weight: 700; letter-spacing: 0.06em;
    background: rgba(56, 189, 248, 0.18); color: #7dd3fc;
    padding: 1px 7px; border-radius: 4px;
}
.buffer-table td.buf-stale { color: #94a3b8; font-weight: 600; }
.stale-badge {
    display: inline-block; font-size: 0.67rem; font-weight: 700;
    padding: 1px 5px; border-radius: 4px; margin-left: 5px;
    background: rgba(245, 158, 11, 0.20); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.45);
}

/* ============ v3.3 新增：状态跃迁告警条 / 方向变化着色 ============ */
.trans-bar {
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    background: rgba(15, 23, 42, 0.82);
    border: 1px solid rgba(148, 163, 184, 0.20);
    border-left: 3px solid var(--tr-color, #64748b);
    border-radius: 9px;
    padding: 8px 14px;
    margin-bottom: 12px;
    font-size: 0.79rem;
    color: #e2e8f0;
}
.trans-bar.live-alert {
    background: linear-gradient(90deg, rgba(245, 158, 11, 0.14) 0%, rgba(15, 23, 42, 0.88) 100%);
    border-color: rgba(245, 158, 11, 0.45);
}
.trans-tag {
    display: inline-block; font-size: 0.68rem; font-weight: 800; letter-spacing: 0.05em;
    padding: 1px 7px; border-radius: 4px; margin-right: 8px;
    background: rgba(148, 163, 184, 0.22); color: #e2e8f0;
}
.trans-tag.hot { background: rgba(239, 68, 68, 0.24); color: #fca5a5; }
.trans-tag.good { background: rgba(16, 185, 129, 0.22); color: #6ee7b7; }
.trans-tag.warn { background: rgba(245, 158, 11, 0.24); color: #fcd34d; }
.trans-meta { font-size: 0.72rem; color: #94a3b8; white-space: nowrap; }
.jump-badge {
    display: inline-block; font-size: 0.68rem; font-weight: 700;
    padding: 1px 6px; border-radius: 4px; margin-left: 6px; vertical-align: middle;
    background: rgba(245, 158, 11, 0.20); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.45);
}
.jump-badge.worse { background: rgba(239, 68, 68, 0.22); color: #fca5a5; border-color: rgba(239, 68, 68, 0.50); }
.jump-badge.better { background: rgba(16, 185, 129, 0.20); color: #6ee7b7; border-color: rgba(16, 185, 129, 0.45); }
.d-good { color: #34d399; font-weight: 600; }
.d-bad { color: #f87171; font-weight: 600; }
.d-flat { color: #94a3b8; }
</style>
""",
    unsafe_allow_html=True,
)


# =========================================================
# 3. Secrets、环境变量与 GitHub 云端持久化引擎
# =========================================================
def load_env_file() -> dict:
    env_vars = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env_vars[k.strip()] = v.strip().strip('"').strip("'")
    return env_vars


def get_secret(key: str, default: str = "") -> str:
    """优先级：Streamlit Cloud Secrets > 系统环境变量 > 本地 .env"""
    try:
        if key in st.secrets:
            val = st.secrets[key]
            if val is not None and str(val).strip() != "":
                return str(val).strip()
    except Exception:
        pass
    env_val = os.getenv(key)
    if env_val is not None and env_val.strip() != "":
        return env_val.strip()
    local_env = load_env_file()
    if key in local_env and local_env[key] != "":
        return local_env[key]
    return default


def get_github_settings() -> dict:
    token = get_secret("GITHUB_TOKEN", "")
    repo = get_secret("GITHUB_REPO", "")       # 格式：owner/repo
    branch = get_secret("GITHUB_BRANCH", "main")
    config_path = get_secret("GITHUB_CONFIG_PATH", "macro_config.json")
    enabled = bool(token and repo and "/" in repo)
    return {
        "enabled": enabled,
        "token": token,
        "repo": repo,
        "branch": branch,
        "config_path": config_path,
    }


def _github_headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "US-Macro-Monitor-Cloud",
    }


@st.cache_data(ttl=60, show_spinner=False)
def fetch_github_config_cached(repo: str, branch: str, path: str, token: str) -> dict:
    """从 GitHub 仓库实时读取最新 macro_config.json（60 秒缓存，支持多访客共享同步）"""
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    try:
        r = requests.get(
            url,
            headers=_github_headers(token),
            params={"ref": branch},
            timeout=12,
        )
        r.raise_for_status()
        payload = r.json()
        raw_b64 = payload.get("content", "")
        decoded = base64.b64decode(raw_b64).decode("utf-8")
        data = json.loads(decoded)
        return {"data": data, "sha": payload.get("sha"), "error": None}
    except Exception as e:
        return {"data": None, "sha": None, "error": str(e)}


def load_config_with_meta() -> tuple[dict, str, str | None]:
    cfg = DEFAULT_CONFIG.copy()
    gh = get_github_settings()
    sync_err = None
    mode = "local"

    if CONFIG_FILE.exists():
        try:
            saved_local = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            cfg.update(saved_local)
        except Exception:
            pass

    if gh["enabled"]:
        res = fetch_github_config_cached(gh["repo"], gh["branch"], gh["config_path"], gh["token"])
        if res["data"] is not None:
            cfg.update(res["data"])
            mode = "github"
        else:
            sync_err = f"GitHub 读取失败，已回退本地副本: {res['error']}"

    env_proxy = get_secret("HTTP_PROXY", "")
    if env_proxy:
        cfg["proxy_enabled"] = True
        cfg["proxy_url"] = env_proxy
    else:
        # 云端环境（Linux/Streamlit Cloud）若未显式配置 HTTP_PROXY，强制关闭本地回环代理防止全站断流
        raw_px = str(cfg.get("proxy_url", "")).lower()
        if gh["enabled"] or os.name != "nt" or ("127.0.0.1" in raw_px) or ("localhost" in raw_px):
            cfg["proxy_enabled"] = False
            cfg["proxy_url"] = ""

    return cfg, mode, sync_err


def save_config_updates(updates: dict, commit_msg: str = "Update macro_config.json via dashboard") -> tuple[bool, str]:
    """
    安全增量保存。
    - 启用 GitHub 持久化时：先 GET 远端最新 JSON 与 sha，仅合并 updates 后提交。
    - 遇到 409 / 422（sha 已被 Actions 或另一个管理员推进）自动重拉 sha 重试一次。
    - 远端失败时**不再写本地**：避免"本容器好像存住了、刷新又变回去"的假成功。
      （Streamlit Cloud 容器重启会清空本地文件，暂存到本地反而误导。）
    """
    gh = get_github_settings()

    def _write_local(payload: dict) -> None:
        local_cfg = DEFAULT_CONFIG.copy()
        if CONFIG_FILE.exists():
            try:
                local_cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
            except Exception:
                pass
        local_cfg.update(payload)
        try:
            tmp_file = CONFIG_FILE.with_suffix(".json.tmp")
            tmp_file.write_text(json.dumps(local_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp_file.replace(CONFIG_FILE)
        except Exception:
            pass

    if not gh["enabled"]:
        _write_local(updates)
        return True, "已保存到本地 macro_config.json（云端重启后会重置，建议在 Secrets 配置 GITHUB_TOKEN 持久化）"

    url = f"https://api.github.com/repos/{gh['repo']}/contents/{gh['config_path']}"
    headers = _github_headers(gh["token"])
    last_err = "未知错误"

    for attempt in range(2):
        try:
            sha = None
            remote_cfg = DEFAULT_CONFIG.copy()
            r_get = requests.get(url, headers=headers, params={"ref": gh["branch"]}, timeout=12)
            if r_get.status_code == 200:
                g_json = r_get.json()
                sha = g_json.get("sha")
                try:
                    remote_data = json.loads(base64.b64decode(g_json.get("content", "")).decode("utf-8"))
                    remote_cfg.update(remote_data)
                except Exception:
                    pass
            elif r_get.status_code != 404:
                r_get.raise_for_status()

            remote_cfg.update(updates)
            remote_cfg["proxy_enabled"] = False
            remote_cfg["proxy_url"] = ""

            content_str = json.dumps(remote_cfg, ensure_ascii=False, indent=2) + "\n"
            body = {
                "message": commit_msg,
                "content": base64.b64encode(content_str.encode("utf-8")).decode("ascii"),
                "branch": gh["branch"],
            }
            if sha:
                body["sha"] = sha

            r_put = requests.put(url, headers=headers, json=body, timeout=15)

            # 并发冲突：Actions 定时任务或另一个管理员先提交了，重拉 sha 再来一次
            if r_put.status_code in (409, 422) and attempt == 0:
                last_err = f"HTTP {r_put.status_code}（commit sha 冲突，正在重试）"
                time.sleep(1.5)
                continue

            r_put.raise_for_status()

            _write_local(updates)
            fetch_github_config_cached.clear()
            return True, "已同步提交至 GitHub 云端仓库，所有访客刷新即同步"

        except Exception as e:
            last_err = str(e)
            if attempt == 0:
                time.sleep(1.0)
                continue
            break

    return False, (
        f"GitHub 同步保存失败：{last_err}。"
        "本次未写入本地，请稍后重试（避免出现「本地看似存住、刷新又回退」的假成功）。"
    )


def parse_iso_date(s: str) -> date | None:
    try:
        return datetime.strptime(str(s).strip()[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def get_manual_freshness(cfg: dict, now_bj: datetime) -> dict:
    today = now_bj.date()

    def latest_release(target_weekday: int, release_hour: int) -> date:
        days_back = (now_bj.weekday() - target_weekday) % 7
        if days_back == 0 and now_bj.hour < release_hour:
            days_back = 7
        return today - timedelta(days=days_back)

    def next_release(target_weekday: int, release_hour: int) -> date:
        days_ahead = (target_weekday - now_bj.weekday()) % 7
        if days_ahead == 0 and now_bj.hour >= release_hour:
            days_ahead = 7
        return today + timedelta(days=days_ahead)

    rules = {
        "aaii": ("aaii_updated", 3, 22),   # 周四 22:00
        "eps": ("eps_updated", 4, 23),     # 周五 23:00
        "cta": ("cta_updated", 0, 12),     # 周一 12:00
    }

    status = {}
    for key, (field, wd, hr) in rules.items():
        last_dt = parse_iso_date(cfg.get(field, ""))
        exp_dt = latest_release(wd, hr)
        nxt_dt = next_release(wd, hr)
        days_ago = (today - last_dt).days if last_dt else 999
        is_due = (last_dt is None) or (last_dt < exp_dt) or (days_ago >= 8)
        status[key] = {
            "is_due": is_due,
            "last_str": last_dt.strftime("%Y-%m-%d") if last_dt else "未记录",
            "days_ago": days_ago,
            "expected_str": exp_dt.strftime("%Y-%m-%d"),
            "next_str": nxt_dt.strftime("%m-%d"),
        }
    return status


def render_source_links(key: str) -> str:
    links = MANUAL_SOURCES[key]["links"]
    parts = [f'<a href="{url}" target="_blank">🔗 {label}</a>' for label, url in links]
    return f'<div class="src-links">{" &nbsp;|&nbsp; ".join(parts)}</div>'


def render_mod_head(kicker: str, title: str, meta: str, pill_text: str, pill_cls: str) -> str:
    return (
        f'<div class="mod-head">'
        f'<div><div class="mod-kicker">{kicker}</div>'
        f'<div class="mod-title">{title}</div>'
        f'<div class="mod-meta">{meta}</div></div>'
        f'<span class="pill {pill_cls}">{pill_text}</span>'
        f'</div>'
    )


def render_trading_box(logic: str, signal: str, level: str = "yellow") -> str:
    color_map = {"green": "#10b981", "yellow": "#f59e0b", "red": "#ef4444", "unknown": "#64748b"}
    c = color_map.get(level, "#3b82f6")
    sig_cls = f"tb-signal-{level}" if level in color_map else "tb-logic"
    return (
        f'<div class="trading-box" style="--tb-color:{c};">'
        f'<div class="tb-row"><span class="tb-tag tb-logic">交易逻辑</span>{logic}</div>'
        f'<div class="tb-row"><span class="tb-tag {sig_cls}">当前信号</span>{signal}</div>'
        f'</div>'
    )


def apply_terminal_chart_style(fig: go.Figure, height: int = 235, y_title: str = "") -> go.Figure:
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(6,9,19,0.45)",
        height=height,
        margin=dict(l=8, r=8, t=12, b=8),
        hovermode="x unified",
        hoverlabel=dict(bgcolor="#0f172a", bordercolor="#334155", font=dict(color="#f8fafc", size=12)),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, font=dict(size=11, color="#cbd5e1")),
        xaxis=dict(showgrid=False, zeroline=False, tickfont=dict(size=10, color="#94a3b8")),
        yaxis=dict(
            title=dict(text=y_title, font=dict(size=10, color="#94a3b8")),
            gridcolor="rgba(148,163,184,0.09)",
            zeroline=False,
            tickfont=dict(size=10, color="#cbd5e1"),
        ),
    )
    return fig


def get_proxies(enabled: bool, proxy_url: str) -> dict | None:
    if enabled and proxy_url.strip():
        return {"http": proxy_url.strip(), "https": proxy_url.strip()}
    return None


def make_session(proxies: dict | None) -> requests.Session:
    """统一浏览器伪装 Session（Yahoo / FRED / Polymarket 共用，避免多套请求头失步）"""
    s = requests.Session()
    s.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/128.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "en-US,en;q=0.9",
        }
    )
    if proxies:
        s.proxies.update(proxies)
    return s


# =========================================================
# 4. 全自动实时数据抓取层（多通道云端防断流架构，无 st UI 闭包）
# =========================================================


def _asof_from_rmt(rmt) -> str | None:
    """把 Yahoo 系的 regularMarketTime 归一成 YYYY-MM-DD。

    为什么要兼容多种类型：v8 Chart 的 meta.regularMarketTime 是 unix 秒；但 yahooquery 在不同
    版本里会把它换成格式化字符串（如 "2026-12-29 16:00:00"）或 datetime 对象。
    以前 str(ts)[:10] 会把时间戳前 10 位当日期（"1765…"），改成 int(ts) 又会在字符串上抛 ValueError
    被 except 吞成 None —— 所以这里一次性把 int / float / str(数字) / 日期字符串 / datetime 全覆盖。
    """
    if rmt is None or rmt == "":
        return None
    if isinstance(rmt, datetime):
        return rmt.strftime("%Y-%m-%d")
    if isinstance(rmt, (int, float)):
        ts = float(rmt)
        if ts > 1e11:  # 毫秒级时间戳
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(
                ZoneInfo("America/New_York")
            ).strftime("%Y-%m-%d")
        except Exception:
            return None
    s = str(rmt).strip()
    if re.fullmatch(r"\d{9,13}", s):
        ts = float(s)
        if ts > 1e11:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(
                ZoneInfo("America/New_York")
            ).strftime("%Y-%m-%d")
        except Exception:
            return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


def _fetch_yahoo_v8_chart_single(session: requests.Session, sym: str) -> tuple[dict | None, pd.DataFrame | None]:
    """直连 Yahoo v8 Chart 接口（免 crumb 校验，一次拉取实时价 + 1 年日线以支持 200MA，云端极稳）"""
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{sym}"
        try:
            r = session.get(url, params={"range": "1y", "interval": "1d"}, timeout=6)
            if r.status_code == 429:
                # 429 限流时两台域名共享配额，直接跳出省一半空等时间
                break
            if r.status_code != 200:
                if r.status_code >= 500:
                    continue
                break
            payload = r.json()
            results = (payload.get("chart") or {}).get("result") or []
            if not results:
                continue
            res0 = results[0]
            meta = res0.get("meta") or {}
            timestamps = res0.get("timestamp") or []
            quote0 = ((res0.get("indicators") or {}).get("quote") or [{}])[0]
            closes = quote0.get("close") or []

            hist_rows = []
            for ts, c in zip(timestamps, closes):
                if ts is not None and c is not None:
                    hist_rows.append({"date": datetime.fromtimestamp(ts, tz=timezone.utc).replace(tzinfo=None), "close": float(c)})

            hist_df = pd.DataFrame(hist_rows) if hist_rows else None
            if hist_df is not None and not hist_df.empty:
                hist_df = hist_df.sort_values("date").drop_duplicates(subset=["date"]).reset_index(drop=True)

            px = meta.get("regularMarketPrice")
            if px is not None:
                px = float(px)
            elif hist_df is not None and not hist_df.empty:
                px = float(hist_df["close"].iloc[-1])

            if px is None:
                continue

            # 涨跌幅与量纲无关（等比缩放不变），^TNX 无需在这里做 /10 换算。
            # 收益率量纲统一在指标层用 FRED DGS10 交叉校验后归一（见 normalize_tnx）。
            chg_pct = 0.0
            prev_close = meta.get("previousClose")
            # 周末/盘前 Yahoo 有时会把 previousClose 重置成最新收盘价导致假 +0.00%，
            # 此时优先用日线序列上一交易日收盘价 (iloc[-2]) 计算真实单日涨跌幅。
            use_hist_prev = (
                hist_df is not None
                and len(hist_df) >= 2
                and (prev_close is None or float(prev_close) <= 0 or abs(px - float(prev_close)) < 1e-6)
            )
            if use_hist_prev:
                last_c = float(hist_df["close"].iloc[-1])
                prev_c = float(hist_df["close"].iloc[-2]) if abs(px - last_c) < 1e-2 else last_c
                if prev_c > 0:
                    chg_pct = (px / prev_c - 1.0) * 100.0
            elif prev_close is not None and float(prev_close) > 0:
                chg_pct = (px / float(prev_close) - 1.0) * 100.0

            as_of_str = None
            mkt_ts = meta.get("regularMarketTime")
            if mkt_ts is not None:
                try:
                    _ny_tz = ZoneInfo("America/New_York")
                    as_of_str = datetime.fromtimestamp(int(mkt_ts), tz=timezone.utc).astimezone(_ny_tz).strftime("%Y-%m-%d")
                except Exception:
                    as_of_str = datetime.fromtimestamp(int(mkt_ts), tz=timezone.utc).strftime("%Y-%m-%d")
            elif hist_df is not None and not hist_df.empty:
                as_of_str = pd.Timestamp(hist_df["date"].iloc[-1]).strftime("%Y-%m-%d")
            return {"price": px, "change_pct": chg_pct, "source": "yahoo_v8", "as_of": as_of_str}, hist_df
        except Exception:
            continue
    return None, None


def _fetch_stooq_single(session: requests.Session, sym: str) -> tuple[dict | None, pd.DataFrame | None]:
    """Stooq 官方免费日线 CSV 兜底（不封云端 IP，支持美股指数、ETF、黄金与港股代理）"""
    stooq_map = {
        "^GSPC": "^spx",
        "RSP": "rsp.us",
        "SPY": "spy.us",
        "DBMF": "dbmf.us",
        "GLD": "gld.us",
        "KWEB": "kweb.us",
        "^HSI": "^hsi",
    }
    stooq_sym = stooq_map.get(sym)
    if not stooq_sym:
        return None, None
    try:
        r = session.get("https://stooq.com/q/d/l/", params={"s": stooq_sym, "i": "d"}, timeout=6)
        if r.status_code != 200 or "Date,Open" not in r.text:
            return None, None
        import io as _io
        df = pd.read_csv(_io.StringIO(r.text))
        if df.empty or "Date" not in df.columns or "Close" not in df.columns:
            return None, None
        df["date"] = pd.to_datetime(df["Date"], errors="coerce")
        df["close"] = pd.to_numeric(df["Close"], errors="coerce")
        df = df[["date", "close"]].dropna().sort_values("date")
        cutoff = datetime.now() - timedelta(days=370)
        df = df[df["date"] >= cutoff].reset_index(drop=True)
        if df.empty:
            return None, None
        px = float(df["close"].iloc[-1])
        prev = float(df["close"].iloc[-2]) if len(df) >= 2 else px
        chg_pct = ((px / prev - 1.0) * 100.0) if prev > 0 else 0.0
        as_of_str = pd.Timestamp(df["date"].iloc[-1]).strftime("%Y-%m-%d")
        return {"price": px, "change_pct": chg_pct, "source": "stooq", "as_of": as_of_str}, df
    except Exception:
        return None, None


@st.cache_data(ttl=300, show_spinner=False)
def fetch_yahoo_market_data(proxy_enabled: bool, proxy_url: str) -> dict:
    """三层行情引擎：Yahoo v8 Chart (免crumb) -> yahooquery -> Stooq CSV"""
    # ^VIX3M 用于 VIX 期限结构；^MOVE 为美债波动率；DX-Y.NYB/GLD/CNH=X/KWEB/^HSI/HKD=X 为看汇做商（黄金与港股）
    symbols = [
        "^GSPC", "^TNX", "RSP", "SPY", "DBMF", "^VIX", "^VIX3M",
        "^MOVE", "DX-Y.NYB", "GLD", "CNH=X", "KWEB", "^HSI", "HKD=X",
    ]
    proxies = get_proxies(proxy_enabled, proxy_url)
    session = make_session(proxies)
    quotes = {}
    history_map = {}
    errors = []

    # 第 1 层：直连 Yahoo v8 Chart（在 Streamlit Cloud 上最稳）
    for sym in symbols:
        q, h = _fetch_yahoo_v8_chart_single(session, sym)
        if q is not None:
            quotes[sym] = q
        if h is not None and not h.empty:
            history_map[sym] = h

    # 第 2 层：对未拿到的标的，回退 yahooquery
    missing_syms = [s for s in symbols if s not in quotes or s not in history_map]
    if missing_syms and Ticker is None:
        errors.append(f"yahooquery 兜底不可用（{_YQ_IMPORT_ERR}），已跳过第 2 层；请确认依赖锁在 yahooquery<3")
    if missing_syms and Ticker is not None:
        try:
            tq_kwargs = {"timeout": 10}
            if proxies:
                tq_kwargs["proxies"] = proxies
            tq = Ticker(missing_syms, **tq_kwargs)
            price_data = tq.price
            if isinstance(price_data, dict):
                for sym in missing_syms:
                    if sym in quotes:
                        continue
                    info = price_data.get(sym)
                    if isinstance(info, dict) and info.get("regularMarketPrice") is not None:
                        px = float(info["regularMarketPrice"])
                        chg_pct = info.get("regularMarketChangePercent")
                        # regularMarketTime 可能是 int 时间戳、datetime 或已格式化字符串，统一走 _asof_from_rmt
                        _yq_asof = _asof_from_rmt(info.get("regularMarketTime"))
                        quotes[sym] = {
                            "price": px,
                            "change_pct": float(chg_pct) * 100 if chg_pct is not None else 0.0,
                            "source": "yahooquery",
                            "as_of": _yq_asof,
                        }
            hist = tq.history(period="1y", interval="1d")
            if isinstance(hist, pd.DataFrame) and not hist.empty:
                hist = hist.reset_index()
                if "date" in hist.columns:
                    hist["date"] = pd.to_datetime(hist["date"], utc=True, errors="coerce").dt.tz_localize(None)
                for sym in missing_syms:
                    if sym in history_map:
                        continue
                    sub = hist[hist["symbol"] == sym].sort_values("date")
                    if not sub.empty and "close" in sub.columns:
                        clean_sub = sub[["date", "close"]].dropna()
                        if not clean_sub.empty:
                            history_map[sym] = clean_sub
                            if sym not in quotes:
                                px = float(clean_sub["close"].iloc[-1])
                                prev = float(clean_sub["close"].iloc[-2]) if len(clean_sub) >= 2 else px
                                quotes[sym] = {
                                    "price": px,
                                    "change_pct": ((px / prev - 1.0) * 100.0) if prev > 0 else 0.0,
                                    "source": "yahooquery_hist",
                                    "as_of": pd.Timestamp(clean_sub["date"].iloc[-1]).strftime("%Y-%m-%d"),
                                }
        except Exception as e:
            errors.append(f"YahooQuery 兜底异常: {e}")

    # 第 3 层：仍缺失的标的，用 Stooq 免费日线 CSV 补齐
    still_missing = [s for s in symbols if s not in quotes or s not in history_map]
    for sym in still_missing:
        q, h = _fetch_stooq_single(session, sym)
        if q is not None and sym not in quotes:
            quotes[sym] = q
        if h is not None and not h.empty and sym not in history_map:
            history_map[sym] = h

    # 仅记录仍未拿到的非 FRED 兜底标的（HKD=X 仅作可选弱方提醒，缺失不报告警）
    final_missing = [
        s for s in symbols
        if s not in quotes and s not in ("^GSPC", "^TNX", "^VIX", "DX-Y.NYB", "CNH=X", "HKD=X")
    ]
    if final_missing:
        errors.append(f"部分 ETF 行情暂缺（{', '.join(final_missing)}），稍后刷新重试。")

    return {"quotes": quotes, "history": history_map, "errors": errors}


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_fred_and_archive(api_key: str, proxy_enabled: bool, proxy_url: str) -> dict:
    """三层 FRED 引擎：官方 JSON API -> 官方免 Key CSV (fredgraph.csv) -> 本地/仓库归档 CSV"""
    proxies = get_proxies(proxy_enabled, proxy_url)
    session = make_session(proxies)
    series_frames = []
    errors = []

    start_date = (datetime.now() - timedelta(days=1300)).strftime("%Y-%m-%d")

    for col_name, series_id in FRED_SERIES.items():
        s_df = None
        last_err = None

        # 第 1 层：有 Key 时优先走官方 JSON API
        if api_key:
            try:
                resp = session.get(
                    "https://api.stlouisfed.org/fred/series/observations",
                    params={
                        "series_id": series_id,
                        "api_key": api_key,
                        "file_type": "json",
                        "observation_start": start_date,
                    },
                    timeout=10,
                )
                resp.raise_for_status()
                obs = resp.json().get("observations", [])
                rows = [
                    {"date": item["date"], col_name: float(item["value"])}
                    for item in obs
                    if item.get("value") not in (None, ".")
                ]
                if rows:
                    s_df = pd.DataFrame(rows).set_index("date")
            except Exception as e:
                last_err = str(e)

        # 第 2 层：无 Key 或 API 失败时，自动降级至 FRED 官方免 Key CSV 接口
        if s_df is None:
            try:
                import io as _io
                csv_resp = session.get(
                    "https://fred.stlouisfed.org/graph/fredgraph.csv",
                    params={"id": series_id, "cosd": start_date},
                    timeout=10,
                )
                csv_resp.raise_for_status()
                raw_csv = pd.read_csv(_io.StringIO(csv_resp.text))
                if not raw_csv.empty and len(raw_csv.columns) >= 2:
                    date_col, val_col = raw_csv.columns[0], raw_csv.columns[1]
                    raw_csv[col_name] = pd.to_numeric(raw_csv[val_col], errors="coerce")
                    clean_csv = raw_csv[[date_col, col_name]].dropna()
                    if not clean_csv.empty:
                        s_df = clean_csv.rename(columns={date_col: "date"}).set_index("date")
                        last_err = None
            except Exception as e:
                last_err = last_err or str(e)

        if s_df is not None:
            series_frames.append(s_df)
        elif last_err:
            errors.append(f"FRED {series_id} 失败: {last_err}")

    if series_frames:
        new_df = pd.concat(series_frames, axis=1, sort=False)
        new_df.index = pd.to_datetime(new_df.index)
        new_df = new_df.sort_index()
    else:
        new_df = pd.DataFrame()

    # 第 3 层：合并仓库/本地历史归档 CSV
    if FRED_ARCHIVE_CSV.exists():
        try:
            old_df = pd.read_csv(FRED_ARCHIVE_CSV, index_col=0, parse_dates=True)
            if not new_df.empty:
                merged = new_df.combine_first(old_df).sort_index()
            else:
                merged = old_df.sort_index()
        except Exception:
            merged = new_df
    else:
        merged = new_df

    if not merged.empty:
        # 剔除「除自然日序列（IORB）外整行皆空」的日期：不剔的话周末行会一直留在 CSV 里
        _cal_cols = [c for c in merged.columns if c in _CALENDAR_ONLY_COLS]
        _other_cols = [c for c in merged.columns if c not in _CALENDAR_ONLY_COLS]
        if _cal_cols and _other_cols:
            merged = merged.loc[merged[_other_cols].notna().any(axis=1)]
        try:
            merged.to_csv(FRED_ARCHIVE_CSV)
        except Exception:
            pass

    return {"df": merged, "errors": errors}


# ---- 4.5 宏观事件日历（FOMC / CPI / 非农 / OPEX）与 Polymarket FOMC 利率概率 ----
# 官方日程来源：federalreserve.gov（2026-11-12 修订版 2027 日程）与 bls.gov 官方发布表
FOMC_SCHEDULE = [
    ("2026-12-09", True),   # Dec 8-9, 2026 (含点阵图 SEP)
    ("2027-01-27", False),
    ("2027-03-17", True),
    ("2027-04-28", False),
    ("2027-06-09", True),
    ("2027-07-28", False),
    ("2027-09-15", True),
    ("2027-10-27", False),
    ("2027-11-17", True),
    ("2028-01-26", False),
]

CPI_SCHEDULE = [
    ("2026-12-10", "11月 CPI"),
    ("2027-01-13", "12月 CPI"),
    ("2027-02-11", "1月 CPI"),
    ("2027-03-10", "2月 CPI"),
    ("2027-04-13", "3月 CPI"),
    ("2027-05-12", "4月 CPI"),
    ("2027-06-10", "5月 CPI"),
    ("2027-07-14", "6月 CPI"),
    ("2027-08-11", "7月 CPI"),
    ("2027-09-14", "8月 CPI"),
    ("2027-10-14", "9月 CPI"),
    ("2027-11-10", "10月 CPI"),
    ("2027-12-10", "11月 CPI"),
]

NFP_SCHEDULE = [
    ("2027-01-08", "12月 非农"),
    ("2027-02-05", "1月 非农"),
    ("2027-03-05", "2月 非农"),
    ("2027-04-02", "3月 非农"),
    ("2027-05-07", "4月 非农"),
    ("2027-06-04", "5月 非农"),
    ("2027-07-02", "6月 非农"),
    ("2027-08-06", "7月 非农"),
    ("2027-09-03", "8月 非农"),
    ("2027-10-08", "9月 非农"),
    ("2027-11-05", "10月 非农"),
    ("2027-12-03", "11月 非农"),
]

_MONTH_NAMES_EN = {
    1: "january", 2: "february", 3: "march", 4: "april", 5: "may", 6: "june",
    7: "july", 8: "august", 9: "september", 10: "october", 11: "november", 12: "december",
}


def _third_friday(year: int, month: int) -> date:
    first_day = date(year, month, 1)
    # Friday is weekday 4
    offset = (4 - first_day.weekday()) % 7
    return date(year, month, 1 + offset + 14)


def _next_opex(ref_date: date) -> dict:
    y, m = ref_date.year, ref_date.month
    d = _third_friday(y, m)
    if d < ref_date:
        m += 1
        if m > 12:
            m = 1
            y += 1
        d = _third_friday(y, m)
    is_quad = d.month in (3, 6, 9, 12)
    return {
        "kind": "OPEX",
        "label": "四巫日 OPEX" if is_quad else "月度 OPEX",
        "date": d,
        "date_str": d.strftime("%Y-%m-%d"),
        "days_left": (d - ref_date).days,
        "time_note": "盘中/尾盘 Gamma 释放",
        "is_quad": is_quad,
    }


def _next_from_schedule(schedule: list[tuple], ref_date: date, kind: str, time_note: str,
                        now_dt: datetime | None = None, same_day_hour: int = 24) -> dict | None:
    for d_str, meta in schedule:
        d = parse_iso_date(d_str)
        if d is None or d < ref_date:
            continue
        # 当天的事件在公布时刻之后就不再是「下一次」：FOMC 14:00 决议（+1h 记者会）、
        # CPI/NFP 08:30 公布（+30min 缓冲）。不这样处理，会议结束后整天仍显示
        # 「下次 FOMC · 0d 距决议」，会被误读成「还没开」。
        if d == ref_date and now_dt is not None and now_dt.hour >= same_day_hour:
            continue
        return {
            "kind": kind,
            "label": meta if isinstance(meta, str) else kind,
            "date": d,
            "date_str": d_str,
            "days_left": (d - ref_date).days,
            "time_note": time_note,
            "has_sep": bool(meta) if isinstance(meta, bool) else False,
        }
    return None


def get_upcoming_macro_events(ny_date: date, now_dt: datetime | None = None) -> dict:
    fomc = _next_from_schedule(FOMC_SCHEDULE, ny_date, "FOMC", "美东 14:00 决议",
                               now_dt, same_day_hour=15)
    cpi = _next_from_schedule(CPI_SCHEDULE, ny_date, "CPI", "美东 08:30 发布",
                              now_dt, same_day_hour=9)
    nfp = _next_from_schedule(NFP_SCHEDULE, ny_date, "非农 NFP", "美东 08:30 发布",
                              now_dt, same_day_hour=9)
    opex = _next_opex(ny_date)

    # 日历耗尽断言：未来 120 天内必须能找到下一场 FOMC / CPI / 非农，否则顶部告警防静默消失
    calendar_warnings = []
    for _nm, _ev in (("FOMC", fomc), ("CPI", cpi), ("非农 NFP", nfp)):
        if _ev is None or _ev["days_left"] > 120:
            calendar_warnings.append(_nm)

    catalysts = [c for c in (cpi, nfp, opex) if c is not None]
    catalysts.sort(key=lambda x: x["days_left"])
    nearest = catalysts[0] if catalysts else None
    return {
        "fomc": fomc,
        "cpi": cpi,
        "nfp": nfp,
        "opex": opex,
        "catalysts": catalysts,
        "nearest": nearest,
        "calendar_warnings": calendar_warnings,
    }


@st.cache_data(ttl=180, show_spinner=False)
def fetch_polymarket_fomc(
    slug: str, proxy_enabled: bool, proxy_url: str, target_fomc_date: str = ""
) -> dict:
    """拉取 Polymarket 下一次 FOMC 利率决议概率（免费平替 CME FedWatch）。"""
    proxies = get_proxies(proxy_enabled, proxy_url)
    session = make_session(proxies)
    events_url = "https://gamma-api.polymarket.com/events"
    search_url = "https://gamma-api.polymarket.com/public-search"

    def _clean_slug(raw: str) -> str:
        s = raw.strip()
        if "/event/" in s:
            s = s.split("/event/", 1)[1]
        return s.split("?", 1)[0].split("#", 1)[0].strip("/")

    def _is_fomc_event(ev: dict) -> bool:
        blob = f"{ev.get('title', '')} {ev.get('slug', '')}".lower()
        return ("fed" in blob or "fomc" in blob) and (
            "decision" in blob or "rate" in blob or "bps" in blob or "cut" in blob
        )

    def _event_vol(ev: dict) -> float:
        for k in ("volume24hr", "volume", "liquidity"):
            v = ev.get(k)
            if v is not None:
                try:
                    return float(v)
                except Exception:
                    pass
        return 0.0

    def _extract_yes_prob(m: dict) -> float | None:
        outcomes = m.get("outcomes", [])
        prices = m.get("outcomePrices", [])
        if isinstance(outcomes, str):
            try:
                outcomes = json.loads(outcomes)
            except Exception:
                outcomes = []
        if isinstance(prices, str):
            try:
                prices = json.loads(prices)
            except Exception:
                prices = []
        if prices:
            try:
                yes_idx = 0
                for idx, o in enumerate(outcomes):
                    if str(o).strip().lower() == "yes":
                        yes_idx = idx
                        break
                if yes_idx < len(prices):
                    return float(prices[yes_idx]) * 100.0
            except Exception:
                pass
        bid, ask = m.get("bestBid"), m.get("bestAsk")
        if bid is not None and ask is not None:
            try:
                return ((float(bid) + float(ask)) / 2.0) * 100.0
            except Exception:
                pass
        return None

    def _short_rate_label(raw_q: str) -> str:
        s = str(raw_q or "").strip()
        low = s.lower()
        if "no change" in low or "hold" in low or "unchanged" in low:
            return "按兵不动"
        m_bps = re.search(r"(\d+\+?)\s*bps", low)
        if m_bps:
            bps = m_bps.group(1)
            if "decrease" in low or "cut" in low or "lower" in low:
                return f"降息 {bps}bp"
            if "increase" in low or "hike" in low or "raise" in low:
                return f"加息 {bps}bp"
        return s[:18]

    try:
        events = []
        last_err = None
        clean_slug = _clean_slug(slug)
        target_dt = parse_iso_date(target_fomc_date) if target_fomc_date else None
        target_mon = _MONTH_NAMES_EN.get(target_dt.month, "") if target_dt else ""

        if clean_slug:
            r = session.get(events_url, params={"slug": clean_slug}, timeout=5)
            r.raise_for_status()
            data = r.json()
            events = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
        else:
            queries = [f"Fed decision in {target_mon}" if target_mon else "Fed decision", "Fed interest rate"]
            for q in queries:
                try:
                    r = session.get(search_url, params={"q": q}, timeout=5)
                    r.raise_for_status()
                    s_data = r.json()
                    raw_evs = s_data.get("events", []) if isinstance(s_data, dict) else []
                    cand = [
                        ev for ev in raw_evs
                        if isinstance(ev, dict)
                        and not ev.get("closed", False)
                        and ev.get("active", True)
                        and _is_fomc_event(ev)
                    ]
                    if cand:
                        events = cand
                        break
                except Exception as e:
                    last_err = str(e)

            if not events:
                try:
                    r = session.get(
                        events_url,
                        params={"active": "true", "closed": "false", "order": "volume24hr", "ascending": "false", "limit": 100},
                        timeout=5,
                    )
                    r.raise_for_status()
                    all_evs = r.json()
                    if isinstance(all_evs, list):
                        events = [ev for ev in all_evs if isinstance(ev, dict) and _is_fomc_event(ev)]
                except Exception as e:
                    last_err = last_err or str(e)

        if not events:
            return {"event": None, "outcomes": [], "error": f"Polymarket FOMC 抓取失败: {last_err}" if last_err else None}

        def _ev_end_date(ev: dict) -> date | None:
            for k in ("endDate", "endDateIso", "end_date_iso"):
                v = ev.get(k)
                if v:
                    d = parse_iso_date(str(v))
                    if d is not None:
                        return d
            return None

        # 优先匹配 endDate 落在目标议息日 ±10 天内的事件，其次匹配月份名与成交量
        def _rank_ev(ev: dict):
            blob = f"{ev.get('title', '')} {ev.get('slug', '')}".lower()
            end_d = _ev_end_date(ev)
            date_ok = 1 if (target_dt and end_d and abs((end_d - target_dt).days) <= 10) else 0
            mon_hit = 1 if (target_mon and target_mon in blob) else 0
            dec_hit = 1 if "decision" in blob else 0
            return (date_ok, mon_hit, dec_hit, _event_vol(ev))

        events = sorted(events, key=_rank_ev, reverse=True)
        chosen = events[0]
        # 严格校验会议日期：未手动指定 Slug 且 endDate 偏离目标议息日 >10 天时，宁可置灰不串会议
        chosen_end = _ev_end_date(chosen)
        if not clean_slug and target_dt and chosen_end and abs((chosen_end - target_dt).days) > 10:
            return {"event": None, "outcomes": [], "error": None}
        raw_markets = chosen.get("markets", []) or []
        open_markets = [m for m in raw_markets if not m.get("closed", False)]
        target_markets = open_markets if open_markets else raw_markets

        outcomes = []
        for m in target_markets:
            prob = _extract_yes_prob(m)
            if prob is not None:
                raw_q = m.get("groupItemTitle") or m.get("question") or ""
                outcomes.append(
                    {
                        "label": _short_rate_label(raw_q),
                        "raw": raw_q,
                        "prob": round(prob, 1),
                    }
                )
        outcomes.sort(key=lambda x: x["prob"], reverse=True)
        return {
            "event": {
                "title": chosen.get("title"),
                "slug": chosen.get("slug"),
                "volume": _event_vol(chosen),
            },
            "outcomes": outcomes[:4],
            "error": None,
        }
    except Exception as e:
        return {"event": None, "outcomes": [], "error": f"Polymarket FOMC 抓取失败: {e}"}


# =========================================================
# 5. 初始化时间、Secrets、权限状态与云端配置
# =========================================================
now_utc = datetime.now(timezone.utc)
now_bj = now_utc + timedelta(hours=8)
# 纽约时区必须走 zoneinfo：写死 UTC−5 在夏令时（EDT=UTC−4）期间会慢 1 小时，
# 导致"美股是否已收盘"判断错误。
try:
    NY_TZ = ZoneInfo("America/New_York")
except Exception:  # 极少数环境缺 tzdata
    NY_TZ = None
now_ny = now_utc.astimezone(NY_TZ) if NY_TZ else (now_utc - timedelta(hours=5))
today_bj_str = now_bj.strftime("%Y-%m-%d")

fred_key = get_secret("FRED_API_KEY", "")
admin_password = get_secret("ADMIN_PASSWORD", "")

if "is_admin" not in st.session_state:
    st.session_state["is_admin"] = False


def _is_admin_entry_requested() -> bool:
    try:
        val = str(st.query_params.get("admin", "")).strip().lower()
        return val in ("1", "true", "yes", "on")
    except Exception:
        return False


def _clear_admin_query_param() -> None:
    try:
        if "admin" in st.query_params:
            del st.query_params["admin"]
    except Exception:
        pass


admin_entry_requested = _is_admin_entry_requested()

# 访客访问默认网址永远不进入管理模式；仅当管理员已验证登录，或未设密码且主动带 ?admin=1 访问时解锁
if admin_password:
    is_admin = bool(st.session_state["is_admin"])
else:
    is_admin = bool(st.session_state["is_admin"] or admin_entry_requested)

cfg, storage_mode, sync_err = load_config_with_meta()
proxy_enabled = bool(cfg.get("proxy_enabled", False))
proxy_url = str(cfg.get("proxy_url", ""))

freshness = get_manual_freshness(cfg, now_bj)
due_items = [MANUAL_SOURCES[k]["title"] for k in ("aaii", "eps", "cta") if freshness[k]["is_due"]]

macro_events = get_upcoming_macro_events(now_ny.date(), now_ny)
next_fomc = macro_events['fomc']

# =========================================================
# 6. 权限路由：访客彻底隐藏侧边栏 | 仅管理员登录后渲染左侧控制台
# =========================================================
if not is_admin:
    # 彻底隐藏侧边栏与展开/折叠箭头，访客界面 100% 纯净全宽
    st.markdown(
        """
        <style>
        section[data-testid="stSidebar"],
        div[data-testid="stSidebar"],
        [data-testid="collapsedControl"],
        [data-testid="stSidebarCollapsedControl"],
        [data-testid="stExpandSidebarButton"],
        [data-testid="stSidebarNav"] {
            display: none !important;
            width: 0 !important;
            min-width: 0 !important;
            visibility: hidden !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    # 仅当你主动在网址后加上 ?admin=1 时，弹出管理员密码验证框
    if admin_entry_requested and admin_password:
        _, mid_col, _ = st.columns([1.2, 1.3, 1.2])
        with mid_col:
            with st.container(border=True):
                st.markdown("#### 🔐 管理员身份验证")
                st.caption("验证通过后将展开左侧周度校准与云端同步控制台。")
                with st.form("admin_url_login_form"):
                    pwd_in = st.text_input(
                        "管理员密码",
                        type="password",
                        placeholder="输入 Secrets 中的 ADMIN_PASSWORD",
                    )
                    b_ok, b_cancel = st.columns([1.4, 1])
                    submitted_login = b_ok.form_submit_button("🔓 解锁控制台", width="stretch")
                    cancelled_login = b_cancel.form_submit_button("返回访客视图", width="stretch")
                    if submitted_login:
                        if hmac.compare_digest(pwd_in.strip(), admin_password):
                            st.session_state["is_admin"] = True
                            st.toast("已进入管理员模式", icon="🔓")
                            st.rerun()
                        else:
                            st.error("密码错误，请重试。")
                    if cancelled_login:
                        _clear_admin_query_param()
                        st.rerun()
else:
    with st.sidebar:
        st.markdown("### ⚙️ 宏观看板控制台")

        if storage_mode == "github":
            st.markdown(
                '<div class="sync-pill"><span>☁️ <b>GitHub 云端同步</b></span>'
                '<span style="color:#34d399;font-weight:700;">● 已连接</span></div>',
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                '<div class="sync-pill"><span>💾 <b>本地配置模式</b></span>'
                '<span style="color:#fbbf24;font-weight:700;">● 未连云端</span></div>',
                unsafe_allow_html=True,
            )

        if sync_err:
            st.warning(sync_err)

        if not admin_password:
            st.warning("⚠️ 尚未在 Secrets 中配置 `ADMIN_PASSWORD`，请尽快设置以防他人通过 `?admin=1` 进入。")
        else:
            c_adm1, c_adm2 = st.columns([1.35, 1])
            c_adm1.markdown("#### 🔓 管理员模式")
            if c_adm2.button("🔒 锁定退出", width="stretch"):
                st.session_state["is_admin"] = False
                _clear_admin_query_param()
                st.rerun()

        if st.button("🔄 同步最新实时与云端数据", width="stretch"):
            st.cache_data.clear()
            st.rerun()

        st.markdown("---")

        if due_items:
            st.error(
                f"🔔 **有 {len(due_items)} 组数据已到期需更新**：\n"
                + "\n".join(f"- {name}" for name in due_items)
            )
        else:
            st.success("✅ 3 组周度手动数据均为最新")

        st.markdown("#### 📅 周度手动校准（3 组）")
        st.caption("保存后自动提交至 GitHub，所有访客刷新即同步。")

        # 手动组 1：AAII
        with st.container(border=True):
            st.markdown(f"**① {MANUAL_SOURCES['aaii']['title']}**")
            st_aaii = freshness["aaii"]
            if st_aaii["is_due"]:
                st.markdown(
                    f'<span class="due-badge">🔴 已到期需更新</span> '
                    f'<span style="font-size:0.76rem;color:#e2e8f0;">上次 {st_aaii["last_str"]}</span>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    f'<span class="ok-badge">🟢 最新</span> '
                    f'<span style="font-size:0.76rem;color:#e2e8f0;">{st_aaii["last_str"]} · 下次 {st_aaii["next_str"]}</span>',
                    unsafe_allow_html=True,
                )
            st.caption(MANUAL_SOURCES["aaii"]["schedule_text"])
            st.markdown(render_source_links("aaii"), unsafe_allow_html=True)

            with st.form("form_aaii"):
                a1, a2, a3 = st.columns(3)
                in_bull = a1.number_input("看涨%", 0.0, 100.0, float(cfg["aaii_bullish"]), step=0.1)
                in_neut = a2.number_input("中性%", 0.0, 100.0, float(cfg["aaii_neutral"]), step=0.1)
                in_bear = a3.number_input("看跌%", 0.0, 100.0, float(cfg["aaii_bearish"]), step=0.1)
                _sum = float(in_bull) + float(in_neut) + float(in_bear)
                st.caption(f"三项合计 {_sum:.1f}%（应为 100%±1，超出将拒绝保存）")
                if st.form_submit_button("☁️ 保存并同步 AAII", width="stretch"):
                    # 求和校验：少打一位小数会把「中性」翻成「极热红灯」，必须拦住
                    if abs(_sum - 100.0) > 1.0:
                        st.error(
                            f"三项合计 {_sum:.1f}%，偏离 100% 超过 1.0，已拒绝保存。"
                            "请核对是否漏打一位小数（例如 3.47 应为 34.7）。"
                        )
                    else:
                        _prev_sp = round(float(cfg.get("aaii_bullish", 0)) - float(cfg.get("aaii_bearish", 0)), 2)
                        _new_sp = round(float(in_bull) - float(in_bear), 2)
                        _aaii_payload = {
                            "aaii_bullish": round(in_bull, 2),
                            "aaii_neutral": round(in_neut, 2),
                            "aaii_bearish": round(in_bear, 2),
                            "aaii_updated": today_bj_str,
                        }
                        if cfg.get("aaii_updated") != today_bj_str or abs(_new_sp - _prev_sp) > 1e-4:
                            _aaii_payload["aaii_prev_spread"] = _prev_sp
                        ok, msg = save_config_updates(
                            _aaii_payload,
                            commit_msg=f"Update AAII sentiment ({today_bj_str})",
                        )
                        if ok:
                            st.toast(msg, icon="✅")
                            st.rerun()
                        else:
                            st.error(msg)

        # 手动组 2：FactSet Forward EPS
        with st.container(border=True):
            st.markdown(f"**② {MANUAL_SOURCES['eps']['title']}**")
            st_eps = freshness["eps"]
            if st_eps["is_due"]:
                st.markdown(
                    f'<span class="due-badge">🔴 已到期需更新</span> '
                    f'<span style="font-size:0.76rem;color:#e2e8f0;">上次 {st_eps["last_str"]}</span>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    f'<span class="ok-badge">🟢 最新</span> '
                    f'<span style="font-size:0.76rem;color:#e2e8f0;">{st_eps["last_str"]} · 下次 {st_eps["next_str"]}</span>',
                    unsafe_allow_html=True,
                )
            st.caption(MANUAL_SOURCES["eps"]["schedule_text"])
            st.markdown(render_source_links("eps"), unsafe_allow_html=True)

            with st.form("form_eps"):
                in_eps = st.number_input("12M Forward EPS ($)", value=float(cfg["forward_eps"]), step=0.5)
                p1, p2 = st.columns(2)
                in_pe5 = p1.number_input("5Y均值P/E", value=float(cfg["pe_5y_avg"]), step=0.1)
                in_pe10 = p2.number_input("10Y均值P/E", value=float(cfg["pe_10y_avg"]), step=0.1)
                if st.form_submit_button("☁️ 保存并同步 EPS", width="stretch"):
                    ok, msg = save_config_updates(
                        {
                            "forward_eps": round(in_eps, 2),
                            "pe_5y_avg": round(in_pe5, 2),
                            "pe_10y_avg": round(in_pe10, 2),
                            "eps_updated": today_bj_str,
                        },
                        commit_msg=f"Update FactSet Forward EPS ({today_bj_str})",
                    )
                    if ok:
                        st.toast(msg, icon="✅")
                        st.rerun()
                    else:
                        st.error(msg)

        # 手动组 3：高盛 CTA 触发位
        with st.container(border=True):
            st.markdown(f"**③ {MANUAL_SOURCES['cta']['title']}**")
            st_cta = freshness["cta"]
            if st_cta["is_due"]:
                st.markdown(
                    f'<span class="due-badge">🔴 已到期需更新</span> '
                    f'<span style="font-size:0.76rem;color:#e2e8f0;">上次 {st_cta["last_str"]}</span>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    f'<span class="ok-badge">🟢 最新</span> '
                    f'<span style="font-size:0.76rem;color:#e2e8f0;">{st_cta["last_str"]} · 下次 {st_cta["next_str"]}</span>',
                    unsafe_allow_html=True,
                )
            st.caption(MANUAL_SOURCES["cta"]["schedule_text"])
            st.markdown(render_source_links("cta"), unsafe_allow_html=True)

            with st.form("form_cta"):
                in_cta_exp = st.slider("CTA 仓位分位 (%)", 0, 100, int(round(cfg["cta_exposure_pct"])))
                t1, t2, t3 = st.columns(3)
                in_neut_lvl = t1.number_input("反转位", value=float(cfg["cta_neutral_lvl"]), step=10.0)
                in_sell_lvl = t2.number_input("减仓位", value=float(cfg["cta_sell_lvl"]), step=10.0)
                in_heavy_lvl = t3.number_input("急抛位", value=float(cfg["cta_heavy_sell_lvl"]), step=10.0)
                if st.form_submit_button("☁️ 保存并同步 CTA", width="stretch"):
                    ok, msg = save_config_updates(
                        {
                            "cta_exposure_pct": float(in_cta_exp),
                            "cta_neutral_lvl": round(in_neut_lvl, 1),
                            "cta_sell_lvl": round(in_sell_lvl, 1),
                            "cta_heavy_sell_lvl": round(in_heavy_lvl, 1),
                            "cta_updated": today_bj_str,
                        },
                        commit_msg=f"Update GS CTA trigger levels ({today_bj_str})",
                    )
                    if ok:
                        st.toast(msg, icon="✅")
                        st.rerun()
                    else:
                        st.error(msg)

        st.markdown("---")
        st.markdown("#### 🤖 全自动模块管理")

        with st.container(border=True):
            b_ts = cfg.get("breadth_updated_ts") or cfg.get("breadth_updated", "未知")
            b_asof = cfg.get("breadth_as_of", "未知")
            b_sample = cfg.get("breadth_sample_size", "-")
            b_miss = cfg.get("breadth_missing", "-")
            st.markdown("**标普 500 广度（Actions 每日 06:30 自动算）**")
            st.caption(f"数据 as-of：`{b_asof}` | 自算于：`{b_ts}` | 样本：`{b_sample}`（{b_miss}）")
            st.caption("注：as-of 是最后一根日线的日期；美股假日跑任务时数值不变、as-of 也不会前进，避免「假新鲜」。")
            if st.button("⚡ 立即自算并同步云端广度", width="stretch"):
                try:
                    from auto_update_breadth import update_sp500_breadth
                    prog = st.progress(0.0, text="正在获取标普 500 成分股...")

                    def _cb(ratio, text):
                        prog.progress(min(max(float(ratio), 0.0), 1.0), text=text)

                    res_b = update_sp500_breadth(progress_callback=_cb, write_local=True)
                    prog.empty()
                    ok, msg = save_config_updates(
                        {
                            "s5fi_50d": res_b["s5fi_50d"],
                            "s5th_200d": res_b["s5th_200d"],
                            "breadth_updated": res_b["updated_date"],
                            "breadth_updated_ts": res_b["updated_ts"],
                            "breadth_as_of": res_b.get("as_of", res_b["updated_date"]),
                            "breadth_sample_size": f"{res_b['valid_50']}/{res_b['total_tickers']}",
                            "breadth_missing": (
                                f"缺 {res_b['missing']} 只" if res_b.get("missing") else "全覆盖"
                            ),
                        },
                        commit_msg=f"Update S&P 500 breadth ({res_b['updated_ts']})",
                    )
                    if ok:
                        st.success(
                            f"已同步：50日线 {res_b['s5fi_50d']}% | 200日线 {res_b['s5th_200d']}% "
                            f"| as-of {res_b.get('as_of')} | 样本 {res_b['valid_50']}/{res_b['total_tickers']}"
                        )
                        st.rerun()
                    else:
                        st.warning(msg)
                except Exception as exc:
                    st.error(f"广度自算失败：{exc}")

        with st.expander("🏛️ FOMC 利率合约设置（Polymarket）", expanded=False):
            st.markdown(
                '<div class="src-links">'
                '<a href="https://polymarket.com/predictions/fed-interest-rates" target="_blank">🔗 FOMC 利率合约</a>'
                '</div>',
                unsafe_allow_html=True,
            )
            with st.form("form_poly"):
                in_fomc_slug = st.text_input(
                    "FOMC 利率 Event Slug（留空自动匹配当月会议）",
                    value=cfg.get("fomc_poly_slug", ""),
                )
                if st.form_submit_button("☁️ 保存 FOMC 合约设置", width="stretch"):
                    ok, msg = save_config_updates(
                        {
                            "fomc_poly_slug": in_fomc_slug.strip(),
                        },
                        commit_msg=f"Update FOMC contract settings ({today_bj_str})",
                    )
                    if ok:
                        st.cache_data.clear()
                        st.toast(msg, icon="✅")
                        st.rerun()
                    else:
                        st.error(msg)

# =========================================================
# 7. 数据抓取 + 指标计算 + 三层状态判定（单一阈值真源）
#    三条设计原则：
#      1) 阈值 / 文案 / 缓冲距离只有一个真源 TH，其它地方禁止再写数字
#      2) 数据缺失一律 unknown（灰灯），不计入分母，绝不当成 green
#      3) 不再输出单一 regime_score，改为三层独立状态 + 一条独立事件条
# =========================================================

# ---- 7.0 阈值真源 & 分级工具 ----
TH = {
    # 标定依据：本地 FRED 归档（1300 天，2023-05 起）实测分位
    #   HY  OAS：p25=280 / p50=302 / p75=323 / p90=347 / p95=365 (bps)
    #   CCC OAS：p25=849 / p50=908 / p75=953 / p90=1046 / p95=1253 (bps)
    # 绝对阈值承担「跨周期危机分级」；归档分位只用于「同区间相对高位」微调，
    # 因为窗口本身由行情决定，纯分位会让阈值随 regime 漂移。
    # 信用与压力层
    "hy_oas":      {"warn": 350.0, "crit": 450.0, "unit": "bps"},
    "hy_d20":      {"warn": 40.0,  "crit": 50.0,  "unit": "bps"},
    "ccc_oas":     {"warn": 1000.0, "crit": 1300.0, "unit": "bps"},
    # 死区：warn 由 1.00 抬到 1.03。归档 894 个交易日（2023-05~2026-12）里，
    # 比值 >=1.00 占 6.4%，但穿越 1.00 共 38 次（约每 24 个交易日一次）——0.98↔1.01
    # 这种摆动没有交易含义，却会把整层灯色翻来翻去。>=1.03 占 4.0%，仍保留真正倒挂的预警。
    "vix_ratio":   {"warn": 1.03,  "crit": 1.10,  "unit": "x"},
    # MOVE（美债期权隐含波动率）：不再写死绝对点位。理由见 grade_move 的 docstring——
    # 和 real10 一样，固定水平阈值会在 regime 上移后长期钉在黄灯。改为「1 年窗口分位 + Δ20d」双条件；
    # 绝对点位 115/130 只留在 TIP 文案里作直觉参考（move_ref），不参与投票。
    "move_pct":    {"warn": 85.0,  "crit": 95.0,  "unit": "分位"},
    "move_d20":    {"warn": 20.0,  "crit": 35.0,  "unit": ""},
    # 绝对地板（防「低波年份陷阱」）：MOVE 全年 75–95 晃荡时，1 年分位会把 94 判成 p95 红灯，
    # 但债市毫无流动性危机。所以用绝对点位兜底：<95 直接绿，95–105 最多黄（封顶），≥105 才按分位/Δ 判红。
    # 注意语义：warn=低波上限、crit=允许打红的绝对下限，不是「high_bad」语义（不走 grade_high_bad）。
    "move_abs":    {"warn": 95.0,  "crit": 105.0, "unit": ""},
    "move_ref":    {"warn": 115.0, "crit": 130.0, "unit": ""},
    # SOFR−IORB（美元资金面）：warn 从 0.0 抬到 +3.0 —— SOFR 正常比 IORB 低 5~10bp，
    # 「翻正就黄」太粘；且必须用 5 日中位而非单日（季末 3/31、6/30、9/30、12/31 会有
    # GSE/货基窗口效应跳 +10~30bp，单日读数一年固定假红四次）。
    "sofr_iorb":   {"warn": 3.0,   "crit": 5.0,   "unit": "bps"},
    "curve_2s10s": {"warn": 0.25,  "crit": 0.00,  "unit": "%"},
    # 估值与赔率层
    "erp_pct":     {"warn": 35.0,  "crit": 20.0,  "unit": "分位"},
    # erp_buffer 只做展示（KPI 副行 + 缓冲表），**不参与层投票**：
    #   ERP 分位 20 → ERP≈0.90%（锚点 0.5%→12 分位、1.0%→22 分位 插值），
    #   而 buffer crit=40bp 更靠里、warn=100bp 落在 ERP 22 分位
    #   （已是红档）→ 它的档位恒被 erp_pct 支配，独立投票权 = 0。腾出的票给 real10。
    "erp_buffer":  {"warn": 100.0, "crit": 40.0,  "unit": "bp"},
    # 10Y 实际利率（DFII10）：本归档 888 个观测，中位 1.97 / p90 2.42 / p95 2.64 / max 2.95（%）。
    #   用「归档分位」而非写死绝对水平 —— 实际利率若进入 2.8–3.0 的新常态，固定阈值会长期钉在红灯
    #   （与曾经的 CCC 600/800 同类错误）。Δ20d 阈值取归档实测：≥25bp 占 13.8% 交易日、≥40bp 占 3.1%。
    "real10":      {"warn": 90.0,  "crit": 95.0,  "unit": "分位"},
    "real10_d20":  {"warn": 25.0,  "crit": 40.0,  "unit": "bp"},
    # 趋势与资金层
    "s5fi":        {"warn": 55.0,  "crit": 40.0,  "unit": "%"},
    "s5th":        {"warn": 55.0,  "crit": 40.0,  "unit": "%"},
    # RSP/SPY 相对 20 日均线偏离（Nasdaq 官方日线实测 2019-01~2026-12，1976 个交易日）：
    #   p5=-2.02% / p10=-1.44% / 中位 -0.14%。原 crit=-1.0% 会让 17.6% 的交易日直接打红
    #   （2023 年 23.2%、2024 年 29.0%、2026 年 23.8%），且这些红标日里 72.7% 指数仍在自身
    #   20 日均线上方（中位 +1.27%）—— 那是「权重抱团」，不是「大盘转弱」。
    #   故重标为 -1.0 / -2.0（≈p17.6 / p5.1），并在层判定处加「需广度或 CTA 共证」规则。
    "rsp_spy":     {"warn": -1.0,  "crit": -2.0,  "unit": "%"},
    "aaii":        {"warn": 20.0,  "crit": 30.0,  "unit": "pp", "low": -25.0},
}

# 缓冲表统一分档常量（消除 _tone 处散落的硬编码数字）
BUF_BANDS = {
    "erp_buffer":  (100.0, 40.0),
    "erp_pct":     (15.0,  5.0),
    "hy_oas":      (100.0, 40.0),
    "ccc_oas":     (300.0, 100.0),
    "hy_d20":      (30.0,  10.0),
    "move_pct":    (10.0,  4.0),   # 分位点：>=85 宽、>=91 紧、>=95 触线（与 crit=95 对齐）
    "move_d20":    (10.0,  5.0),   # Δ20d 点：>=25 宽、>=30 紧、>=35 触线（与 crit=35 对齐）
    "s5fi":        (20.0,  8.0),
    "cta_down":    (3.0,   1.0),   # SPX 高于减仓位的安全跌幅空间 (%)
    "cta_up":      (3.0,   0.0),   # SPX 距上方反转位的距离 (%)
}

# 手动周更数据宽限天数（兼顾感恩节等休刊周；超过此天数自动置灰退出投票）
MANUAL_MAX_AGE_DAYS = 14
EPS_WARN_AGE_DAYS = 7
EPS_MAX_AGE_DAYS = 21

# ---- 指标悬停释义（HTML 片段；阈值一律从 TH 取，不另立第三套数字）----
# 先在 stress 单卡验证（元素/定位/裁切全部通过）→ 已验证放开全三层。
# 若想逐层灰度，把元组改成 ("stress",) 即可。
TIP_ENABLED_LAYERS = ("stress", "valuation", "trend")

_TIP: dict[str, dict[str, str]] = {
    "stress": {
        "HY OAS": (
            "<b>高收益债信用利差</b>（bps）<br>"
            "垃圾债相对同期限国债多付的利息，就是全市场信用风险的价格。<br>"
            f"<span class='tb-k'>&lt;{TH['hy_oas']['warn']:.0f}bp 信用宽松　·　"
            f"≥{TH['hy_oas']['crit']:.0f}bp 视为压力确认，网格需降密度</span>"
        ),
        "CCC 尾部利差": (
            "<b>最弱发行人的利差</b><br>"
            "CCC 及以下垃圾债，处在信用链条最底端，通常领先 HY 整体走阔。<br>"
            f"<span class='tb-k'>若 HY 未动而 CCC 飙升（≥{TH['ccc_oas']['crit']:.0f}bp），"
            "说明资金正撤离最高风险资产 —— 早期预警</span>"
        ),
        "VIX 期限结构": (
            "<b>近月 VIX ÷ 3 个月 VIX3M</b><br>"
            "正常 &lt;1.0（远期波动率更高）；倒挂 &gt;1.0 表示机构正急买短期保护。<br>"
            f"<span class='tb-k'>倒挂＝短线暴跌概率抬升；转黄阈值为 {TH['vix_ratio']['warn']:.2f}x、"
            f"转红 {TH['vix_ratio']['crit']:.2f}x（留了死区，避免 0.98↔1.01 的摆动反复翻灯）</span>"
        ),
        "美债波动率 (MOVE)": (
            "<b>ICE BofA 美债期权隐含波动率（债市 VIX）</b><br>"
            "衡量国债市场流动性与做市商压力；高利率环境下，跨资产去杠杆常先从债市引爆。<br>"
            f"<span class='tb-k'>判档走「近 1 年分位 + Δ20d」：分位 ≥{TH['move_pct']['warn']:.0f} 或 Δ20d ≥{TH['move_d20']['warn']:.0f} 转黄；"
            f"分位 ≥{TH['move_pct']['crit']:.0f} 或 Δ20d ≥{TH['move_d20']['crit']:.0f} 转红（不写死绝对点位，避免 regime 上移后长期钉黄）<br>"
            f"绝对地板（防低波年份误报）：点位 &lt;{TH['move_abs']['warn']:.0f} 直接绿、{TH['move_abs']['warn']:.0f}–{TH['move_abs']['crit']:.0f} 最高黄、≥{TH['move_abs']['crit']:.0f} 才按分位/Δ 判红；"
            f"直觉参考：绝对点位 ≥{TH['move_ref']['warn']:.0f} / ≥{TH['move_ref']['crit']:.0f} 约相当于过去两轮紧张区</span>"
        ),
    },
    "valuation": {
        "ERP 分位（经验锚）": (
            "<b>股权风险溢价</b><br>"
            "盈利收益率(E/P) − 10Y 美债 = 买股票相对买国债多拿的补偿。<br>"
            f"<span class='tb-k'>分位越低越贵：&lt;{TH['erp_pct']['crit']:.0f} 分位视为赔率极差、"
            "禁止加杠杆；&gt;50 分位才谈得上便宜。<br>"
            "副行的「归零余量」= ERP 本身还有多少 bp，10Y 再上行这么多就归零"
            "（原「10Y 利率缓冲」只作展示，不再单独投票）</span>"
        ),
        "10Y 实际利率": (
            "<b>10Y TIPS 实际利率</b>（DFII10，水平分位 + Δ20d）<br>"
            "名义 10Y = 实际利率 + 通胀预期。股市怕的是<b>实际利率</b>这一半：<br>"
            f"<span class='tb-k'>归档分位 ≥{TH['real10']['warn']:.0f}% 转黄、"
            f"≥{TH['real10']['crit']:.0f}% 转红；或 20 日急升 ≥{TH['real10_d20']['warn']:.0f}bp / "
            f"{TH['real10_d20']['crit']:.0f}bp（不等极端水平也会先亮）</span>"
        ),
    },
    "trend": {
        "市场广度": (
            "<b>站上 50 日 / 200 日均线的标普成分股占比</b><br>"
            "检验牛市是百花齐放，还是巨头独舞。<br>"
            f"<span class='tb-k'>指数新高而广度走低＝顶背离；跌破 {TH['s5fi']['crit']:.0f}% 转弱，"
            "&lt;25% 才是恐慌逆向抄底区</span>"
        ),
        "RSP/SPY 相对强度": (
            "<b>等权标普 ÷ 市值加权标普</b>（相对 20 日均线）<br>"
            "衡量资金流向了谁。<br>"
            f"<span class='tb-k'>走强＝扩散到中小盘（健康）；走弱＝少数权重独撑指数（脆弱）。<br>"
            f"低于 {TH['rsp_spy']['warn']:.1f}% 转黄、{TH['rsp_spy']['crit']:.1f}% 转红；"
            "但它<b>不能单独把趋势层打红</b>——广度转黄/红或 CTA 破减仓位才算共证</span>"
        ),
        "CTA 触发距离": (
            "<b>SPX 距趋势基金机械买卖阈值的距离</b><br>"
            "CTA 只看价格与波动率，不看基本面。<br>"
            "<span class='tb-k'>跌破减仓位→程序化抛盘（跌→强平→更跌）；"
            "站上反转位→空头回补。看距离比看仓位百分比更实时</span>"
        ),
        "AAII 多空差": (
            "<b>散户看涨% − 看跌%</b>（逆向指标）<br>"
            "散户往往在顶部亢奋、底部绝望。<br>"
            f"<span class='tb-k'>&gt;+{TH['aaii']['crit']:.0f}pp 常对应短期高点；"
            f"&lt;{abs(TH['aaii']['low']):.0f}pp 反而是经典买点</span>"
        ),
    },
}

# 归档分位超过此值即「同区间高位」：绝对水平虽未触红线，也不该给绿灯
PCT_HIGH_TAG = 85.0

# ERP → 历史分位的经验锚（分段线性插值）。
# forward EPS 没有免费历史序列，算不出 HY OAS 那样的真分位，所以用可校准的经验锚，
# 界面上会明确标注「经验锚」，不伪装成实测分位。
ERP_PCT_ANCHORS = [
    (0.0, 5.0), (0.5, 12.0), (1.0, 22.0), (1.5, 35.0), (2.0, 50.0),
    (2.5, 62.0), (3.0, 74.0), (3.5, 85.0), (4.0, 92.0),
]

LEVEL_HEX = {"green": "#10b981", "yellow": "#f59e0b", "red": "#ef4444", "unknown": "#64748b"}
LEVEL_CN = {"green": "绿", "yellow": "黄", "red": "红", "unknown": "灰"}
LEVEL_RANK = {"green": 2, "yellow": 1, "red": 0}  # unknown 不参与比较


def erp_percentile(erp_val):
    if erp_val is None:
        return None
    pts = ERP_PCT_ANCHORS
    if erp_val <= pts[0][0]:
        return 2.0
    if erp_val >= pts[-1][0]:
        return 97.0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= erp_val <= x1:
            return round(y0 + (erp_val - x0) / (x1 - x0) * (y1 - y0), 1)
    return None


def erp_at_percentile(target_pct):
    """erp_percentile 的反函数：给定经验分位，反解需要的 ERP（%）。

    用途：一键情景里「ERP 回 35 分位」不该写死 1.50，必须从 ERP_PCT_ANCHORS 反解，
    否则以后调锚点，情景按钮会和分位判定不一致。
    """
    if target_pct is None:
        return None
    pts = ERP_PCT_ANCHORS
    if target_pct <= pts[0][1]:
        return pts[0][0]
    if target_pct >= pts[-1][1]:
        return pts[-1][0]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if y0 <= target_pct <= y1:
            return round(x0 + (target_pct - y0) / (y1 - y0) * (x1 - x0), 3)
    return None


def grade_high_bad(v, key):
    """值越大越差：利差 / 概率 / VIX 比值。"""
    if v is None:
        return "unknown"
    if v >= TH[key]["crit"]:
        return "red"
    if v >= TH[key]["warn"]:
        return "yellow"
    return "green"


def grade_low_bad(v, key):
    """值越小越差：广度 / 分位 / 缓冲 / 相对强度。"""
    if v is None:
        return "unknown"
    if v >= TH[key]["warn"]:
        return "green"
    if v >= TH[key]["crit"]:
        return "yellow"
    return "red"


def worst_of(*levels):
    """取最差档，unknown 被忽略（全部 unknown 才返回 unknown）。"""
    valid = [lv for lv in levels if lv in LEVEL_RANK]
    if not valid:
        return "unknown"
    return min(valid, key=lambda lv: LEVEL_RANK[lv])


def grade_real10(pct_rank, d20_bp):
    """10Y 实际利率：水平分位与 20 日变化各投一票，取更差档。

    为什么用分位而不是绝对水平：实际利率是长期趋势变量，写死 2.2%/2.5% 这种数字，
    一旦 regime 上移就会长期钉在红灯（与 CCC 600/800 同类错误）。分位保证「只在窗口内
    相对极端时报警」，Δ20d 负责抓「还没到极端但冲得太快」。
    """
    if pct_rank is None and d20_bp is None:
        return "unknown"
    return worst_of(grade_high_bad(pct_rank, "real10"), grade_high_bad(d20_bp, "real10_d20"))


def grade_move(pct_rank, d20, move_px=None):
    """MOVE（美债波动率）：「近 1 年分位 + Δ20d」双条件 + 绝对地板护栏。

    为什么不再写死 115/130：MOVE 的中枢随 regime 漂移（2017 年 ~60，2022–25 年 ~100–120），
    固定绝对阈值会在「新常态」里长期钉在黄灯——和当初拒绝把 real10 写死 2.2%/2.5% 是同一个道理。
    分位用抓到的 1 年日线窗口自校准；Δ20d 抓「还没到极端但冲得很快」的脉冲。

    但纯分位有「低波年份陷阱」：若全年在 75–95 晃，某天涨到 94 也能触发 1 年 p95 红灯，
    把信用/压力层和行动条打成「全面防守」，而债市并没有流动性危机。所以再用绝对点位封顶：
      · move_px < 95            → 直接绿（低波区，分位再高也只是矮子里拔将军）
      · 95 ≤ move_px < 105      → 最高黄（分位/Δ 判出来的红封顶为黄）
      · move_px ≥ 105           → 分位/Δ 判什么是什么
    绝对点位 115/130 只留在 TIP 里作直觉参考（TH.move_ref），不参与判定。
    move_px 传 None 时退回纯分位口径（仅在没有报价/历史的极端情况）。
    """
    if pct_rank is None and d20 is None:
        return "unknown"
    lv = worst_of(grade_high_bad(pct_rank, "move_pct"), grade_high_bad(d20, "move_d20"))
    if move_px is None:
        return lv
    if move_px < TH["move_abs"]["warn"]:
        return "green"
    if move_px < TH["move_abs"]["crit"]:
        return "yellow" if lv == "red" else lv
    return lv


def classify_rate_driver(nominal_d20, real_d20, be_d20):
    """把名义 10Y 的变化拆成「实际利率 / 盈亏平衡通胀」，判读这波利率往哪边走。

    三者同单位（bp）时近似可加：Δ名义 ≈ Δ实际 + Δ通胀预期。
    返回 {code, level, text}；level 只用于配色，不参与三层投票。
    """
    if nominal_d20 is None or real_d20 is None or be_d20 is None:
        return {
            "code": "unknown",
            "level": "unknown",
            "text": "实际利率（DFII10）或通胀预期（T10YIE）序列缺失，暂不判读驱动来源。",
        }
    if abs(nominal_d20) < 5.0:
        return {
            "code": "flat",
            "level": "green",
            "text": f"20 日内名义 10Y 基本走平（{nominal_d20:+.0f}bp），利率不是当前的边际定价变量。",
        }
    if nominal_d20 < 0:
        if real_d20 <= be_d20:
            return {
                "code": "easing_real",
                "level": "green",
                "text": (
                    f"名义 10Y 回落 {abs(nominal_d20):.0f}bp，主要由实际利率（{real_d20:+.0f}bp）贡献 "
                    f"→ 折现率顺风，高久期成长股压力缓解。"
                ),
            }
        return {
            "code": "easing_be",
            "level": "green",
            "text": (
                f"名义 10Y 回落 {abs(nominal_d20):.0f}bp，主要由通胀预期（{be_d20:+.0f}bp）贡献 "
                f"→ 折现率顺风，但通胀预期下行常伴随需求走弱，别当纯利好。"
            ),
        }
    if real_d20 >= be_d20 + 5.0:
        return {
            "code": "real_driven",
            "level": "red",
            "text": (
                f"名义 10Y 上行 {nominal_d20:+.0f}bp 由<b>实际利率</b>主导"
                f"（实际 {real_d20:+.0f}bp vs 通胀预期 {be_d20:+.0f}bp）"
                f"→ DCF 折现率抬升，直接压高久期成长股（AI / 半导体 / 商业航天）；"
                f"名义资产无法靠涨价对冲，这是给成长股仓位做利率防守的触发器。"
            ),
        }
    if be_d20 >= real_d20 + 5.0:
        return {
            "code": "inflation_driven",
            "level": "yellow",
            "text": (
                f"名义 10Y 上行 {nominal_d20:+.0f}bp 由<b>通胀预期</b>主导"
                f"（通胀 {be_d20:+.0f}bp vs 实际 {real_d20:+.0f}bp）"
                f"→ 名义现金流可随物价上修，对股市的杀伤力小于实际利率上行，但要防美联储转鹰。"
            ),
        }
    return {
        "code": "mixed",
        "level": "yellow",
        "text": (
            f"实际利率（{real_d20:+.0f}bp）与通胀预期（{be_d20:+.0f}bp）同步上行 "
            f"→ 折现率与成本端双压，是杀伤力最大的组合。"
        ),
    }


def sep_change_bp(cur: dict, prev: dict) -> dict:
    """点阵逐年变化（bp）。缺值给 None，不拿 0 冒充「没变」。"""
    out = {}
    for _k in ("2026", "2027", "2028", "2029", "longer"):
        _a = (cur or {}).get(_k)
        _b = (prev or {}).get(_k)
        out[_k] = round((_a - _b) * 100) if (_a is not None and _b is not None) else None
    return out


def policy_gap_bp(market_2y: float | None, fed_dot: float | None) -> int | None:
    """市场隐含路径 − 联储点阵（bp）。>0 = 市场比联储更鹰（定价了更多加息 / 更少降息）。

    用 2Y 对 2027 点阵比较，而不是对 2026：2Y 覆盖未来两年，2026 只剩几周，
    拿 2026 点阵去比会把「期限错配」当成「预期差」（会凭空多出 60bp 的假裂口）。
    """
    if market_2y is None or fed_dot is None:
        return None
    return round((float(market_2y) - float(fed_dot)) * 100)


def fmt_policy_range(upper: float | None, step: float = 0.25) -> str:
    """目标区间：FRED 的 DFEDTARU 是上限，下限 = 上限 − step。"""
    if upper is None:
        return "N/A"
    return f"{float(upper) - step:.2f}–{float(upper):.2f}%"


def build_sep_svg(cur: dict, prev: dict, labels=None, w: int = 360, h: int = 86) -> str:
    """点阵路径对比图（内联 SVG，不引 CDN）。实线=本期，虚线=上次。"""
    labels = labels or [("2026", "26"), ("2027", "27"), ("2028", "28"), ("2029", "29"), ("longer", "长期")]
    keys = [k for k, _ in labels]
    c_vals = [(cur or {}).get(k) for k in keys]
    p_vals = [(prev or {}).get(k) for k in keys]
    allv = [v for v in (c_vals + p_vals) if v is not None]
    if not allv:
        return ""
    lo, hi = min(allv), max(allv)
    span = max(hi - lo, 0.4)  # 至少留 40bp 视野，避免两点差 10bp 被拉成垂直跳变
    lo_eff = lo - (span - (hi - lo)) / 2
    pad_l, pad_r, pad_t, pad_b = 12, 14, 12, 16
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    def _pt(i, v):
        x = pad_l + (plot_w * i / max(len(keys) - 1, 1))
        y = pad_t + plot_h * (1 - (v - lo_eff) / span)
        return x, y

    def _points(vals):
        pts = []
        for i, v in enumerate(vals):
            if v is None:
                continue
            x, y = _pt(i, v)
            pts.append(f"{x:.1f},{y:.1f}")
        return " ".join(pts)

    def _dots(vals, color, r):
        out = []
        for i, v in enumerate(vals):
            if v is None:
                continue
            x, y = _pt(i, v)
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{color}"/>')
        return "".join(out)

    ticks = "".join(
        f'<text x="{pad_l + plot_w * i / max(len(keys) - 1, 1):.1f}" y="{h - 3}" '
        f'text-anchor="middle" font-size="8" fill="#94a3b8">{lbl}</text>'
        for i, (_, lbl) in enumerate(labels)
    )
    return (
        f'<svg class="sep-svg" viewBox="0 0 {w} {h}" width="100%" height="{h}" '
        f'preserveAspectRatio="xMidYMid meet" role="img" aria-label="点阵路径对比">'
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + plot_h}" stroke="#334155" stroke-width="1"/>'
        f'<polyline points="{_points(p_vals)}" fill="none" stroke="#64748b" stroke-width="1.4" '
        f'stroke-dasharray="4 3"/>'
        f'<polyline points="{_points(c_vals)}" fill="none" stroke="#f59e0b" stroke-width="2"/>'
        f"{_dots(p_vals, '#64748b', 2.2)}{_dots(c_vals, '#f59e0b', 2.8)}"
        f"{ticks}"
        f"</svg>"
    )


def pill_cls(level: str) -> str:
    """unknown 需要单独的灰色 pill，不能落到 pill-unknown（无此样式）。"""
    return "pill-grey" if level == "unknown" else f"pill-{level}"


def pct_nudge(level: str, pct) -> str:
    """归档分位处于同区间高位时，把绿灯降为黄灯（绝不升级到红）。
    解决「绝对水平还算正常、但在过去 3.6 年属于最宽的一档」这种盲区。"""
    if level == "green" and pct is not None and pct >= PCT_HIGH_TAG:
        return "yellow"
    return level


def summarize_layer(items):
    cnt = {k: 0 for k in ("green", "yellow", "red", "unknown")}
    for it in items:
        cnt[it["level"]] = cnt.get(it["level"], 0) + 1
    valid = [it for it in items if it["level"] in LEVEL_RANK]
    if not valid:
        return {"level": "unknown", "cnt": cnt, "valid": 0, "worst": None}
    worst = min(valid, key=lambda it: LEVEL_RANK[it["level"]])
    return {"level": worst["level"], "cnt": cnt, "valid": len(valid), "worst": worst["name"]}


def apply_trend_cap(lay, breadth_level, cta_level):
    """RSP/SPY 单指标不得独立把趋势层打红：广度健康且 CTA 未破位时，层色封顶黄灯。

    依据：2019-01~2026-12 实测 1976 个交易日，RSP/SPY 偏离 20 日均线 < -1% 占 17.6%，
    这些红标日里 72.7% 指数仍在自身 20 日均线上方（中位 +1.27%）——那是「权重抱团」，
    不是「大盘转弱」。

    封顶条件只要求「广度 = 绿 且 CTA ≠ 红」，**不要求 CTA 必须绿**：SPX 长期待在
    「反转位—减仓位」的窄走廊里（当前 7,141–7,517，约 5% 带宽），CTA 常年黄灯，
    若要求它绿，这条封顶规则几乎永不生效。共证成立（广度转黄/红，或 CTA 破减仓位）才升红。
    """
    if lay.get("level") == "red" and lay.get("worst") == "RSP/SPY 相对强度":
        if breadth_level == "green" and cta_level != "red":
            lay["level"] = "yellow"
            lay["capped"] = True
            lay["cap_note"] = "仅等权背离（广度健康 / CTA 未破位）→ 封顶黄灯"
    return lay


LAYER_META = {
    "stress": {
        "cn": "信用与压力层", "q": "能不能扛？要不要止损", "accent": "#ef4444",
        "labels": {"green": "无压力", "yellow": "边际转紧", "red": "压力确认", "unknown": "数据不足"},
    },
    "valuation": {
        "cn": "估值与赔率层", "q": "能不能加杠杆？值不值得追高", "accent": "#f59e0b",
        "labels": {"green": "赔率尚可", "yellow": "赔率偏薄", "red": "赔率极差", "unknown": "数据不足"},
    },
    "trend": {
        "cn": "趋势与资金层", "q": "顺势还是逆向", "accent": "#3b82f6",
        "labels": {"green": "顺势偏多", "yellow": "结构分化", "red": "转弱 / 逆向", "unknown": "数据不足"},
    },
}

# ---- 7.1 数据抓取（三源并行 + Yahoo/FRED 60s 熔断 + Polymarket 300s 熔断）----
BREAKER_COOLDOWN = 60
BREAKER_POLY_COOLDOWN = 300


def _breaker_until(key: str) -> float:
    try:
        return float(st.session_state.get(f"_brk_{key}", 0.0))
    except Exception:
        return 0.0


def _breaker_trip(key: str, cooldown: int = BREAKER_COOLDOWN) -> None:
    st.session_state[f"_brk_{key}"] = time.time() + cooldown


def _secs_since(ts) -> str:
    if not ts:
        return "从未成功"
    d = int(time.time() - float(ts))
    if d < 120:
        return f"{d} 秒前"
    if d < 7200:
        return f"{d // 60} 分钟前"
    return f"{d // 3600} 小时前"


with st.spinner("正在并行连接 Yahoo Finance、FRED 信用数据库与 Polymarket..."):
    _now_ts = time.time()
    _run_yahoo = _now_ts >= _breaker_until("yahoo")
    _run_fred = _now_ts >= _breaker_until("fred")
    _run_poly = _now_ts >= _breaker_until("poly")

    _futs = {}
    with ThreadPoolExecutor(max_workers=3) as _ex:
        if _run_yahoo:
            _futs["yahoo"] = _ex.submit(fetch_yahoo_market_data, proxy_enabled, proxy_url)
        if _run_fred:
            _futs["fred"] = _ex.submit(fetch_fred_and_archive, fred_key, proxy_enabled, proxy_url)
        if _run_poly:
            _futs["fomc"] = _ex.submit(
                fetch_polymarket_fomc,
                cfg.get("fomc_poly_slug", ""),
                proxy_enabled,
                proxy_url,
                next_fomc["date_str"] if next_fomc else "",
            )

        # --- 行情结果 ---
        if not _run_yahoo:
            cached_mkt = st.session_state.get("_last_mkt") or {"quotes": {}, "history": {}, "errors": []}
            mkt = {
                "quotes": cached_mkt.get("quotes", {}),
                "history": cached_mkt.get("history", {}),
                "errors": list(cached_mkt.get("errors", [])) + [
                    f"行情接口熔断中（约 {max(0, int(_breaker_until('yahoo') - time.time()))} 秒后重试）；"
                    f"当前显示 {_secs_since(st.session_state.get('_yahoo_ok_ts'))} 抓到的数据"
                ],
            }
        else:
            mkt = _futs["yahoo"].result()
            if not mkt["quotes"]:
                fetch_yahoo_market_data.clear()
                _breaker_trip("yahoo", BREAKER_COOLDOWN)
                cached_mkt = st.session_state.get("_last_mkt") or {"quotes": {}, "history": {}}
                mkt = {
                    "quotes": cached_mkt.get("quotes", {}),
                    "history": cached_mkt.get("history", {}),
                    "errors": list(mkt.get("errors", [])) + [
                        "行情接口本轮全部失败，已熔断 60 秒；"
                        f"当前显示 {_secs_since(st.session_state.get('_yahoo_ok_ts'))} 的数据"
                    ],
                }
            else:
                st.session_state["_last_mkt"] = mkt
                st.session_state["_yahoo_ok_ts"] = time.time()

        # --- FRED 结果 ---
        if not _run_fred:
            fred_res = st.session_state.get("_last_fred") or {"df": pd.DataFrame(), "errors": []}
        else:
            fred_res = _futs["fred"].result()
            if fred_res["df"].empty:
                fetch_fred_and_archive.clear()
                _breaker_trip("fred", BREAKER_COOLDOWN)
                fred_res = st.session_state.get("_last_fred") or fred_res
            else:
                st.session_state["_last_fred"] = fred_res
                st.session_state["_fred_ok_ts"] = time.time()

        # --- Polymarket FOMC 结果（300s 熔断，避免不通时反复卡顿）---
        if not _run_poly:
            _rem = max(0, int(_breaker_until("poly") - time.time()))
            _last_f = st.session_state.get("_last_fomc_poly") or {"event": None, "outcomes": [], "error": None}
            fomc_poly_res = {
                "event": _last_f.get("event"),
                "outcomes": _last_f.get("outcomes", []),
                "error": f"Polymarket 熔断中（约 {_rem} 秒后重试）；当前显示 {_secs_since(st.session_state.get('_poly_ok_ts'))} 的数据",
            }
        else:
            fomc_poly_res = _futs["fomc"].result()
            if fomc_poly_res.get("error"):
                fetch_polymarket_fomc.clear()
                _breaker_trip("poly", BREAKER_POLY_COOLDOWN)
                _last_f = st.session_state.get("_last_fomc_poly")
                if _last_f:
                    fomc_poly_res = {**_last_f, "error": f"Polymarket 暂不可达，已熔断 {BREAKER_POLY_COOLDOWN} 秒"}
            elif fomc_poly_res.get("outcomes"):
                st.session_state["_last_fomc_poly"] = fomc_poly_res
                st.session_state["_poly_ok_ts"] = time.time()

quotes = mkt["quotes"]
hist_map = mkt["history"]
fred_df = fred_res["df"].copy() if hasattr(fred_res["df"], "copy") else fred_res["df"]


# ---- 7.2 指标计算 ----
@st.cache_data(ttl=1800, show_spinner=False)
def fetch_treasury_curve(proxy_enabled: bool, proxy_url: str) -> dict | None:
    """美国财政部官方日频收益率曲线（nominal + real），返回最新一个交易日及前一天。

    为什么需要它：FRED 的 DGS10 / DGS2 / DFII10 / T10YIE 都是**次日**才同步，
    而财政部当天 18:00 ET 就发布当天收盘。实测 12-03 / 12-04 / 12-07 三天，
    Treasury 与 FRED 的 10Y、2Y、实际利率、breakeven **逐项完全一致**（差 0.00）——
    它是 FRED 的上游同源数据，不是第二套口径，只是快 1–2 天。

    返回 None 时调用方回退 FRED（失败绝不阻断首屏）。
    """
    proxies = get_proxies(proxy_enabled, proxy_url)
    session = make_session(proxies)
    base = ("https://home.treasury.gov/resource-center/data-chart-center/"
            "interest-rates/daily-treasury-rates.csv/{y}/all"
            "?type={t}&field_tdr_date_value={y}&page&_format=csv")

    def _rows(kind: str, year: int):
        try:
            r = session.get(base.format(y=year, t=kind), timeout=12)
            if r.status_code != 200 or "Date" not in r.text[:300]:
                return None
            got = list(csv.DictReader(io.StringIO(r.text)))
            return got or None
        except Exception:
            return None

    def _sorted(rows):
        out = []
        for row in rows or []:
            try:
                d = datetime.strptime((row.get("Date") or "").strip(), "%m/%d/%Y").date()
            except Exception:
                continue
            out.append((d, row))
        out.sort(key=lambda x: x[0], reverse=True)
        return out

    def _v(row, *keys):
        if not row:
            return None
        for k in keys:
            raw = (row.get(k) or "").strip()
            if not raw:
                continue
            try:
                return float(raw)
            except Exception:
                continue
        return None

    yr = datetime.now(timezone.utc).year
    nom = _rows("daily_treasury_yield_curve", yr) or _rows("daily_treasury_yield_curve", yr - 1)
    real = _rows("daily_treasury_real_yield_curve", yr) or _rows(
        "daily_treasury_real_yield_curve", yr - 1)
    nom = _sorted(nom)
    if not nom:
        return None
    real = _sorted(real)

    # 实际利率只在与名义值同一天时才算 breakeven，否则宁缺勿错（跨日相减会造出假 bp）
    real_by_day = {d: row for d, row in real}

    def _pack(idx):
        d, row = nom[idx]
        rrow = real_by_day.get(d)
        d10 = _v(row, "10 Yr", "10 YR")
        d2 = _v(row, "2 Yr", "2 YR")
        r10 = _v(rrow, "10 YR", "10 Yr")
        return {
            "date": d.strftime("%Y-%m-%d"),
            "dgs10": d10,
            "dgs2": d2,
            "dfii10": r10,
            "t10yie": round(d10 - r10, 2) if (d10 is not None and r10 is not None) else None,
            "t10y2y": round(d10 - d2, 2) if (d10 is not None and d2 is not None) else None,
        }

    cur = _pack(0)
    prev = _pack(1) if len(nom) > 1 else None
    if prev:
        cur["prev_date"] = prev["date"]
        for k in ("dgs10", "dgs2", "dfii10", "t10yie", "t10y2y"):
            cur[f"prev_{k}"] = prev.get(k)
    return cur


def _fred_series(col: str):
    if fred_df.empty or col not in fred_df.columns:
        return None
    s = fred_df[col].dropna()
    return s if not s.empty else None


def _latest_fred_val(col: str):
    s = _fred_series(col)
    return float(s.iloc[-1]) if s is not None else None


def _fred_price_chg_date(col: str) -> tuple[float | None, float, str | None]:
    s = _fred_series(col)
    if s is None:
        return None, 0.0, None
    val = float(s.iloc[-1])
    prev = float(s.iloc[-2]) if len(s) >= 2 else val
    chg = ((val / prev - 1.0) * 100.0) if prev > 0 else 0.0
    dt = s.index[-1].strftime("%Y-%m-%d")
    return val, chg, dt


def latest_fred(col: str):
    s = _fred_series(col)
    if s is None:
        return None, None, None
    val = float(s.iloc[-1])
    prev = float(s.iloc[-2]) if len(s) > 1 else val
    return val, val - prev, s.index[-1].strftime("%Y-%m-%d")


def _fred_delta_n(col: str, n: int, scale: float = 1.0):
    """计算某 FRED 序列近 n 个观测值的绝对变化量。"""
    s = _fred_series(col)
    if s is None or len(s) < n + 1:
        return None
    return float((s.iloc[-1] - s.iloc[-(n + 1)]) * scale)

# ---- Treasury 官方日频曲线补最新 1–2 天（只补内存，不写回 CSV）----
# FRED 的 DGS10 / DGS2 / DFII10 / T10YIE 都**次日**才同步，而财政部当天 18:00 ET
# 就发布当天收盘（同日数值与 FRED 逐项一致，见 fetch_treasury_curve 的说明）。
# 把新观测接到内存归档末尾后，latest_fred / _fred_delta_n / 归档分位一次性全部受益，
# 而且「名义 = 实际利率 + 通胀预期」与各自的 Δ20d 自动同 as-of，不会拼不上。
_TREAS_COLS = {"DGS10": "dgs10", "DGS2": "dgs2", "DFII10": "dfii10",
               "T10YIE": "t10yie", "T10Y2Y": "t10y2y"}
rate_src = "FRED"
rate_filled = 0
_treas = fetch_treasury_curve(proxy_enabled, proxy_url)
if _treas and _treas.get("date") and not fred_df.empty:
    _td = pd.Timestamp(_treas["date"])
    # 逐列判断：归档里 12-08/12-09 这种「部分列有值」的行很常见（FRED 各序列更新节奏不同），
    # 所以不能拿「整表最大日期」当判据——那会让 DGS10 停在 12-07、DFII10 停在 12-08，
    # 拼出「5.01 = 2.88 + 2.11」这种三个数据日的伪等式。
    for _c, _k in _TREAS_COLS.items():
        _v = _treas.get(_k)
        if _v is None or _c not in fred_df.columns:
            continue
        _s = fred_df[_c].dropna()
        _last = _s.index.max() if len(_s) else None
        if _last is None or _td > _last:
            fred_df.loc[_td, _c] = _v
            rate_filled += 1
    if rate_filled:
        fred_df = fred_df.sort_index()
        rate_src = "TREASURY"



def last_completed_session(ny_dt: datetime) -> date:
    """美东最近一个「已收盘」的交易日。

    规则：周末回退到上周五；工作日 16:00 前回退到前一个工作日。
    这是看板所有「数据 as-of」的统一定义——盘中和盘前拿到的都是上一场收盘，
    所以在美东 09:30~16:00 之间，它永远是昨天。
    """
    ref = ny_dt.date()
    if ref.weekday() < 5 and ny_dt.hour < 16:
        ref = ref - timedelta(days=1)
    while ref.weekday() >= 5:
        ref = ref - timedelta(days=1)
    return ref


def _trading_days_lag(asof_str: str | None, ny_dt: datetime) -> int:
    """
    计算数据 as-of 日期距离美东最近一个已完成交易日落后了几个工作日（Mon-Fri）。
    周末或盘前不会误报滞后；>1 表示数据已明显落后于最新收盘。
    """
    d = parse_iso_date(asof_str or "")
    if d is None:
        return 0
    ref = last_completed_session(ny_dt)
    if d >= ref:
        return 0
    lag = 0
    cur = d
    while cur < ref:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            lag += 1
    return lag


def _fmt_mmdd(asof_str: str | None) -> str:
    if not asof_str:
        return "—"
    return str(asof_str)[5:10] if len(str(asof_str)) >= 10 else str(asof_str)


def _src_label(src: str | None, asof: str | None) -> str:
    mmdd = _fmt_mmdd(asof)
    if not src:
        return "等待数据"
    if src in ("yahoo_v8", "yahooquery"):
        return f"Yahoo {mmdd}" if asof else "Yahoo 实时"
    if src == "yahooquery_hist":
        return f"Yahoo 日线 {mmdd}"
    if src == "stooq":
        return f"Stooq 收盘 {mmdd}"
    if src == "fred":
        return f"FRED 收盘 {mmdd}"
    if src == "treasury":
        return f"UST 官方曲线 {mmdd}"
    return f"{src} {mmdd}"


def _cfg_num(cfg_dict: dict, key: str) -> float | None:
    v = cfg_dict.get(key)
    if v is None or v == "":
        return None
    try:
        return float(v)
    except Exception:
        return None


def normalize_tnx(raw, dgs10_ref):
    """
    ^TNX 在不同数据源/不同时期可能报「百分数」也可能报「收益率×10」。
    拿 FRED DGS10 做交叉校验：原值与「原值/10」中，谁离 DGS10 更近就采用谁。
    """
    if raw is None:
        return None
    raw = float(raw)
    if not dgs10_ref or dgs10_ref <= 0:
        return raw / 10.0 if raw > 20 else raw
    return min([raw, raw / 10.0], key=lambda c: abs(c - dgs10_ref))


dgs10_fred, dgs10_chg_pct, dgs10_dt = _fred_price_chg_date("DGS10")
# 收益率各分量均取自「已把 Treasury 最新观测接到末尾」的 fred_df（见上方补数据段），
# 因此 dgs10_fred / real_rate / breakeven / curve_2s10s 天然同一个 as-of。
dgs2_val, dgs2_chg, dgs2_dt = latest_fred("DGS2")
real_rate, _, real_dt = latest_fred("DFII10")
breakeven, _, be_dt = latest_fred("T10YIE")
curve_2s10s, curve_chg, curve_dt = latest_fred("T10Y2Y")

# 10Y 名义统一用「收盘口径」，不再拿 ^TNX 实时值参与 ERP 与利率分解：
# 混用会让「名义 = 实际利率 + 通胀预期」拼不上（实测 4.94 vs 2.88+2.11 = 4.99，差 5bp）。
# 盘中 ^TNX 只作为附注，见 tnx_intraday。
tnx_yield = dgs10_fred
tnx_chg = dgs10_chg_pct
tnx_src = rate_src.lower()
tnx_asof = dgs10_dt
tnx_from_fred = True

_q_tnx = quotes.get("^TNX") or {}
tnx_intraday = None
_tnx_in_session = (
    now_ny.weekday() < 5
    and (now_ny.hour > 9 or (now_ny.hour == 9 and now_ny.minute >= 30))
    and now_ny.hour < 16
)
if _tnx_in_session:
    tnx_intraday = normalize_tnx(_q_tnx.get("price"), dgs10_fred)

_q_spx = quotes.get("^GSPC") or {}
spx_px = _q_spx.get("price")
spx_chg = _q_spx.get("change_pct", 0.0)
spx_src = _q_spx.get("source") if spx_px is not None else None
spx_asof = _q_spx.get("as_of") if spx_px is not None else None
if spx_px is None:
    spx_px, spx_chg, spx_asof = _fred_price_chg_date("SP500")
    if spx_px is not None:
        spx_src = "fred"

_q_vix = quotes.get("^VIX") or {}
vix_live = _q_vix.get("price")
vix_chg = _q_vix.get("change_pct", 0.0)
vix_src = _q_vix.get("source") if vix_live is not None else None
vix_asof = _q_vix.get("as_of") if vix_live is not None else None
if vix_live is None:
    vix_live, vix_chg, vix_asof = _fred_price_chg_date("VIXCLS")
    if vix_live is not None:
        vix_src = "fred"

_q_vix3m = quotes.get("^VIX3M") or {}
vix3m_px = _q_vix3m.get("price")
vix3m_asof = _q_vix3m.get("as_of") if vix3m_px is not None else None
if vix3m_px is None:
    vix3m_px, _, vix3m_asof = _fred_price_chg_date("VIX3M")

_q_dbmf = quotes.get("DBMF") or {}
dbmf_px = _q_dbmf.get("price")
dbmf_chg = _q_dbmf.get("change_pct", 0.0)
dbmf_src = _q_dbmf.get("source") if dbmf_px is not None else None
dbmf_asof = _q_dbmf.get("as_of") if dbmf_px is not None else None

spx_lag = _trading_days_lag(spx_asof, now_ny)
spx_stale = (spx_px is not None and spx_lag > 1)
vix_lag = _trading_days_lag(vix_asof, now_ny)
vix_stale = (vix_live is not None and vix_lag > 1)
tnx_lag = _trading_days_lag(tnx_asof, now_ny)
tnx_stale = (tnx_yield is not None and tnx_lag > 1)

fwd_pe = (spx_px / cfg["forward_eps"]) if (spx_px and cfg["forward_eps"] > 0) else None
earnings_yield = (100.0 / fwd_pe) if fwd_pe else None
# ERP = E/P − 10Y，两端必须同一天：混用会让「指数跌了 2% 而利率还停在前天」变成
# 一个凭空变便宜的假赔率。行情源挂了 SPX 会退回 FRED（慢一天），此时把 10Y 也退回同日。
_erp_spx_date = str(spx_asof)[:10] if spx_asof else ""
_erp_tnx = tnx_yield
_erp_tnx_date = str(dgs10_dt)[:10] if dgs10_dt else ""
_erp_mixed = bool(_erp_spx_date and _erp_tnx_date and _erp_spx_date != _erp_tnx_date)
if _erp_mixed:
    _s10 = _fred_series("DGS10")
    if _s10 is not None:
        _sub = _s10[_s10.index <= pd.Timestamp(_erp_spx_date)]
        if len(_sub):
            _erp_tnx = float(_sub.iloc[-1])
            _erp_tnx_date = _erp_spx_date

erp = (earnings_yield - _erp_tnx) if (earnings_yield is not None and _erp_tnx is not None) else None
erp_pct = erp_percentile(erp)
erp_buffer_bp = round(erp * 100.0, 0) if erp is not None else None

hy_oas, hy_chg, hy_dt = latest_fred("HY_OAS")
ig_oas, _, ig_dt = latest_fred("IG_OAS")
ccc_oas, _, ccc_dt = latest_fred("CCC_OAS")
# real_rate / breakeven / curve_2s10s 已在「收益率口径统一」段取好（可能被 Treasury 覆盖），此处不再重取
hy_bps = hy_oas * 100.0 if hy_oas is not None else None
ccc_bps = ccc_oas * 100.0 if ccc_oas is not None else None

# HY / CCC / 2s10s 变化率与归档分位
hy_series_bps = None
hy_d5 = _fred_delta_n("HY_OAS", 5, 100.0)
hy_d20 = None
hy_z = None
hy_pct_rank = None
_hy = _fred_series("HY_OAS")
if _hy is not None:
    hy_series_bps = _hy * 100.0
    if len(hy_series_bps) >= 21:
        hy_d20 = float(hy_series_bps.iloc[-1] - hy_series_bps.iloc[-21])
    if len(hy_series_bps) >= 60:
        mu = float(hy_series_bps.mean())
        sd = float(hy_series_bps.std())
        if sd > 0:
            hy_z = round((float(hy_series_bps.iloc[-1]) - mu) / sd, 2)
    hy_pct_rank = round(float((hy_series_bps <= hy_series_bps.iloc[-1]).mean() * 100.0), 1)

ig_bps = ig_oas * 100.0 if ig_oas is not None else None
ig_d5 = _fred_delta_n("IG_OAS", 5, 100.0)
ig_d20 = _fred_delta_n("IG_OAS", 20, 100.0)
ig_pct_rank = None
_ig = _fred_series("IG_OAS")
if _ig is not None:
    _ig_bps = _ig * 100.0
    ig_pct_rank = round(float((_ig_bps <= _ig_bps.iloc[-1]).mean() * 100.0), 1)

ccc_d5 = _fred_delta_n("CCC_OAS", 5, 100.0)
ccc_d20 = _fred_delta_n("CCC_OAS", 20, 100.0)
ccc_pct_rank = None
_ccc = _fred_series("CCC_OAS")
if _ccc is not None:
    _ccc_bps = _ccc * 100.0
    ccc_pct_rank = round(float((_ccc_bps <= _ccc_bps.iloc[-1]).mean() * 100.0), 1)

# ---- P0 新增：美债波动率 (^MOVE) ----
_q_move = quotes.get("^MOVE") or {}
move_px = _q_move.get("price")
move_chg = _q_move.get("change_pct", 0.0)
move_src = _q_move.get("source") if move_px is not None else None
move_asof = _q_move.get("as_of") if move_px is not None else None
move_d5 = None
move_d20 = None
move_pct_rank = None
move_floor_px = move_px          # 绝对地板护栏用的点位：优先实时报价，没有就用序列最后收盘
if "^MOVE" in hist_map and not hist_map["^MOVE"].empty:
    _mv_s = hist_map["^MOVE"].set_index("date")["close"].dropna()
    # 分位用「1 年日线窗口」自校准：当前值（优先实时报价）在近 1 年里的相对位置
    _mv_last = float(move_px) if move_px is not None else (float(_mv_s.iloc[-1]) if len(_mv_s) else None)
    if move_floor_px is None:
        move_floor_px = _mv_last
    if len(_mv_s) >= 120 and _mv_last is not None:
        move_pct_rank = round(float((_mv_s <= _mv_last).mean() * 100.0), 1)
    if len(_mv_s) >= 6:
        move_d5 = round(float(_mv_s.iloc[-1] - _mv_s.iloc[-6]), 1)
    if len(_mv_s) >= 21:
        move_d20 = round(float(_mv_s.iloc[-1] - _mv_s.iloc[-21]), 1)

# ---- P0 新增：美元资金面 (SOFR - IORB, bps) ----
sofr_val, _, sofr_dt = latest_fred("SOFR")
iorb_val, _, iorb_dt = latest_fred("IORB")
sofr_iorb_bp = None
sofr_iorb_d20 = None
sofr_iorb_dt = None
sofr_iorb_med5 = None          # 5 日中位：判档用它，不用单日（季末跳升不构成「美元荒」）
_s_sofr = _fred_series("SOFR")
_s_iorb = _fred_series("IORB")
if _s_sofr is not None and _s_iorb is not None:
    _si_df = pd.concat([_s_sofr.rename("sofr"), _s_iorb.rename("iorb")], axis=1, sort=False).dropna()
    if not _si_df.empty:
        _si_sp = (_si_df["sofr"] - _si_df["iorb"]) * 100.0
        sofr_iorb_bp = round(float(_si_sp.iloc[-1]), 1)
        sofr_iorb_dt = _si_sp.index[-1].strftime("%Y-%m-%d")
        if len(_si_sp) >= 3:
            sofr_iorb_med5 = round(float(_si_sp.iloc[-5:].median()), 1)
        if len(_si_sp) >= 21:
            sofr_iorb_d20 = round(float(_si_sp.iloc[-1] - _si_sp.iloc[-21]), 1)

# ---- P1 精简版新增：看汇做商（黄金 & 港股跨资产指标，不进入美股三层投票）----
def _series_ma_stats(s: pd.Series | None, cur_price: float | None = None):
    """均线偏离统计。传 cur_price（实时报价）时用它算偏离，保证「卡片显示的价格」与
    「算偏离用的价格」是同一个；不传才退回序列最后收盘。"""
    if s is None or s.empty:
        return None, None, None, None, None
    s = s.dropna()
    if s.empty:
        return None, None, None, None, None
    cur = float(cur_price) if cur_price is not None else float(s.iloc[-1])
    ma20 = float(s.rolling(20).mean().iloc[-1]) if len(s) >= 20 else None
    ma50 = float(s.rolling(50).mean().iloc[-1]) if len(s) >= 50 else None
    ma200 = float(s.rolling(200).mean().iloc[-1]) if len(s) >= 200 else None
    dev20 = round((cur / ma20 - 1.0) * 100.0, 2) if (ma20 and ma20 > 0) else None
    dev50 = round((cur / ma50 - 1.0) * 100.0, 2) if (ma50 and ma50 > 0) else None
    dev200 = round((cur / ma200 - 1.0) * 100.0, 2) if (ma200 and ma200 > 0) else None
    d20_pct = round((cur / float(s.iloc[-21]) - 1.0) * 100.0, 2) if (len(s) >= 21 and float(s.iloc[-21]) > 0) else None
    return cur, dev20, dev50, dev200, d20_pct

# ---- 看汇做商（黄金 / 港股）的判定常量 ----
# 黄金「过热」：GLD 相对 200MA 的偏离。注意它是「趋势拉伸」不是「风险」——
# 单边牛市里可以长期 >15%，所以模块 pill 只把它当 caution（黄），不会把整卡染红。
GOLD_OVERHEAT_DEV200 = 15.0
# USDCNH 站上 20MA 的幅度阈值（%）：0.30 太敏感（岸离人民币单日就能 0.2~0.5% 波动），抬到 0.60
CNH_WEAK_DEV20 = 0.60
# 港元弱方兑换保证（7.75–7.85 区间）提醒线：贴近 7.85 才提示
HKD_WEAK_ALERT_LVL = 7.845

# 1) 美元总闸门：优先 DX-Y.NYB，缺失时自动回退 FRED 广义贸易加权美元 DTWEXBGS
_q_dxy = quotes.get("DX-Y.NYB") or {}
dxy_px = _q_dxy.get("price")
dxy_chg = _q_dxy.get("change_pct", 0.0)
dxy_src = _q_dxy.get("source") if dxy_px is not None else None
dxy_asof = _q_dxy.get("as_of") if dxy_px is not None else None
dxy_is_broad = False
dxy_series = None
if "DX-Y.NYB" in hist_map and not hist_map["DX-Y.NYB"].empty:
    dxy_series = hist_map["DX-Y.NYB"].set_index("date")["close"].dropna()
elif _fred_series("DTWEXBGS") is not None:
    dxy_series = _fred_series("DTWEXBGS")
    dxy_px, dxy_chg, dxy_asof = _fred_price_chg_date("DTWEXBGS")
    dxy_src = "fred"
    dxy_is_broad = True
_, dxy_dev20, dxy_dev50, _, dxy_d20_pct = _series_ma_stats(dxy_series, dxy_px)

# 2) 黄金：GLD（支持 50MA / 200MA，无期货换月跳空）
_q_gld = quotes.get("GLD") or {}
gld_px = _q_gld.get("price")
gld_chg = _q_gld.get("change_pct", 0.0)
gld_src = _q_gld.get("source") if gld_px is not None else None
gld_asof = _q_gld.get("as_of") if gld_px is not None else None
gld_series = hist_map["GLD"].set_index("date")["close"].dropna() if ("GLD" in hist_map and not hist_map["GLD"].empty) else None
_, gld_dev20, gld_dev50, gld_dev200, gld_d20_pct = _series_ma_stats(gld_series, gld_px)

# 3) 离岸人民币：优先 CNH=X，缺失时回退 FRED DEXCHUS
_q_cnh = quotes.get("CNH=X") or {}
cnh_px = _q_cnh.get("price")
cnh_chg = _q_cnh.get("change_pct", 0.0)
cnh_src = _q_cnh.get("source") if cnh_px is not None else None
cnh_asof = _q_cnh.get("as_of") if cnh_px is not None else None
cnh_series = None
if "CNH=X" in hist_map and not hist_map["CNH=X"].empty:
    cnh_series = hist_map["CNH=X"].set_index("date")["close"].dropna()
elif _fred_series("DEXCHUS") is not None:
    cnh_series = _fred_series("DEXCHUS")
    cnh_px, cnh_chg, cnh_asof = _fred_price_chg_date("DEXCHUS")
    cnh_src = "fred"
_, cnh_dev20, _, _, cnh_d20_pct = _series_ma_stats(cnh_series, cnh_px)

# 4) 港股：^HSI + KWEB/SPY 相对强度
_q_hsi = quotes.get("^HSI") or {}
hsi_px = _q_hsi.get("price")
hsi_chg = _q_hsi.get("change_pct", 0.0)
_q_kweb = quotes.get("KWEB") or {}
kweb_px = _q_kweb.get("price")
kweb_chg = _q_kweb.get("change_pct", 0.0)

_q_spy = quotes.get("SPY") or {}
spy_px_q = _q_spy.get("price")
kweb_spy_df = None
kweb_spy_ma20 = None
kweb_spy_dev20 = None
kweb_spy_d20_pct = None
# 盘中实时对齐：KWEB 与 SPY 都在报价时，用「实时比值」算偏离，跟 GLD/DXY/CNH 同口径
kweb_spy_cur = (float(kweb_px) / float(spy_px_q)) if (kweb_px is not None and spy_px_q) else None
if "KWEB" in hist_map and "SPY" in hist_map:
    _kw_s = hist_map["KWEB"].set_index("date")["close"]
    _sp_s = hist_map["SPY"].set_index("date")["close"]
    kweb_spy_df = (_kw_s / _sp_s).dropna()
    if not kweb_spy_df.empty:
        kweb_spy_ma20 = kweb_spy_df.rolling(20).mean()
        _, kweb_spy_dev20, _, _, kweb_spy_d20_pct = _series_ma_stats(kweb_spy_df, kweb_spy_cur)

# 5) 轻量级港元弱方兑换保证提醒（HKD=X >= 7.845 才提示，平时不占空间）
_q_hkd = quotes.get("HKD=X") or {}
hkd_px = _q_hkd.get("price")
hkd_weak_alert = bool(hkd_px is not None and hkd_px >= HKD_WEAK_ALERT_LVL)

curve_d20_bp = _fred_delta_n("T10Y2Y", 20, 100.0)

# ---- 10Y 分解：实际利率（DFII10）与盈亏平衡通胀（T10YIE）----
# 名义 10Y ≈ 实际利率 + 通胀预期。两者对股市的含义相反：
#   实际利率↑ = 折现率↑，杀高久期成长股，且企业无法靠涨价对冲；
#   通胀预期↑ = 名义现金流可上修，杀伤力小得多（真正的风险是美联储因此转鹰）。
real10_d5 = _fred_delta_n("DFII10", 5, 100.0)
real10_d20 = _fred_delta_n("DFII10", 20, 100.0)
real10_pct_rank = None
_real10_s = _fred_series("DFII10")
if _real10_s is not None:
    real10_pct_rank = round(float((_real10_s <= _real10_s.iloc[-1]).mean() * 100.0), 1)

be_d5 = _fred_delta_n("T10YIE", 5, 100.0)
be_d20 = _fred_delta_n("T10YIE", 20, 100.0)
be_pct_rank = None
_be_s = _fred_series("T10YIE")
if _be_s is not None:
    be_pct_rank = round(float((_be_s <= _be_s.iloc[-1]).mean() * 100.0), 1)

nominal_d20 = _fred_delta_n("DGS10", 20, 100.0)
rate_driver = classify_rate_driver(nominal_d20, real10_d20, be_d20)

_arch_days = int((fred_df.index.max() - fred_df.index.min()).days) if not fred_df.empty else 0
_arch_label = f"归档 {_arch_days // 365}.{int(_arch_days % 365 / 36.5)} 年" if _arch_days else "归档"

vix_ratio = None
if vix_live and vix3m_px and vix3m_px > 0:
    vix_ratio = round(float(vix_live) / float(vix3m_px), 3)

# VIX 期限结构近 5 日 / 20 日变化（使用 FRED VIXCLS/VIX3M 序列）
vix_ratio_d5 = None
vix_ratio_d20 = None
_vix_s = _fred_series("VIXCLS")
_vix3m_s = _fred_series("VIX3M")
if _vix_s is not None and _vix3m_s is not None:
    _vr_df = (_vix_s / _vix3m_s).dropna()
    if len(_vr_df) >= 6:
        vix_ratio_d5 = round(float(_vr_df.iloc[-1] - _vr_df.iloc[-6]), 2)
    if len(_vr_df) >= 21:
        vix_ratio_d20 = round(float(_vr_df.iloc[-1] - _vr_df.iloc[-21]), 2)

# 10Y / 2Y 收益率与 ERP 近 5 日 / 20 日变化（全用已有 FRED / 行情序列）
dgs10_d5_bp = _fred_delta_n("DGS10", 5, 100.0)
dgs10_d20_bp = _fred_delta_n("DGS10", 20, 100.0)

dgs2_d20_bp = _fred_delta_n("DGS2", 20, 100.0)
# dgs2_val 已在上方统一段取好（Treasury 优先），这里只补兜底与 20 日变化
if dgs2_val is None and dgs10_fred is not None and curve_2s10s is not None:
    dgs2_val = round(dgs10_fred - curve_2s10s, 3)
    dgs2_dt = curve_dt or dgs10_dt
if dgs2_d20_bp is None and dgs10_d20_bp is not None and curve_d20_bp is not None:
    dgs2_d20_bp = round(dgs10_d20_bp - curve_d20_bp, 1)

erp_d5_bp = None
erp_d20_bp = None
_spx_hist_s = _fred_series("SP500")
_dgs10_s = _fred_series("DGS10")
if _spx_hist_s is not None and _dgs10_s is not None and cfg.get("forward_eps", 0) > 0:
    _erp_df = pd.concat([_spx_hist_s.rename("spx"), _dgs10_s.rename("tnx")], axis=1, sort=False).dropna()
    if not _erp_df.empty:
        _erp_s = (100.0 * float(cfg["forward_eps"]) / _erp_df["spx"]) - _erp_df["tnx"]
        if len(_erp_s) >= 6:
            erp_d5_bp = round(float((_erp_s.iloc[-1] - _erp_s.iloc[-6]) * 100.0), 0)
        if len(_erp_s) >= 21:
            erp_d20_bp = round(float((_erp_s.iloc[-1] - _erp_s.iloc[-21]) * 100.0), 0)

# SPX 近 5 日 / 20 日涨跌幅（用于 CTA 触发距离的变化方向）
spx_d5_pct = None
spx_d20_pct = None
_spx_px_s = None
if "^GSPC" in hist_map and not hist_map["^GSPC"].empty:
    _spx_px_s = hist_map["^GSPC"].set_index("date")["close"].dropna()
elif _spx_hist_s is not None:
    _spx_px_s = _spx_hist_s
if _spx_px_s is not None:
    if len(_spx_px_s) >= 6 and float(_spx_px_s.iloc[-6]) > 0:
        spx_d5_pct = round((float(_spx_px_s.iloc[-1]) / float(_spx_px_s.iloc[-6]) - 1.0) * 100.0, 2)
    if len(_spx_px_s) >= 21 and float(_spx_px_s.iloc[-21]) > 0:
        spx_d20_pct = round((float(_spx_px_s.iloc[-1]) / float(_spx_px_s.iloc[-21]) - 1.0) * 100.0, 2)

# 2s10s 宏观周期状态机（移出压力层投票，作为独立周期背景）：
#   - 当前 < 0%：倒挂预警（red，领先 6–24M）
#   - 近 24 个月内曾倒挂且当前已回正：再陡化观察期（yellow，历史上衰退常始于再陡化阶段）
#   - 近 24 个月未倒挂：按水平值判趋平（yellow）或正常陡化（green）
def eval_curve_state(curve_series, cur_val):
    if cur_val is None:
        return {"level": "unknown", "stage": "数据不足", "detail": "等待 FRED T10Y2Y"}
    min_24m = None
    last_inv_dt = None
    inv_in_24m = False
    last_inv_all_dt = None
    last_inv_months_ago = None

    if curve_series is not None and not curve_series.empty:
        latest_ts = curve_series.index.max()
        cutoff_24m = latest_ts - pd.Timedelta(days=730)
        recent = curve_series[curve_series.index >= cutoff_24m]
        if not recent.empty:
            min_24m = float(recent.min())
            inv_rows = recent[recent < 0]
            if not inv_rows.empty:
                inv_in_24m = True
                last_inv_dt = inv_rows.index[-1].strftime("%Y-%m-%d")

        all_inv = curve_series[curve_series < 0]
        if not all_inv.empty:
            last_all_ts = all_inv.index[-1]
            last_inv_all_dt = last_all_ts.strftime("%Y-%m-%d")
            last_inv_months_ago = max(1, int(round((latest_ts - last_all_ts).days / 30.4375)))

    if cur_val < 0:
        return {
            "level": "red",
            "stage": "倒挂预警",
            "detail": f"领先 6–24M 周期信号 · as-of {_fmt_mmdd(curve_dt)}",
        }
    if inv_in_24m:
        steep_bp = round((cur_val - min_24m) * 100.0, 0) if min_24m is not None else None
        extra = f"距 24M 谷底 +{steep_bp:.0f}bp" if steep_bp is not None else "倒挂已结束"
        return {
            "level": "yellow",
            "stage": "再陡化观察期",
            "detail": f"曾倒挂（末次 {last_inv_dt}）· {extra} · 历史衰退常发于陡化后",
        }

    # 区分「多年未倒挂」与「刚出 24M 窗口不久」，直接标出末次倒挂日期与距今月数
    if last_inv_all_dt and last_inv_months_ago is not None:
        _no_inv_note = f"近 24M 未倒挂（末次 {last_inv_all_dt}，已 {last_inv_months_ago} 个月）"
    else:
        _no_inv_note = "近 24M 未倒挂（归档期内无倒挂）"

    if cur_val < TH["curve_2s10s"]["warn"]:
        return {
            "level": "yellow",
            "stage": "趋平观察",
            "detail": f"{_no_inv_note} · 曲线偏平 · as-of {_fmt_mmdd(curve_dt)}",
        }
    return {
        "level": "green",
        "stage": "正常陡化",
        "detail": f"{_no_inv_note} · 周期正常 · as-of {_fmt_mmdd(curve_dt)}",
    }


curve_state = eval_curve_state(_fred_series("T10Y2Y"), curve_2s10s)


def eval_curve_driver(d10_bp: float | None, d2_bp: float | None) -> dict | None:
    """
    基于近 20 日 10Y 与 2Y 的变动方向，拆解收益率曲线驱动形态（熊陡 / 牛陡 / 熊平 / 牛平）：
      - 变陡 (d10 - d2 >= +5bp)：均值上行(d10+d2>=0) = 熊陡；均值下行 = 牛陡
      - 变平 (d10 - d2 <= -5bp)：均值上行(d10+d2>=0) = 熊平；均值下行 = 牛平
    """
    if d10_bp is None or d2_bp is None:
        return None
    spread_chg = d10_bp - d2_bp
    avg_chg = d10_bp + d2_bp
    if abs(spread_chg) < 5.0:
        return {
            "tag": "形态走平",
            "cls": "",
            "desc": "近20日10Y与2Y同步移动（利差变动<5bp），暂无新陡平驱动",
        }
    if spread_chg >= 5.0:
        if avg_chg >= 0:
            return {
                "tag": "熊陡",
                "cls": "urgent",
                "desc": "10Y领涨变陡：通胀/发债推升长端，易压缩ERP与成长股估值",
            }
        return {
            "tag": "牛陡",
            "cls": "urgent",
            "desc": "2Y领跌变陡：市场押注被迫降息，常见于衰退前夜（需警惕）",
        }
    if avg_chg >= 0:
        return {
            "tag": "熊平",
            "cls": "soon",
            "desc": "2Y领涨变平：紧缩/推迟降息预期升温，压制短端流动性",
        }
    return {
        "tag": "牛平",
        "cls": "cool",
        "desc": "10Y领跌变平：避险买盘压低长端利率，短期缓和杀估值压力",
    }


curve_driver = eval_curve_driver(dgs10_d20_bp, dgs2_d20_bp)

# RSP / SPY：等权相对强度的 20 日均线偏离
ratio_df = None
ma20_ratio = None
rsp_spy_dev_pct = None
rsp_d5_pct = None
rsp_d20_pct = None
if "RSP" in hist_map and "SPY" in hist_map:
    _rsp = hist_map["RSP"].set_index("date")["close"]
    _spy = hist_map["SPY"].set_index("date")["close"]
    ratio_df = (_rsp / _spy).dropna()
    if not ratio_df.empty:
        ma20_ratio = ratio_df.rolling(20).mean()
        if not ma20_ratio.empty and not pd.isna(ma20_ratio.iloc[-1]) and float(ma20_ratio.iloc[-1]) > 0:
            rsp_spy_dev_pct = round(
                (float(ratio_df.iloc[-1]) / float(ma20_ratio.iloc[-1]) - 1.0) * 100.0, 2
            )
        rsp_d5_pct = (
            round((float(ratio_df.iloc[-1]) / float(ratio_df.iloc[-6]) - 1.0) * 100.0, 2)
            if len(ratio_df) >= 6 and float(ratio_df.iloc[-6]) > 0 else None
        )
        rsp_d20_pct = (
            round((float(ratio_df.iloc[-1]) / float(ratio_df.iloc[-21]) - 1.0) * 100.0, 2)
            if len(ratio_df) >= 21 and float(ratio_df.iloc[-21]) > 0 else None
        )

# 顶背离：标普创 20 日新高，但等权比值 / 广度没有同步新高
spx_at_20d_high = False
_div_src = hist_map.get("^GSPC")
if _div_src is None or _div_src.empty:
    _div_src = hist_map.get("SPY")
if _div_src is not None and not _div_src.empty:
    _c = _div_src.set_index("date")["close"].dropna()
    if len(_c) >= 21:
        spx_at_20d_high = float(_c.iloc[-1]) >= float(_c.tail(20).max()) - 1e-6

div_signals = []
if spx_at_20d_high and ratio_df is not None and len(ratio_df) >= 21:
    _r_hi = float(ratio_df.tail(20).max())
    if float(ratio_df.iloc[-1]) < _r_hi - 1e-9:
        _gap = (float(ratio_df.iloc[-1]) / _r_hi - 1.0) * 100.0
        div_signals.append(
            f"等权背离：标普创 20 日新高，RSP/SPY 仍低于 20 日高点 {abs(_gap):.2f}%"
        )
breadth_hist = []
_bf = BASE_DIR / "breadth_history.json"
if _bf.exists():
    try:
        _raw_hist = json.loads(_bf.read_text(encoding="utf-8"))
        if isinstance(_raw_hist, list):
            breadth_hist = _raw_hist
    except Exception:
        breadth_hist = []
if spx_at_20d_high and len(breadth_hist) >= 20:
    _bvals = [float(h["s5fi"]) for h in breadth_hist[-20:] if isinstance(h, dict) and "s5fi" in h]
    if len(_bvals) >= 20 and _bvals[-1] < max(_bvals) - 5.0:
        div_signals.append(
            f"广度背离：标普创 20 日新高，但 S5FI {_bvals[-1]:.1f}% 比近 20 期高点低 {max(_bvals) - _bvals[-1]:.1f}pp"
        )

# 广度近 5 期 / 20 期变化（来自 breadth_history.json）
s5fi_d5_pp = None
s5fi_d20_pp = None
s5fi_d_label = None
_bh_valid = [h for h in breadth_hist if isinstance(h, dict) and "s5fi" in h]
if len(_bh_valid) >= 6:
    s5fi_d5_pp = round(float(_bh_valid[-1]["s5fi"]) - float(_bh_valid[-6]["s5fi"]), 1)
    s5fi_d_label = "Δ5d"
elif len(_bh_valid) >= 2:
    s5fi_d5_pp = round(float(_bh_valid[-1]["s5fi"]) - float(_bh_valid[-2]["s5fi"]), 1)
    s5fi_d_label = "较上期"
if len(_bh_valid) >= 21:
    s5fi_d20_pp = round(float(_bh_valid[-1]["s5fi"]) - float(_bh_valid[-21]["s5fi"]), 1)

# ---- 7.3 三层判定（含广度 90% 样本护栏 + 手动数据超 14 天过期降灰）----
# 广度样本护栏：样本字符串必须满足 valid/total >= 90%，且缺键时返回 None 落灰而非 0 报红
_bd_match = re.match(r"^(\d+)/(\d+)$", str(cfg.get("breadth_sample_size", "")).strip())
breadth_sample_ok = bool(_bd_match) and (
    int(_bd_match.group(1)) / max(1, int(_bd_match.group(2))) >= 0.90
)
s5fi_raw = _cfg_num(cfg, "s5fi_50d")
s5th_raw = _cfg_num(cfg, "s5th_200d")
s5fi = s5fi_raw if breadth_sample_ok else None
s5th = s5th_raw if breadth_sample_ok else None

_aaii_bull_v = _cfg_num(cfg, "aaii_bullish")
_aaii_bear_v = _cfg_num(cfg, "aaii_bearish")
aaii_spread = (_aaii_bull_v - _aaii_bear_v) if (_aaii_bull_v is not None and _aaii_bear_v is not None) else None

# 手动数据过期判定：CTA/AAII 维持 >14 天置灰；EPS 滞后 8–21 天保留判定并标黄提示，>21 天才置灰
eps_days_ago = freshness["eps"]["days_ago"]
eps_stale_warn = EPS_WARN_AGE_DAYS < eps_days_ago <= EPS_MAX_AGE_DAYS
eps_expired_hard = eps_days_ago > EPS_MAX_AGE_DAYS
aaii_expired_hard = freshness["aaii"]["days_ago"] > MANUAL_MAX_AGE_DAYS
cta_expired_hard = freshness["cta"]["days_ago"] > MANUAL_MAX_AGE_DAYS

level_hy = pct_nudge(
    worst_of(grade_high_bad(hy_bps, "hy_oas"), grade_high_bad(hy_d20, "hy_d20")), hy_pct_rank
)
level_ccc = pct_nudge(grade_high_bad(ccc_bps, "ccc_oas"), ccc_pct_rank)
level_vix = grade_high_bad(vix_ratio, "vix_ratio")
level_move = grade_move(move_pct_rank, move_d20, move_floor_px)
level_sofr_iorb = grade_high_bad(sofr_iorb_med5, "sofr_iorb")

level_erp_pct = "unknown" if eps_expired_hard else grade_low_bad(erp_pct, "erp_pct")
level_real10 = grade_real10(real10_pct_rank, real10_d20)

level_s5 = worst_of(grade_low_bad(s5fi, "s5fi"), grade_low_bad(s5th, "s5th"))
level_rsp = grade_low_bad(rsp_spy_dev_pct, "rsp_spy")

if aaii_spread is None or aaii_expired_hard:
    level_aaii = "unknown"
elif aaii_spread >= TH["aaii"]["crit"]:
    level_aaii = "red"
elif aaii_spread >= TH["aaii"]["warn"]:
    level_aaii = "yellow"
else:
    level_aaii = "green"

# CTA：统一距离公式 (阈值 / 现价 - 1) * 100；SPX 滞后或触发位超 14 天过期时置灰
cta_sell_lvl = float(cfg["cta_sell_lvl"])
cta_neutral_lvl = float(cfg["cta_neutral_lvl"])
cta_dist_sell_pct = ((cta_sell_lvl / spx_px - 1.0) * 100.0) if spx_px else None      # 例：-3.58%（需再跌 3.58% 触发）
cta_dist_neutral_pct = ((cta_neutral_lvl / spx_px - 1.0) * 100.0) if spx_px else None  # 例：+1.50%（需再涨 1.50% 触发）

if spx_px is None or cta_expired_hard:
    level_cta = "unknown"
elif spx_px >= cta_neutral_lvl:
    level_cta = "green"
elif spx_px > cta_sell_lvl:
    level_cta = "yellow"
else:
    level_cta = "red"

# ---- P1 跨资产状态灯（黄金 / 港股，不参与美股三层投票）----
# 语义说明：level_gold 是「动作灯」（green=右侧转强可跟、yellow=逆风观望、red=过热禁追），
# 不是「风险灯」；模块 pill 会把它降级成 caution（见 _fx_pill_level），避免把「金价太强」当成 risk-off。
if gld_px is None or dxy_dev20 is None:
    level_gold = "unknown"
    gold_stage = "数据不足"
elif gld_dev200 is not None and gld_dev200 >= GOLD_OVERHEAT_DEV200:
    level_gold = "red"
    gold_stage = "过热警惕"
elif dxy_dev20 < 0 and (gld_dev50 is not None and gld_dev50 >= 0):
    level_gold = "green"
    gold_stage = "右侧转强"
else:
    level_gold = "yellow"
    gold_stage = "逆风观望"

# 港股：red 需要「人民币显著走弱」或「美国信用压力 + 人民币走弱」共振；
# 单看美国 HY 破 450（离岸无关的美国信用事件）不再直接判港股红灯。
if cnh_dev20 is None or kweb_spy_dev20 is None:
    level_hk = "unknown"
    hk_stage = "数据不足"
elif cnh_dev20 >= CNH_WEAK_DEV20 or (level_hy == "red" and cnh_dev20 > 0):
    level_hk = "red"
    hk_stage = "离岸失血"
elif (dxy_dev20 is not None and dxy_dev20 < 0) and cnh_dev20 <= 0 and kweb_spy_dev20 > 0:
    level_hk = "green"
    hk_stage = "资金回流"
else:
    level_hk = "yellow"
    hk_stage = "底部蓄势"



def _fmt(v, unit="", digits=0, sign=False):
    if v is None:
        return "N/A"
    s = f"{v:+.{digits}f}" if sign else f"{v:.{digits}f}"
    return f"{s}{unit}"


# 压力层回到 HY / CCC / VIX 三项（2s10s 已移至独立宏观周期背景卡）
def _fmt_dir(val, unit="", digits=0, high_is_bad=False, flat_eps=1e-6) -> str:
    """将变化量格式化为带方向箭头与语义色的小字（变好=绿，变差=红，走平=灰）。"""
    if val is None:
        return ""
    if abs(val) <= flat_eps:
        return f'<span class="d-flat mono">→0{unit}</span>'
    is_up = val > 0
    arrow = "↑" if is_up else "↓"
    cls = ("d-bad" if is_up else "d-good") if high_is_bad else ("d-good" if is_up else "d-bad")
    return f'<span class="{cls} mono">{arrow}{val:+.{digits}f}{unit}</span>'


def _join_deltas(d5_html: str, d20_html: str, lbl5: str = "Δ5d", lbl20: str = "Δ20d") -> str:
    parts = []
    if d5_html:
        parts.append(f"{lbl5} {d5_html}")
    if d20_html:
        parts.append(f"{lbl20} {d20_html}")
    return " / ".join(parts)


_hy_note_parts = []
_hy_delta = _join_deltas(
    _fmt_dir(hy_d5, "bp", 0, high_is_bad=True, flat_eps=0.5),
    _fmt_dir(hy_d20, "bp", 0, high_is_bad=True, flat_eps=0.5),
)
if _hy_delta:
    _hy_note_parts.append(_hy_delta)
if hy_pct_rank is not None:
    _hy_note_parts.append(f"分位 {hy_pct_rank:.0f}%")
    # 绝对水平没触线、只因归档分位偏高被 pct_nudge 抬成黄：必须标明来源，
    # 否则会被读成「压力确认」，而它其实只是「相对近 3.6 年偏宽」的温和提醒。
    if level_hy == "yellow" and worst_of(
        grade_high_bad(hy_bps, "hy_oas"), grade_high_bad(hy_d20, "hy_d20")
    ) == "green":
        _hy_note_parts.append("分位降级(非绝对压力)")
if hy_z is not None:
    _hy_note_parts.append(f"z {hy_z:+.2f}")
if hy_dt:
    _hy_note_parts.append(f"as-of {_fmt_mmdd(hy_dt)}")

_ccc_note_parts = []
_ccc_delta = _join_deltas(
    _fmt_dir(ccc_d5, "bp", 0, high_is_bad=True, flat_eps=1.0),
    _fmt_dir(ccc_d20, "bp", 0, high_is_bad=True, flat_eps=1.0),
)
if _ccc_delta:
    _ccc_note_parts.append(_ccc_delta)
if ccc_pct_rank is not None:
    _ccc_note_parts.append(f"分位 {ccc_pct_rank:.0f}%")
if ccc_bps is not None and hy_bps and hy_bps > 0:
    _ccc_note_parts.append(f"CCC/HY {ccc_bps / hy_bps:.1f}x")
if ccc_dt:
    _ccc_note_parts.append(f"as-of {_fmt_mmdd(ccc_dt)}")

_vix_note_parts = [f"VIX {_fmt(vix_live, '', 1)} / 3M {_fmt(vix3m_px, '', 1)}"]
_vix_delta = _join_deltas(
    _fmt_dir(vix_ratio_d5, "", 2, high_is_bad=True, flat_eps=0.005),
    _fmt_dir(vix_ratio_d20, "", 2, high_is_bad=True, flat_eps=0.005),
)
if _vix_delta:
    _vix_note_parts.append(_vix_delta)
if vix_asof:
    _vix_note_parts.append(f"{'FRED ' if vix_src == 'fred' else ''}{_fmt_mmdd(vix_asof)}")

items_stress = [
    {
        "key": "hy",
        "name": "HY OAS",
        "level": level_hy,
        "value": _fmt(hy_bps, " bps", 0),
        "note": " · ".join(_hy_note_parts) if _hy_note_parts else "样本不足",
    },
    {
        "key": "ccc",
        "name": "CCC 尾部利差",
        "level": level_ccc,
        "value": _fmt(ccc_bps, " bps", 0),
        "note": " · ".join(_ccc_note_parts) if _ccc_note_parts else "信用金丝雀",
    },
    {
        "key": "vix",
        "name": "VIX 期限结构",
        "level": level_vix,
        "value": _fmt(vix_ratio, "x", 2),
        "note": " · ".join(_vix_note_parts),
    },
    {
        "key": "move",
        "name": "美债波动率 (MOVE)",
        "level": level_move,
        "value": _fmt(move_px, "", 1),
        "note": " · ".join(
            [p for p in [
                _join_deltas(
                    _fmt_dir(move_d5, "", 1, high_is_bad=True, flat_eps=0.2),
                    _fmt_dir(move_d20, "", 1, high_is_bad=True, flat_eps=0.2),
                ),
                (f"分位 {move_pct_rank:.0f}%" if move_pct_rank is not None else ""),
                f"黄≥p{TH['move_pct']['warn']:.0f}/+{TH['move_d20']['warn']:.0f} · 红≥p{TH['move_pct']['crit']:.0f}/+{TH['move_d20']['crit']:.0f}",
                _fmt_mmdd(move_asof) if move_asof else "",
            ] if p]
        ) or "等待 ^MOVE 行情（1 年日线算分位）",
    },
]

_eps_tag = f"EPS {_fmt_mmdd(cfg.get('eps_updated'))}" + (
    " · 过期>21d" if eps_expired_hard
    else (f' · <span style="color:#fbbf24;font-weight:600;">滞后{eps_days_ago}d</span>' if eps_stale_warn else "")
)
_erp_delta = _join_deltas(
    _fmt_dir(erp_d5_bp, "bp", 0, high_is_bad=False, flat_eps=0.5),
    _fmt_dir(erp_d20_bp, "bp", 0, high_is_bad=False, flat_eps=0.5),
)
_erp_note = (
    f"ERP {_fmt(erp, '%', 2, sign=True)}"
    + (f" · {_erp_delta}" if _erp_delta else "")
    + (f" · 归零余量 {erp_buffer_bp:+.0f}bp" if erp_buffer_bp is not None else "")
    + (f" · 10Y@{_fmt_mmdd(_erp_tnx_date)} 配对" if _erp_mixed else "")
    + f" · {_eps_tag}"
)

_real10_delta = _join_deltas(
    _fmt_dir(real10_d5, "bp", 0, high_is_bad=True, flat_eps=0.5),
    _fmt_dir(real10_d20, "bp", 0, high_is_bad=True, flat_eps=0.5),
)
_real10_note_parts = []
if real10_pct_rank is not None:
    _real10_note_parts.append(f"归档分位 {real10_pct_rank:.0f}%")
if _real10_delta:
    _real10_note_parts.append(_real10_delta)
if tnx_yield is not None and breakeven is not None:
    _real10_note_parts.append(f"名义 {tnx_yield:.2f}% 中通胀预期 {breakeven:.2f}%")
_real10_note = " · ".join(_real10_note_parts) if _real10_note_parts else "等待 FRED DFII10"

items_valuation = [
    {
        "key": "erp_pct",
        "name": "ERP 分位（经验锚）",
        "level": level_erp_pct,
        "value": _fmt(erp_pct, " 分位", 0),
        "note": _erp_note,
    },
    {
        "key": "real10",
        "name": "10Y 实际利率",
        "level": level_real10,
        "value": f"{real_rate:.2f}%" if real_rate is not None else "N/A",
        "note": _real10_note,
    },
]

_bd_val_txt = f"{s5fi:.1f}/{s5th:.1f}%" if (s5fi is not None and s5th is not None) else "未达标/灰"
_bd_delta = _join_deltas(
    _fmt_dir(s5fi_d5_pp, "pp", 1, high_is_bad=False, flat_eps=0.05),
    _fmt_dir(s5fi_d20_pp, "pp", 1, high_is_bad=False, flat_eps=0.05),
    lbl5=s5fi_d_label or "Δ5d",
)
_bd_note_txt = (
    (f"50D {_bd_delta} · " if _bd_delta else f"50D/200D · 历史积累中({len(_bh_valid)}期) · ")
    + f"as-of {_fmt_mmdd(cfg.get('breadth_as_of', cfg.get('breadth_updated')))}"
    if breadth_sample_ok
    else f"样本 {cfg.get('breadth_sample_size', '未自算')} (<90%已置灰)"
)

_rsp_delta = _join_deltas(
    _fmt_dir(rsp_d5_pct, "%", 2, high_is_bad=False, flat_eps=0.01),
    _fmt_dir(rsp_d20_pct, "%", 2, high_is_bad=False, flat_eps=0.01),
)
_rsp_note_txt = "偏离20MA" + (f" · {_rsp_delta}" if _rsp_delta else "")

_spx_delta = _join_deltas(
    _fmt_dir(spx_d5_pct, "%", 1, high_is_bad=False, flat_eps=0.05),
    _fmt_dir(spx_d20_pct, "%", 1, high_is_bad=False, flat_eps=0.05),
)
_cta_note_txt = (f"SPX {_spx_delta} · " if _spx_delta else "") + f"触发位 {_fmt_mmdd(cfg.get('cta_updated'))}" + (
    " · 过期>14d" if cta_expired_hard else (f" · SPX滞后{spx_lag}日" if spx_stale else f" · 减仓 {cta_sell_lvl:,.0f}")
)

_aaii_prev_sp = _cfg_num(cfg, "aaii_prev_spread")
_aaii_diff_prev = round(aaii_spread - _aaii_prev_sp, 1) if (aaii_spread is not None and _aaii_prev_sp is not None) else None
_aaii_delta_txt = (
    f"较上期 {_fmt_dir(_aaii_diff_prev, 'pp', 1, high_is_bad=True, flat_eps=0.05)} · "
    if _aaii_diff_prev is not None else ""
)
_aaii_note_txt = _aaii_delta_txt + f"AAII {_fmt_mmdd(cfg.get('aaii_updated'))}" + (
    " · 过期>14d" if aaii_expired_hard else ""
)
_aaii_extreme_cold = aaii_spread is not None and aaii_spread <= TH["aaii"]["low"]

items_trend = [
    {
        "key": "breadth",
        "name": "市场广度",
        "level": level_s5,
        "value": _bd_val_txt,
        "note": _bd_note_txt,
    },
    {
        "key": "rsp_spy",
        "name": "RSP/SPY 相对强度",
        "level": level_rsp,
        "value": _fmt(rsp_spy_dev_pct, "%", 2, sign=True),
        "note": _rsp_note_txt,
    },
    {
        "key": "cta",
        "name": "CTA 触发距离",
        "level": level_cta,
        "value": f"距反转位 {cta_dist_neutral_pct:+.1f}%" if cta_dist_neutral_pct is not None else "N/A",
        "note": _cta_note_txt,
    },
    {
        "key": "aaii",
        "name": "AAII 多空差",
        "level": level_aaii,
        "value": f"{aaii_spread:+.1f} pp" if aaii_spread is not None else "N/A",
        "note": _aaii_note_txt,
        "flag": "极冷买点" if (_aaii_extreme_cold and not aaii_expired_hard) else "",
    },
]

def _asof_range(*dates) -> str:
    """把一组数据日期压成「最早 ~ 最晚」，同一日就只显示一个。

    存在的理由：三层的数据天然不同步（HY/CCC 靠 FRED 慢一天、广度靠 Actions、
    VIX/SPX 走实时、AAII 周更），以前只在 note 里零散标日期，用户很难一眼看出
    「这一层的结论是用哪几天的数据拼的」。
    """
    ds = sorted({str(d)[:10] for d in dates if d and str(d) not in ("None", "")})
    if not ds:
        return "—"
    if len(ds) == 1:
        return ds[0][5:]
    return f"{ds[0][5:]} ~ {ds[-1][5:]}"


layers = {
    "stress": {
        "items": items_stress,
        **summarize_layer(items_stress),
        "asof": _asof_range(hy_dt, ccc_dt, vix_asof, move_asof),
    },
    "valuation": {
        "items": items_valuation,
        **summarize_layer(items_valuation),
        "asof": _asof_range(dgs10_dt, spx_asof),
    },
    "trend": {
        "items": items_trend,
        **summarize_layer(items_trend),
        "asof": _asof_range(cfg.get("breadth_as_of"), spx_asof, cfg.get("aaii_updated")),
    },
}

# RSP/SPY 单指标不得独立把趋势层打红：需广度或 CTA 共证（规则见 apply_trend_cap）。
layers["trend"] = apply_trend_cap(layers["trend"], level_s5, level_cta)

# 供下方各模块沿用（P/E 与 ERP 同源判定，避免两卡结论互相打架）
sig_erp = level_erp_pct
sig_oas = level_hy
sig_brd = level_s5
sig_pe = level_erp_pct
sig_aaii = level_aaii
sig_cta = level_cta

all_levels = [it["level"] for it in (items_stress + items_valuation + items_trend)]
n_unknown = sum(1 for lv in all_levels if lv == "unknown")
unknown_names = [it["name"] for it in (items_stress + items_valuation + items_trend) if it["level"] == "unknown"]

# ---- 7.3a 跨日状态跃迁检测（读取 state_history.json，按「变化」而非「常亮状态」告警）----
ITEM_CN_MAP = {
    "hy": "HY OAS", "ccc": "CCC 利差", "vix": "VIX 结构", "move": "MOVE 债市波动",
    "erp_pct": "ERP 分位", "real10": "10Y 实际利率",
    "breadth": "市场广度", "rsp_spy": "RSP/SPY", "cta": "CTA 距离", "aaii": "AAII 情绪",
}


def _diff_snapshots(prev_s: dict, cur_s: dict) -> dict:
    """比较两期快照的层跃迁与细项跃迁。"""
    layer_changes = []
    item_changes = []
    worst_dir = "info"  # worse > better > info
    layer_jump_map = {}

    for lk in ("stress", "valuation", "trend"):
        p_lv = prev_s.get(lk, "unknown")
        c_lv = cur_s.get(lk, "unknown")
        if p_lv != c_lv and p_lv in LEVEL_RANK and c_lv in LEVEL_RANK:
            direction = "worse" if LEVEL_RANK[c_lv] < LEVEL_RANK[p_lv] else "better"
            txt = f"{LAYER_META[lk]['cn']} {LEVEL_CN[p_lv]}→{LEVEL_CN[c_lv]}"
            layer_changes.append({"key": lk, "txt": txt, "dir": direction})
            layer_jump_map[lk] = {"txt": f"{LEVEL_CN[p_lv]}→{LEVEL_CN[c_lv]}", "dir": direction}
            if direction == "worse":
                worst_dir = "worse"
            elif worst_dir != "worse":
                worst_dir = "better"

    p_items = prev_s.get("items") or {}
    c_items = cur_s.get("items") or {}
    for ik, label in ITEM_CN_MAP.items():
        p_lv = p_items.get(ik, "unknown")
        c_lv = c_items.get(ik, "unknown")
        if p_lv != c_lv and p_lv in LEVEL_RANK and c_lv in LEVEL_RANK:
            direction = "worse" if LEVEL_RANK[c_lv] < LEVEL_RANK[p_lv] else "better"
            item_changes.append({"key": ik, "txt": f"{label} {LEVEL_CN[p_lv]}→{LEVEL_CN[c_lv]}", "dir": direction})
            if direction == "worse":
                worst_dir = "worse"
            elif worst_dir != "worse":
                worst_dir = "better"

    return {
        "has_change": bool(layer_changes or item_changes),
        "layer_changes": layer_changes,
        "item_changes": item_changes,
        "layer_jump_map": layer_jump_map,
        "dir": worst_dir,
    }


def detect_state_transitions(history: list[dict], current_snap: dict, ref_date: date) -> dict:
    clean_hist = sorted(
        [h for h in history if isinstance(h, dict) and h.get("date")],
        key=lambda x: str(x["date"]),
    )
    if not clean_hist:
        return {"status": "empty", "live": None, "last": None, "history_len": 0, "layer_jump_map": {}}

    # 1. 只有当「本期快照日期」还没有归档记录时，才用实时快照兜底比对。
    #    定时任务已写下同期记录后一律走第 2 步——否则「实时报价 vs 归档」的
    #    数据源差异（FRED 慢一天、报价含盘前）会被反复报成「今日跃迁」。
    _have_rec_for_sess = any(str(h["date"])[:10] == current_snap["date"] for h in clean_hist)
    if not _have_rec_for_sess:
        prev_entries = [h for h in clean_hist if str(h["date"])[:10] < current_snap["date"]]
        baseline = prev_entries[-1] if prev_entries else None
        live_diff = _diff_snapshots(baseline, current_snap) if baseline else {"has_change": False, "layer_jump_map": {}}

        if live_diff["has_change"]:
            return {
                "status": "live_jump",
                "live": {
                    "from_date": str(baseline["date"])[:10],
                    "to_date": current_snap["date"],
                    # 该场收盘是否就是美东今天：决定文案写「今日」还是「补记」
                    "is_today": current_snap["date"] == ref_date.strftime("%Y-%m-%d"),
                    **live_diff,
                },
                "last": None,
                "history_len": len(clean_hist),
                "layer_jump_map": live_diff["layer_jump_map"],
            }

    # 2. 今日无跃迁：向前扫描历史记录寻找最近一次状态跃迁
    for idx in range(len(clean_hist) - 1, 0, -1):
        d_res = _diff_snapshots(clean_hist[idx - 1], clean_hist[idx])
        if d_res["has_change"]:
            t_dt = parse_iso_date(str(clean_hist[idx]["date"]))
            days_ago = max(0, (ref_date - t_dt).days) if t_dt else None
            return {
                "status": "past_jump",
                "live": None,
                "last": {
                    "date": str(clean_hist[idx]["date"])[:10],
                    "days_ago": days_ago,
                    **d_res,
                },
                "history_len": len(clean_hist),
                "layer_jump_map": {},
            }

    return {
        "status": "stable",
        "live": None,
        "last": {"since": str(clean_hist[0]["date"])[:10], "latest": str(clean_hist[-1]["date"])[:10]},
        "history_len": len(clean_hist),
        "layer_jump_map": {},
    }


state_history = []
if STATE_HISTORY_FILE.exists():
    try:
        _raw_sh = json.loads(STATE_HISTORY_FILE.read_text(encoding="utf-8"))
        if isinstance(_raw_sh, list):
            state_history = _raw_sh
    except Exception:
        state_history = []

# 快照日期统一用「美东最近一个已收盘交易日」，与 state_history.json 的 date（广度 as-of）同口径。
# 之前用 now_ny.date()：盘前会把今天标成 12-09，而归档里最新一条是 12-08，两个不同数据日直接相比。
_session_ny = last_completed_session(now_ny)
current_state_snap = {
    "date": _session_ny.strftime("%Y-%m-%d"),
    "stress": layers["stress"]["level"],
    "valuation": layers["valuation"]["level"],
    "trend": layers["trend"]["level"],
    "items": {it["key"]: it["level"] for it in (items_stress + items_valuation + items_trend)},
}
transition_info = detect_state_transitions(state_history, current_state_snap, now_ny.date())

# ---- 7.3b 交易行动条规则映射（区分尾部独走 vs 全面压力 + 补齐 unknown 兜底 + 72h 事件簇）----
_lv_s = layers["stress"]["level"]
_lv_v = layers["valuation"]["level"]
_lv_t = layers["trend"]["level"]

_ccc_hy_ratio = (ccc_bps / hy_bps) if (ccc_bps is not None and hy_bps and hy_bps > 0) else None
_is_broad_stress = (
    (hy_bps is not None and hy_bps >= TH["hy_oas"]["crit"])
    or (hy_d20 is not None and hy_d20 >= TH["hy_d20"]["crit"])
    or (vix_ratio is not None and vix_ratio >= TH["vix_ratio"]["crit"])
    or (level_move == "red")
)
_is_tail_only_stress = (
    _lv_s == "red"
    and (not _is_broad_stress)
    and (ccc_bps is not None and ccc_bps >= TH["ccc_oas"]["crit"])
    and (hy_bps is not None and hy_bps < 400.0)
    and (_ccc_hy_ratio is not None and _ccc_hy_ratio > 3.7)
)

action_chips = []
if _lv_s == "green" and _lv_v == "green" and _lv_t == "green":
    act_color = "#10b981"
    act_headline = "三层共振偏多 → 允许进攻：可加底仓 / 适度使用杠杆"
    act_detail = "信用宽松、赔率尚可且趋势顺畅，属于高胜率进攻窗口。"
    action_chips = [("允许加仓", "act-chip-green"), ("网格正常/加密", "act-chip-green"), ("可用杠杆", "act-chip-green")]
elif _is_tail_only_stress:
    act_color = "#f59e0b"
    act_headline = "尾部独走 → 不对称网格：跌侧放宽至 5%，涨侧维持 3.5%，停备用格、禁杠杆"
    act_detail = (
        f"HY ({hy_bps:.0f}bp) 与波动率未全面恶化，仅 CCC ({ccc_bps:.0f}bp，CCC/HY {_ccc_hy_ratio:.2f}x) 独自极端；"
        "回避信用敏感标的，跌时别接太密、涨时照常减。解除信号：CCC < 1200 且 CCC/HY < 3.2x 恢复对称格距。"
    )
    action_chips = [("跌侧放宽 5%", "act-chip-amber"), ("涨侧照常 3.5%", "act-chip-green"), ("停备用格", "act-chip-red"), ("禁加杠杆", "act-chip-red")]
    if _lv_v == "red":
        action_chips.append(("赔率极差", "act-chip-red"))
elif _lv_s == "red":
    act_color = "#ef4444"
    act_headline = "全面压力确认 → 防守优先：网格整体降密度、停备用格、禁开方向大仓"
    act_detail = "HY 整体利差、20 日动量或 VIX 期限结构已确认全局压力，格距建议由 3.5% 放宽至 5–6%，避免单向穿透。"
    action_chips = [("网格降密度", "act-chip-red"), ("暂停备用格", "act-chip-red"), ("禁加杠杆", "act-chip-red")]
    if _lv_v == "red":
        action_chips.append(("赔率极差", "act-chip-red"))
elif _lv_v == "red":
    act_color = "#f59e0b"
    if _lv_t in ("yellow", "red"):
        if spx_px is not None and spx_px <= cta_sell_lvl:
            act_headline = "贵且已破 CTA 减仓位 → 禁加杠杆、停做 T、严控下行风险"
            act_detail = "估值赔率极差叠加系统化卖盘释放，先等抛压出清再恢复做 T。"
            action_chips = [("禁加杠杆", "act-chip-red"), ("暂停做 T", "act-chip-red"), ("不加底仓", "act-chip-amber")]
        else:
            act_headline = "贵但未破位 → 敞口不动、禁加杠杆、只做 T 不加底仓"
            act_detail = "ERP 处于历史低分位且趋势分化/窄走廊，维持底仓正常做 T，不新加方向性杠杆。"
            action_chips = [("禁加杠杆", "act-chip-red"), ("只做 T 不加仓", "act-chip-amber"), ("敞口不动", "act-chip-amber")]
    else:
        act_headline = "贵但趋势健康 → 禁加杠杆、持仓顺势持有，可用期权对冲利率冲击"
        act_detail = "信用与广度未坏无需盲目清仓，但赔率偏薄，把风险预算从加杠杆挪到利率防守。"
        action_chips = [("禁加杠杆", "act-chip-red"), ("持仓顺势", "act-chip-green"), ("正常做 T", "act-chip-green")]
elif _lv_t == "red":
    act_color = "#ef4444"
    act_headline = "趋势转弱 / 触发卖盘 → 减仓防守，暂停逆向加仓"
    act_detail = "广度跌破红线或 SPX 跌破 CTA 减仓位，等待企稳信号或广度进入冰点区再动手。"
    action_chips = [("不加底仓", "act-chip-red"), ("收紧止损", "act-chip-red")]
elif "unknown" in (_lv_s, _lv_v, _lv_t):
    act_color = "#f59e0b"
    _miss_layers = [
        LAYER_META[k]["cn"]
        for k, v in (("stress", _lv_s), ("valuation", _lv_v), ("trend", _lv_t))
        if v == "unknown"
    ]
    act_headline = f"{'、'.join(_miss_layers)}数据不足 → 维持敞口但禁用杠杆，先补齐数据再决策"
    act_detail = "核心维度存在数据缺失或过期，禁止将「看不见」当作「无风险」进行加仓或高频网格操作。"
    action_chips = [("禁加杠杆", "act-chip-red"), ("敞口不动", "act-chip-amber"), ("待补数据", "act-chip-amber")]
else:
    act_color = "#3b82f6"
    act_headline = "中性震荡 → 维持核心敞口，控制节奏、高抛低吸做 T"
    act_detail = "各层未见极端共振，按既有仓位纪律执行即可，重点盯紧下方缓冲表最窄的触发线。"
    action_chips = [("维持敞口", "act-chip-amber"), ("正常做 T", "act-chip-green"), ("控杠杆", "act-chip-amber")]

_act_cautions = []
if n_unknown >= 2:
    _act_cautions.append(f"{n_unknown} 项指标缺失")
if spx_stale:
    _act_cautions.append(f"SPX 滞后 {spx_lag} 个交易日（{_src_label(spx_src, spx_asof)}）")

# 72h 事件簇检测：3 日内 ≥2 个 A 级事件（FOMC / CPI / 非农）提前预警
_a_events = [e for e in (macro_events.get("fomc"), macro_events.get("cpi"), macro_events.get("nfp")) if e is not None]
_cluster_72h = [e for e in _a_events if 0 <= e["days_left"] <= 3]
if len(_cluster_72h) >= 2:
    _cl_names = "+".join(e["kind"] for e in sorted(_cluster_72h, key=lambda x: x["days_left"]))
    _act_cautions.append(
        f"3 日内密集 {len(_cluster_72h)} 个 A 级事件（{_cl_names}）→ 会前不买短到期买方期权（防 IV 崩塌），事件当日与次日暂停新增低吸格、卖格照常"
    )
else:
    if next_fomc and 0 <= next_fomc["days_left"] <= 2:
        _act_cautions.append(f"距 FOMC 利率决议仅 {next_fomc['days_left']} 天（美东 14:00），警惕利率与成长股大幅波动")
    _near_cat = macro_events.get("nearest")
    if _near_cat and _near_cat["kind"] in ("CPI", "非农 NFP") and 0 <= _near_cat["days_left"] <= 1:
        _act_cautions.append(f"距 {_near_cat['label']} 发布仅 {_near_cat['days_left']} 天（美东 08:30），短线网格注意避开数据跳空")

if sofr_iorb_med5 is not None and sofr_iorb_med5 >= TH["sofr_iorb"]["crit"]:
    _act_cautions.append(
        f"SOFR−IORB 5 日中位 {sofr_iorb_med5:+.1f}bp（≥{TH['sofr_iorb']['crit']:.0f}bp），美元资金面偏紧，防跨资产抽水"
    )
if _act_cautions:
    act_detail += " ｜ ⚠️ 提示：" + "；".join(_act_cautions) + "。"


# ---- 7.4 距下一档阈值缓冲（统一使用 BUF_BANDS + 统一 CTA 百分比口径）----
def _tone(buf, band_key):
    if buf is None:
        return "buf-tight"
    warn, crit = BUF_BANDS[band_key]
    if buf >= warn:
        return "buf-wide"
    if buf >= crit:
        return "buf-tight"
    return "buf-crit"


buffer_rows = []


def _add_row(name, cur_txt, next_txt, buf_txt, tone, meaning, urg=0.0):
    """urg = 紧迫度（越大越紧迫），用于首屏只置顶最紧迫 3 项。
    定义：urg = 1 − 当前缓冲 / 该行"宽"档阈值 → 1 表示刚好贴到黄线，>1 表示已越线。
    数值跨单位（bp / pp / % / 分位）不可直接比大小，必须先归一化，否则 bp 会恒排第一。"""
    buffer_rows.append(
        {"name": name, "cur": cur_txt, "next": next_txt,
         "buf": buf_txt, "tone": tone, "meaning": meaning, "urg": urg}
    )


if erp is not None:
    _erp_buf_txt = f"{erp_buffer_bp:+.0f} bp" if erp_buffer_bp >= 0 else f"已负溢价 {abs(erp_buffer_bp):.0f} bp"
    _add_row(
        "ERP 转负溢价", _fmt(erp, "%", 2, sign=True), "0.00%",
        _erp_buf_txt, _tone(erp_buffer_bp, "erp_buffer"),
        "10Y 再上行这么多，股票盈利收益率将低于无风险利率",
        urg=1 - erp_buffer_bp / BUF_BANDS["erp_buffer"][0],
    )
if erp_pct is not None:
    _ep_diff = erp_pct - TH["erp_pct"]["crit"]
    _ep_txt = (
        f"距红线 +{_ep_diff:.0f} 分位" if _ep_diff >= 0
        else f"已低于红线 {abs(_ep_diff):.0f} 分位"
    )
    _add_row(
        "ERP 分位进红区", f"{erp_pct:.0f} 分位", f"{TH['erp_pct']['crit']:.0f} 分位",
        _ep_txt, _tone(_ep_diff, "erp_pct"),
        "跌到 20 分位以下即视为赔率极差（禁加杠杆）",
        urg=1 - _ep_diff / BUF_BANDS["erp_pct"][0],
    )
if hy_bps is not None:
    _hy_diff = TH["hy_oas"]["crit"] - hy_bps
    _hy_txt = f"{_hy_diff:+.0f} bp" if _hy_diff >= 0 else f"已超出 {abs(_hy_diff):.0f} bp"
    _add_row(
        "HY OAS 进压力区", f"{hy_bps:.0f} bps", f"{TH['hy_oas']['crit']:.0f} bps",
        _hy_txt, _tone(_hy_diff, "hy_oas"),
        "利差走阔到这里，网格应降密度、停止加仓",
        urg=1 - _hy_diff / BUF_BANDS["hy_oas"][0],
    )
if ccc_bps is not None:
    _ccc_diff = TH["ccc_oas"]["crit"] - ccc_bps
    _ccc_txt = f"{_ccc_diff:+.0f} bp" if _ccc_diff >= 0 else f"已超出 {abs(_ccc_diff):.0f} bp"
    _add_row(
        "CCC 尾部利差进红区", f"{ccc_bps:.0f} bps", f"{TH['ccc_oas']['crit']:.0f} bps",
        _ccc_txt, _tone(_ccc_diff, "ccc_oas"),
        "尾部发行人再融资失败是最早的违约前兆",
        urg=1 - _ccc_diff / BUF_BANDS["ccc_oas"][0],
    )
if hy_d20 is not None:
    _d20_diff = TH["hy_d20"]["crit"] - hy_d20
    _d20_txt = f"{_d20_diff:+.0f} bp" if _d20_diff >= 0 else f"已超出 {abs(_d20_diff):.0f} bp"
    _add_row(
        "HY OAS 20 日动量告警", f"Δ20d {hy_d20:+.0f} bp", f"+{TH['hy_d20']['crit']:.0f} bp",
        _d20_txt, _tone(_d20_diff, "hy_d20"),
        "快速走阔往往领先股市下跌 2–6 周",
        urg=1 - _d20_diff / BUF_BANDS["hy_d20"][0],
    )
if s5fi is not None:
    _s5_diff = s5fi - TH["s5fi"]["crit"]
    _s5_txt = f"{_s5_diff:+.1f} pp" if _s5_diff >= 0 else f"已低于红线 {abs(_s5_diff):.1f} pp"
    _add_row(
        "$S5FI 进红区", f"{s5fi:.1f}%", f"{TH['s5fi']['crit']:.0f}%",
        _s5_txt, _tone(_s5_diff, "s5fi"),
        "跌破红线即广度转弱；反过来 <25% 才是逆向抄底区",
        urg=1 - _s5_diff / BUF_BANDS["s5fi"][0],
    )
if spx_px is not None:
    # 统一使用 (阈值/现价 - 1)*100：负数表示标普还需跌 X%，正数表示还需涨 X%
    _spx_cur_lbl = f"{spx_px:,.0f}" + (f" (滞后{spx_lag}日)" if spx_stale else "")
    _down_room = -cta_dist_sell_pct   # 正值 = 距离跌破还有多少 % 缓冲
    _sell_tone = "buf-stale" if (spx_stale or cta_expired_hard) else _tone(_down_room, "cta_down")
    _neut_tone = "buf-stale" if (spx_stale or cta_expired_hard) else (
        "buf-tight" if 0 <= cta_dist_neutral_pct <= BUF_BANDS["cta_up"][0] else "buf-wide"
    )
    _add_row(
        "SPX → CTA 减仓位", _spx_cur_lbl, f"{cta_sell_lvl:,.0f}",
        f"{cta_dist_sell_pct:+.2f}%", _sell_tone,
        f"标普再跌 {abs(cta_dist_sell_pct):.2f}% 触发机械减仓（源：{_src_label(spx_src, spx_asof)}）"
        if cta_dist_sell_pct < 0 else "已跌破减仓位，机械卖盘释放中",
        urg=(-2.0 if (spx_stale or cta_expired_hard) else 1 - _down_room / BUF_BANDS["cta_down"][0]),
    )
    _add_row(
        "SPX → CTA 反转位", _spx_cur_lbl, f"{cta_neutral_lvl:,.0f}",
        f"{cta_dist_neutral_pct:+.2f}%", _neut_tone,
        f"标普再涨 {cta_dist_neutral_pct:.2f}% 触发空头回补 + 追买共振"
        if cta_dist_neutral_pct > 0 else "已站上反转位，多头顺势窗口",
        urg=-3.0,
    )
if move_pct_rank is not None or move_d20 is not None:
    # 红灯条件是「分位 ≥95 或 Δ20d ≥35」——缓冲表要跟层判定同一个逻辑：
    # 两条各自算离 red 线的缓冲，取更紧的那条当本行结论（否则 Δ20d 先打红时这里还会显示宽缓冲）。
    _mv_cands = []
    if move_pct_rank is not None:
        _mv_cands.append({
            "diff": TH["move_pct"]["crit"] - move_pct_rank,
            "cur": f"分位 {move_pct_rank:.0f}%", "thr": f"p{TH['move_pct']['crit']:.0f}",
            "band": "move_pct", "unit": "p",
        })
    if move_d20 is not None:
        _mv_cands.append({
            "diff": TH["move_d20"]["crit"] - move_d20,
            "cur": f"Δ20d {move_d20:+.1f}", "thr": f"+{TH['move_d20']['crit']:.0f}",
            "band": "move_d20", "unit": "",
        })
    _mv_pick = min(_mv_cands, key=lambda x: x["diff"])
    _mv_diff = _mv_pick["diff"]
    _mv_u = _mv_pick["unit"]
    _mv_txt = f"{_mv_diff:+.0f}{_mv_u}" if _mv_diff >= 0 else f"已超出 {abs(_mv_diff):.0f}{_mv_u}"
    _mv_cur_txt = " · ".join(c["cur"] for c in _mv_cands)
    _add_row(
        "美债波动率 (MOVE) 进红区", _mv_cur_txt, _mv_pick["thr"],
        _mv_txt, _tone(_mv_diff, _mv_pick["band"]),
        f"1 年窗口分位破 {TH['move_pct']['crit']:.0f}% 或 Δ20d ≥{TH['move_d20']['crit']:.0f} 任一先到即打红（缓冲取更紧的一条）",
        urg=1 - _mv_diff / BUF_BANDS[_mv_pick["band"]][0],
    )

# =========================================================
# 8. 顶部状态栏 + 三层状态 + 行动条 + 事件/周期 + Hero KPI + 缓冲表
# =========================================================

sync_chip = "CLOUD SYNC" if storage_mode == "github" else "LOCAL MODE"
_fred_rows = len(fred_df) if not fred_df.empty else 0

# ---- 实时时钟（秒级）----
# Streamlit 的 markdown 不会执行 <script>（innerHTML 插入的脚本被浏览器忽略），
# 所以这里用 <iframe srcdoc>：srcdoc 是一份独立文档，其中的 script 会正常执行。
# 时区走 Intl，美东自动处理 EDT/EST 切换，不用手算 UTC−4/−5。
# 注意：iframe 只负责「现在几点」，不参与任何数据判定——数据时效另有 as-of 标注。
_CLOCK_DOC = (
    "<style>html,body{margin:0;padding:0;background:#0b1220;overflow:hidden;"
    "font-family:'JetBrains Mono',ui-monospace,SFMono-Regular,Menlo,monospace;}"
    ".wrap{display:flex;gap:8px;align-items:center;height:30px}"
    ".chip{background:#0d1322;border:1px solid rgba(148,163,184,0.22);"
    "border-radius:7px;padding:4px 9px;font-size:11.5px;color:#cbd5e1;white-space:nowrap}"
    ".chip b{color:#64748b;font-weight:600;margin-right:4px;font-size:10.5px}"
    "</style>"
    "<div class='wrap'>"
    "<div class='chip'><b id='tzn'>NY</b><span id='nyt'>--:--:--</span></div>"
    "<div class='chip'><b>BJ/SG</b><span id='bjt'>--:--:--</span></div>"
    "</div>"
    "<script>"
    "(function(){"
    "function fmt(d,tz){"
    "try{var p=new Intl.DateTimeFormat('en-US',{timeZone:tz,year:'numeric',"
    "month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',"
    "hour12:false}).formatToParts(d),o={};p.forEach(function(x){o[x.type]=x.value});"
    "var hh=o.hour==='24'?'00':o.hour;"
    "return o.year+'-'+o.month+'-'+o.day+' '+hh+':'+o.minute+':'+o.second;}catch(e){return '--:--:--'}}"
    "function tzname(d){"
    "try{var q=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',"
    "timeZoneName:'short'}).formatToParts(d),r='NY';"
    "q.forEach(function(x){if(x.type==='timeZoneName')r=x.value});return r;}catch(e){return 'NY'}}"
    "function tick(){var d=new Date();"
    "var a=document.getElementById('nyt'),b=document.getElementById('bjt'),c=document.getElementById('tzn');"
    "if(a)a.textContent=fmt(d,'America/New_York');"
    "if(b)b.textContent=fmt(d,'Asia/Shanghai');"
    "if(c)c.textContent=tzname(d);}"
    "tick();setInterval(tick,1000);"
    "})();"
    "</script>"
)
_CLOCK_IFRAME = (
    '<iframe scrolling="no" frameborder="0" width="356" height="30" '
    'style="border:0;background:#0b1220;overflow:hidden;vertical-align:middle;'
    'border-radius:8px;" '
    'srcdoc="' + _CLOCK_DOC.replace('"', "&quot;") + '"></iframe>'
)

topbar_html = (
    f'<div class="term-topbar">'
    f'<div class="term-title-wrap">'
    f'<div class="live-pulse"></div>'
    f'<div><div class="term-title">US MACRO &amp; MARKET REGIME MONITOR</div>'
    f'<div class="term-sub">三层状态 · 信用压力 / 估值赔率 / 趋势资金 · 周期背景与事件条独立</div></div>'
    f'</div>'
    f'<div class="term-clocks mono">'
    f'{_CLOCK_IFRAME}'
    f'<div class="clock-chip"><span>RATES</span>{rate_src} · {_fmt_mmdd(dgs10_dt)}</div>'
    f'<div class="clock-chip"><span>FRED</span>{_fred_rows}D · {sync_chip}</div>'
    f'</div></div>'
)
st.markdown(topbar_html, unsafe_allow_html=True)

# ---- 交易行动条（把三层状态直接映射为可执行开关）----
# 紧凑布局：常驻只有「标签 + 结论 + 开关」一行；详细依据与 ⚠ 提示收进「依据」浮层，
# 避免 sticky 条在矮窗口里撑到 135px 遮挡内容。
_chips_html = "".join(
    f'<span class="act-chip {cls}">{txt}</span>' for txt, cls in action_chips
)
_more_txt = ("⚠ 依据与提示" if _act_cautions else "依据")
st.markdown(
    f'<div class="action-bar" style="--act-color:{act_color};">'
    f'<div class="act-left">'
    f'<span class="act-tag">交易行动指引</span>'
    f'<span class="act-title">{act_headline}</span>'
    f'</div>'
    f'<div class="act-chips">{_chips_html}'
    f'<details class="act-more"><summary>{_more_txt}</summary>'
    f'<div class="act-sub">{act_detail}</div></details>'
    f'</div>'
    f'</div>',
    unsafe_allow_html=True,
)

# ---- 状态跃迁告警条（只高亮「发生变化」的信号，解决常亮灯疲劳）----
if transition_info["status"] == "live_jump":
    _lv = transition_info["live"]
    _tr_dir = _lv["dir"]
    _tr_col = "#ef4444" if _tr_dir == "worse" else ("#10b981" if _tr_dir == "better" else "#f59e0b")
    _tag_cls = "hot" if _tr_dir == "worse" else ("good" if _tr_dir == "better" else "warn")
    _l_txt = " · ".join(c["txt"] for c in _lv["layer_changes"])
    _i_txt = "、".join(c["txt"] for c in _lv["item_changes"])
    _body = (_l_txt + (f"（细项：{_i_txt}）" if _i_txt else "")) if _l_txt else f"细项变动：{_i_txt}"
    # 只有「该场收盘＝美东今天」才叫今日跃迁；否则是定时任务还没写入的补记
    _is_today = bool(_lv.get("is_today"))
    _tag_txt = "⚡ 今日状态跃迁" if _is_today else "⚡ 收盘跃迁 · 补记"
    _meta_txt = f"较上期快照 {_lv['from_date']}" if _is_today else f"as-of {_lv['to_date']} ｜ 较上期 {_lv['from_date']}"
    st.markdown(
        f'<div class="trans-bar live-alert" style="--tr-color:{_tr_col};">'
        f'<div><span class="trans-tag {_tag_cls}">{_tag_txt}</span><b>{_body}</b></div>'
        f'<span class="trans-meta mono">{_meta_txt}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )
elif transition_info["status"] == "past_jump":
    _ls = transition_info["last"]
    _days_lbl = f"{_ls['days_ago']} 天前" if _ls["days_ago"] is not None else _ls["date"]
    _l_txt = " · ".join(c["txt"] for c in _ls["layer_changes"])
    _i_txt = "、".join(c["txt"] for c in _ls["item_changes"][:3])
    _summary = _l_txt if _l_txt else _i_txt
    st.markdown(
        f'<div class="trans-bar" style="--tr-color:#64748b;">'
        f'<div><span class="trans-tag">状态跃迁追踪</span>上次变化：<b>{_days_lbl}</b>（{_ls["date"]} · {_summary}）｜ 本场（{_session_ny.strftime("%m-%d")}）无新跃迁</div>'
        f'<span class="trans-meta mono">已归档 {transition_info["history_len"]} 期</span>'
        f'</div>',
        unsafe_allow_html=True,
    )
elif transition_info["status"] == "stable":
    _ls = transition_info["last"]
    st.markdown(
        f'<div class="trans-bar" style="--tr-color:#3b82f6;">'
        f'<div><span class="trans-tag">状态跃迁追踪</span>近 {transition_info["history_len"]} 期三层状态保持稳定，无级别跃迁（可按既定策略执行）</div>'
        f'<span class="trans-meta mono">{_ls["since"]} ~ {_ls["latest"]}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )
else:
    st.markdown(
        '<div class="trans-bar" style="--tr-color:#475569;">'
        '<div><span class="trans-tag">状态跃迁追踪</span>已启用 · 等待下一次 06:30 自动任务写入首条 <code>state_history.json</code> 快照后开始追踪跃迁</div>'
        '<span class="trans-meta mono">0 期归档</span>'
        '</div>',
        unsafe_allow_html=True,
    )

# 数据质量提示：unknown ≥ 2、某层无有效样本、核心行情滞后或催化日历耗尽时明确提醒
_layer_empty = [LAYER_META[k]["cn"] for k in layers if layers[k]["valid"] == 0]
_cal_warns = macro_events.get("calendar_warnings") or []
if n_unknown >= 2 or _layer_empty or spx_stale or _cal_warns:
    _warns = []
    if _cal_warns:
        _warns.append(f"宏观催化日历已耗尽（{'、'.join(_cal_warns)} 未来 120 天无排期），请更新年度日历表。")
    if n_unknown >= 2 or _layer_empty:
        _detail = "、".join(unknown_names) if unknown_names else "全部指标"
        _w = f"共 {n_unknown} 项指标缺失或过期（{_detail}），已置灰且不计入分层判定。"
        if _layer_empty:
            _w += f" 其中「{'、'.join(_layer_empty)}」整层无有效样本。"
        _warns.append(_w)
    if spx_stale:
        _warns.append(
            f"主行情源受限，当前 SPX 为 {_src_label(spx_src, spx_asof)}（滞后 {spx_lag} 个交易日），"
            "ERP 与 CTA 距离均基于历史收盘测算，盘中决策请注意核对实时价。"
        )
    st.markdown(
        f'<div class="data-warn"><span class="dw-tag">数据口径提醒</span>'
        f'<span>{" ｜ ".join(_warns)}</span></div>',
        unsafe_allow_html=True,
    )

if is_admin and due_items:
    st.warning(
        f"🔔 **管理员待更新提醒**：**{'、'.join(due_items)}** 已过本周发布窗口，请点击左侧栏对应直达链接抄入最新数字并同步云端。"
    )

all_errs = mkt["errors"] + fred_res["errors"] + ([fomc_poly_res["error"]] if fomc_poly_res.get("error") else [])
if all_errs:
    with st.expander(f"⚠️ 部分数据接口提示 ({len(all_errs)})", expanded=False):
        for err in all_errs:
            st.warning(err)


def fmt_delta_span(val: float | None, suffix: str = "%", invert: bool = False) -> str:
    if val is None:
        return '<span class="delta-neutral">—</span>'
    is_pos = val >= 0
    cls = ("delta-down" if is_pos else "delta-up") if invert else ("delta-up" if is_pos else "delta-down")
    arrow = "▲" if is_pos else "▼"
    return f'<span class="{cls} mono">{arrow} {val:+.2f}{suffix}</span>'


# ---- 三层状态卡 ----
def _mini_bar(cnt):
    total = max(1, sum(cnt.get(k, 0) for k in ("green", "yellow", "red", "unknown")))
    segs = []
    for lv in ("green", "yellow", "red", "unknown"):
        c = cnt.get(lv, 0)
        if c:
            segs.append(
                f'<span style="display:block;height:100%;width:{c / total * 100:.1f}%;'
                f'background:{LEVEL_HEX[lv]};"></span>'
            )
    return "".join(segs)


def _layer_card(key: str) -> str:
    meta = LAYER_META[key]
    lay = layers[key]
    lv = lay["level"]
    cnt = lay["cnt"]
    valid = lay["valid"]
    if valid == 0:
        cnt_txt = "无有效样本"
    else:
        cnt_txt = (
            f'<span style="color:#10b981;">绿 {cnt["green"]}</span> · '
            f'<span style="color:#f59e0b;">黄 {cnt["yellow"]}</span> · '
            f'<span style="color:#ef4444;">红 {cnt["red"]}</span>'
            + (f' · <span style="color:#94a3b8;">灰 {cnt["unknown"]}</span>' if cnt["unknown"] else "")
        )
    rows = []
    _tip_map = _TIP.get(key, {}) if key in TIP_ENABLED_LAYERS else {}
    for it in lay["items"]:
        _tip_txt = _tip_map.get(it["name"])
        _tip_html = (
            f'<span class="tip"><span class="tip-i">?</span>'
            f'<span class="tip-b">{_tip_txt}</span></span>'
            if _tip_txt
            else ""
        )
        _flag_html = f'<span class="li-flag">{it["flag"]}</span>' if it.get("flag") else ""
        rows.append(
            f'<div class="layer-item">'
            f'<div class="li-top">'
            f'<span class="li-name"><span class="led led-{it["level"]}"></span>{it["name"]}{_tip_html}'
            f'{_flag_html}</span>'
            f'<span class="li-val mono">{it["value"]}</span>'
            f'</div>'
            f'<div class="li-note">{it["note"]}</div>'
            f'</div>'
        )
    _jm = transition_info.get("layer_jump_map", {}).get(key)
    _jump_html = f'<span class="jump-badge {_jm["dir"]}">{_jm["txt"]}</span>' if _jm else ""
    _cap_html = f'<div class="layer-cap">⚠ {lay["cap_note"]}</div>' if lay.get("cap_note") else ""
    return (
        f'<div class="layer-card" style="--layer-accent:{meta["accent"]};">'
        f'<div class="layer-name">{meta["cn"]}</div>'
        f'<div class="layer-verdict" style="color:{LEVEL_HEX[lv]};">{meta["labels"][lv]}{_jump_html}</div>'
        f'<div class="layer-count">{cnt_txt} · {meta["q"]}'
        f'<span class="layer-asof">数据 as-of {layers.get(key, {}).get("asof", "—")}</span></div>'
        f'{_cap_html}'
        f'<div class="layer-mini"><div class="lm-bar">{_mini_bar(cnt)}</div></div>'
        f'<div class="layer-items">{"".join(rows)}</div>'
        f'</div>'
    )


st.markdown(
    f'<div class="layer-grid">{"".join(_layer_card(k) for k in ("stress", "valuation", "trend"))}</div>',
    unsafe_allow_html=True,
)

# 三层脚注（原 Hero"三层状态概览"卡的信息，移到结论面板旁边，避免重复占首屏）
st.markdown(
    f'<div class="layer-foot">判定项 <b>{len(all_levels) - n_unknown}/{len(all_levels)}</b>'
    f' · 置灰 <b>{n_unknown}</b>'
    + (f'（{"、".join(unknown_names)}）' if unknown_names else "（全部有效）")
    + ' · 横向颜色条 = 该层绿/黄/红占比</div>',
    unsafe_allow_html=True,
)

# ---- 2×2 宏观事件与周期雷达（均不参与三层投票，专管短线催化与宏观周期背景）----
# 1) FOMC 倒计时 + Polymarket 利率概率
_fomc_days_txt = f"{next_fomc['days_left']}" if next_fomc else "—"
_fomc_date_txt = next_fomc["date_str"] if next_fomc else "待更新"
_fomc_sep_tag = " · 含点阵图 SEP" if (next_fomc and next_fomc.get("has_sep")) else ""
_fomc_outcomes = fomc_poly_res.get("outcomes") or []
_fomc_ev = fomc_poly_res.get("event")
if _fomc_outcomes:
    _fomc_pills = "".join(
        f'<span class="mini-prob-pill {"hot" if idx == 0 else ""}">'
        f'{o["label"]} <b>{o["prob"]:.0f}%</b></span>'
        for idx, o in enumerate(_fomc_outcomes[:3])
    )
    _fomc_top_prob = f'{_fomc_outcomes[0]["prob"]:.0f}%'
    _fomc_top_lbl = _fomc_outcomes[0]["label"]
    _fomc_sub = f'<div class="mini-prob-row">{_fomc_pills}</div>'
else:
    _fomc_top_prob = "灰"
    _fomc_top_lbl = "盘口未匹配"
    _fomc_sub = '<div class="ev-q" style="margin-top:3px;">暂未匹配到 Polymarket 议息盘口（可在管理栏手动指定 Slug）</div>'

_fomc_day_col = "#ef4444" if (next_fomc and next_fomc["days_left"] <= 2) else ("#fbbf24" if (next_fomc and next_fomc["days_left"] <= 7) else "#d8b4fe")

# 2) CPI / 非农 / OPEX 下一事件倒计时
_cats = macro_events.get("catalysts") or []
_near = macro_events.get("nearest")
if _near:
    _near_days = f"{_near['days_left']}"
    _near_title = f'{_near["label"]} · {_near["date_str"][5:10]}（{_near["time_note"]}）'
    _near_col = "#ef4444" if _near["days_left"] <= 1 else ("#fbbf24" if _near["days_left"] <= 3 else "#60a5fa")
else:
    _near_days = "—"
    _near_title = "日历待更新"
    _near_col = "#94a3b8"

_cat_pills = []
for c in _cats:
    _p_cls = "urgent" if c["days_left"] <= 1 else ("soon" if c["days_left"] <= 3 else "")
    _cat_pills.append(
        f'<span class="mini-prob-pill {_p_cls}">'
        f'{c["label"]} <b>{c["date_str"][5:10]}</b> ({c["days_left"]}d)</span>'
    )
_cat_pills_html = f'<div class="mini-prob-row">{"".join(_cat_pills)}</div>'

# 3) 美元资金面（SOFR − IORB，bps）
_si_val_txt = f"{sofr_iorb_med5:+.1f}bp" if sofr_iorb_med5 is not None else "N/A"
_si_col = LEVEL_HEX.get(level_sofr_iorb, "#64748b")
_si_stage = {"green": "资金充裕", "yellow": "边际收紧", "red": "美元偏荒"}.get(level_sofr_iorb, "等待 FRED")
_si_detail = (
    f"SOFR {sofr_val:.2f}% / IORB {iorb_val:.2f}% · 最新 {sofr_iorb_bp:+.1f}bp · 5 日中位 {sofr_iorb_med5:+.1f}bp"
    + (f" · Δ20d {sofr_iorb_d20:+.1f}bp" if sofr_iorb_d20 is not None else "")
    + f" · as-of {_fmt_mmdd(sofr_iorb_dt)}"
    if (sofr_val is not None and iorb_val is not None and sofr_iorb_med5 is not None)
    else "等待 FRED SOFR / IORB 序列加载"
)

# 4) 2s10s 收益率曲线 + 2Y 锚 + 陡平驱动形态（熊陡/牛陡/熊平/牛平）
_cyc_col = LEVEL_HEX.get(curve_state["level"], "#64748b")
_cyc_val = _fmt(curve_2s10s, "%", 2, sign=True)
_dgs2_txt = f"{dgs2_val:.2f}%" if dgs2_val is not None else "N/A"
_rate_d20_parts = []
if dgs10_d20_bp is not None:
    _rate_d20_parts.append(f"10Y Δ20d {dgs10_d20_bp:+.0f}bp")
if dgs2_d20_bp is not None:
    _rate_d20_parts.append(f"2Y Δ20d {dgs2_d20_bp:+.0f}bp")
_cyc_sub = curve_state["detail"] + (f" · {' / '.join(_rate_d20_parts)}" if _rate_d20_parts else "")
if curve_driver:
    _drv_pill = f'<span class="mini-prob-pill {curve_driver["cls"]}" style="margin-left:6px;"><b>{curve_driver["tag"]}</b></span>'
    _drv_explain_html = f'<div class="ev-q" style="margin-top:3px;color:#cbd5e1;"><b>{curve_driver["tag"]}</b>：{curve_driver["desc"]}</div>'
else:
    _drv_pill = ""
    _drv_explain_html = ""

# 4b) 政策路径 · 点阵（SEP）：联储自己认为未来两年利率去哪。
# 点阵直接定价的是 2Y（未来两年路径的均值，期限溢价≈0），到 10Y 还要过「通胀预期」这道闸门——
# 归档实测 2Y 单日 |Δ|≥10bp 的 73 个交易日里，10Y 100% 同向、|Δ10Y| 中位 10bp 对 |Δ2Y| 12bp。
# 所以它和 2Y / 2s10s 是一组，挂在模块 01（10Y 解剖）旁边会把主语搞混。
# 一年只发布 4 次（3/6/9/12），抓不到就沿用上次值并由 sep_updated 显示采集日。
_sep_cur = cfg.get("sep_path") or {}
_sep_prev = cfg.get("sep_path_prev") or {}
_sep_chg = sep_change_bp(_sep_cur, _sep_prev)
_dot_27 = _sep_cur.get("2027")
_gap = policy_gap_bp(dgs2_val, _dot_27)
_tgt_up = cfg.get("policy_target_upper")
_tgt_dt = cfg.get("policy_target_asof")
_tgt_txt = fmt_policy_range(_tgt_up)
if _tgt_up is not None:
    # 该序列是「生效值」：美东 12-10 才变 4.25，必须标 as-of，别让人以为漏了加息
    _tgt_txt += f"（as-of {_fmt_mmdd(_tgt_dt)}）"

_pp_cells = []
for _k, _lbl in (("2026", "2026"), ("2027", "2027"), ("2028", "2028"),
                 ("2029", "2029"), ("longer", "长期")):
    _v = _sep_cur.get(_k)
    if _v is None:
        continue
    _d = _sep_chg.get(_k)
    if _d is None:
        _dtxt, _dcls = "—", "flat"
    elif _d == 0:
        _dtxt, _dcls = "持平", "flat"
    else:
        _dtxt = f"{_d:+d}bp"
        _dcls = "up" if _d > 0 else "down"
    _pp_cells.append(
        f'<div class="pp-cell"><div class="pp-yr">{_lbl}</div>'
        f'<div class="pp-val mono">{_v:.1f}</div>'
        f'<div class="pp-chg {_dcls} mono">{_dtxt}</div></div>'
    )

if _gap is None:
    _gap_txt = "市场 vs 联储：2Y 或点阵缺值，无法判定"
    _gap_cls = "flat"
elif abs(_gap) <= 25:
    _gap_txt = (
        f"市场隐含（2Y {dgs2_val:.2f}%）与联储 2027 点阵（{_dot_27:.1f}%）"
        f"差 {_gap:+d}bp，<b>基本对齐</b> → 「长端还没反映联储路径」这条理由不成立，"
        "利率方向更多看通胀数据本身。"
    )
    _gap_cls = "flat"
elif _gap > 25:
    _gap_txt = (
        f"市场比联储更鹰 <b>{_gap:+d}bp</b>（2Y {dgs2_val:.2f}% vs 2027 点阵 {_dot_27:.1f}%）"
        "→ 紧缩已被定价大半；只要数据不明显超预期，长端反而有回落空间。"
    )
    _gap_cls = "up"
else:
    _gap_txt = (
        f"市场比联储更鸽 <b>{_gap:+d}bp</b>（2Y {dgs2_val:.2f}% vs 2027 点阵 {_dot_27:.1f}%）"
        "→ 若联储不改点阵，短端与长端都得向上补，估值承压。"
    )
    _gap_cls = "down"
_sep_svg = build_sep_svg(_sep_cur, _sep_prev, w=520, h=90) if _sep_cur else ""

# ---- 事件/周期：默认压成 4 个 chip（首屏省 ~150px），明细折叠 ----
_fomc_chip_sub = f"{_fomc_date_txt}{_fomc_sep_tag}"
if _fomc_outcomes:
    _fomc_chip_sub += f" · {_fomc_top_lbl} {_fomc_top_prob}"
else:
    _fomc_chip_sub += " · 盘口灰"
_fomc_chip_sub = _fomc_chip_sub.replace(" · 含点阵图 SEP", " 含SEP")
_near_chip_sub = f'{_near["label"]} {_near["date_str"][5:10]}' if _near else "日历待更新"
_si_chip_sub = f'{_si_stage} · SOFR−IORB'
_cyc_chip_sub = f'{curve_state["stage"]} · 2Y {_dgs2_txt}'

st.markdown(
    f'<div class="chip-rail">'
    f'<div class="ev-chip" style="--c:#a855f7;"><span class="ec-lbl">FOMC</span>'
    f'<span class="ec-val">{_fomc_days_txt}d</span><span class="ec-sub">{_fomc_chip_sub}</span></div>'
    f'<div class="ev-chip" style="--c:#3b82f6;"><span class="ec-lbl">催化</span>'
    f'<span class="ec-val">{_near_days}d</span><span class="ec-sub">{_near_chip_sub}</span></div>'
    f'<div class="ev-chip" style="--c:{_si_col};"><span class="ec-lbl">资金面</span>'
    f'<span class="ec-val">{_si_val_txt}</span><span class="ec-sub">{_si_chip_sub}</span></div>'
    f'<div class="ev-chip" style="--c:{_cyc_col};"><span class="ec-lbl">2s10s</span>'
    f'<span class="ec-val">{_cyc_val}</span><span class="ec-sub">{_cyc_chip_sub}</span></div>'
    f'</div>'
    f'<details class="more-fold"><summary>展开政策路径（点阵 + 2Y + 2s10s）/ 催化 / 美元资金面（3 张卡）</summary>'
    f'<div class="event-cycle-grid">'
    # Card 1: 政策路径（FOMC 倒计时 + Polymarket 利率定价 + 点阵 + 2Y + 2s10s 合并成一张）
    # 合并理由：点阵直接定价 2Y，2s10s = 10Y − 2Y 正是短端到长端的接口，三者本就是一根链条；
    # 而 Polymarket 的「下次会议加息概率」与点阵的「市场 vs 联储裂口」是同一件事的两种度量。
    f'<div class="policy-strip" style="--cyc-color:{_cyc_col};">'
    f'<div class="pp-head"><span class="cy-tag">政策路径 · 点阵 + 曲线（不投票 · 定价的是短端 2Y）</span>'
    f'<span class="pp-meta mono">SEP {cfg.get("sep_meeting", "—")} vs {cfg.get("sep_prev_meeting", "上次")}'
    f' · 目标区间 {_tgt_txt}</span></div>'
    f'<div class="pp-fomc">'
    f'<span><b>下次 FOMC</b> · {_fomc_date_txt}{_fomc_sep_tag}</span>'
    f'<span class="pp-fomc-num mono">{_fomc_days_txt}<span class="pp-unit">d</span></span>'
    f'<span class="ev-q">距决议</span>'
    f'{_fomc_sub}'
    f'</div>'
    f'<div class="pp-body"><div class="pp-cells">{"".join(_pp_cells)}</div>'
    f'<div class="pp-chart">{_sep_svg}</div></div>'
    f'<div class="pp-verdict {_gap_cls}">{_gap_txt}</div>'
    f'<div class="pp-curve"><b style="color:{_cyc_col};">2s10s {curve_state["stage"]}</b>{_drv_pill}'
    f' · <span class="mono">2Y {_dgs2_txt} / 10Y {_fmt(dgs10_fred, "%", 2)}</span> · {_cyc_sub}</div>'
    f'{_drv_explain_html}'
    f'</div>'

    # Card 2: CPI / NFP / OPEX Next Catalyst
    f'<div class="cat-strip">'
    f'<div class="strip-body">'
    f'<span class="ct-tag">宏观催化日历 · 按美东日历</span>'
    f'<div class="ev-main" style="margin-top:5px;"><b>下一催化</b> · {_near_title}</div>'
    f'{_cat_pills_html}'
    f'</div>'
    f'<div class="strip-metrics">'
    f'<div class="strip-metric-box"><div class="ev-num mono" style="color:{_near_col};">{_near_days}</div>'
    f'<div class="ev-q">距最近催化(天)</div></div>'
    f'</div></div>'

    # Card 3: USD Funding Liquidity (SOFR - IORB)
    f'<div class="event-strip" style="border-left-color:{_si_col};">'
    f'<div class="strip-body">'
    f'<span class="ev-tag" style="background:rgba(6,182,212,0.20);color:#67e8f9;">美元资金面 · 不参与分层判定</span>'
    f'<div class="ev-main" style="margin-top:5px;"><b>SOFR − IORB 利差</b> · <span style="color:{_si_col};font-weight:700;">{_si_stage}</span></div>'
    f'<div class="ev-q" style="margin-top:2px;">{_si_detail} · 判档用 5 日中位（单日季末跳升不算）：≥{TH["sofr_iorb"]["warn"]:+.0f}bp 转黄、≥{TH["sofr_iorb"]["crit"]:+.0f}bp 转红警惕美元荒</div>'
    f'</div>'
    f'<div class="strip-metrics">'
    f'<div class="strip-metric-box"><div class="ev-num mono" style="color:{_si_col};">{_si_val_txt}</div>'
    f'<div class="ev-q">SOFR − IORB</div></div>'
    f'</div></div>'

    f'</div>'
    f'</details>',
    unsafe_allow_html=True,
)

# ---- Hero KPI（透明展示数据来源与滞后状态）----
spx_str = f"{spx_px:,.2f}" if spx_px is not None else "N/A"
spx_src_html = _src_label(spx_src, spx_asof) + (f'<span class="stale-badge">滞后{spx_lag}日</span>' if spx_stale else "")
tnx_str = f"{tnx_yield:.2f}%" if tnx_yield is not None else "N/A"
tnx_src_short = _src_label(tnx_src, tnx_asof) + (
    f'<span class="stale-badge">滞后{tnx_lag}日</span>' if tnx_stale else "")
if tnx_intraday is not None and tnx_yield:
    _id_bp = (tnx_intraday - tnx_yield) * 100.0
    tnx_meta_txt = (f"盘中 {tnx_intraday:.2f}% ({_id_bp:+.0f}bp) · "
                    f"判定仍用收盘 {tnx_yield:.2f}%")
elif real_rate is not None:
    tnx_meta_txt = f"实际利率 {real_rate:.2f}%"
else:
    tnx_meta_txt = "较前交易日收盘"

hy_str = f"{hy_bps:.0f} bps" if hy_bps is not None else "N/A"
hy_delta_span = (
    f'<span class="{"delta-down" if hy_chg > 0 else ("delta-up" if hy_chg < 0 else "delta-neutral")} mono">{hy_chg * 100:+.0f} bps</span>'
    if hy_chg is not None else '<span class="delta-neutral">等待 FRED</span>'
)
hy_src_short = f"FRED {_fmt_mmdd(hy_dt)}" if hy_dt else "等待 FRED"
hy_meta_txt = f"归档分位 {hy_pct_rank:.0f}% · 较前日" if hy_pct_rank is not None else "T+1 日更"

vix_str = f"{vix_live:.2f}" if vix_live is not None else "N/A"
vix_ratio_str = f"{vix_ratio:.2f}x" if vix_ratio is not None else "N/A"
vix_src_short = _src_label(vix_src, vix_asof) + (f'<span class="stale-badge">滞后{vix_lag}日</span>' if vix_stale else "")
vix_meta_txt = f"VIX/3M {vix_ratio_str} · 较前日"

dbmf_str = f"${dbmf_px:.2f}" if dbmf_px is not None else "N/A"
dbmf_src_short = _src_label(dbmf_src, dbmf_asof) if dbmf_px is not None else "趋势净值"

_short_layer_names = {"stress": "信用压力", "valuation": "估值赔率", "trend": "趋势资金"}
_overview_rows = []
for _k in ("stress", "valuation", "trend"):
    _lay = layers[_k]
    _overview_rows.append(
        f'<div class="lm-row"><span style="width:58px;white-space:nowrap;color:#94a3b8;">{_short_layer_names[_k]}</span>'
        f'<span class="lm-bar">{_mini_bar(_lay["cnt"])}</span>'
        f'<span style="width:56px;white-space:nowrap;text-align:right;color:{LEVEL_HEX[_lay["level"]]};">'
        f'{LAYER_META[_k]["labels"][_lay["level"]]}</span></div>'
    )

# KPI 第 1 张：ERP 股债差（原"三层状态概览"与下方三层面板重复，已替换）
_erp_kpi_color = LEVEL_HEX.get(sig_erp, "#64748b")
_erp_kpi_val = f"{erp:+.2f}%" if erp is not None else "N/A"
_erp_kpi_pct = f"分位 {erp_pct:.0f} · 经验锚" if erp_pct is not None else "分位 N/A"
if erp_buffer_bp is None:
    _erp_kpi_buf = "缓冲 N/A"
elif erp_buffer_bp >= 0:
    _erp_kpi_buf = f"10Y 再上行 {erp_buffer_bp:.0f}bp 即负溢价"
else:
    _erp_kpi_buf = f"已负溢价 {abs(erp_buffer_bp):.0f}bp"
_eps_src_html = f"EPS {_fmt_mmdd(cfg.get('eps_updated'))}" + (
    '<span class="stale-badge">已过期</span>' if eps_expired_hard
    else (f'<span class="stale-badge">滞后{eps_days_ago}d</span>' if eps_stale_warn else "")
)

hero_html = (
    f'<div class="hero-grid">'
    f'<div class="kpi-card" style="--accent:#f59e0b;">'
    f'<div class="kpi-label">ERP 股债差 (E/P − 10Y)</div>'
    f'<div class="kpi-val mono" style="color:{_erp_kpi_color};">{_erp_kpi_val}</div>'
    f'<div class="kpi-sub">'
    f'<div class="kpi-sub-row"><span class="kpi-src">{_erp_kpi_pct}</span>'
    f'<span class="kpi-src">{_eps_src_html}</span></div>'
    f'<div class="kpi-sub-meta">{_erp_kpi_buf}</div>'
    f'</div></div>'

    f'<div class="kpi-card" style="--accent:#3b82f6;">'
    f'<div class="kpi-label">S&amp;P 500 (^GSPC)</div>'
    f'<div class="kpi-val mono">{spx_str}</div>'
    f'<div class="kpi-sub">'
    f'<div class="kpi-sub-row">{fmt_delta_span(spx_chg)}<span class="kpi-src">{spx_src_html}</span></div>'
    f'<div class="kpi-sub-meta">较前交易日收盘</div>'
    f'</div></div>'

    f'<div class="kpi-card" style="--accent:#06b6d4;">'
    f'<div class="kpi-label">10Y 美债收益率 (^TNX)</div>'
    f'<div class="kpi-val mono">{tnx_str}</div>'
    f'<div class="kpi-sub">'
    f'<div class="kpi-sub-row">{fmt_delta_span(tnx_chg, "%", invert=True)}<span class="kpi-src">{tnx_src_short}</span></div>'
    f'<div class="kpi-sub-meta">{tnx_meta_txt}</div>'
    f'</div></div>'

    f'<div class="kpi-card" style="--accent:#f59e0b;">'
    f'<div class="kpi-label">HY OAS 信用利差</div>'
    f'<div class="kpi-val mono">{hy_str}</div>'
    f'<div class="kpi-sub">'
    f'<div class="kpi-sub-row">{hy_delta_span}<span class="kpi-src">{hy_src_short}</span></div>'
    f'<div class="kpi-sub-meta">{hy_meta_txt}</div>'
    f'</div></div>'

    f'<div class="kpi-card" style="--accent:#ef4444;">'
    f'<div class="kpi-label">VIX / 期限结构</div>'
    f'<div class="kpi-val mono">{vix_str}</div>'
    f'<div class="kpi-sub">'
    f'<div class="kpi-sub-row">{fmt_delta_span(vix_chg, "%", invert=True)}<span class="kpi-src">{vix_src_short}</span></div>'
    f'<div class="kpi-sub-meta">{vix_meta_txt}</div>'
    f'</div></div>'

    f'<div class="kpi-card" style="--accent:#a855f7;">'
    f'<div class="kpi-label">DBMF (CTA 代理 ETF)</div>'
    f'<div class="kpi-val mono">{dbmf_str}</div>'
    f'<div class="kpi-sub">'
    f'<div class="kpi-sub-row">{fmt_delta_span(dbmf_chg)}<span class="kpi-src">{dbmf_src_short}</span></div>'
    f'<div class="kpi-sub-meta">趋势净值 · 较前交易日</div>'
    f'</div></div>'
    f'</div>'
)
st.markdown(hero_html, unsafe_allow_html=True)

if div_signals:
    st.markdown(
        f'<div class="div-alert"><span class="da-tag">顶背离</span>'
        f'<span>{" ｜ ".join(div_signals)}</span></div>',
        unsafe_allow_html=True,
    )

# ---- 距阈值缓冲表：只置顶最紧迫 3 项，其余折叠（紧迫度已归一化）----
def _buf_row_html(r):
    return (
        f'<tr><td>{r["name"]}</td>'
        f'<td class="mono">{r["cur"]}</td>'
        f'<td class="mono">{r["next"]}</td>'
        f'<td class="buf {r["tone"]}">{r["buf"]}</td>'
        f'<td style="color:#94a3b8;font-size:0.74rem;">{r["meaning"]}</td></tr>'
    )


_BUF_HEAD = (
    '<thead><tr><th>关键位</th><th>当前</th><th>下一档</th>'
    '<th style="text-align:right;">缓冲</th><th>含义</th></tr></thead>'
)
_ranked = sorted(buffer_rows, key=lambda r: r.get("urg", 0.0), reverse=True)
_top3 = _ranked[:3]
_rest = _ranked[3:]
_top_rows_html = "".join(_buf_row_html(r) for r in _top3)
_rest_rows_html = "".join(_buf_row_html(r) for r in _rest)
_top_name = _top3[0]["name"] if _top3 else "—"
_rest_block = (
    f'<details class="more-fold"><summary>展开其余 {len(_rest)} 项阈值缓冲</summary>'
    f'<table class="buffer-table">{_BUF_HEAD}<tbody>{_rest_rows_html}</tbody></table></details>'
    if _rest else ""
)

st.markdown(
    f'<div class="buffer-wrap">'
    f'<div class="buffer-head">距下一档阈值的缓冲 <b>· 置顶最紧迫 3 项</b>'
    f'（按"已消耗比例"排序，跨单位可比） · 当前最紧迫：<b>{_top_name}</b></div>'
    f'<table class="buffer-table">{_BUF_HEAD}<tbody>{_top_rows_html}</tbody></table>'
    f'{_rest_block}'
    f'</div>',
    unsafe_allow_html=True,
)

# =========================================================
# 9. 第一行：模块 1（ERP） & 模块 5（远期市盈率）
# =========================================================
row1_l, row1_r = st.columns([1.22, 1], gap="medium")

with row1_l:
    with st.container(border=True):
        erp_pill_cls = pill_cls(sig_erp)
        erp_pill_txt = {
            "green": "● 估值安全垫足",
            "yellow": "● 溢价偏薄",
            "red": "● 赔率极差 / 负溢价",
        }.get(sig_erp, "● 数据不足")
        st.markdown(
            render_mod_head(
                "01 / EQUITY RISK PREMIUM",
                "股债收益率差 (ERP) 与估值敏感度推演",
                "公式：12M Forward E/P − 10Y 美债收益率 · 价格与利率实时更新",
                erp_pill_txt,
                erp_pill_cls,
            ),
            unsafe_allow_html=True,
        )

        erp_color = LEVEL_HEX.get(sig_erp, "#64748b")
        st.markdown(
            f'<div class="mini-grid-3">'
            f'<div class="mini-box"><div class="mini-lbl">实时 ERP</div>'
            f'<div class="mini-num mono" style="color:{erp_color};">{f"{erp:+.2f}%" if erp is not None else "N/A"}</div>'
            f'<div class="mini-note">历史分位 {f"{erp_pct:.0f}% (经验锚)" if erp_pct is not None else "N/A"}'
            f' · 红区 &lt; {TH["erp_pct"]["crit"]:.0f} 分位</div></div>'
            f'<div class="mini-box"><div class="mini-lbl">标普盈利收益率 (E/P)</div>'
            f'<div class="mini-num mono">{f"{earnings_yield:.2f}%" if earnings_yield is not None else "N/A"}</div>'
            f'<div class="mini-note">EPS ${cfg["forward_eps"]:.2f} / SPX</div></div>'
            f'<div class="mini-box"><div class="mini-lbl">10Y 盈亏平衡通胀 (T10YIE)</div>'
            f'<div class="mini-num mono">{f"{breakeven:.2f}%" if breakeven is not None else "N/A"}</div>'
            f'<div class="mini-note">Δ20d {f"{be_d20:+.0f}bp" if be_d20 is not None else "N/A"}'
            f' · 分位 {f"{be_pct_rank:.0f}%" if be_pct_rank is not None else "N/A"}</div></div>'
            f'</div>',
            unsafe_allow_html=True,
        )

        # 利率驱动分解：同样是 +bp 的上行，"实际利率领头"和"通胀预期领头"对股市是两回事
        _rd_nom = f"{tnx_yield:.2f}%" if tnx_yield is not None else "N/A"
        _rd_real = f"{real_rate:.2f}%" if real_rate is not None else "N/A"
        _rd_be = f"{breakeven:.2f}%" if breakeven is not None else "N/A"
        _rd_d20_txt = (
            f"Δ20d：名义 {nominal_d20:+.0f} = 实际 {real10_d20:+.0f} + 通胀 {be_d20:+.0f} bp"
            if (nominal_d20 is not None and real10_d20 is not None and be_d20 is not None)
            else ""
        )
        _rd_pct_txt = (
            f"实际利率处归档 {real10_pct_rank:.0f} 分位 · 通胀预期 {be_pct_rank:.0f} 分位"
            if (real10_pct_rank is not None and be_pct_rank is not None)
            else ""
        )
        st.markdown(
            f'<div class="rate-decomp" style="--rd-color:{LEVEL_HEX.get(rate_driver["level"], "#64748b")};">'
            f'<div class="rd-head">利率驱动分解 · 名义 10Y = 实际利率 (DFII10) + 盈亏平衡通胀 (T10YIE)'
            f'{" · " + _rd_pct_txt if _rd_pct_txt else ""}</div>'
            f'<div><span class="rd-lbl">10Y 名义</span> <span class="rd-eq mono" style="color:#e2e8f0;">{_rd_nom}</span>'
            f'<span class="rd-op">=</span>'
            f'<span class="rd-lbl">实际利率</span> <span class="rd-eq mono" style="color:#f87171;">{_rd_real}</span>'
            f'<span class="rd-op">+</span>'
            f'<span class="rd-lbl">通胀预期</span> <span class="rd-eq mono" style="color:#60a5fa;">{_rd_be}</span>'
            f'<span class="rd-d20 mono">{_rd_d20_txt}</span></div>'
            f'<div class="rd-verdict">{rate_driver["text"]}</div>'
            f'</div>',
            unsafe_allow_html=True,
        )

        # 点阵已迁到首屏「政策路径 · 点阵 + 曲线」卡：点阵直接定价 2Y，不属于 10Y 的解剖，
        # 挂在利率驱动分解旁边会把主语搞混。这里只留一行引用，保持本模块主语 = 10Y / 折现率。
        if _sep_cur:
            _ref_bits = []
            if _dot_27 is not None:
                _ref_bits.append(f"2027 点阵 {_dot_27:.1f}%")
            if dgs2_val is not None:
                _ref_bits.append(f"2Y {dgs2_val:.2f}%")
            if _gap is not None:
                _ref_bits.append(f"市场−联储 {_gap:+d}bp")
            st.caption(
                "↗ **政策路径**：" + " · ".join(_ref_bits)
                + " —— 点阵定价的是 **2Y**（未来两年路径均值），到 10Y 还要过「通胀预期」这道闸门"
                "（见上方「利率驱动分解」）。完整点阵表与逐年变化在首屏「政策路径 · 点阵 + 曲线」卡。"
            )

        default_tnx = float(min(max(round(tnx_yield, 2), 3.0), 6.5)) if tnx_yield is not None else 4.50
        default_erp = float(min(max(round(erp, 2), -0.5), 3.0)) if erp is not None else 0.50
        default_eps = float(cfg["forward_eps"]) if cfg.get("forward_eps") else 420.0
        for _sk, _sv in (("whatif_tnx", default_tnx), ("whatif_erp", default_erp), ("whatif_eps", default_eps)):
            if _sk not in st.session_state:
                st.session_state[_sk] = _sv

        # 折叠：它是「偶尔算一次」的换算器，不该和三层状态卡抢首屏
        with st.expander("🎛️ 估值敏感度换算器（非预测 · 点开拖滑块）", expanded=False):
            st.caption(
                "输出 = **EPS × 100 ÷ (10Y + ERP)**。本质是同一组数字的换算——"
                "你设的目标 ERP 就是你的结论，它不含盈利增长与时间维度，"
                "给的是**敏感度**，不是目标价。"
                f"当前实时锚：10Y `{default_tnx:.2f}%` / ERP `{default_erp:+.2f}%` / EPS `${default_eps:.2f}`"
            )

            # 一键情景：把「利率冲击 / 杀估值 / 双杀」三条常用路径固化，省得每次手拨滑块。
            # ERP 的目标值由 ERP_PCT_ANCHORS 反解（35 分位 → 1.50%），不在这里写死数字。
            _scen_defs = [
                ("利率 +50bp", "10Y 上行 50bp、ERP 保持不变：只看折现率", 0.5, None, 0.0, None),
                ("ERP 回 35 分位", f"10Y 不动、ERP 回到 35 分位（≈{erp_at_percentile(35.0):.2f}%）", 0.0, 35.0, 0.0, None),
                ("双杀", f"10Y +50bp 且 ERP 回 35 分位（≈{erp_at_percentile(35.0):.2f}%）", 0.5, 35.0, 0.0, None),
                ("EPS −5%", "只砍盈利 5%，利率与溢价都不动", 0.0, None, -0.05, "mult"),
            ]
            _scen_vals = []
            for _lbl, _help, _dt, _pct, _deps, _mode in _scen_defs:
                _tnx_v = float(min(max(default_tnx + _dt, 3.0), 6.5))
                _erp_v = float(min(max(erp_at_percentile(_pct) if _pct is not None else default_erp, -0.5), 3.0))
                _eps_v = float(min(max(default_eps * (1 + _deps) if _mode == "mult" else default_eps, 250.0), 550.0))
                _scen_vals.append((_lbl, _tnx_v, _erp_v, _eps_v, _help))
            _sc_cols = st.columns(4)
            for _i, (_lbl, _tnx_v, _erp_v, _eps_v, _help) in enumerate(_scen_vals):
                if _sc_cols[_i].button(_lbl, key=f"btn_scen_{_i}", help=_help, width="stretch"):
                    st.session_state["whatif_tnx"] = _tnx_v
                    st.session_state["whatif_erp"] = _erp_v
                    st.session_state["whatif_eps"] = _eps_v
                    st.rerun()

            # 当前滑块恰好等于某个预设时给出标签，避免「不知道自己在哪个情景里」
            _cur_tnx = float(st.session_state["whatif_tnx"]) if "whatif_tnx" in st.session_state else default_tnx
            _cur_erp = float(st.session_state["whatif_erp"]) if "whatif_erp" in st.session_state else default_erp
            _cur_eps = float(st.session_state["whatif_eps"]) if "whatif_eps" in st.session_state else default_eps
            _active_scen = next(
                (_lbl for _lbl, _t, _e, _p, _h in _scen_vals
                 if abs(_cur_tnx - _t) < 1e-9 and abs(_cur_erp - _e) < 1e-9 and abs(_cur_eps - _p) < 1e-9),
                "",
            )
            _rc_l, _rc_r = st.columns([3.2, 1.1])
            if _active_scen:
                _rc_l.caption(f"当前情景：**{_active_scen}**（非实时锚，点「↺ 重置」回到实时）")
            if _rc_r.button("↺ 重置为当前值", key="btn_reset_whatif", width="stretch"):
                st.session_state["whatif_tnx"] = default_tnx
                st.session_state["whatif_erp"] = default_erp
                st.session_state["whatif_eps"] = default_eps
                st.rerun()

            sc1, sc2, sc3 = st.columns(3)
            sim_tnx = sc1.slider("假设 10Y 美债收益率 (%)", 3.00, 6.50, step=0.01, key="whatif_tnx")
            sim_erp = sc2.slider("假设目标 ERP 补偿 (%)", -0.50, 3.00, step=0.05, key="whatif_erp")
            sim_eps = sc3.slider("假设 forward EPS ($)", 250.0, 550.0, step=1.0, key="whatif_eps")
            implied_ey = sim_tnx + sim_erp
            implied_pe = 100.0 / implied_ey if implied_ey > 0 else 0
            implied_spx = sim_eps * implied_pe
            upside = ((implied_spx / spx_px) - 1) * 100 if spx_px else 0
            up_color = "#10b981" if upside >= 0 else "#ef4444"

            # 弹性：在当前 E/P 处，每 +10bp 约跌多少（−ΔEY/EY），换算成点数更能直接用
            _el_pct = (0.10 / implied_ey * 100.0) if implied_ey > 0 else 0.0
            _el_pts = -implied_spx * _el_pct / 100.0
            # 变动拆解（乘法口径，ln 可加）：利率/溢价一路、EPS 一路
            _base_ey = (erp + tnx_yield) if (erp is not None and tnx_yield is not None) else implied_ey
            _rate_part = -((implied_ey / _base_ey) - 1.0) * 100.0 if _base_ey else 0.0
            _eps_part = ((sim_eps / default_eps) - 1.0) * 100.0 if default_eps else 0.0

            st.markdown(
                f'<div class="whatif-result mono">'
                f'推演情景：10Y = <b>{sim_tnx:.2f}%</b> · ERP = <b>{sim_erp:+.2f}%</b> · EPS = <b>${sim_eps:.2f}</b>'
                f' &nbsp;→&nbsp; 隐含远期 P/E <b>{implied_pe:.1f}x</b> · 隐含标普点位 <b>{implied_spx:,.0f}</b> '
                f'(<span style="color:{up_color};font-weight:700;">{upside:+.1f}%</span>)'
                f'</div>',
                unsafe_allow_html=True,
            )
            st.caption(
                f"弹性：E/P 每 +10bp ≈ **−{_el_pct:.2f}%**（约 {_el_pts:+,.0f} 点）"
                f" ｜ 本次变动拆解：利率/溢价 **{_rate_part:+.1f}%** ＋ EPS **{_eps_part:+.1f}%**"
            )

        if erp is None:
            erp_sig_txt = "等待标普 500 与 10Y 美债行情加载后生成动态判断。"
        elif erp < 0:
            erp_sig_txt = (
                f"当前 ERP 为 {erp:+.2f}%（负溢价），无风险美债收益率已高于股市盈利收益率，"
                f"估值安全垫归零；10Y 还能上行 {max(0, erp_buffer_bp or 0):.0f}bp 的余地都没有了，"
                "长久期成长股对利率边际变化极度敏感。"
            )
        elif erp_pct is not None and erp_pct <= TH["erp_pct"]["crit"]:
            erp_sig_txt = (
                f"当前 ERP 为 {erp:+.2f}%（历史约 {erp_pct:.0f} 分位，经验锚），已进入赔率极差区；"
                f"10Y 只需再上行 {max(0, erp_buffer_bp or 0):.0f}bp 即转负溢价。"
                "这种环境下上涨必须靠 EPS 上修兑现，不宜加杠杆。"
            )
        elif erp_pct is not None and erp_pct <= TH["erp_pct"]["warn"]:
            erp_sig_txt = (
                f"当前 ERP 为 {erp:+.2f}%（历史约 {erp_pct:.0f} 分位，经验锚），赔率偏薄；"
                f"股市相对美债补偿有限，10Y 上行 {max(0, erp_buffer_bp or 0):.0f}bp 就会压到零。"
            )
        else:
            erp_sig_txt = (
                f"当前 ERP 为 {erp:+.2f}%（历史约 {erp_pct:.0f} 分位，经验锚），安全垫相对充裕，"
                "权益资产对利率波动的容忍度较高，回踩更易吸引配置买盘。"
            )

        st.markdown(
            render_trading_box(
                "衡量买股票相对无风险美债多赚多少风险溢价；ERP 越窄甚至转负，意味着“买债比买股性价比更高”，大盘估值容错率急剧下降。",
                erp_sig_txt,
                sig_erp,
            ),
            unsafe_allow_html=True,
        )

with row1_r:
    with st.container(border=True):
        pe_due = is_admin and freshness["eps"]["is_due"]
        pe_status_txt = "● EPS 待更新" if pe_due else {
            "green": "● 估值合理",
            "yellow": "● 赔率偏薄",
            "red": "● 赔率极差",
        }.get(sig_pe, "● 数据不足")
        pe_status_cls = "pill-red" if pe_due else pill_cls(sig_pe)
        st.markdown(
            render_mod_head(
                "05 / FORWARD VALUATION",
                "S&P 500 远期市盈率 (12M Forward P/E)",
                f"盈利锚：FactSet 12M Fwd EPS ${cfg['forward_eps']:.2f}（更新于 {cfg['eps_updated']}）",
                pe_status_txt,
                pe_status_cls,
            ),
            unsafe_allow_html=True,
        )

        prem_5y = ((fwd_pe / cfg["pe_5y_avg"]) - 1) * 100 if fwd_pe else None
        prem_10y = ((fwd_pe / cfg["pe_10y_avg"]) - 1) * 100 if fwd_pe else None
        st.markdown(
            f'<div class="mini-grid-3">'
            f'<div class="mini-box"><div class="mini-lbl">实时远期 P/E</div>'
            f'<div class="mini-num mono" style="color:#60a5fa;">{f"{fwd_pe:.2f}x" if fwd_pe else "N/A"}</div>'
            f'<div class="mini-note">SPX / Fwd EPS</div></div>'
            f'<div class="mini-box"><div class="mini-lbl">较 5 年均值 ({cfg["pe_5y_avg"]:.1f}x)</div>'
            f'<div class="mini-num mono">{f"{prem_5y:+.1f}%" if prem_5y is not None else "N/A"}</div>'
            f'<div class="mini-note">{"溢价区间" if (prem_5y or 0) > 0 else "折价区间"}</div></div>'
            f'<div class="mini-box"><div class="mini-lbl">较 10 年均值 ({cfg["pe_10y_avg"]:.1f}x)</div>'
            f'<div class="mini-num mono">{f"{prem_10y:+.1f}%" if prem_10y is not None else "N/A"}</div>'
            f'<div class="mini-note">长期中枢锚</div></div>'
            f'</div>',
            unsafe_allow_html=True,
        )

        if fwd_pe:
            bar_color = LEVEL_HEX.get(sig_pe, "#60a5fa")
            fig_pe = go.Figure(
                go.Bar(
                    x=["当前实时 Fwd P/E", "5 年历史均值", "10 年历史均值"],
                    y=[fwd_pe, cfg["pe_5y_avg"], cfg["pe_10y_avg"]],
                    text=[f"{fwd_pe:.2f}x", f"{cfg['pe_5y_avg']:.1f}x", f"{cfg['pe_10y_avg']:.1f}x"],
                    textposition="outside",
                    textfont=dict(color="#f8fafc", size=12, family="JetBrains Mono"),
                    marker=dict(color=[bar_color, "#3b82f6", "#475569"], line=dict(width=0)),
                    width=0.48,
                )
            )
            ymax = max(fwd_pe, cfg["pe_5y_avg"], cfg["pe_10y_avg"]) * 1.22
            fig_pe.update_yaxes(range=[0, ymax])
            apply_terminal_chart_style(fig_pe, height=205, y_title="P/E (x)")
            st.plotly_chart(fig_pe, width="stretch")
        else:
            st.info("等待标普 500 行情加载以计算实时远期市盈率。")

        # P/E 结论锚定 ERP（同一个 E/P 分子），不再独立判断"贵/便宜"，
        # 否则会出现「P/E 低于 10 年均值=折价，可左侧布局」与「ERP 偏薄=易杀估值」同屏打架。
        if fwd_pe is None:
            pe_sig_txt = "等待指数行情加载。"
        elif erp is None:
            pe_sig_txt = (
                f"当前远期 P/E 为 {fwd_pe:.2f}x，但缺少可用的 10Y 无风险利率，"
                "无法折算成相对债券的赔率；此卡不单独给出贵/便宜结论。"
            )
        elif erp_pct is not None and erp_pct <= TH["erp_pct"]["crit"]:
            pe_sig_txt = (
                f"{fwd_pe:.2f}x 相对 10 年均值 {cfg['pe_10y_avg']:.1f}x 看似折价，"
                f"但 E/P 只比 10Y 高 {erp:+.2f}%（历史 {erp_pct:.0f} 分位）——"
                "折价来自 EPS 上修而非安全边际，不能当作左侧布局理由。"
            )
        elif erp_pct is not None and erp_pct <= TH["erp_pct"]["warn"]:
            pe_sig_txt = (
                f"当前远期 P/E 为 {fwd_pe:.2f}x，相对自身历史（10 年均值 {cfg['pe_10y_avg']:.1f}x）偏便宜，"
                f"但相对债券仅剩 {erp:+.2f}% 补偿（{erp_pct:.0f} 分位）；"
                "赔率偏薄，向上空间要靠 EPS 继续上修来兑现。"
            )
        else:
            pe_sig_txt = (
                f"当前远期 P/E 为 {fwd_pe:.2f}x，且 E/P 对 10Y 仍有 {erp:+.2f}% 补偿（{erp_pct:.0f} 分位），"
                "相对自身历史与相对债券两个口径一致偏松，估值不构成主要风险。"
            )

        st.markdown(
            render_trading_box(
                "衡量市场愿为未来 12 个月盈利支付的倍数。注意：只看「比过去贵还是便宜」会系统性偏宽松——"
                "估值真正该比的是无风险利率，所以这里与 ERP 同源判定。",
                pe_sig_txt,
                sig_pe,
            ),
            unsafe_allow_html=True,
        )

# =========================================================
# 10. 第二行：模块 2（信用利差 OAS） & 模块 3（全自动市场广度）
# =========================================================
row2_l, row2_r = st.columns([1.22, 1], gap="medium")

with row2_l:
    with st.container(border=True):
        oas_pill_txt = {
            "green": "● 信用宽松",
            "yellow": "● 温和警戒",
            "red": "● 信用紧缩预警",
        }.get(sig_oas, "● 数据不足")
        st.markdown(
            render_mod_head(
                "02 / CREDIT SPREADS · AUTO FRED ARCHIVE",
                "CDS 平替：ICE BofA 高收益债 / 投资级信用利差 (OAS)",
                f"FRED 官方 T+1 日更并归档 · 最新日期 {hy_dt or 'N/A'}",
                oas_pill_txt,
                pill_cls(sig_oas),
            ),
            unsafe_allow_html=True,
        )

        if not fred_df.empty and "HY_OAS" in fred_df.columns:
            hy_series = fred_df["HY_OAS"].dropna() * 100.0
            ig_series = fred_df["IG_OAS"].dropna() * 100.0 if "IG_OAS" in fred_df.columns else pd.Series(dtype=float)
            pct_rank = (hy_series <= hy_series.iloc[-1]).mean() * 100.0

            st.markdown(
                f'<div class="mini-grid-3">'
                f'<div class="mini-box"><div class="mini-lbl">HY OAS 高收益债利差</div>'
                f'<div class="mini-num mono" style="color:#f59e0b;">{hy_series.iloc[-1]:.0f} bps</div>'
                f'<div class="mini-note">归档区间分位 {pct_rank:.0f}%</div></div>'
                f'<div class="mini-box"><div class="mini-lbl">IG OAS 投资级利差（科技发债代理）</div>'
                f'<div class="mini-num mono" style="color:#38bdf8;">{f"{ig_series.iloc[-1]:.0f} bps" if not ig_series.empty else "N/A"}</div>'
                f'<div class="mini-note">{"Δ20d " + f"{ig_d20:+.0f}bp" if ig_d20 is not None else "蓝筹融资成本"}'
                f'{" · 分位 " + f"{ig_pct_rank:.0f}%" if ig_pct_rank is not None else ""}</div></div>'
                f'<div class="mini-box"><div class="mini-lbl">CCC 尾部垃圾债利差</div>'
                f'<div class="mini-num mono" style="color:#f87171;">{f"{ccc_oas*100:.0f} bps" if ccc_oas is not None else "N/A"}</div>'
                f'<div class="mini-note">衰退风险先行金丝雀</div></div>'
                f'</div>',
                unsafe_allow_html=True,
            )

            fig_oas = go.Figure()
            fig_oas.add_trace(
                go.Scatter(
                    x=hy_series.index, y=hy_series.values, name="HY OAS (bps)",
                    line=dict(color="#f59e0b", width=2.2),
                    fill="tozeroy", fillcolor="rgba(245, 158, 11, 0.10)",
                )
            )
            if not ig_series.empty:
                fig_oas.add_trace(
                    go.Scatter(
                        x=ig_series.index, y=ig_series.values, name="IG OAS (bps)",
                        line=dict(color="#38bdf8", width=1.8),
                    )
                )
            fig_oas.add_hline(y=450, line_dash="dash", line_color="#ef4444", annotation_text="压力线 450 bps", annotation_font_color="#f87171")
            apply_terminal_chart_style(fig_oas, height=230, y_title="bps")
            st.plotly_chart(fig_oas, width="stretch")
        else:
            st.warning("尚未获取到 FRED OAS 数据，请检查云端 Secrets 中的 `FRED_API_KEY`。")

        _d20_note = f"，近 20 日变化 {hy_d20:+.0f} bps" if hy_d20 is not None else ""
        _pct_note = f"（{_arch_label}分位 {hy_pct_rank:.0f}%）" if hy_pct_rank is not None else ""
        if sig_oas == "unknown" or hy_bps is None:
            oas_sig_txt = "等待 FRED 信用利差数据加载。"
        elif sig_oas == "red":
            if hy_bps >= TH["hy_oas"]["crit"]:
                oas_sig_txt = (
                    f"当前 HY OAS 已突破 {hy_bps:.0f} bps 高压区（压力线 {TH['hy_oas']['crit']:.0f} bps）{_d20_note}，"
                    "企业再融资承压、信用违约预期升温；防守优先，网格降密度并回避高杠杆小盘股。"
                )
            else:
                oas_sig_txt = (
                    f"当前 HY OAS 水平虽为 {hy_bps:.0f} bps，但近 20 日快速走阔 {hy_d20:+.0f} bps"
                    f"（已触及 +{TH['hy_d20']['crit']:.0f} bps 动量红线）{_pct_note}；"
                    "信用利差加速恶化往往领先股市下跌 2–6 周，须立刻收紧风险预算。"
                )
        elif sig_oas == "yellow":
            if hy_bps >= TH["hy_oas"]["warn"]:
                oas_sig_txt = (
                    f"当前 HY OAS 升至 {hy_bps:.0f} bps（警戒区间 {_pct_note}{_d20_note}），"
                    f"需紧盯 CCC 尾部利差是否同步走阔，若继续突破 {TH['hy_oas']['crit']:.0f} bps 应果断降低高贝塔仓位。"
                )
            elif hy_d20 is not None and hy_d20 >= TH["hy_d20"]["warn"]:
                oas_sig_txt = (
                    f"当前 HY OAS 为 {hy_bps:.0f} bps，但近 20 日走阔 {hy_d20:+.0f} bps（接近 +{TH['hy_d20']['crit']:.0f} bps 动量警戒线），"
                    "信用边际正在转紧，暂不宜激进加仓。"
                )
            else:
                oas_sig_txt = (
                    f"当前 HY OAS 为 {hy_bps:.0f} bps，绝对值虽未破 {TH['hy_oas']['warn']:.0f} bps，"
                    f"但已处于{_arch_label} {hy_pct_rank:.0f}% 相对高位{_d20_note}，由绿降黄提醒留意边际变化。"
                )
        else:
            oas_sig_txt = (
                f"当前 HY OAS 仅 {hy_bps:.0f} bps{_pct_note}{_d20_note}，远低于 {TH['hy_oas']['crit']:.0f} bps 压力线，"
                "债券市场未定价流动性危机或衰退；此时股市回调多属技术洗盘，可维持底仓正常做 T。"
            )

        st.markdown(
            render_trading_box(
                "债券市场是更聪明的“先知”：只要信用利差不飙升，美股很难走出系统性流动性崩盘；反之若股市横盘而 HY/CCC 利差悄然走阔，往往是重大风险前兆。",
                oas_sig_txt,
                sig_oas,
            ),
            unsafe_allow_html=True,
        )

with row2_r:
    with st.container(border=True):
        brd_pill_txt = {
            "green": "● 广度健康",
            "yellow": "● 结构分化",
            "red": "● 广度转弱/冰点",
        }.get(sig_brd, "● 样本不足 / 置灰")
        st.markdown(
            render_mod_head(
                "03 / MARKET BREADTH · AUTO DAILY 06:30",
                "市场广度 (标普 500 均线占比 + RSP/SPY)",
                f"数据 as-of {cfg.get('breadth_as_of', cfg['breadth_updated'])} · "
                f"自算于 {cfg.get('breadth_updated_ts', '-')} · "
                f"样本 {cfg.get('breadth_sample_size', '-')}（{cfg.get('breadth_missing', '-')}）",
                brd_pill_txt,
                pill_cls(sig_brd),
            ),
            unsafe_allow_html=True,
        )

        c50 = LEVEL_HEX[grade_low_bad(s5fi, "s5fi")]
        c200 = LEVEL_HEX[grade_low_bad(s5th, "s5th")]
        _s5fi_disp = f"{s5fi:.2f}%" if s5fi is not None else (f"{s5fi_raw:.2f}% (样本不足)" if s5fi_raw is not None else "N/A")
        _s5th_disp = f"{s5th:.2f}%" if s5th is not None else (f"{s5th_raw:.2f}% (样本不足)" if s5th_raw is not None else "N/A")
        _s5fi_w = min(max(s5fi or 0.0, 0.0), 100.0)
        _s5th_w = min(max(s5th or 0.0, 0.0), 100.0)
        st.markdown(
            f'<div class="prog-row">'
            f'<div class="prog-head"><span><b>$S5FI</b> 站上 50 日均线比例（中短期动能）</span><span class="mono" style="color:{c50};font-weight:700;">{_s5fi_disp}</span></div>'
            f'<div class="prog-track"><div class="prog-fill" style="width:{_s5fi_w:.1f}%;background:{c50};"></div></div>'
            f'</div>'
            f'<div class="prog-row">'
            f'<div class="prog-head"><span><b>$S5TH</b> 站上 200 日均线比例（长期牛熊线）</span><span class="mono" style="color:{c200};font-weight:700;">{_s5th_disp}</span></div>'
            f'<div class="prog-track"><div class="prog-fill" style="width:{_s5th_w:.1f}%;background:{c200};"></div></div>'
            f'</div>',
            unsafe_allow_html=True,
        )

        rsp_above_ma20 = None
        if "RSP" in hist_map and "SPY" in hist_map:
            rsp_df = hist_map["RSP"].set_index("date")["close"]
            spy_df = hist_map["SPY"].set_index("date")["close"]
            ratio_df = (rsp_df / spy_df).dropna()
            if not ratio_df.empty:
                ma20 = ratio_df.rolling(20).mean()
                if not pd.isna(ma20.iloc[-1]):
                    rsp_above_ma20 = float(ratio_df.iloc[-1]) >= float(ma20.iloc[-1])
                fig_br = go.Figure()
                fig_br.add_trace(
                    go.Scatter(
                        x=ratio_df.index, y=ratio_df.values, name="RSP / SPY 等权比值",
                        line=dict(color="#10b981", width=2.2),
                        fill="tozeroy", fillcolor="rgba(16, 185, 129, 0.10)",
                    )
                )
                fig_br.add_trace(
                    go.Scatter(
                        x=ma20.index, y=ma20.values, name="20 日均线",
                        line=dict(color="#94a3b8", width=1.4, dash="dot"),
                    )
                )
                apply_terminal_chart_style(fig_br, height=200, y_title="RSP/SPY")
                st.plotly_chart(fig_br, width="stretch")
        else:
            st.info("未获取到 RSP / SPY 历史序列。")

        # 判据用 TH 单一真源；样本未达 90% 或缺失时明确提示置灰
        if s5fi is None or s5th is None:
            brd_sig_txt = (
                f"当前广度样本为「{cfg.get('breadth_sample_size', '未记录')}」，未满足 90% 有效覆盖门槛或数据缺失，"
                "已自动置灰并退出趋势层投票；请先运行每日广度自算任务。"
            )
        else:
            _s5fi_v, _s5th_v = s5fi, s5th
            if _s5fi_v < 25:
                brd_sig_txt = (
                    f"$S5FI 已跌至 {_s5fi_v:.1f}% 极端冰点区，市场出现无差别超卖；"
                    "历史上该区域常孕育高赔率左侧反弹，网格可在此加密而非降密度。"
                )
            elif _s5fi_v >= TH["s5fi"]["warn"] and _s5th_v >= TH["s5th"]["warn"]:
                extra = (
                    "且 RSP/SPY 位于 20 日均线上方，资金正向中小盘健康扩散。"
                    if (rsp_spy_dev_pct or 0) > TH["rsp_spy"]["warn"]
                    else "但 RSP/SPY 仍在 20 日均线下方，需留意行情重新缩回少数权重。"
                )
                brd_sig_txt = (
                    f"50/200 日线广度均过 {TH['s5fi']['warn']:.0f}%"
                    f"（{_s5fi_v:.1f}% / {_s5th_v:.1f}%），多头基础扎实，{extra}"
                )
            elif _s5th_v < TH["s5th"]["crit"]:
                brd_sig_txt = (
                    f"长期广度已转弱（200日线仅 {_s5th_v:.1f}%），即使 50 日线还在 {_s5fi_v:.1f}%，"
                    "也说明多数个股已跌破长期趋势线——这是分化后期的典型形态，减密度优先。"
                )
            else:
                brd_sig_txt = (
                    f"当前广度处于中性分化期（50日 {_s5fi_v:.1f}% / 200日 {_s5th_v:.1f}%），"
                    "需严防“指数虚强、个股走弱”的顶背离，选股上向强趋势板块聚焦。"
                )

        if div_signals:
            brd_sig_txt += " ｜ 已检出：" + "；".join(div_signals) + "。"

        st.markdown(
            render_trading_box(
                "检验牛市是“百花齐放”还是“巨头独舞”：指数新高而广度/等权下行是见顶或轮动预警；"
                "$S5FI 跌破 20% 是经典的恐慌抄底窗口，RSP/SPY 上行代表资金扩散。",
                brd_sig_txt,
                sig_brd,
            ),
            unsafe_allow_html=True,
        )

# =========================================================
# 11. 第三行：模块 4（看汇做商：黄金与港股跨资产雷达） & 模块 6（AAII 情绪）
# =========================================================
row3_l, row3_r = st.columns([1.22, 1], gap="medium")

with row3_l:
    with st.container(border=True):
        # 黄金「过热」是动作灯不是风险灯：模块 pill 只把它降为 caution（黄），不把整卡染红
        _gold_pill_lv = "yellow" if level_gold == "red" else level_gold
        _fx_worst = worst_of(_gold_pill_lv, level_hk)
        _fx_pill_txt = f"🥇 {gold_stage}  |  🇭🇰 {hk_stage}"
        st.markdown(
            render_mod_head(
                "04 / CROSS-ASSET FX · 看汇做商（不参与美股三层投票）",
                "美元总闸门与跨资产雷达 (黄金 GLD & 港股/中概 KWEB·HSI)",
                "信用闸门复用 HY_OAS · 新增 DXY / GLD / CNH / KWEB/SPY · 状态灯独立判定",
                _fx_pill_txt,
                pill_cls(_fx_worst),
            ),
            unsafe_allow_html=True,
        )

        _dxy_lbl = "广义美元 (FRED)" if dxy_is_broad else "美元指数 (DXY)"
        _dxy_col = "#f87171" if (dxy_dev20 is not None and dxy_dev20 > 0) else "#34d399"
        _gld_col = LEVEL_HEX.get(level_gold, "#64748b")
        _cnh_col = "#f87171" if (cnh_dev20 is not None and cnh_dev20 > 0) else "#34d399"
        _kw_col = "#34d399" if (kweb_spy_dev20 is not None and kweb_spy_dev20 > 0) else "#f59e0b"

        st.markdown(
            f'<div class="mini-grid-4">'
            f'<div class="mini-box"><div class="mini-lbl">{_dxy_lbl}</div>'
            f'<div class="mini-num mono" style="color:{_dxy_col};">{f"{dxy_px:.2f}" if dxy_px is not None else "N/A"}</div>'
            f'<div class="mini-note">20MA {f"{dxy_dev20:+.1f}%" if dxy_dev20 is not None else "N/A"}'
            f' · 50MA {f"{dxy_dev50:+.1f}%" if dxy_dev50 is not None else "N/A"}</div></div>'

            f'<div class="mini-box"><div class="mini-lbl">🥇 黄金 (GLD)</div>'
            f'<div class="mini-num mono" style="color:{_gld_col};">{f"${gld_px:.2f}" if gld_px is not None else "N/A"}</div>'
            f'<div class="mini-note">50MA {f"{gld_dev50:+.1f}%" if gld_dev50 is not None else "N/A"}'
            f' · 200MA {f"{gld_dev200:+.1f}%" if gld_dev200 is not None else "N/A"}</div></div>'

            f'<div class="mini-box"><div class="mini-lbl">💱 离岸人民币 (CNH)</div>'
            f'<div class="mini-num mono" style="color:{_cnh_col};">{f"{cnh_px:.4f}" if cnh_px is not None else "N/A"}</div>'
            f'<div class="mini-note">20MA {f"{cnh_dev20:+.2f}%" if cnh_dev20 is not None else "N/A"}'
            f' · Δ20d {f"{cnh_d20_pct:+.1f}%" if cnh_d20_pct is not None else "N/A"}</div></div>'

            f'<div class="mini-box"><div class="mini-lbl">🇭🇰 中概/港资 KWEB/SPY</div>'
            f'<div class="mini-num mono" style="color:{_kw_col};">{f"{kweb_spy_dev20:+.1f}%" if kweb_spy_dev20 is not None else "N/A"}</div>'
            f'<div class="mini-note">20MA 偏离 · KWEB=在美中概互联网 · HSI {f"{hsi_px:,.0f}" if hsi_px is not None else "N/A"}'
            f' ({f"{hsi_chg:+.1f}%" if hsi_px is not None else "—"})</div></div>'
            f'</div>',
            unsafe_allow_html=True,
        )

        if hkd_weak_alert:
            st.markdown(
                f'<div class="div-alert" style="margin-top:0;margin-bottom:8px;">'
                f'<span class="da-tag">港元弱方提示</span>'
                f'<span>USD/HKD 报 {hkd_px:.4f}（贴近 7.85 弱方兑换保证），金管局存在收水抽流动性风险。</span>'
                f'</div>',
                unsafe_allow_html=True,
            )

        tab_hk, tab_gold, tab_dxy = st.tabs(["🇭🇰 KWEB / SPY 中概相对度", "🥇 GLD vs 50/200MA", "💵 美元指数 DXY"])

        with tab_hk:
            if kweb_spy_df is not None and not kweb_spy_df.empty:
                fig_ks = go.Figure()
                fig_ks.add_trace(
                    go.Scatter(
                        x=kweb_spy_df.index, y=kweb_spy_df.values, name="KWEB / SPY",
                        line=dict(color="#38bdf8", width=2.1),
                        fill="tozeroy", fillcolor="rgba(56, 189, 248, 0.10)",
                    )
                )
                if kweb_spy_ma20 is not None:
                    fig_ks.add_trace(
                        go.Scatter(
                            x=kweb_spy_ma20.index, y=kweb_spy_ma20.values, name="20 日均线",
                            line=dict(color="#94a3b8", width=1.4, dash="dot"),
                        )
                    )
                apply_terminal_chart_style(fig_ks, height=195, y_title="KWEB/SPY")
                st.plotly_chart(fig_ks, width="stretch")
            else:
                st.info("未获取到 KWEB / SPY 历史序列。")

        with tab_gold:
            if gld_series is not None and not gld_series.empty:
                fig_gld = go.Figure()
                fig_gld.add_trace(
                    go.Scatter(
                        x=gld_series.index, y=gld_series.values, name="GLD ($)",
                        line=dict(color="#f59e0b", width=2.1),
                        fill="tozeroy", fillcolor="rgba(245, 158, 11, 0.10)",
                    )
                )
                if len(gld_series) >= 50:
                    fig_gld.add_trace(
                        go.Scatter(
                            x=gld_series.index, y=gld_series.rolling(50).mean().values, name="50MA",
                            line=dict(color="#38bdf8", width=1.4, dash="dot"),
                        )
                    )
                if len(gld_series) >= 200:
                    fig_gld.add_trace(
                        go.Scatter(
                            x=gld_series.index, y=gld_series.rolling(200).mean().values, name="200MA",
                            line=dict(color="#ef4444", width=1.3, dash="dash"),
                        )
                    )
                apply_terminal_chart_style(fig_gld, height=195, y_title="GLD ($)")
                st.plotly_chart(fig_gld, width="stretch")
            else:
                st.info("未获取到 GLD 历史序列。")

        with tab_dxy:
            if dxy_series is not None and not dxy_series.empty:
                fig_dxy = go.Figure()
                fig_dxy.add_trace(
                    go.Scatter(
                        x=dxy_series.index, y=dxy_series.values, name=_dxy_lbl,
                        line=dict(color="#a855f7", width=2.1),
                        fill="tozeroy", fillcolor="rgba(168, 85, 247, 0.10)",
                    )
                )
                if len(dxy_series) >= 20:
                    fig_dxy.add_trace(
                        go.Scatter(
                            x=dxy_series.index, y=dxy_series.rolling(20).mean().values, name="20MA",
                            line=dict(color="#94a3b8", width=1.4, dash="dot"),
                        )
                    )
                if len(dxy_series) >= 50:
                    fig_dxy.add_trace(
                        go.Scatter(
                            x=dxy_series.index, y=dxy_series.rolling(50).mean().values, name="50MA",
                            line=dict(color="#f59e0b", width=1.3, dash="dash"),
                        )
                    )
                apply_terminal_chart_style(fig_dxy, height=195, y_title="USD")
                st.plotly_chart(fig_dxy, width="stretch")
            else:
                st.info("未获取到美元指数历史序列。")

        # 黄金与港股独立信号文案
        if level_gold == "red":
            _g_txt = (
                f"🥇 <b>黄金（过热警惕）</b>：GLD 高于 200MA 达 {gld_dev200:+.1f}%（>{GOLD_OVERHEAT_DEV200:.0f}% 为趋势拉伸，"
                f"非 risk-off 信号），筹码偏拥挤，禁加杠杆追高。"
            )
        elif level_gold == "green":
            _g_txt = f"🥇 <b>黄金（右侧转强）</b>：美元跌破 20MA（{dxy_dev20:+.1f}%）且 GLD 站稳 50MA（{gld_dev50:+.1f}%），流动性拐点初现。"
        elif level_gold == "yellow":
            _g_txt = f"🥇 <b>黄金（逆风观望）</b>：美元仍在 20MA 上方或金价未稳 50MA，执行「别急」纪律，等美元见顶。"
        else:
            _g_txt = "🥇 <b>黄金</b>：等待 DXY / GLD 行情加载。"

        if level_hk == "red":
            if cnh_dev20 >= CNH_WEAK_DEV20:
                _h_why = f"CNH 站上 20MA 达 {cnh_dev20:+.2f}%（≥{CNH_WEAK_DEV20:.1f}%）"
            else:
                _h_why = f"美国信用压力确认且人民币走弱（CNH 20MA {cnh_dev20:+.2f}%）"
            _h_txt = f"🇭🇰 <b>港股（离岸失血）</b>：{_h_why}，外资抽水期切忌接飞刀。"
        elif level_hk == "green":
            _h_txt = f"🇭🇰 <b>港股（资金回流）</b>：美元走弱 + CNH 企稳（{cnh_dev20:+.2f}%）+ KWEB/SPY 站上 20MA（{kweb_spy_dev20:+.1f}%），三重共振可上仓位。"
        elif level_hk == "yellow":
            _h_txt = f"🇭🇰 <b>港股（底部蓄势）</b>：汇率或相对强度尚未共振（KWEB/SPY 偏离 20MA {kweb_spy_dev20:+.1f}%），适合小仓位定投吃股息。"
        else:
            _h_txt = "🇭🇰 <b>港股</b>：等待 CNH / KWEB 行情加载。"

        st.markdown(
            render_trading_box(
                "黄金与港股本质是美元信用的镜像：美元强势与美元荒压制两者估值，唯有美元拐头叠加汇率/相对强度站上 20MA，才进入高胜率右侧窗口。",
                f"{_g_txt}<br>{_h_txt}",
                _fx_worst,
            ),
            unsafe_allow_html=True,
        )

with row3_r:
    with st.container(border=True):
        aaii_due = is_admin and freshness["aaii"]["is_due"]
        aaii_pill_txt = "● 已到期需更新" if aaii_due else {
            "green": "● 情绪健康",
            "yellow": "● 情绪偏热",
            "red": "● 情绪过热",
        }.get(sig_aaii, "● 已过期 / 置灰")
        aaii_pill_cls = "pill-red" if aaii_due else pill_cls(sig_aaii)
        st.markdown(
            render_mod_head(
                "06 / RETAIL SENTIMENT · CONTRARIAN",
                "AAII 个人投资者情绪调查 (逆向温度计)",
                f"每周四更新 · 当前基准 {cfg['aaii_updated']} · 历史均值多空差 +6.5%",
                aaii_pill_txt,
                aaii_pill_cls,
            ),
            unsafe_allow_html=True,
        )

        # 逆向指标的正确语义：
        #   极冷（<= -25）是买点，用绿色；偏热/过热才降档。色块与信号灯同源，不再自相矛盾。
        if aaii_spread <= TH["aaii"]["low"]:
            sp_col = "#10b981"
            _sp_label = "极冷 · 逆向买点"
        elif aaii_spread >= TH["aaii"]["crit"]:
            sp_col = "#ef4444"
            _sp_label = "过热 · 逆向警示"
        elif aaii_spread >= TH["aaii"]["warn"]:
            sp_col = "#f59e0b"
            _sp_label = "偏热"
        else:
            sp_col = "#f8fafc"
            _sp_label = "中性区间"
        st.markdown(
            f'<div class="mini-grid-3">'
            f'<div class="mini-box"><div class="mini-lbl">看涨 Bullish</div>'
            f'<div class="mini-num mono" style="color:#10b981;">{cfg["aaii_bullish"]:.1f}%</div>'
            f'<div class="mini-note">历史均值 37.5%</div></div>'
            f'<div class="mini-box"><div class="mini-lbl">看跌 Bearish</div>'
            f'<div class="mini-num mono" style="color:#ef4444;">{cfg["aaii_bearish"]:.1f}%</div>'
            f'<div class="mini-note">历史均值 31.0%</div></div>'
            f'<div class="mini-box"><div class="mini-lbl">多空差 Bull−Bear</div>'
            f'<div class="mini-num mono" style="color:{sp_col};">{aaii_spread:+.1f} pp</div>'
            f'<div class="mini-note">{_sp_label} · 过热 &gt;+{TH["aaii"]["crit"]:.0f} / 极冷 &lt;{TH["aaii"]["low"]:.0f}</div></div>'
            f'</div>'
            f'<div class="aaii-stack">'
            f'<div style="width:{cfg["aaii_bullish"]}%;background:#10b981;" title="Bullish"></div>'
            f'<div style="width:{cfg["aaii_neutral"]}%;background:#475569;" title="Neutral"></div>'
            f'<div style="width:{cfg["aaii_bearish"]}%;background:#ef4444;" title="Bearish"></div>'
            f'</div>',
            unsafe_allow_html=True,
        )

        fig_aaii = go.Figure(
            go.Bar(
                x=["看涨 Bullish", "中性 Neutral", "看跌 Bearish"],
                y=[cfg["aaii_bullish"], cfg["aaii_neutral"], cfg["aaii_bearish"]],
                text=[f"{cfg['aaii_bullish']:.1f}%", f"{cfg['aaii_neutral']:.1f}%", f"{cfg['aaii_bearish']:.1f}%"],
                textposition="outside",
                textfont=dict(color="#f8fafc", size=12, family="JetBrains Mono"),
                marker_color=["#10b981", "#64748b", "#ef4444"],
                width=0.45,
            )
        )
        fig_aaii.add_hline(y=37.5, line_dash="dot", line_color="#94a3b8", annotation_text="看涨历史均值 37.5%", annotation_font_color="#cbd5e1")
        fig_aaii.update_yaxes(range=[0, max(cfg["aaii_bullish"], cfg["aaii_neutral"], cfg["aaii_bearish"], 45) * 1.25])
        apply_terminal_chart_style(fig_aaii, height=175, y_title="%")
        st.plotly_chart(fig_aaii, width="stretch")

        _bull, _bear, _neut = (
            float(cfg["aaii_bullish"]), float(cfg["aaii_bearish"]), float(cfg["aaii_neutral"])
        )
        if aaii_spread >= TH["aaii"]["crit"]:
            aaii_sig_txt = (
                f"多空差 {aaii_spread:+.1f}pp，散户一致看涨的拥挤度已到过热区；"
                "逆向视角提示短期易现震荡洗盘，切忌在情绪高潮期追涨。"
            )
        elif aaii_spread <= TH["aaii"]["low"]:
            aaii_sig_txt = (
                f"多空差深跌至 {aaii_spread:+.1f}pp，散户极度悲观；"
                "这是经典逆向买点区，历史上多对应中短期阶段性底部——"
                "但只在信用利差没有同步走阔时才成立（见信用与压力层）。"
            )
        elif aaii_spread >= TH["aaii"]["warn"]:
            aaii_sig_txt = (
                f"多空差 {aaii_spread:+.1f}pp，情绪偏热但未到极端；"
                "可减短线多头、不必动中长期仓位。"
            )
        else:
            aaii_sig_txt = (
                f"当前多空差 {aaii_spread:+.1f}pp（看涨 {_bull:.1f}% / 看跌 {_bear:.1f}%），"
                f"处于中性区间，不构成逆向阻力。"
                + (
                    f" 值得注意：中性项仅 {_neut:.1f}%（历史均值约 31%），说明情绪在极化而非单向看多。"
                    if _neut < 26 else ""
                )
            )

        st.markdown(
            render_trading_box(
                "散户逆向指标：顶部集体亢奋（>+30pp）、底部集体绝望（<-25pp）；"
                "日常中性区间参考权重低，只有触及极值才值得动作。"
                "注意它是滞后指标，不能单独用来择时。",
                aaii_sig_txt,
                sig_aaii,
            ),
            unsafe_allow_html=True,
        )

# =========================================================
# 12. 第四行：模块 7（CTA 系统化资金跟踪）
# =========================================================
with st.container(border=True):
    cta_due = is_admin and freshness["cta"]["is_due"]
    # 信号只由「SPX 距触发位距离」决定；仓位分位仅作背景参考（周更手填，易过时）
    _dist_to_neutral = ((float(cfg["cta_neutral_lvl"]) / spx_px - 1) * 100) if spx_px else None
    _dist_to_sell = ((float(cfg["cta_sell_lvl"]) / spx_px - 1) * 100) if spx_px else None
    if cta_due:
        cta_pill_txt = "● 触发位待更新"
    elif sig_cta == "red":
        cta_pill_txt = "● 已破减仓位 · 机械卖盘"
    elif sig_cta == "green":
        cta_pill_txt = "● 已站上反转位 · 空头回补"
    elif sig_cta == "yellow":
        cta_pill_txt = "● 窄走廊 · 双向不对称"
    else:
        cta_pill_txt = "● 数据不足"
    cta_pill_cls = "pill-red" if cta_due else pill_cls(sig_cta)
    st.markdown(
        render_mod_head(
            "07 / SYSTEMATIC CTA FLOWS · DBMF AUTO + GS LEVELS",
            "CTA 系统化趋势资金跟踪 (仓位仪表盘仅背景参考 + DBMF 趋势 + 触发位距离)",
            f"DBMF 行情实时更新 · 高盛触发点位校准于 {cfg['cta_updated']}（周更手填）",
            cta_pill_txt,
            cta_pill_cls,
        ),
        unsafe_allow_html=True,
    )

    c_g, c_chart, c_tbl = st.columns([0.85, 1.35, 1.15], gap="medium")

    with c_g:
        # 仪表盘保留作为「机构拥挤度」的背景参考，不参与任何评分
        gauge_color = "#10b981" if cfg["cta_exposure_pct"] <= 35 else ("#f59e0b" if cfg["cta_exposure_pct"] <= 75 else "#ef4444")
        fig_gauge = go.Figure(
            go.Indicator(
                mode="gauge+number",
                value=cfg["cta_exposure_pct"],
                number={"suffix": "%", "font": {"size": 30, "color": "#f8fafc", "family": "JetBrains Mono"}},
                title={"text": "CTA 仓位分位（背景参考）", "font": {"size": 12, "color": "#cbd5e1"}},
                gauge={
                    "axis": {"range": [0, 100], "tickwidth": 1, "tickcolor": "#475569", "tickfont": {"size": 10, "color": "#94a3b8"}},
                    "bar": {"color": gauge_color, "thickness": 0.32},
                    "bgcolor": "rgba(148,163,184,0.08)",
                    "borderwidth": 0,
                    "steps": [
                        {"range": [0, 35], "color": "rgba(16, 185, 129, 0.14)"},
                        {"range": [35, 75], "color": "rgba(245, 158, 11, 0.14)"},
                        {"range": [75, 100], "color": "rgba(239, 68, 68, 0.16)"},
                    ],
                },
            )
        )
        fig_gauge.update_layout(paper_bgcolor="rgba(0,0,0,0)", height=225, margin=dict(l=14, r=14, t=30, b=8))
        st.plotly_chart(fig_gauge, width="stretch")

    with c_chart:
        if "DBMF" in hist_map:
            dbmf_df = hist_map["DBMF"].set_index("date")["close"]
            dbmf_ma20 = dbmf_df.rolling(20).mean()
            fig_cta = go.Figure()
            fig_cta.add_trace(
                go.Scatter(
                    x=dbmf_df.index, y=dbmf_df.values, name="DBMF 收盘价 (CTA 代理)",
                    line=dict(color="#a855f7", width=2.2),
                    fill="tozeroy", fillcolor="rgba(168, 85, 247, 0.10)",
                )
            )
            fig_cta.add_trace(
                go.Scatter(
                    x=dbmf_ma20.index, y=dbmf_ma20.values, name="20 日均线",
                    line=dict(color="#94a3b8", width=1.4, dash="dot"),
                )
            )
            apply_terminal_chart_style(fig_cta, height=225, y_title="DBMF ($)")
            st.plotly_chart(fig_cta, width="stretch")
        else:
            st.info("未获取到 DBMF 历史行情。")

    with c_tbl:
        if spx_px:
            rows_cta = [
                ("🟢 短期反转 / 追买位", cfg["cta_neutral_lvl"], "#10b981"),
                ("🟡 长期防守 / 减仓位", cfg["cta_sell_lvl"], "#f59e0b"),
                ("🔴 深跌止损 / 急抛位", cfg["cta_heavy_sell_lvl"], "#ef4444"),
            ]
            tr_html = []
            for label, lvl, col in rows_cta:
                diff_pts = lvl - spx_px
                diff_pct = (lvl / spx_px - 1) * 100.0
                pct_col = "#10b981" if diff_pct > 0 else "#f87171"
                tr_html.append(
                    f'<tr>'
                    f'<td style="font-weight:600;">{label}</td>'
                    f'<td class="mono" style="font-weight:700;color:{col};">{lvl:,.0f}</td>'
                    f'<td class="mono" style="color:{pct_col};font-weight:700;">{diff_pct:+.2f}% '
                    f'<span style="color:#94a3b8;font-weight:400;">({diff_pts:+.0f})</span></td>'
                    f'</tr>'
                )
            st.markdown(
                f'<div style="font-size:0.74rem;color:#cbd5e1;margin-bottom:4px;">'
                f'当前标普 500：<b class="mono" style="color:#f8fafc;">{spx_px:,.2f}</b> · 触发距离实时重算</div>'
                f'<table class="cta-table">'
                f'<thead><tr><th>触发档位</th><th>SPX 阈值</th><th>距现价缓冲</th></tr></thead>'
                f'<tbody>{"".join(tr_html)}</tbody>'
                f'</table>',
                unsafe_allow_html=True,
            )
        else:
            st.info("等待 S&P 500 现价以计算触发点位安全缓冲。")

    # 判定严格只看「SPX 现价与触发位的直接比较」（避免带符号百分比判断写反）
    _exp_bg = f"（背景：手填仓位分位 {cfg['cta_exposure_pct']:.0f}%，{cfg['cta_updated']} 更新，仅作拥挤度参考）"
    _sell_lvl = float(cfg["cta_sell_lvl"])
    _neut_lvl = float(cfg["cta_neutral_lvl"])
    if spx_px is None:
        cta_sig_txt = "等待 S&P 500 现价以判定 CTA 触发位距离。"
    elif spx_px <= _sell_lvl:
        _below_pct = (1.0 - spx_px / _sell_lvl) * 100.0
        cta_sig_txt = (
            f"标普现价 {spx_px:,.0f} 已跌破减仓位 {_sell_lvl:,.0f}"
            f"（低于 {_below_pct:.2f}%），系统化趋势卖盘正处释放阶段；"
            "切忌接飞刀，等抛压出清或波动率回落再动手。" + _exp_bg
        )
    elif spx_px >= _neut_lvl:
        _above_pct = (spx_px / _neut_lvl - 1.0) * 100.0
        _buf_sell_pct = (spx_px / _sell_lvl - 1.0) * 100.0
        cta_sig_txt = (
            f"标普现价 {spx_px:,.0f} 已站上反转位 {_neut_lvl:,.0f}"
            f"（高出 {_above_pct:.2f}%），空头回补与追涨买盘可能共振；"
            f"距离下方减仓位还有 {_buf_sell_pct:.2f}% 缓冲，属于顺势窗口。" + _exp_bg
        )
    else:
        _to_neut_pct = (_neut_lvl / spx_px - 1.0) * 100.0
        _to_sell_pct = (1.0 - _sell_lvl / spx_px) * 100.0
        cta_sig_txt = (
            f"标普 {spx_px:,.0f} 正处于「上距反转位 +{_to_neut_pct:.2f}% / "
            f"下距减仓位 -{_to_sell_pct:.2f}%」的窄走廊："
            "向上突破解锁回补买盘，向下跌破解锁机械卖盘，双向不对称，"
            "适合用期权表达而非盲目加方向性杠杆。" + _exp_bg
        )

    st.markdown(
        render_trading_box(
            "CTA 只按价格趋势与波动率机械买卖、完全不看基本面：跌破阈值会触发“下跌→强平→暴跌”的负反馈，"
            "站上反转位则提供空头回补弹药。判定用触发位距离，不用周更的仓位百分比。",
            cta_sig_txt,
            sig_cta,
        ),
        unsafe_allow_html=True,
    )

# =========================================================
# 13. 底部权威数据源与刷新频率速查栏
# =========================================================
footer_cards = [
    ("1. ERP 股债差", "Yahoo 实时 + FactSet EPS", "https://www.factset.com/earningsinsight", "价格 5m / EPS 周五手填"),
    ("2. 信用与债波", "FRED HY/IG/CCC + ^MOVE + SOFR−IORB", "https://fred.stlouisfed.org/series/BAMLH0A0HYM2", "T+1 + 实时 · 30m 缓存"),
    ("3. 市场广度", "自算 S5FI/S5TH + RSP/SPY", "https://www.barchart.com/stocks/quotes/$S5FI", "Actions 06:30 · 标 as-of"),
    ("4. 看汇做商", "DXY / GLD / CNH / KWEB/SPY / HSI", "https://finance.yahoo.com/quote/DX-Y.NYB", "5m 实时 · 1Y 日线算 200MA"),
    ("5. 远期 P/E", "FactSet / Yardeni", "https://yardeni.com/charts/sp-500-earnings/", "结论锚定 ERP，不单独判贵贱"),
    ("6. AAII 情绪", "AAII Sentiment Survey", "https://www.aaii.com/sentimentsurvey", "周四手填 · 三项求和校验"),
    ("7. CTA 资金流", "高盛触发位 + DBMF + VIX 期限结构", "https://wholesale.banking.societegenerale.com/en/prime-services-indices/", "判定用触发位距离（实时）"),
]
fc_html = []
for t, s, u, freq in footer_cards:
    fc_html.append(
        f'<div class="src-card">'
        f'<div class="src-card-title"><a href="{u}" target="_blank">{t} ↗</a></div>'
        f'<div class="src-card-sub">{s}<br><span class="mono" style="color:#cbd5e1;">{freq}</span></div>'
        f'</div>'
    )
st.markdown(f'<div class="footer-grid">{"".join(fc_html)}</div>', unsafe_allow_html=True)
