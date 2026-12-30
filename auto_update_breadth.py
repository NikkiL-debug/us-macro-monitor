from __future__ import annotations

import io
import json
import os
import re
import time
from datetime import datetime, timezone, timedelta, date
from html.parser import HTMLParser
from pathlib import Path

import pandas as pd
import requests
try:
    from yahooquery import Ticker
except Exception as _yq_exc:  # 依赖装错版本（如 yahooquery 3.x 无 Ticker）时给出明确报错而不是裸 ImportError
    Ticker = None
    _YQ_IMPORT_ERR = repr(_yq_exc)
else:
    _YQ_IMPORT_ERR = ""

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "macro_config.json"
FRED_ARCHIVE_CSV = BASE_DIR / "fred_macro_archive.csv"
TICKER_CACHE_FILE = BASE_DIR / "sp500_tickers_cache.json"
# 广度历史序列：供看板做「指数新高 vs 广度未新高」顶背离检测
BREADTH_HISTORY_FILE = BASE_DIR / "breadth_history.json"
STATE_HISTORY_FILE = BASE_DIR / "state_history.json"

# 最小有效样本占比：90%。Yahoo 日常会因代码变更/拆股/单批限流丢掉几只，
# 门槛设到 495 会让定时任务大概率天天空转，450/500 是实战与准确性的折中。
MIN_VALID_RATIO = 0.90

CSV_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
WIKI_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"

FRED_SERIES = {
    "HY_OAS": "BAMLH0A0HYM2",
    "IG_OAS": "BAMLC0A0CM",
    "CCC_OAS": "BAMLH0A3HYC",
    "DGS10": "DGS10",
    # 2Y 是「市场隐含政策路径」的温度计，主程序早就用了，这里以前漏了 → 归档里的
    # DGS2 只被本地手动跑更新、Actions 不更新，会悄悄变旧
    "DGS2": "DGS2",
    "T10YIE": "T10YIE",
    "DFII10": "DFII10",
    "VIXCLS": "VIXCLS",
    # 新增：期限利差（宏观周期领先量）与 3M VIX（VIX 期限结构分母）
    "SP500": "SP500",
    "T10Y2Y": "T10Y2Y",
    "VIX3M": "VXVCLS",
}


