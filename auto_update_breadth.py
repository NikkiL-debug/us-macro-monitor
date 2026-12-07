from __future__ import annotations

import io
import json
import os
import re
import time
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from pathlib import Path

import pandas as pd
import requests
from yahooquery import Ticker

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "macro_config.json"
FRED_ARCHIVE_CSV = BASE_DIR / "fred_macro_archive.csv"
TICKER_CACHE_FILE = BASE_DIR / "sp500_tickers_cache.json"
# 广度历史序列：供看板做「指数新高 vs 广度未新高」顶背离检测
BREADTH_HISTORY_FILE = BASE_DIR / "breadth_history.json"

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
    "T10YIE": "T10YIE",
    "DFII10": "DFII10",
    "VIXCLS": "VIXCLS",
    # 新增：期限利差（宏观周期领先量）与 3M VIX（VIX 期限结构分母）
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
    log_msg(f"Computing S&P 500 breadth for {len(tickers)} tickers ({len(chunks)} batches)...")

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
    # 数据 as-of：优先用最后一根日线的日期，取不到才退回计算日
    as_of_str = latest_bar_date.strftime("%Y-%m-%d") if latest_bar_date is not None else today_str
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
    """可选：在 GitHub Actions 中同步永久归档 FRED OAS 历史 CSV"""
    api_key = os.getenv("FRED_API_KEY", "").strip()
    if not api_key:
        log_msg("FRED_API_KEY not set in env; skipping FRED CSV archive step.")
        return

    session = requests.Session()
    session.headers.update({"User-Agent": "US-Macro-Monitor-Actions"})
    start_date = (datetime.now() - timedelta(days=1300)).strftime("%Y-%m-%d")
    frames = []

    for col_name, series_id in FRED_SERIES.items():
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
                frames.append(pd.DataFrame(rows).set_index("date"))
        except Exception as e:
            log_msg(f"FRED {series_id} warning: {e}")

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


if __name__ == "__main__":
    update_sp500_breadth(write_local=True)
    update_fred_archive_if_key_present()
