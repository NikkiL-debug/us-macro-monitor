from __future__ import annotations

import base64
import hmac
import json
import os
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
from yahooquery import Ticker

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
ENV_FILE = BASE_DIR / ".env"

FRED_SERIES = {
    "HY_OAS": "BAMLH0A0HYM2",   # 高收益债 OAS (%)
    "IG_OAS": "BAMLC0A0CM",     # 投资级企业债 OAS (%)
    "CCC_OAS": "BAMLH0A3HYC",   # CCC及以下垃圾债 OAS (%)
    "DGS10": "DGS10",           # 10Y 美债收盘定盘价 (%)
    "T10YIE": "T10YIE",         # 10Y 盈亏平衡通胀 (%)
    "DFII10": "DFII10",         # 10Y TIPS 实际利率 (%)
    "VIXCLS": "VIXCLS",         # VIX 收盘价
    "SP500": "SP500",           # S&P 500 官方收盘价（云端行情终极兜底）
}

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
    "breadth_sample_size": "基准初始化",
    "poly_slug": "",
    "shutdown_deadline": "2026-12-11",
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
.kpi-sub { font-size: 0.75rem; margin-top: 6px; display: flex; align-items: center; gap: 6px; color: #94a3b8; }
.delta-up { color: #10b981; font-weight: 600; }
.delta-down { color: #ef4444; font-weight: 600; }
.delta-neutral { color: #94a3b8; font-weight: 600; }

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
.mini-box {
    background: rgba(6, 9, 19, 0.55);
    border: 1px solid rgba(148, 163, 184, 0.12);
    border-radius: 9px;
    padding: 9px 11px;
}
.mini-lbl { font-size: 0.70rem; color: #94a3b8; font-weight: 600; margin-bottom: 3px; }
.mini-num { font-size: 1.18rem; font-weight: 700; color: #f8fafc; }
.mini-note { font-size: 0.70rem; color: #94a3b8; margin-top: 2px; }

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
    安全增量保存：
    - 启用 GitHub 持久化时，先 GET 远端最新 JSON 与 sha，仅合并 updates 字段后提交，
      防止覆盖每日自动算好的广度数据，同时清缓存让所有访客刷新即同步。
    """
    gh = get_github_settings()

    local_cfg = DEFAULT_CONFIG.copy()
    if CONFIG_FILE.exists():
        try:
            local_cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    local_cfg.update(updates)
    try:
        tmp_file = CONFIG_FILE.with_suffix(".json.tmp")
        tmp_file.write_text(json.dumps(local_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp_file.replace(CONFIG_FILE)
    except Exception:
        pass

    if not gh["enabled"]:
        return True, "已保存到本地 macro_config.json（云端重启后会重置，建议在 Secrets 配置 GITHUB_TOKEN 持久化）"

    url = f"https://api.github.com/repos/{gh['repo']}/contents/{gh['config_path']}"
    headers = _github_headers(gh["token"])
    try:
        sha = None
        remote_cfg = local_cfg.copy()
        r_get = requests.get(url, headers=headers, params={"ref": gh["branch"]}, timeout=12)
        if r_get.status_code == 200:
            g_json = r_get.json()
            sha = g_json.get("sha")
            try:
                remote_data = json.loads(base64.b64decode(g_json.get("content", "")).decode("utf-8"))
                remote_cfg = DEFAULT_CONFIG.copy()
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
        r_put.raise_for_status()

        fetch_github_config_cached.clear()
        return True, "已同步提交至 GitHub 云端仓库，所有访客刷新即同步"
    except Exception as e:
        return False, f"GitHub 同步保存失败（已暂存当前容器）：{e}"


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
    color_map = {"green": "#10b981", "yellow": "#f59e0b", "red": "#ef4444"}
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
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    if proxies:
        s.proxies.update(proxies)
    return s


# =========================================================
# 4. 全自动实时数据抓取层（多通道云端防断流架构，无 st UI 闭包）
# =========================================================
def _make_browser_session(proxies: dict | None) -> requests.Session:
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


def _fetch_yahoo_v8_chart_single(session: requests.Session, sym: str) -> tuple[dict | None, pd.DataFrame | None]:
    """直连 Yahoo v8 Chart 接口（免 crumb 校验，一次拉取实时价 + 6 个月日线，云端极稳）"""
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{sym}"
        try:
            r = session.get(url, params={"range": "6mo", "interval": "1d"}, timeout=12)
            if r.status_code != 200:
                continue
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
                    val = float(c)
                    if sym == "^TNX" and val > 20:
                        val = val / 10.0
                    hist_rows.append({"date": datetime.fromtimestamp(ts, tz=timezone.utc).replace(tzinfo=None), "close": val})

            hist_df = pd.DataFrame(hist_rows) if hist_rows else None
            if hist_df is not None and not hist_df.empty:
                hist_df = hist_df.sort_values("date").drop_duplicates(subset=["date"]).reset_index(drop=True)

            px = meta.get("regularMarketPrice")
            if px is not None:
                px = float(px)
                if sym == "^TNX" and px > 20:
                    px = px / 10.0
            elif hist_df is not None and not hist_df.empty:
                px = float(hist_df["close"].iloc[-1])

            if px is None:
                continue

            chg_pct = 0.0
            prev_close = meta.get("previousClose")
            if prev_close is not None and float(prev_close) > 0:
                prev_val = float(prev_close)
                if sym == "^TNX" and prev_val > 20:
                    prev_val = prev_val / 10.0
                chg_pct = (px / prev_val - 1.0) * 100.0
            elif hist_df is not None and len(hist_df) >= 2:
                last_c = float(hist_df["close"].iloc[-1])
                prev_c = float(hist_df["close"].iloc[-2]) if abs(px - last_c) < 1e-4 else last_c
                if prev_c > 0:
                    chg_pct = (px / prev_c - 1.0) * 100.0

            return {"price": px, "change_pct": chg_pct, "source": "yahoo_v8"}, hist_df
        except Exception:
            continue
    return None, None


def _fetch_stooq_single(session: requests.Session, sym: str) -> tuple[dict | None, pd.DataFrame | None]:
    """Stooq 官方免费日线 CSV 兜底（不封云端 IP，支持 ^GSPC / RSP / SPY / DBMF）"""
    stooq_map = {
        "^GSPC": "^spx",
        "RSP": "rsp.us",
        "SPY": "spy.us",
        "DBMF": "dbmf.us",
    }
    stooq_sym = stooq_map.get(sym)
    if not stooq_sym:
        return None, None
    try:
        r = session.get("https://stooq.com/q/d/l/", params={"s": stooq_sym, "i": "d"}, timeout=12)
        if r.status_code != 200 or "Date,Open" not in r.text:
            return None, None
        import io as _io
        df = pd.read_csv(_io.StringIO(r.text))
        if df.empty or "Date" not in df.columns or "Close" not in df.columns:
            return None, None
        df["date"] = pd.to_datetime(df["Date"], errors="coerce")
        df["close"] = pd.to_numeric(df["Close"], errors="coerce")
        df = df[["date", "close"]].dropna().sort_values("date")
        cutoff = datetime.now() - timedelta(days=190)
        df = df[df["date"] >= cutoff].reset_index(drop=True)
        if df.empty:
            return None, None
        px = float(df["close"].iloc[-1])
        prev = float(df["close"].iloc[-2]) if len(df) >= 2 else px
        chg_pct = ((px / prev - 1.0) * 100.0) if prev > 0 else 0.0
        return {"price": px, "change_pct": chg_pct, "source": "stooq"}, df
    except Exception:
        return None, None


@st.cache_data(ttl=300, show_spinner=False)
def fetch_yahoo_market_data(proxy_enabled: bool, proxy_url: str) -> dict:
    """三层行情引擎：Yahoo v8 Chart (免crumb) -> yahooquery -> Stooq CSV"""
    symbols = ["^GSPC", "^TNX", "RSP", "SPY", "DBMF", "^VIX"]
    proxies = get_proxies(proxy_enabled, proxy_url)
    session = _make_browser_session(proxies)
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
    if missing_syms:
        try:
            tq_kwargs = {"timeout": 15}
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
                        if sym == "^TNX" and px > 20:
                            px = px / 10.0
                        chg_pct = info.get("regularMarketChangePercent")
                        quotes[sym] = {
                            "price": px,
                            "change_pct": float(chg_pct) * 100 if chg_pct is not None else 0.0,
                            "source": "yahooquery",
                        }
            hist = tq.history(period="6mo", interval="1d")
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
                                if sym == "^TNX" and px > 20:
                                    px = px / 10.0
                                prev = float(clean_sub["close"].iloc[-2]) if len(clean_sub) >= 2 else px
                                quotes[sym] = {
                                    "price": px,
                                    "change_pct": ((px / prev - 1.0) * 100.0) if prev > 0 else 0.0,
                                    "source": "yahooquery_hist",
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

    # 仅记录仍未拿到的非 FRED 兜底标的
    final_missing = [s for s in symbols if s not in quotes and s not in ("^GSPC", "^TNX", "^VIX")]
    if final_missing:
        errors.append(f"部分 ETF 行情暂缺（{', '.join(final_missing)}），稍后刷新重试。")

    return {"quotes": quotes, "history": history_map, "errors": errors}


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_fred_and_archive(api_key: str, proxy_enabled: bool, proxy_url: str) -> dict:
    """三层 FRED 引擎：官方 JSON API -> 官方免 Key CSV (fredgraph.csv) -> 本地/仓库归档 CSV"""
    proxies = get_proxies(proxy_enabled, proxy_url)
    session = _make_browser_session(proxies)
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
                    timeout=15,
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
                    timeout=15,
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
        new_df = pd.concat(series_frames, axis=1)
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
        try:
            merged.to_csv(FRED_ARCHIVE_CSV)
        except Exception:
            pass

    return {"df": merged, "errors": errors}


@st.cache_data(ttl=180, show_spinner=False)
def fetch_polymarket_shutdown(slug: str, proxy_enabled: bool, proxy_url: str) -> dict:
    proxies = get_proxies(proxy_enabled, proxy_url)
    session = make_session(proxies)
    events_url = "https://gamma-api.polymarket.com/events"
    search_url = "https://gamma-api.polymarket.com/public-search"

    def _clean_slug(raw: str) -> str:
        s = raw.strip()
        if "/event/" in s:
            s = s.split("/event/", 1)[1]
        s = s.split("?", 1)[0].split("#", 1)[0].strip("/")
        return s

    def _is_shutdown_event(ev: dict) -> bool:
        blob = f"{ev.get('title', '')} {ev.get('slug', '')}".lower()
        return "shutdown" in blob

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

    try:
        events = []
        last_err = None
        clean_slug = _clean_slug(slug)

        if clean_slug:
            r = session.get(events_url, params={"slug": clean_slug}, timeout=15)
            r.raise_for_status()
            data = r.json()
            events = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
        else:
            try:
                r = session.get(search_url, params={"q": "government shutdown"}, timeout=15)
                r.raise_for_status()
                s_data = r.json()
                raw_evs = s_data.get("events", []) if isinstance(s_data, dict) else []
                events = [
                    ev for ev in raw_evs
                    if isinstance(ev, dict)
                    and not ev.get("closed", False)
                    and ev.get("active", True)
                    and _is_shutdown_event(ev)
                ]
            except Exception as e:
                last_err = str(e)

            if not events:
                for params in (
                    {"active": "true", "closed": "false", "order": "volume24hr", "ascending": "false", "limit": 100},
                    {"active": "true", "closed": "false", "limit": 100},
                ):
                    try:
                        r = session.get(events_url, params=params, timeout=15)
                        r.raise_for_status()
                        all_events = r.json()
                        if isinstance(all_events, list):
                            events = [
                                ev for ev in all_events
                                if isinstance(ev, dict) and _is_shutdown_event(ev)
                            ]
                            last_err = None
                            break
                    except Exception as e:
                        last_err = str(e)

        events = sorted(events, key=_event_vol, reverse=True)

        parsed = []
        for ev in events[:5]:
            raw_markets = ev.get("markets", []) or []
            open_markets = [m for m in raw_markets if not m.get("closed", False)]
            target_markets = open_markets if open_markets else raw_markets

            ev_markets = []
            for m in target_markets:
                yes_prob = _extract_yes_prob(m)
                if yes_prob is not None:
                    ev_markets.append(
                        {
                            "question": m.get("groupItemTitle") or m.get("question") or ev.get("title"),
                            "yes_prob": yes_prob,
                            "volume": float(m.get("volumeNum") or m.get("volume") or 0),
                        }
                    )
            if ev_markets:
                parsed.append(
                    {
                        "title": ev.get("title"),
                        "slug": ev.get("slug"),
                        "volume": _event_vol(ev),
                        "markets": ev_markets,
                    }
                )

        if not parsed and last_err:
            return {"events": [], "error": f"Polymarket API 请求失败: {last_err}"}
        return {"events": parsed, "error": None}
    except Exception as e:
        return {"events": [], "error": f"Polymarket API 请求失败: {e}"}


# =========================================================
# 5. 初始化时间、Secrets、权限状态与云端配置
# =========================================================
now_utc = datetime.now(timezone.utc)
now_bj = now_utc + timedelta(hours=8)
now_ny = now_utc - timedelta(hours=5)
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

dl_date = parse_iso_date(cfg.get("shutdown_deadline", ""))
shutdown_days_left = (dl_date - now_bj.date()).days if dl_date else None
shutdown_expired = (shutdown_days_left is not None and shutdown_days_left < 0)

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
                    submitted_login = b_ok.form_submit_button("🔓 解锁控制台", use_container_width=True)
                    cancelled_login = b_cancel.form_submit_button("返回访客视图", use_container_width=True)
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
            if c_adm2.button("🔒 锁定退出", use_container_width=True):
                st.session_state["is_admin"] = False
                _clear_admin_query_param()
                st.rerun()

        if st.button("🔄 同步最新实时与云端数据", use_container_width=True):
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

        if shutdown_expired:
            st.warning(f"⚠️ 停摆截止日 `{cfg['shutdown_deadline']}` 已过，请在下方更新。")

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
                if st.form_submit_button("☁️ 保存并同步 AAII", use_container_width=True):
                    ok, msg = save_config_updates(
                        {
                            "aaii_bullish": round(in_bull, 2),
                            "aaii_neutral": round(in_neut, 2),
                            "aaii_bearish": round(in_bear, 2),
                            "aaii_updated": today_bj_str,
                        },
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
                if st.form_submit_button("☁️ 保存并同步 EPS", use_container_width=True):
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
                if st.form_submit_button("☁️ 保存并同步 CTA", use_container_width=True):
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
            b_sample = cfg.get("breadth_sample_size", "-")
            st.markdown("**标普 500 广度（Actions 每日 06:30 自动算）**")
            st.caption(f"最近更新：`{b_ts}` | 样本：`{b_sample}`")
            if st.button("⚡ 立即自算并同步云端广度", use_container_width=True):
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
                            "breadth_sample_size": f"{res_b['valid_50']}/{res_b['total_tickers']}",
                        },
                        commit_msg=f"Update S&P 500 breadth ({res_b['updated_ts']})",
                    )
                    if ok:
                        st.success(f"已同步：50日线 {res_b['s5fi_50d']}% | 200日线 {res_b['s5th_200d']}%")
                        st.rerun()
                    else:
                        st.warning(msg)
                except Exception as exc:
                    st.error(f"广度自算失败：{exc}")

        with st.expander("🏛️ 停摆合约与截止日", expanded=shutdown_expired):
            st.markdown(
                '<div class="src-links"><a href="https://polymarket.com/predictions/us-government-shutdown" target="_blank">🔗 查看 Polymarket 停摆合约</a></div>',
                unsafe_allow_html=True,
            )
            with st.form("form_poly"):
                in_slug = st.text_input("Event Slug（留空自动匹配最热合约）", value=cfg["poly_slug"])
                in_dl = st.text_input("拨款截止日 (YYYY-MM-DD)", value=cfg["shutdown_deadline"])
                if st.form_submit_button("☁️ 保存停摆设置", use_container_width=True):
                    ok, msg = save_config_updates(
                        {
                            "poly_slug": in_slug.strip(),
                            "shutdown_deadline": in_dl.strip(),
                        },
                        commit_msg=f"Update shutdown settings ({today_bj_str})",
                    )
                    if ok:
                        st.cache_data.clear()
                        st.toast(msg, icon="✅")
                        st.rerun()
                    else:
                        st.error(msg)

# =========================================================
# 7. 拉取全部全自动数据源与核心指标计算
# =========================================================
with st.spinner("正在连接 Yahoo Finance、FRED 信用数据库与 Polymarket..."):
    mkt = fetch_yahoo_market_data(proxy_enabled, proxy_url)
    fred_res = fetch_fred_and_archive(fred_key, proxy_enabled, proxy_url)
    poly_res = fetch_polymarket_shutdown(cfg["poly_slug"], proxy_enabled, proxy_url)

quotes = mkt["quotes"]
hist_map = mkt["history"]
fred_df = fred_res["df"]

spx_px = quotes.get("^GSPC", {}).get("price")
spx_chg = quotes.get("^GSPC", {}).get("change_pct", 0.0)
tnx_yield = quotes.get("^TNX", {}).get("price")
tnx_chg = quotes.get("^TNX", {}).get("change_pct", 0.0)
vix_live = quotes.get("^VIX", {}).get("price")
vix_chg = quotes.get("^VIX", {}).get("change_pct", 0.0)
dbmf_px = quotes.get("DBMF", {}).get("price")
dbmf_chg = quotes.get("DBMF", {}).get("change_pct", 0.0)

# 防止单次云端抖动导致的空缓存污染（若某通道完全为空，清掉该缓存下次立刻重试）
if not quotes:
    fetch_yahoo_market_data.clear()
if fred_df.empty:
    fetch_fred_and_archive.clear()

# 第 4 层终极兜底：若实时行情源暂不可用，自动回退至 FRED 官方日线收盘价，杜绝核心指标 N/A
def _fred_price_and_chg(col: str) -> tuple[float | None, float]:
    if fred_df.empty or col not in fred_df.columns:
        return None, 0.0
    s = fred_df[col].dropna()
    if s.empty:
        return None, 0.0
    val = float(s.iloc[-1])
    prev = float(s.iloc[-2]) if len(s) >= 2 else val
    chg = ((val / prev - 1.0) * 100.0) if prev > 0 else 0.0
    return val, chg

if spx_px is None:
    spx_px, spx_chg = _fred_price_and_chg("SP500")
if tnx_yield is None:
    tnx_yield, tnx_chg = _fred_price_and_chg("DGS10")
if vix_live is None:
    vix_live, vix_chg = _fred_price_and_chg("VIXCLS")

fwd_pe = (spx_px / cfg["forward_eps"]) if (spx_px and cfg["forward_eps"] > 0) else None
earnings_yield = (100.0 / fwd_pe) if fwd_pe else None
erp = (earnings_yield - tnx_yield) if (earnings_yield is not None and tnx_yield is not None) else None


def latest_fred(col: str):
    if fred_df.empty or col not in fred_df.columns:
        return None, None, None
    s = fred_df[col].dropna()
    if s.empty:
        return None, None, None
    val = float(s.iloc[-1])
    prev = float(s.iloc[-2]) if len(s) > 1 else val
    dt = s.index[-1].strftime("%Y-%m-%d")
    return val, val - prev, dt


hy_oas, hy_chg, hy_dt = latest_fred("HY_OAS")
ig_oas, ig_chg, _ = latest_fred("IG_OAS")
ccc_oas, _, _ = latest_fred("CCC_OAS")
real_rate, _, _ = latest_fred("DFII10")
breakeven, _, _ = latest_fred("T10YIE")
hy_bps = hy_oas * 100.0 if hy_oas is not None else None

events = poly_res.get("events", [])
top_poly_prob = None
if events and events[0].get("markets"):
    top_poly_prob = max(m["yes_prob"] for m in events[0]["markets"])

aaii_spread = cfg["aaii_bullish"] - cfg["aaii_bearish"]

sig_erp = "green" if (erp is not None and erp >= 1.0) else ("yellow" if (erp is not None and erp >= 0.0) else "red")
sig_oas = "green" if (hy_bps is not None and hy_bps < 350) else ("yellow" if (hy_bps is not None and hy_bps < 450) else ("red" if hy_bps is not None else "yellow"))
sig_brd = "green" if (cfg["s5fi_50d"] >= 55 and cfg["s5th_200d"] >= 55) else ("yellow" if cfg["s5fi_50d"] >= 35 else "red")
sig_poly = "green" if (top_poly_prob is None or top_poly_prob < 25) else ("yellow" if top_poly_prob < 50 else "red")
sig_pe = "green" if (fwd_pe is not None and fwd_pe <= cfg["pe_5y_avg"]) else ("yellow" if (fwd_pe is not None and fwd_pe <= 22.0) else ("red" if fwd_pe is not None else "yellow"))
sig_aaii = "green" if (-15 <= aaii_spread <= 20) else ("yellow" if aaii_spread <= 30 else "red")
if spx_px:
    if cfg["cta_exposure_pct"] <= 30 and spx_px > cfg["cta_sell_lvl"]:
        sig_cta = "green"
    elif spx_px > cfg["cta_sell_lvl"]:
        sig_cta = "yellow"
    else:
        sig_cta = "red"
else:
    sig_cta = "yellow"

signal_list = [
    ("ERP 股债差", sig_erp, f"{erp:+.2f}%" if erp is not None else "N/A"),
    ("HY 信用利差", sig_oas, f"{hy_bps:.0f} bps" if hy_bps is not None else "N/A"),
    ("市场广度 50D", sig_brd, f"{cfg['s5fi_50d']:.1f}%"),
    ("政府停摆", sig_poly, f"{top_poly_prob:.0f}%" if top_poly_prob is not None else (f"{shutdown_days_left}d" if shutdown_days_left is not None else "N/A")),
    ("远期 P/E", sig_pe, f"{fwd_pe:.1f}x" if fwd_pe is not None else "N/A"),
    ("AAII 差值", sig_aaii, f"{aaii_spread:+.1f}%"),
    ("CTA 仓位", sig_cta, f"{cfg['cta_exposure_pct']:.0f}%"),
]

score_map = {"green": 100, "yellow": 58, "red": 18}
regime_score = int(round(sum(score_map[s[1]] for s in signal_list) / len(signal_list)))
cnt_g = sum(1 for s in signal_list if s[1] == "green")
cnt_y = sum(1 for s in signal_list if s[1] == "yellow")
cnt_r = sum(1 for s in signal_list if s[1] == "red")

if regime_score >= 72:
    regime_label, regime_color = "RISK-ON · 偏多健康", "#10b981"
elif regime_score >= 48:
    regime_label, regime_color = "NEUTRAL · 震荡警惕", "#f59e0b"
else:
    regime_label, regime_color = "RISK-OFF · 高危防御", "#ef4444"

# =========================================================
# 8. 顶部终端状态栏 + Hero KPI 网格 + 7 信号灯总览条
# =========================================================
sync_chip = "CLOUD SYNC" if storage_mode == "github" else "LOCAL MODE"
topbar_html = (
    f'<div class="term-topbar">'
    f'<div class="term-title-wrap">'
    f'<div class="live-pulse"></div>'
    f'<div><div class="term-title">US MACRO &amp; MARKET REGIME MONITOR</div>'
    f'<div class="term-sub">美股宏观估值 · 信用利差 · 市场广度 · 停摆风险 · 情绪与 CTA 资金终端</div></div>'
    f'</div>'
    f'<div class="term-clocks mono">'
    f'<div class="clock-chip"><span>EST</span>{now_ny.strftime("%Y-%m-%d %H:%M")}</div>'
    f'<div class="clock-chip"><span>BJ/SG</span>{now_bj.strftime("%Y-%m-%d %H:%M")}</div>'
    f'<div class="clock-chip"><span>FRED</span>{len(fred_df)}D · {sync_chip}</div>'
    f'</div></div>'
)
st.markdown(topbar_html, unsafe_allow_html=True)

if is_admin and due_items:
    st.warning(
        f"🔔 **管理员待更新提醒**：**{'、'.join(due_items)}** 已过本周发布窗口，请点击左侧栏对应直达链接抄入最新数字并同步云端。"
    )

all_errs = mkt["errors"] + fred_res["errors"] + ([poly_res["error"]] if poly_res["error"] else [])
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


spx_str = f"{spx_px:,.2f}" if spx_px is not None else "N/A"
tnx_str = f"{tnx_yield:.2f}%" if tnx_yield is not None else "N/A"
real_str = f"实际利率 {real_rate:.2f}%" if real_rate is not None else "10Y 定盘"
hy_str = f"{hy_bps:.0f} bps" if hy_bps is not None else "N/A"
hy_delta_html = (
    f'<span class="{"delta-down" if hy_chg > 0 else "delta-up"} mono">{hy_chg*100:+.0f} bps</span> <span>({hy_dt})</span>'
    if hy_chg is not None else '<span class="delta-neutral">等待 FRED</span>'
)
vix_str = f"{vix_live:.2f}" if vix_live is not None else "N/A"
dbmf_str = f"${dbmf_px:.2f}" if dbmf_px is not None else "N/A"

hero_html = (
    f'<div class="hero-grid">'
    f'<div class="kpi-card" style="--accent:{regime_color};">'
    f'<div class="kpi-label">综合市场状态评分</div>'
    f'<div style="display:flex;align-items:baseline;justify-content:space-between;">'
    f'<span class="kpi-val mono" style="color:{regime_color};">{regime_score}<span style="font-size:0.85rem;color:#64748b;"> /100</span></span>'
    f'<span style="font-size:0.74rem;font-weight:700;color:{regime_color};">{regime_label}</span>'
    f'</div>'
    f'<div class="regime-bar-bg"><div class="regime-bar-fill" style="width:{regime_score}%;background:{regime_color};"></div></div>'
    f'<div class="kpi-sub mono"><span style="color:#10b981;">● {cnt_g} 健康</span> · <span style="color:#f59e0b;">● {cnt_y} 警惕</span> · <span style="color:#ef4444;">● {cnt_r} 预警</span></div>'
    f'</div>'

    f'<div class="kpi-card" style="--accent:#3b82f6;">'
    f'<div class="kpi-label">S&amp;P 500 (^GSPC)</div>'
    f'<div class="kpi-val mono">{spx_str}</div>'
    f'<div class="kpi-sub">{fmt_delta_span(spx_chg)} <span>日内实时</span></div>'
    f'</div>'

    f'<div class="kpi-card" style="--accent:#06b6d4;">'
    f'<div class="kpi-label">10Y 美债收益率 (^TNX)</div>'
    f'<div class="kpi-val mono">{tnx_str}</div>'
    f'<div class="kpi-sub">{fmt_delta_span(tnx_chg, "%", invert=True)} <span>{real_str}</span></div>'
    f'</div>'

    f'<div class="kpi-card" style="--accent:#f59e0b;">'
    f'<div class="kpi-label">HY OAS 信用利差</div>'
    f'<div class="kpi-val mono">{hy_str}</div>'
    f'<div class="kpi-sub">{hy_delta_html}</div>'
    f'</div>'

    f'<div class="kpi-card" style="--accent:#ef4444;">'
    f'<div class="kpi-label">VIX 波动率指数</div>'
    f'<div class="kpi-val mono">{vix_str}</div>'
    f'<div class="kpi-sub">{fmt_delta_span(vix_chg, "%", invert=True)} <span>恐慌标尺</span></div>'
    f'</div>'

    f'<div class="kpi-card" style="--accent:#a855f7;">'
    f'<div class="kpi-label">DBMF (CTA 代理 ETF)</div>'
    f'<div class="kpi-val mono">{dbmf_str}</div>'
    f'<div class="kpi-sub">{fmt_delta_span(dbmf_chg)} <span>趋势净值</span></div>'
    f'</div>'
    f'</div>'
)
st.markdown(hero_html, unsafe_allow_html=True)

sig_strip_items = []
for name, lvl, val_txt in signal_list:
    sig_strip_items.append(
        f'<div class="sig-pill">'
        f'<div class="sig-left"><span class="led led-{lvl}"></span><span>{name}</span></div>'
        f'<span class="sig-val mono">{val_txt}</span>'
        f'</div>'
    )
st.markdown(f'<div class="signal-strip">{"".join(sig_strip_items)}</div>', unsafe_allow_html=True)

# =========================================================
# 9. 第一行：模块 1（ERP） & 模块 5（远期市盈率）
# =========================================================
row1_l, row1_r = st.columns([1.22, 1], gap="medium")

with row1_l:
    with st.container(border=True):
        erp_pill_cls = f"pill-{sig_erp}"
        erp_pill_txt = "● 估值安全垫足" if sig_erp == "green" else ("● 溢价偏薄" if sig_erp == "yellow" else "● 负溢价高压")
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

        erp_color = "#10b981" if sig_erp == "green" else ("#f59e0b" if sig_erp == "yellow" else "#ef4444")
        st.markdown(
            f'<div class="mini-grid-3">'
            f'<div class="mini-box"><div class="mini-lbl">实时 ERP</div>'
            f'<div class="mini-num mono" style="color:{erp_color};">{f"{erp:+.2f}%" if erp is not None else "N/A"}</div>'
            f'<div class="mini-note">历史警戒线 &lt; 0.00%</div></div>'
            f'<div class="mini-box"><div class="mini-lbl">标普盈利收益率 (E/P)</div>'
            f'<div class="mini-num mono">{f"{earnings_yield:.2f}%" if earnings_yield is not None else "N/A"}</div>'
            f'<div class="mini-note">EPS ${cfg["forward_eps"]:.2f} / SPX</div></div>'
            f'<div class="mini-box"><div class="mini-lbl">10Y 通胀预期 (T10YIE)</div>'
            f'<div class="mini-num mono">{f"{breakeven:.2f}%" if breakeven is not None else "N/A"}</div>'
            f'<div class="mini-note">实际利率 {f"{real_rate:.2f}%" if real_rate is not None else "N/A"}</div></div>'
            f'</div>',
            unsafe_allow_html=True,
        )

        st.caption("🎛️ **What-If 估值压力测试**：拖动 10Y 美债利率或目标 ERP，实时测算标普 500 合理点位")
        sc1, sc2 = st.columns(2)
        default_tnx = float(min(max(round(tnx_yield, 2), 3.0), 6.5)) if tnx_yield else 4.5
        sim_tnx = sc1.slider("假设 10Y 美债收益率 (%)", 3.0, 6.5, default_tnx, 0.05)
        sim_erp = sc2.slider("假设目标 ERP 补偿 (%)", -0.5, 3.0, 0.5, 0.1)
        implied_ey = sim_tnx + sim_erp
        implied_pe = 100.0 / implied_ey if implied_ey > 0 else 0
        implied_spx = cfg["forward_eps"] * implied_pe
        upside = ((implied_spx / spx_px) - 1) * 100 if spx_px else 0
        up_color = "#10b981" if upside >= 0 else "#ef4444"
        st.markdown(
            f'<div class="whatif-result mono">'
            f'推演情景：10Y = <b>{sim_tnx:.2f}%</b> · ERP = <b>{sim_erp:+.2f}%</b> &nbsp;→&nbsp; '
            f'合理远期 P/E <b>{implied_pe:.1f}x</b> · 隐含标普点位 <b>{implied_spx:,.0f}</b> '
            f'(<span style="color:{up_color};font-weight:700;">{upside:+.1f}%</span>)'
            f'</div>',
            unsafe_allow_html=True,
        )

        if erp is None:
            erp_sig_txt = "等待标普 500 与 10Y 美债行情加载后生成动态判断。"
        elif erp < 0:
            erp_sig_txt = f"当前 ERP 为 {erp:+.2f}%（负溢价），无风险美债收益率已高于股市盈利收益率，估值安全垫归零；高估值长久期成长股对美债利率上行极为敏感，不宜盲目追高。"
        elif erp < 1.0:
            erp_sig_txt = f"当前 ERP 为 {erp:+.2f}%（偏薄区），股市相对美债补偿有限，上涨必须靠 EPS 上修驱动；若 10Y 美债再次走高，容易触发阶段性杀估值。"
        else:
            erp_sig_txt = f"当前 ERP 为 {erp:+.2f}%（安全垫充裕），权益资产相对美债具备合理风险溢价，大盘对利率波动的容忍度较高，回踩更易吸引配置买盘。"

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
        pe_status_txt = "● EPS 待更新" if pe_due else ("● 估值偏贵" if sig_pe == "red" else ("● 中性偏高" if sig_pe == "yellow" else "● 估值合理"))
        pe_status_cls = "pill-red" if pe_due else f"pill-{sig_pe}"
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
            bar_color = "#ef4444" if fwd_pe > 22 else ("#f59e0b" if fwd_pe > cfg["pe_5y_avg"] else "#10b981")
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
            st.plotly_chart(fig_pe, use_container_width=True)
        else:
            st.info("等待标普 500 行情加载以计算实时远期市盈率。")

        if fwd_pe is None:
            pe_sig_txt = "等待指数行情加载。"
        elif fwd_pe > 22.0:
            pe_sig_txt = f"当前远期 P/E 达 {fwd_pe:.2f}x（显著高于 5 年均值 {cfg['pe_5y_avg']:.1f}x），市场已定价极高盈利预期；财报季容错率低，不及预期个股易遭重杀。"
        elif fwd_pe <= cfg["pe_10y_avg"]:
            pe_sig_txt = f"当前远期 P/E 为 {fwd_pe:.2f}x（低于 10 年均值 {cfg['pe_10y_avg']:.1f}x），估值具备明显历史折价；只要未触发经济衰退，中线左侧布局赔率占优。"
        else:
            pe_sig_txt = f"当前远期 P/E 为 {fwd_pe:.2f}x，处于 5 年均值（{cfg['pe_5y_avg']:.1f}x）与 10 年均值（{cfg['pe_10y_avg']:.1f}x）附近的合理中性带，行情主驱动仍是盈利增速与流动性。"

        st.markdown(
            render_trading_box(
                "衡量市场愿为未来 12 个月盈利支付的倍数；高估值不会单独引发暴跌，但会限制上行空间，并在宏观利空出现时放大杀估值弹性。",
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
        oas_pill_txt = "● 信用宽松" if sig_oas == "green" else ("● 温和警戒" if sig_oas == "yellow" else "● 信用紧缩预警")
        st.markdown(
            render_mod_head(
                "02 / CREDIT SPREADS · AUTO FRED ARCHIVE",
                "CDS 平替：ICE BofA 高收益债 / 投资级信用利差 (OAS)",
                f"FRED 官方 T+1 日更并归档 · 最新日期 {hy_dt or 'N/A'}",
                oas_pill_txt,
                f"pill-{sig_oas}",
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
                f'<div class="mini-box"><div class="mini-lbl">IG OAS 投资级利差</div>'
                f'<div class="mini-num mono" style="color:#38bdf8;">{f"{ig_series.iloc[-1]:.0f} bps" if not ig_series.empty else "N/A"}</div>'
                f'<div class="mini-note">大型蓝筹融资成本</div></div>'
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
            st.plotly_chart(fig_oas, use_container_width=True)
        else:
            st.warning("尚未获取到 FRED OAS 数据，请检查云端 Secrets 中的 `FRED_API_KEY`。")

        if hy_bps is None:
            oas_sig_txt = "等待 FRED 信用利差数据加载。"
        elif hy_bps < 350:
            oas_sig_txt = f"当前 HY OAS 仅 {hy_bps:.0f} bps（远低于 450 bps 压力线），债券市场完全没有定价流动性危机或衰退；此时股市回调多属技术洗盘或获利了结，切忌误判为系统性崩盘。"
        elif hy_bps < 450:
            oas_sig_txt = f"当前 HY OAS 升至 {hy_bps:.0f} bps（警戒区间），需密切观察 CCC 尾部利差是否加速走阔，若继续突破 450 bps 应果断降低高贝塔仓位。"
        else:
            oas_sig_txt = f"当前 HY OAS 已突破 {hy_bps:.0f} bps 高压区，企业再融资明显承压、信用违约预期升温；这是真熊市/衰退的经典共振信号，防守优先，回避高杠杆小盘股。"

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
        brd_pill_txt = "● 广度健康" if sig_brd == "green" else ("● 结构分化" if sig_brd == "yellow" else "● 广度转弱/冰点")
        st.markdown(
            render_mod_head(
                "03 / MARKET BREADTH · AUTO DAILY 06:30",
                "市场广度 (标普 500 均线占比 + RSP/SPY)",
                f"最近自算：{cfg.get('breadth_updated_ts', cfg['breadth_updated'])} · 样本 {cfg.get('breadth_sample_size', '-')}",
                brd_pill_txt,
                f"pill-{sig_brd}",
            ),
            unsafe_allow_html=True,
        )

        c50 = "#10b981" if cfg["s5fi_50d"] >= 55 else ("#f59e0b" if cfg["s5fi_50d"] >= 35 else "#ef4444")
        c200 = "#10b981" if cfg["s5th_200d"] >= 55 else ("#f59e0b" if cfg["s5th_200d"] >= 40 else "#ef4444")
        st.markdown(
            f'<div class="prog-row">'
            f'<div class="prog-head"><span><b>$S5FI</b> 站上 50 日均线比例（中短期动能）</span><span class="mono" style="color:{c50};font-weight:700;">{cfg["s5fi_50d"]:.2f}%</span></div>'
            f'<div class="prog-track"><div class="prog-fill" style="width:{min(max(cfg["s5fi_50d"],0),100):.1f}%;background:{c50};"></div></div>'
            f'</div>'
            f'<div class="prog-row">'
            f'<div class="prog-head"><span><b>$S5TH</b> 站上 200 日均线比例（长期牛熊线）</span><span class="mono" style="color:{c200};font-weight:700;">{cfg["s5th_200d"]:.2f}%</span></div>'
            f'<div class="prog-track"><div class="prog-fill" style="width:{min(max(cfg["s5th_200d"],0),100):.1f}%;background:{c200};"></div></div>'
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
                st.plotly_chart(fig_br, use_container_width=True)
        else:
            st.info("未获取到 RSP / SPY 历史序列。")

        if cfg["s5fi_50d"] < 25:
            brd_sig_txt = f"$S5FI 已跌至 {cfg['s5fi_50d']:.1f}% 极端冰点区，市场出现无差别超卖；历史上该区域常孕育高赔率左侧反弹，适合分批捡筹码。"
        elif cfg["s5fi_50d"] >= 60 and cfg["s5th_200d"] >= 60:
            extra = "且 RSP/SPY 位于 20 日均线上方，资金正向中小盘健康扩散。" if rsp_above_ma20 else "但需留意 RSP/SPY 相对动能是否跟进，防止行情重新缩回少数权重。"
            brd_sig_txt = f"50/200 日线广度均超 60%（{cfg['s5fi_50d']:.1f}% / {cfg['s5th_200d']:.1f}%），多头基础扎实，{extra}"
        else:
            brd_sig_txt = f"当前广度处于中性分化期（50日 {cfg['s5fi_50d']:.1f}% / 200日 {cfg['s5th_200d']:.1f}%），需严防“指数虚强、个股走弱”的顶背离，选股上向强趋势板块聚焦。"

        st.markdown(
            render_trading_box(
                "检验牛市是“百花齐放”还是“巨头独舞”：指数新高而广度下行是见顶/轮动预警；$S5FI 跌破 20% 则是经典的恐慌抄底窗口，RSP/SPY 上行代表资金扩散。",
                brd_sig_txt,
                sig_brd,
            ),
            unsafe_allow_html=True,
        )

# =========================================================
# 11. 第三行：模块 4（联邦政府停摆） & 模块 6（AAII 情绪）
# =========================================================
row3_l, row3_r = st.columns(2, gap="medium")

with row3_l:
    with st.container(border=True):
        poly_pill_txt = "● 低风险" if sig_poly == "green" else ("● 博弈升温" if sig_poly == "yellow" else "● 高危定价")
        st.markdown(
            render_mod_head(
                "04 / FISCAL & POLICY RISK · LIVE POLYMARKET",
                "联邦政府停摆监测 (Polymarket 实时隐含概率)",
                "Gamma API 每 3 分钟自动轮询全球最大预测市场真实盘口",
                poly_pill_txt,
                f"pill-{sig_poly}",
            ),
            unsafe_allow_html=True,
        )

        if shutdown_days_left is not None:
            if shutdown_days_left >= 0:
                cd_val = f"{shutdown_days_left} DAYS"
                cd_desc = f"距离美国国会拨款法案截止日 <b>{cfg['shutdown_deadline']}</b>"
            else:
                cd_val = "EXPIRED"
                cd_desc = f"设定截止日 <b>{cfg['shutdown_deadline']}</b> 已过 {-shutdown_days_left} 天"
            st.markdown(
                f'<div class="countdown-box">'
                f'<div><div class="cd-lbl">⏳ 联邦拨款倒计时</div><div style="font-size:0.78rem;color:#94a3b8;margin-top:2px;">{cd_desc}</div></div>'
                f'<div class="cd-num mono">{cd_val}</div>'
                f'</div>',
                unsafe_allow_html=True,
            )

        if events:
            top_ev = events[0]
            st.markdown(
                f'<div style="font-size:0.80rem;color:#cbd5e1;margin-bottom:10px;">'
                f'<b>当前最活跃合约</b>：{top_ev["title"]} '
                f'<span class="mono" style="color:#94a3b8;font-size:0.73rem;">({top_ev["slug"]})</span></div>',
                unsafe_allow_html=True,
            )
            for m in top_ev["markets"][:4]:
                prob = m["yes_prob"]
                p_col = "#ef4444" if prob >= 50 else ("#f59e0b" if prob >= 25 else "#10b981")
                st.markdown(
                    f'<div class="prog-row">'
                    f'<div class="prog-head"><span>{m["question"]}</span>'
                    f'<span class="mono" style="color:{p_col};font-weight:700;">{prob:.1f}%</span></div>'
                    f'<div class="prog-track"><div class="prog-fill" style="width:{min(max(prob,0),100):.1f}%;background:{p_col};"></div></div>'
                    f'</div>',
                    unsafe_allow_html=True,
                )
        else:
            st.info("当前未自动检索到高成交量的活跃停摆合约，可在侧边栏手动填入最新 Event Slug。" if is_admin else "当前暂无高成交量的活跃政府停摆合约盘口。")

        if top_poly_prob is None:
            poly_sig_txt = "暂未匹配到高流动性停摆盘口，重点盯紧截止日前 3–5 天国会谈判进展。"
        elif top_poly_prob >= 50:
            poly_sig_txt = f"当前市场定价停摆概率高达 {top_poly_prob:.1f}%，短期易引发 VIX 脉冲与政府外包/国防板块承压；注意博弈“预期发酵跌、落地或妥协反弹”的节奏。"
        elif top_poly_prob >= 25:
            poly_sig_txt = f"当前停摆概率为 {top_poly_prob:.1f}%，处于两党博弈敏感带，消息面容易放大盘中振幅，临近截止日前慎用高杠杆短线期权。"
        else:
            poly_sig_txt = f"当前停摆概率仅 {top_poly_prob:.1f}%，财政停摆尾部风险暂处低位，对大盘核心定价扰动有限。"

        st.markdown(
            render_trading_box(
                "真金白银下注的政治风险前瞻指标：停摆会扰动短期财政支出、延迟 CPI/非农等关键宏观数据发布并推升短期波动率，通常在“闹僵期压盘、达成协议时利空出尽”。",
                poly_sig_txt,
                sig_poly,
            ),
            unsafe_allow_html=True,
        )

with row3_r:
    with st.container(border=True):
        aaii_due = is_admin and freshness["aaii"]["is_due"]
        aaii_pill_txt = "● 已到期需更新" if aaii_due else ("● 情绪过热" if sig_aaii == "red" else ("● 温和偏多" if sig_aaii == "yellow" else "● 情绪健康"))
        aaii_pill_cls = "pill-red" if aaii_due else f"pill-{sig_aaii}"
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

        sp_col = "#ef4444" if aaii_spread >= 25 else ("#10b981" if aaii_spread <= -15 else "#f8fafc")
        st.markdown(
            f'<div class="mini-grid-3">'
            f'<div class="mini-box"><div class="mini-lbl">看涨 Bullish</div>'
            f'<div class="mini-num mono" style="color:#10b981;">{cfg["aaii_bullish"]:.1f}%</div>'
            f'<div class="mini-note">历史均值 37.5%</div></div>'
            f'<div class="mini-box"><div class="mini-lbl">看跌 Bearish</div>'
            f'<div class="mini-num mono" style="color:#ef4444;">{cfg["aaii_bearish"]:.1f}%</div>'
            f'<div class="mini-note">历史均值 31.0%</div></div>'
            f'<div class="mini-box"><div class="mini-lbl">多空差 Bull−Bear</div>'
            f'<div class="mini-num mono" style="color:{sp_col};">{aaii_spread:+.1f}%</div>'
            f'<div class="mini-note">极热&gt;+25% / 极冷&lt;-15%</div></div>'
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
        st.plotly_chart(fig_aaii, use_container_width=True)

        if aaii_spread >= 25:
            aaii_sig_txt = f"多空差高达 {aaii_spread:+.1f}%，散户一致看涨拥挤度过热；逆向视角提示短期易现震荡洗盘，切忌在情绪高潮期盲目追涨。"
        elif aaii_spread <= -15:
            aaii_sig_txt = f"多空差深跌至 {aaii_spread:+.1f}%，散户极度悲观；经典逆向买点区正在形成，历史上通常对应中短期阶段性底部。"
        else:
            aaii_sig_txt = f"当前多空差为 {aaii_spread:+.1f}%（看涨 {cfg['aaii_bullish']:.1f}% vs 看跌 {cfg['aaii_bearish']:.1f}%），情绪温和偏多且远未过热，暂不构成逆向阻力。"

        st.markdown(
            render_trading_box(
                "经典的散户逆向指标：散户往往在顶部集体亢奋（Bull−Bear > +25%）、在底部集体绝望（< -15%）；日常中性区间参考权重低，但触及极值时胜率极高。",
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
    cta_pill_txt = "● 触发位待更新" if cta_due else ("● 仓位偏轻/上行弹药足" if cfg["cta_exposure_pct"] <= 30 else ("● 仓位偏满警惕止损" if cfg["cta_exposure_pct"] >= 75 else "● 中性跟随"))
    cta_pill_cls = "pill-red" if cta_due else f"pill-{sig_cta}"
    st.markdown(
        render_mod_head(
            "07 / SYSTEMATIC CTA FLOWS · DBMF AUTO + GS LEVELS",
            "CTA 系统化趋势资金跟踪 (仓位仪表盘 + DBMF 实时趋势 + 高盛触发点位标尺)",
            f"DBMF 行情实时更新 · 高盛触发点位校准于 {cfg['cta_updated']}",
            cta_pill_txt,
            cta_pill_cls,
        ),
        unsafe_allow_html=True,
    )

    c_g, c_chart, c_tbl = st.columns([0.85, 1.35, 1.15], gap="medium")

    with c_g:
        gauge_color = "#10b981" if cfg["cta_exposure_pct"] <= 35 else ("#f59e0b" if cfg["cta_exposure_pct"] <= 75 else "#ef4444")
        fig_gauge = go.Figure(
            go.Indicator(
                mode="gauge+number",
                value=cfg["cta_exposure_pct"],
                number={"suffix": "%", "font": {"size": 30, "color": "#f8fafc", "family": "JetBrains Mono"}},
                title={"text": "估算 CTA 仓位分位", "font": {"size": 12, "color": "#cbd5e1"}},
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
        st.plotly_chart(fig_gauge, use_container_width=True)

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
            st.plotly_chart(fig_cta, use_container_width=True)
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

    if spx_px and spx_px <= cfg["cta_sell_lvl"]:
        cta_sig_txt = f"标普现价 ({spx_px:,.0f}) 已跌破长期防守位 ({cfg['cta_sell_lvl']:,.0f})，系统化趋势卖盘处于释放阶段；切忌盲目接飞刀，等抛压出清或波动率回落再动手。"
    elif cfg["cta_exposure_pct"] <= 30:
        cta_sig_txt = f"当前 CTA 仓位已洗至 {cfg['cta_exposure_pct']:.0f}% 低位，向下机械抛压边际衰竭；若标普放量突破上方反转位 {cfg['cta_neutral_lvl']:,.0f}，极易引爆空头回补与追涨买盘共振（非对称偏多）。"
    elif cfg["cta_exposure_pct"] >= 75:
        cta_sig_txt = f"CTA 仓位高达 {cfg['cta_exposure_pct']:.0f}%（多头拥挤），上方增量买盘枯竭、下方触发减仓位（{cfg['cta_sell_lvl']:,.0f}）后将引发踩踏式抛盘，须紧盯防守位。"
    else:
        cta_sig_txt = f"CTA 仓位处于 {cfg['cta_exposure_pct']:.0f}% 中性区，距离减仓触发位（{cfg['cta_sell_lvl']:,.0f}）尚有缓冲空间，短期资金流以顺势温和调仓为主。"

    st.markdown(
        render_trading_box(
            "CTA 只按价格趋势与波动率机械买卖、完全不看基本面：仓位过满+跌破阈值会触发“下跌→强平→暴跌”的负反馈踩踏；仓位洗空后则提供向上逼空与追涨的强力买盘弹药。",
            cta_sig_txt,
            sig_cta,
        ),
        unsafe_allow_html=True,
    )

# =========================================================
# 13. 底部权威数据源与刷新频率速查栏
# =========================================================
footer_cards = [
    ("1. ERP 股债差", "Yahoo 实时 + FactSet EPS", "https://www.factset.com/earningsinsight", "价格 5m / EPS 周五"),
    ("2. 信用利差 OAS", "FRED BAMLH0A0HYM2", "https://fred.stlouisfed.org/series/BAMLH0A0HYM2", "全自动 30m + 云端归档"),
    ("3. 市场广度", "SP500 自算 + RSP/SPY", "https://www.barchart.com/stocks/quotes/$S5FI", "Actions 06:30 自动"),
    ("4. 联邦停摆", "Polymarket Gamma API", "https://polymarket.com/predictions/us-government-shutdown", "全自动 3m 实时赔率"),
    ("5. 远期 P/E", "FactSet / Yardeni", "https://yardeni.com/charts/sp-500-earnings/", "价格 5m / EPS 周五"),
    ("6. AAII 情绪", "AAII Sentiment Survey", "https://www.aaii.com/sentimentsurvey", "周四同步校准"),
    ("7. CTA 资金流", "DBMF + 高盛研报点位", "https://wholesale.banking.societegenerale.com/en/prime-services-indices/", "DBMF 5m / 点位周一"),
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