def log_msg(msg: str) -> None:
    now_bj = datetime.now(timezone.utc) + timedelta(hours=8)
    print(f"[{now_bj.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def get_proxies(cfg: dict) -> dict | None:
    env_proxy = os.getenv("HTTP_PROXY", "").strip()
    if env_proxy:
        return {"http": env_proxy, "https": env_proxy}
    if cfg.get("proxy_enabled") and str(cfg.get("proxy_url", "")).strip():
        p = str(cfg["proxy_url"]).strip()
        return {"http": p, "https": p}
    return None


def normalize_ticker(sym: str) -> str:
    return sym.strip().upper().replace(".", "-")


class _WikiTableFirstColParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_table = False
        self.in_tr = False
        self.col_idx = -1
        self.in_td = False
        self.cur_text = []
        self.tickers = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        if tag == "table" and attrs_dict.get("id") == "constituents":
            self.in_table = True
        elif self.in_table and tag == "tr":
            self.in_tr = True
            self.col_idx = -1
        elif self.in_tr and tag == "td":
            self.col_idx += 1
            if self.col_idx == 0:
                self.in_td = True
                self.cur_text = []

    def handle_endtag(self, tag):
        if tag == "table" and self.in_table:
            self.in_table = False
        elif tag == "tr" and self.in_tr:
            self.in_tr = False
        elif tag == "td" and self.in_td:
            self.in_td = False
            raw = "".join(self.cur_text).strip()
            if raw and re.match(r"^[A-Za-z0-9.\-]{1,8}$", raw):
                self.tickers.append(normalize_ticker(raw))

    def handle_data(self, data):
        if self.in_td:
            self.cur_text.append(data)


def fetch_sp500_tickers(proxies: dict | None) -> list[str]:
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    if proxies:
        session.proxies.update(proxies)

    try:
        r = session.get(CSV_URL, timeout=15)
        r.raise_for_status()
        df = pd.read_csv(io.StringIO(r.text))
        col = "Symbol" if "Symbol" in df.columns else df.columns[0]
        tickers = sorted({normalize_ticker(str(x)) for x in df[col].dropna().tolist() if str(x).strip()})
        if len(tickers) >= 450:
            TICKER_CACHE_FILE.write_text(json.dumps(tickers, indent=2), encoding="utf-8")
            log_msg(f"Loaded {len(tickers)} S&P 500 tickers from GitHub CSV.")
            return tickers
    except Exception as e:
        log_msg(f"GitHub CSV fetch failed ({e}), trying Wikipedia...")

    try:
        r = session.get(WIKI_URL, timeout=15)
        r.raise_for_status()
        parser = _WikiTableFirstColParser()
        parser.feed(r.text)
        tickers = sorted(set(parser.tickers))
        if len(tickers) >= 450:
            TICKER_CACHE_FILE.write_text(json.dumps(tickers, indent=2), encoding="utf-8")
            log_msg(f"Loaded {len(tickers)} S&P 500 tickers from Wikipedia.")
            return tickers
    except Exception as e:
        log_msg(f"Wikipedia fetch failed ({e}), trying local cache...")

    if TICKER_CACHE_FILE.exists():
        try:
            tickers = json.loads(TICKER_CACHE_FILE.read_text(encoding="utf-8"))
            if len(tickers) >= 400:
                return tickers
        except Exception:
            pass

    raise RuntimeError("Unable to retrieve S&P 500 constituent list.")


def _fetch_chunk_history(chunk: list[str], proxies: dict | None) -> pd.DataFrame:
    if Ticker is None:
        raise RuntimeError(f"yahooquery 不可用（{_YQ_IMPORT_ERR}）：请把依赖锁在 yahooquery<3（3.x 已无 Ticker）")
    kwargs = {"timeout": 25}
    if proxies:
        kwargs["proxies"] = proxies

    for attempt in range(2):
        try:
            tq = Ticker(chunk, asynchronous=(attempt == 0), max_workers=4, **kwargs)
            hist = tq.history(period="1y", interval="1d")
            if isinstance(hist, pd.DataFrame) and not hist.empty:
                return hist
        except Exception as e:
            log_msg(f"Chunk attempt {attempt + 1} failed ({e}), retrying...")
            time.sleep(1.5)
    return pd.DataFrame()


def _ny_now() -> datetime:
    """美东当前时间。优先 zoneinfo；极少数环境缺 tzdata 时退回 UTC-5。"""
    now_utc = datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        return now_utc.astimezone(ZoneInfo("America/New_York"))
    except Exception:
        return now_utc - timedelta(hours=5)


def last_completed_session_ny(now_ny: datetime, settle_min: int = 15) -> date:
    """美东最近一个「已收盘且有成交数据」的交易日。

    与主程序 `last_completed_session` 同口径，额外留 settle_min 分钟缓冲：
    16:00 收盘后行情源要几分钟才写完当日 bar，16:15 前仍视为未完成。

    存在的理由：GitHub schedule 经常延迟（实测 2h51m、5h16m），一个本该在盘前跑的
    cron 会落到盘中；此时行情源已经把「当日未完成 bar」返回，直接取 iloc[-1] 会把
    盘中价当收盘价，并把 breadth_as_of 记成当天（2026-12-09 实际踩到）。
    """
    ref = now_ny.date()
    minutes = now_ny.hour * 60 + now_ny.minute
    if ref.weekday() < 5 and minutes < 16 * 60 + int(settle_min):
        ref = ref - timedelta(days=1)
    while ref.weekday() >= 5:
        ref = ref - timedelta(days=1)
    return ref


def cut_incomplete_bars(df, cutoff):
    """丢掉 date 晚于 cutoff 的行（即当日未完成的 bar）；无 date 列原样返回。"""
    if df is None or "date" not in getattr(df, "columns", []):
        return df
    return df[df["date"].dt.normalize() <= pd.Timestamp(cutoff)]


def update_sp500_breadth(progress_callback=None, write_local: bool = True) -> dict:
    cfg = load_config()
    proxies = get_proxies(cfg)
    tickers = fetch_sp500_tickers(proxies)

    chunk_size = 45
    chunks = [tickers[i : i + chunk_size] for i in range(0, len(tickers), chunk_size)]

    above_50 = valid_50 = above_200 = valid_200 = 0
    # 记录「最后一根日线」的日期：这才是数据的 as-of 日，
    # 不能拿「计算当天」冒充（美国假日跑任务时数值不变但时间戳会变新）。
    latest_bar_date = None

    # 盘中 bar 守卫：只保留「已完成交易日」的日线。cron 延迟到盘中时，
    # 行情源会把当日未完成 bar 一并返回，取 iloc[-1] 就等于把盘中价当收盘价。
    _now_ny = _ny_now()
    _cutoff_d = last_completed_session_ny(_now_ny)
    cutoff = pd.Timestamp(_cutoff_d)
    dropped_bars = 0
    log_msg(
        f"Computing S&P 500 breadth for {len(tickers)} tickers ({len(chunks)} batches); "
        f"NY now={_now_ny:%Y-%m-%d %H:%M}, cutoff={_cutoff_d} (drop in-progress bars)"
    )

    for idx, chunk in enumerate(chunks, start=1):
        if progress_callback:
            progress_callback(idx / len(chunks), f"正在计算标普 500 广度：第 {idx}/{len(chunks)} 批...")

        hist = _fetch_chunk_history(chunk, proxies)
        if hist.empty:
            continue

        hist = hist.reset_index()
        if "symbol" not in hist.columns or "close" not in hist.columns:
            continue

        if "date" in hist.columns:
            hist["date"] = pd.to_datetime(hist["date"], utc=True, errors="coerce").dt.tz_localize(None)

        for _, grp in hist.groupby("symbol"):
            grp = grp.dropna(subset=["close"])
            if "date" in grp.columns:
                grp = grp.sort_values("date")
                _before = len(grp)
                grp = cut_incomplete_bars(grp, cutoff)
                if len(grp) < _before:
                    dropped_bars += 1
            closes = grp["close"].astype(float)
            n = len(closes)
            if n < 50:
                continue

            if "date" in grp.columns:
                try:
                    bar_d = pd.Timestamp(grp["date"].iloc[-1]).normalize()
                    if latest_bar_date is None or bar_d > latest_bar_date:
                        latest_bar_date = bar_d
                except Exception:
                    pass

            latest = float(closes.iloc[-1])
            ma50 = float(closes.tail(50).mean())
            valid_50 += 1
            if latest > ma50:
                above_50 += 1

            if n >= 200:
                ma200 = float(closes.tail(200).mean())
                valid_200 += 1
                if latest > ma200:
                    above_200 += 1

    # 90% 样本门槛：低于此说明抓取大面积失败，宁可不更新也不要出有偏的数
    min_required = int(len(tickers) * MIN_VALID_RATIO)
    if valid_50 < min_required or valid_200 < min_required:
        raise RuntimeError(
            f"Valid stock count too low (50D={valid_50}, 200D={valid_200}, "
            f"required>={min_required}/{len(tickers)})."
        )

    pct_50 = round(above_50 / valid_50 * 100.0, 2)
    pct_200 = round(above_200 / valid_200 * 100.0, 2)

    now_bj = datetime.now(timezone.utc) + timedelta(hours=8)
    today_str = now_bj.strftime("%Y-%m-%d")
    ts_str = now_bj.strftime("%Y-%m-%d %H:%M")
    # 数据 as-of：优先用最后一根日线的日期；取不到时退回「最近已收盘交易日」，
    # 而不是计算当天（否则盘中落地的 run 会把 as-of 记成当天）。
    as_of_str = latest_bar_date.strftime("%Y-%m-%d") if latest_bar_date is not None else _cutoff_d.strftime("%Y-%m-%d")
    if dropped_bars:
        log_msg(f"Guard: dropped in-progress bars for {dropped_bars} symbols (as-of {as_of_str})")
    missing_n = max(0, len(tickers) - valid_50)
    missing_label = f"缺 {missing_n} 只" if missing_n else "全覆盖"

    if write_local:
        latest_cfg = load_config()
        latest_cfg["s5fi_50d"] = pct_50
        latest_cfg["s5th_200d"] = pct_200
        latest_cfg["breadth_updated"] = today_str
        latest_cfg["breadth_updated_ts"] = ts_str
        latest_cfg["breadth_as_of"] = as_of_str
        latest_cfg["breadth_sample_size"] = f"{valid_50}/{len(tickers)}"
        latest_cfg["breadth_missing"] = missing_label
        latest_cfg["proxy_enabled"] = False
        latest_cfg["proxy_url"] = ""
        tmp_file = CONFIG_FILE.with_suffix(".json.tmp")
        tmp_file.write_text(json.dumps(latest_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp_file.replace(CONFIG_FILE)

    # 追加广度历史（供看板做顶背离检测），按 as_of 去重、保留最近 400 条
    try:
        history = []
        if BREADTH_HISTORY_FILE.exists():
            history = json.loads(BREADTH_HISTORY_FILE.read_text(encoding="utf-8"))
            if not isinstance(history, list):
                history = []
        history = [h for h in history if isinstance(h, dict) and h.get("date") != as_of_str]
        history.append({"date": as_of_str, "s5fi": pct_50, "s5th": pct_200})
        history = sorted(history, key=lambda h: str(h.get("date", "")))[-400:]
        BREADTH_HISTORY_FILE.write_text(
            json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except Exception as exc:
        log_msg(f"breadth_history write skipped: {exc}")

    res = {
        "s5fi_50d": pct_50,
        "s5th_200d": pct_200,
        "valid_50": valid_50,
        "valid_200": valid_200,
        "total_tickers": len(tickers),
        "missing": missing_n,
        "as_of": as_of_str,
        "updated_date": today_str,
        "updated_ts": ts_str,
    }
    log_msg(
        f"Breadth updated: S5FI={pct_50}%, S5TH={pct_200}%, "
        f"samples={valid_50}/{len(tickers)} ({missing_label}), as_of={as_of_str}"
    )
    return res


def update_fred_archive_if_key_present() -> None:
    """在 GitHub Actions 中同步永久归档 FRED 历史 CSV（有 Key 走 API，无 Key 自动降级官方 CSV）"""
    api_key = os.getenv("FRED_API_KEY", "").strip()
    session = requests.Session()
    session.headers.update({"User-Agent": "US-Macro-Monitor-Actions"})
    start_date = (datetime.now() - timedelta(days=1300)).strftime("%Y-%m-%d")
    frames = []

    for col_name, series_id in FRED_SERIES.items():
        s_df = None
        if api_key:
            try:
                r = session.get(
                    "https://api.stlouisfed.org/fred/series/observations",
                    params={
                        "series_id": series_id,
                        "api_key": api_key,
                        "file_type": "json",
                        "observation_start": start_date,
                    },
                    timeout=15,
                )
                r.raise_for_status()
                rows = [
                    {"date": item["date"], col_name: float(item["value"])}
                    for item in r.json().get("observations", [])
                    if item.get("value") not in (None, ".")
                ]
                if rows:
                    s_df = pd.DataFrame(rows).set_index("date")
            except Exception as e:
                log_msg(f"FRED API {series_id} warning: {e}")

        if s_df is None:
            try:
                r_csv = session.get(
                    "https://fred.stlouisfed.org/graph/fredgraph.csv",
                    params={"id": series_id, "cosd": start_date},
                    timeout=15,
                )
                r_csv.raise_for_status()
                raw_csv = pd.read_csv(io.StringIO(r_csv.text))
                if not raw_csv.empty and len(raw_csv.columns) >= 2:
                    d_col, v_col = raw_csv.columns[0], raw_csv.columns[1]
                    raw_csv[col_name] = pd.to_numeric(raw_csv[v_col], errors="coerce")
                    clean_csv = raw_csv[[d_col, col_name]].dropna()
                    if not clean_csv.empty:
                        s_df = clean_csv.rename(columns={d_col: "date"}).set_index("date")
            except Exception as e:
                log_msg(f"FRED CSV {series_id} warning: {e}")

        if s_df is not None:
            frames.append(s_df)

    if not frames:
        return

    new_df = pd.concat(frames, axis=1)
    new_df.index = pd.to_datetime(new_df.index)
    new_df = new_df.sort_index()

    if FRED_ARCHIVE_CSV.exists():
        try:
            old_df = pd.read_csv(FRED_ARCHIVE_CSV, index_col=0, parse_dates=True)
            merged = new_df.combine_first(old_df).sort_index()
        except Exception:
            merged = new_df
    else:
        merged = new_df

    merged.to_csv(FRED_ARCHIVE_CSV)
    log_msg(f"FRED archive updated: {len(merged)} rows saved to {FRED_ARCHIVE_CSV.name}.")


# =========================================================
# 每日状态快照归档（供看板实现「按状态跃迁告警」）
# 阈值与 us_macro_dashboard.py 中的 TH 保持严格一致
# =========================================================
_TH = {
    "hy_oas":     {"warn": 350.0,  "crit": 450.0},
    "hy_d20":     {"warn": 40.0,   "crit": 50.0},
    "ccc_oas":    {"warn": 1000.0, "crit": 1300.0},
    # 与主程序 TH 同步：1.00→1.03 死区，避免 0.98↔1.01 的摆动翻灯
    "vix_ratio":  {"warn": 1.03,   "crit": 1.10},
    "erp_pct":    {"warn": 35.0,   "crit": 20.0},
    # erp_buffer 仅展示、不投票（档位恒被 erp_pct 支配），保留是为了与主程序 TH 逐项对齐
    "erp_buffer": {"warn": 100.0,  "crit": 40.0},
    # 与 us_macro_dashboard.py 的 TH 保持一致：实际利率走归档分位 + Δ20d 双条件
    "real10":     {"warn": 90.0,   "crit": 95.0},
    "real10_d20": {"warn": 25.0,   "crit": 40.0},
    "s5fi":       {"warn": 55.0,   "crit": 40.0},
    "s5th":       {"warn": 55.0,   "crit": 40.0},
    "rsp_spy":    {"warn": -1.0,   "crit": -2.0},
    # MOVE：与主程序 grade_move 同口径（1 年窗口分位 + Δ20d，不写死绝对点位）
    "move_pct":   {"warn": 85.0,   "crit": 95.0},
    "move_d20":   {"warn": 20.0,   "crit": 35.0},
    # 绝对地板：<95 直接绿、95–105 最高黄、≥105 才按分位/Δ 判红（防低波年份把 94 判成 p95 红灯）
    "move_abs":   {"warn": 95.0,   "crit": 105.0},
    "aaii":       {"warn": 20.0,   "crit": 30.0, "low": -25.0},
}
_ERP_ANCHORS = [
    (0.0, 5.0), (0.5, 12.0), (1.0, 22.0), (1.5, 35.0), (2.0, 50.0),
    (2.5, 62.0), (3.0, 74.0), (3.5, 85.0), (4.0, 92.0),
]
_LEVEL_RANK = {"green": 2, "yellow": 1, "red": 0}


def _erp_pct(val: float | None) -> float | None:
    if val is None:
        return None
    if val <= _ERP_ANCHORS[0][0]:
        return 2.0
    if val >= _ERP_ANCHORS[-1][0]:
        return 97.0
    for (x0, y0), (x1, y1) in zip(_ERP_ANCHORS, _ERP_ANCHORS[1:]):
        if x0 <= val <= x1:
            return round(y0 + (val - x0) / (x1 - x0) * (y1 - y0), 1)
    return None


def _grade_hi(v, key):
    if v is None:
        return "unknown"
    return "red" if v >= _TH[key]["crit"] else ("yellow" if v >= _TH[key]["warn"] else "green")


def _grade_lo(v, key):
    if v is None:
        return "unknown"
    return "green" if v >= _TH[key]["warn"] else ("yellow" if v >= _TH[key]["crit"] else "red")


def _worst(*lvs):
    valid = [lv for lv in lvs if lv in _LEVEL_RANK]
    return min(valid, key=lambda lv: _LEVEL_RANK[lv]) if valid else "unknown"


def _nudge(lv, pct):
    return "yellow" if (lv == "green" and pct is not None and pct >= 85.0) else lv


def _grade_real10(pct_rank, d20_bp):
    """与主程序 grade_real10 同口径：水平分位与 Δ20d 取更差档。"""
    if pct_rank is None and d20_bp is None:
        return "unknown"
    return _worst(_grade_hi(pct_rank, "real10"), _grade_hi(d20_bp, "real10_d20"))


def _grade_move(pct_rank, d20, move_px=None):
    """与主程序 grade_move 同口径：1 年窗口分位 / Δ20d 取更差档，再套绝对地板护栏。"""
    if pct_rank is None and d20 is None:
        return "unknown"
    lv = _worst(_grade_hi(pct_rank, "move_pct"), _grade_hi(d20, "move_d20"))
    if move_px is None:
        return lv
    if move_px < _TH["move_abs"]["warn"]:
        return "green"
    if move_px < _TH["move_abs"]["crit"]:
        return "yellow" if lv == "red" else lv
    return lv


def _trend_cap(lv_brd, lv_rsp, lv_cta, lv_aaii):
    """与主程序 apply_trend_cap 同口径：RSP/SPY 不得单独把趋势层打红。

    广度还健康（绿）且 CTA 尚未破位（非红）时，RSP/SPY 独红封顶黄灯；
    广度转黄/红，或 CTA 已破减仓位，才允许升红。
    """
    lv = _worst(lv_brd, lv_rsp, lv_cta, lv_aaii)
    if lv == "red" and lv_rsp == "red" and lv_brd == "green" and lv_cta != "red":
        return "yellow"
    return lv


# ---- FOMC 点阵图（SEP）：一年只发布 4 次，抓取失败就保留上一次的值，绝不写空 ----------
# URL 依赖会议日期（fomcprojtablYYYYMMDD.htm），所以维护一份 SEP 会议日期表；
# 每次取「今天之前最近一个」，404（表还没发布）就跳过。
SEP_MEETINGS = (
    "2026-09-16",
    "2026-12-09",
    "2027-03-17",
    "2027-06-09",
    "2027-09-15",
    "2027-11-17",
)
SEP_URL_TMPL = "https://www.federalreserve.gov/monetarypolicy/fomcprojtabl{}.htm"
SEP_HORIZONS = ("2026", "2027", "2028", "2029", "longer")


def _numeric_cells(row_html: str) -> list[float]:
    """抽取一行里的纯数字单元格（'4.1' 收、'4.6–4.9' 和 '&nbsp;' 不收），保持列序。"""
    vals = []
    for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.S):
        txt = re.sub(r"<[^>]+>", "", cell).replace("&nbsp;", " ")
        txt = re.sub(r"\s+", "", txt)
        if re.fullmatch(r"\d+(\.\d+)?", txt):
            vals.append(float(txt))
    return vals


def parse_sep_html(html: str) -> dict | None:
    """从 SEP 页面解析联邦基金利率中位数（本期 + 上一次），纯函数便于离线回归。

    页面 Table 1 的 Memo 行依次是：中位数(5 年) → 集中趋势(5 段区间) → 全体区间(5 段)，
    紧随其后是一行 "September projection" 给出上次同名行的数值。
    只取每行的前 5 个纯数字即可（区间含 '–' 或 '-'，会被过滤掉）。
    """
    if not html:
        return None
    cur = prev = None
    for row in re.findall(r"<tr.*?</tr>", html, re.S | re.I):
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", row))
        if cur is None and "Federal funds rate" in txt:
            nums = _numeric_cells(row)
            if len(nums) >= len(SEP_HORIZONS):
                cur = nums[: len(SEP_HORIZONS)]
            continue
        if cur is not None and prev is None and "September projection" in txt:
            nums = _numeric_cells(row)
            if len(nums) >= len(SEP_HORIZONS):
                prev = nums[: len(SEP_HORIZONS)]
                break
    if cur is None:
        return None
    out = dict(zip(SEP_HORIZONS, cur))
    if prev is not None:
        out.update({f"prev_{k}": v for k, v in zip(SEP_HORIZONS, prev)})
    return out


def fetch_sep_path(now_ny: datetime | None = None) -> tuple[str, dict] | None:
    """抓最近一次已开完的 SEP 表；任何失败都返回 None（保留旧值）。"""
    now_ny = now_ny or _ny_now()
    today = now_ny.date()
    cands = [m for m in SEP_MEETINGS if datetime.strptime(m, "%Y-%m-%d").date() <= today]
    if not cands:
        return None
    meeting = cands[-1]
    url = SEP_URL_TMPL.format(meeting.replace("-", ""))
    try:
        r = requests.get(url, timeout=20, headers={"User-Agent": "US-Macro-Monitor-Actions"})
        if r.status_code != 200:
            log_msg(f"SEP {meeting}: HTTP {r.status_code}（表可能还没发布），保留旧值")
            return None
        parsed = parse_sep_html(r.text)
        if not parsed:
            log_msg(f"SEP {meeting}: 解析失败（页面结构可能变了），保留旧值")
            return None
        return meeting, parsed
    except Exception as e:  # 网络/证书/超时都不该让整条流水线失败
        log_msg(f"SEP {meeting} fetch failed: {e}")
        return None


def update_sep_path(write_local: bool = True) -> dict | None:
    """把 SEP 点阵写进 macro_config.json（内容没变就不写，避免无谓提交）。"""
    got = fetch_sep_path()
    if not got:
        return None
    meeting, parsed = got
    cur = {k: parsed[k] for k in SEP_HORIZONS if k in parsed}
    prev = {k: parsed[f"prev_{k}"] for k in SEP_HORIZONS if f"prev_{k}" in parsed}
    idx = SEP_MEETINGS.index(meeting)
    prev_meeting = SEP_MEETINGS[idx - 1] if idx > 0 else None

    cfg = load_config()
    if cfg.get("sep_meeting") == meeting and cfg.get("sep_path") == cur:
        return None
    cfg["sep_meeting"] = meeting
    cfg["sep_prev_meeting"] = prev_meeting
    cfg["sep_path"] = cur
    cfg["sep_path_prev"] = prev
    cfg["sep_updated"] = _ny_now().strftime("%Y-%m-%d")
    if write_local:
        tmp_file = CONFIG_FILE.with_suffix(".json.tmp")
        tmp_file.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp_file.replace(CONFIG_FILE)
    log_msg(
        f"SEP updated ({meeting}): "
        + ", ".join(f"{k}={v}" for k, v in cur.items())
        + (f" | prev={prev_meeting} " + ", ".join(f"{k}={v}" for k, v in prev.items()) if prev else "")
    )
    return cfg


def parse_target_upper_csv(text: str) -> tuple[str, float] | None:
    """解析 FRED graph CSV（observation_date,DFEDTARU），取最后一个有效行。"""
    vals = []
    for line in (text or "").strip().splitlines()[1:]:
        parts = [p.strip() for p in line.strip().split(",")]
        if len(parts) != 2 or parts[1] in ("", "."):
            continue
        try:
            vals.append((parts[0], float(parts[1])))
        except ValueError:
            continue
    return vals[-1] if vals else None


def fetch_policy_target(timeout: int = 20) -> tuple[str, float] | None:
    """联邦基金目标区间上限（DFEDTARU），返回 (as-of 日期, 值)。

    单独抓、不并入 fred_macro_archive.csv：该序列按**自然日**发布（含周末与假日），
    一旦进 FRED_SERIES 的并集，归档会从 934 行涨到 1304 行、塞满只有它一列的周末行。
    """
    start = (datetime.now(timezone.utc) - timedelta(days=45)).strftime("%Y-%m-%d")
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFEDTARU&cosd={start}"
    try:
        r = requests.get(url, timeout=timeout, headers={"User-Agent": "US-Macro-Monitor-Actions"})
        if r.status_code != 200:
            log_msg(f"DFEDTARU: HTTP {r.status_code}，保留旧值")
            return None
        return parse_target_upper_csv(r.text)
    except Exception as e:
        log_msg(f"DFEDTARU fetch failed: {e}")
        return None


def update_policy_target(write_local: bool = True) -> None:
    """把「当前目标区间上限」写进 config（变动次日生效，所以要带 as-of）。"""
    got = fetch_policy_target()
    if not got:
        return
    asof, upper = got
    cfg = load_config()
    if cfg.get("policy_target_upper") == upper and cfg.get("policy_target_asof") == asof:
        return
    cfg["policy_target_upper"] = upper
    cfg["policy_target_asof"] = asof
    if write_local:
        tmp_file = CONFIG_FILE.with_suffix(".json.tmp")
        tmp_file.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp_file.replace(CONFIG_FILE)
    log_msg(f"Policy target updated: {upper:.2f} (as-of {asof})")


def update_state_history() -> dict | None:
    """汇总当日三层与 9 项细项判定，追加写入 state_history.json（按日期去重，保留 400 条）。"""
    cfg = load_config()
    proxies = get_proxies(cfg)
    fred_df = pd.DataFrame()
    if FRED_ARCHIVE_CSV.exists():
        try:
            fred_df = pd.read_csv(FRED_ARCHIVE_CSV, index_col=0, parse_dates=True).sort_index()
        except Exception:
            pass

    def _fser(col):
        if fred_df.empty or col not in fred_df.columns:
            return None
        s = fred_df[col].dropna()
        return s if not s.empty else None

    hy_s = _fser("HY_OAS")
    ccc_s = _fser("CCC_OAS")
    vix_s = _fser("VIXCLS")
    vix3m_s = _fser("VIX3M")
    dgs10_s = _fser("DGS10")
    spx_s = _fser("SP500")

    hy_bps = float(hy_s.iloc[-1] * 100.0) if hy_s is not None else None
    hy_d20 = float((hy_s.iloc[-1] - hy_s.iloc[-21]) * 100.0) if (hy_s is not None and len(hy_s) >= 21) else None
    hy_pct = float((hy_s <= hy_s.iloc[-1]).mean() * 100.0) if hy_s is not None else None

    ccc_bps = float(ccc_s.iloc[-1] * 100.0) if ccc_s is not None else None
    ccc_pct = float((ccc_s <= ccc_s.iloc[-1]).mean() * 100.0) if ccc_s is not None else None

    vix_ratio = None
    if vix_s is not None and vix3m_s is not None and float(vix3m_s.iloc[-1]) > 0:
        vix_ratio = round(float(vix_s.iloc[-1]) / float(vix3m_s.iloc[-1]), 3)

    # 拉取 RSP / SPY 60 天收盘算相对强度，并顺手补 SPX 最新收盘与 VIX 期限结构
    # VIX 优先用行情源：FRED 的 VIXCLS/VIX3M 常慢一天（当天行只有 T10YIE/T10Y2Y 有值），
    # 会让归档里的 vix 比页面落后一个交易日，从而在页面上报出「假跃迁」。
    rsp_spy_dev = None
    spx_px = float(spx_s.iloc[-1]) if spx_s is not None else None
    vix_ratio_src = "fred"
    # MOVE：1 年日线窗口的分位 + Δ20d（与主程序 grade_move 同口径；窗口必须同为 1 年）
    move_pct_rank = None
    move_d20 = None
    move_last_px = None
    try:
        tq_kw = {"timeout": 15}
        if proxies:
            tq_kw["proxies"] = proxies
        tq = Ticker(["RSP", "SPY", "^GSPC", "^VIX", "^VIX3M", "^MOVE"], **tq_kw)
        h = tq.history(period="1y", interval="1d")
        if isinstance(h, pd.DataFrame) and not h.empty:
            h = h.reset_index()
            if "date" in h.columns:
                h["date"] = pd.to_datetime(h["date"], utc=True, errors="coerce").dt.tz_localize(None)
                # 同一道盘中守卫：快照代表「已收盘的一场」，不能拿盘中价当收盘
                h = cut_incomplete_bars(h, last_completed_session_ny(_ny_now()))
            rsp_sub = h[h["symbol"] == "RSP"].dropna(subset=["close"]).sort_values("date").set_index("date")["close"]
            spy_sub = h[h["symbol"] == "SPY"].dropna(subset=["close"]).sort_values("date").set_index("date")["close"]
            ratio = (rsp_sub / spy_sub).dropna()
            if len(ratio) >= 20:
                ma20 = float(ratio.tail(20).mean())
                if ma20 > 0:
                    rsp_spy_dev = round((float(ratio.iloc[-1]) / ma20 - 1.0) * 100.0, 2)
            gspc_sub = h[h["symbol"] == "^GSPC"].dropna(subset=["close"]).sort_values("date")
            if not gspc_sub.empty:
                spx_px = float(gspc_sub["close"].iloc[-1])
            vix_sub = h[h["symbol"] == "^VIX"].dropna(subset=["close"]).sort_values("date")
            vix3m_sub = h[h["symbol"] == "^VIX3M"].dropna(subset=["close"]).sort_values("date")
            if not vix_sub.empty and not vix3m_sub.empty:
                _v3m = float(vix3m_sub["close"].iloc[-1])
                _vixq = float(vix_sub["close"].iloc[-1])
                if _v3m > 0 and _vixq > 0:
                    vix_ratio = round(_vixq / _v3m, 3)
                    vix_ratio_src = "quote"
            move_sub = h[h["symbol"] == "^MOVE"].dropna(subset=["close"]).sort_values("date").set_index("date")["close"]
            if len(move_sub) >= 120:
                _mv_last = float(move_sub.iloc[-1])
                move_last_px = _mv_last
                move_pct_rank = round(float((move_sub <= _mv_last).mean() * 100.0), 1)
                if len(move_sub) >= 21:
                    move_d20 = round(_mv_last - float(move_sub.iloc[-21]), 1)
    except Exception as e:
        log_msg(f"RSP/SPY/SPX/VIX/MOVE fetch for state_history warning: {e}")

    tnx_val = float(dgs10_s.iloc[-1]) if dgs10_s is not None else None
    fwd_eps = float(cfg.get("forward_eps") or 0)
    erp = ((100.0 * fwd_eps / spx_px) - tnx_val) if (spx_px and fwd_eps > 0 and tnx_val is not None) else None
    erp_p = _erp_pct(erp)
    erp_buf = round(erp * 100.0, 0) if erp is not None else None

    # 10Y 实际利率（DFII10）：估值层第 2 票，取代原先重复计票的 erp_buffer
    real10_s = _fser("DFII10")
    real10_pct = float((real10_s <= real10_s.iloc[-1]).mean() * 100.0) if real10_s is not None else None
    real10_d20 = (
        float((real10_s.iloc[-1] - real10_s.iloc[-21]) * 100.0)
        if (real10_s is not None and len(real10_s) >= 21) else None
    )

    # 广度样本护栏 (>=90%)
    m_bd = re.match(r"^(\d+)/(\d+)$", str(cfg.get("breadth_sample_size", "")).strip())
    bd_ok = bool(m_bd) and (int(m_bd.group(1)) / max(1, int(m_bd.group(2))) >= 0.90)
    s5fi = float(cfg["s5fi_50d"]) if (bd_ok and cfg.get("s5fi_50d") is not None) else None
    s5th = float(cfg["s5th_200d"]) if (bd_ok and cfg.get("s5th_200d") is not None) else None

    aaii_sp = (
        float(cfg["aaii_bullish"]) - float(cfg["aaii_bearish"])
        if (cfg.get("aaii_bullish") is not None and cfg.get("aaii_bearish") is not None)
        else None
    )

    lv_hy = _nudge(_worst(_grade_hi(hy_bps, "hy_oas"), _grade_hi(hy_d20, "hy_d20")), hy_pct)
    lv_ccc = _nudge(_grade_hi(ccc_bps, "ccc_oas"), ccc_pct)
    lv_vix = _grade_hi(vix_ratio, "vix_ratio")
    lv_move = _grade_move(move_pct_rank, move_d20, move_last_px)
    lv_erp_pct = _grade_lo(erp_p, "erp_pct")
    lv_real10 = _grade_real10(real10_pct, real10_d20)
    lv_brd = _worst(_grade_lo(s5fi, "s5fi"), _grade_lo(s5th, "s5th"))
    lv_rsp = _grade_lo(rsp_spy_dev, "rsp_spy")

    if spx_px is None or cfg.get("cta_neutral_lvl") is None or cfg.get("cta_sell_lvl") is None:
        lv_cta = "unknown"
    elif spx_px >= float(cfg["cta_neutral_lvl"]):
        lv_cta = "green"
    elif spx_px > float(cfg["cta_sell_lvl"]):
        lv_cta = "yellow"
    else:
        lv_cta = "red"

    if aaii_sp is None:
        lv_aaii = "unknown"
    elif aaii_sp >= _TH["aaii"]["crit"]:
        lv_aaii = "red"
    elif aaii_sp >= _TH["aaii"]["warn"]:
        lv_aaii = "yellow"
    else:
        lv_aaii = "green"

    # 快照日期 = 广度的 as-of；再夹一道上限，保证永远不会记到「还没收盘的今天」
    # （config 可能是别的 run 写的、也可能被盘中 run 污染过，不能盲信）
    _cap = last_completed_session_ny(_ny_now()).strftime("%Y-%m-%d")
    snap_date = str(cfg.get("breadth_as_of") or _cap)
    if snap_date > _cap:
        log_msg(f"Guard: breadth_as_of {snap_date} 晚于最近已收盘交易日 {_cap}，按 {_cap} 记录")
        snap_date = _cap
    entry = {
        "date": snap_date,
        "stress": _worst(lv_hy, lv_ccc, lv_vix, lv_move),
        "valuation": _worst(lv_erp_pct, lv_real10),
        "trend": _trend_cap(lv_brd, lv_rsp, lv_cta, lv_aaii),
        "items": {
            "hy": lv_hy,
            "ccc": lv_ccc,
            "vix": lv_vix,
            "move": lv_move,
            "erp_pct": lv_erp_pct,
            "real10": lv_real10,
            "breadth": lv_brd,
            "rsp_spy": lv_rsp,
            "cta": lv_cta,
            "aaii": lv_aaii,
        },
    }

    history = []
    if STATE_HISTORY_FILE.exists():
        try:
            raw = json.loads(STATE_HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                history = raw
        except Exception:
            history = []
    history = [h for h in history if isinstance(h, dict) and h.get("date") != snap_date]
    history.append(entry)
    history = sorted(history, key=lambda h: str(h.get("date", "")))[-400:]
    STATE_HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log_msg(
        f"State history updated ({snap_date}): stress={entry['stress']}, "
        f"valuation={entry['valuation']}, trend={entry['trend']} (total {len(history)} records)"
    )
    return entry


if __name__ == "__main__":
    update_sp500_breadth(write_local=True)
    update_fred_archive_if_key_present()
    update_policy_target(write_local=True)
    update_sep_path(write_local=True)
    update_state_history()
