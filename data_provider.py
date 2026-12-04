"""AKShare adapters. Any upstream failure is surfaced, never replaced by sample prices."""
from __future__ import annotations
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Callable
import pandas as pd

TZ = ZoneInfo("Asia/Shanghai")


def now_cn() -> datetime:
    return datetime.now(TZ)


def _ak():
    try:
        import akshare as ak
    except ImportError as e:
        raise RuntimeError("没有安装AKShare，请按README安装依赖。") from e
    return ak


def _resolve(ak, *names):
    for name in names:
        f = getattr(ak, name, None)
        if callable(f):
            return f
    raise RuntimeError("当前AKShare版本没有相应行情接口（尝试：" + ", ".join(names) + "）")


def spot_snapshot() -> tuple[pd.DataFrame, datetime]:
    f = _resolve(_ak(), "stock_zh_a_spot_em")
    d = f()
    completed = now_cn()  # NOT exchange quote timestamp
    if not isinstance(d, pd.DataFrame) or d.empty:
        raise RuntimeError("全市场行情返回空表，未进行筛选。")
    return d, completed


def daily_hist(symbol: str) -> pd.DataFrame:
    f = _resolve(_ak(), "stock_zh_a_hist_em", "stock_zh_a_hist")
    day = now_cn()
    start = (day - timedelta(days=115)).strftime("%Y%m%d")
    end = day.strftime("%Y%m%d")
    # Unadjusted prices should be compared with unadjusted intraday snapshot.
    d = f(symbol=symbol, period="daily", start_date=start, end_date=end, adjust="")
    if not isinstance(d, pd.DataFrame):
        raise RuntimeError("日K行情格式错误")
    return d


def minute_hist(symbol: str) -> pd.DataFrame:
    f = _resolve(_ak(), "stock_zh_a_hist_min_em")
    today = now_cn().strftime("%Y-%m-%d")
    d = f(symbol=symbol, start_date=f"{today} 09:30:00", end_date=f"{today} 15:01:00",
          period="1", adjust="")
    if not isinstance(d, pd.DataFrame):
        raise RuntimeError("1分钟行情格式错误")
    return d


def industry_mapping(limit: int = 4, report: Callable[[str], None] | None = None) -> tuple[dict[str, tuple[str, float]], list[str]]:
    ak = _ak()
    errors: list[str] = []
    mapping: dict[str, tuple[str, float]] = {}
    try:
        boards = _resolve(ak, "stock_board_industry_name_em")()
        if not isinstance(boards, pd.DataFrame) or boards.empty:
            return {}, ["无法获取行业排行"]
        name = next((k for k in ("板块名称", "行业名称", "名称") if k in boards), None)
        pct = next((k for k in ("涨跌幅", "涨跌幅(%)") if k in boards), None)
        if not name or not pct:
            return {}, ["行业排行缺少名称或涨幅字段"]
        boards = boards.copy()
        boards[pct] = pd.to_numeric(boards[pct], errors="coerce")
        boards = boards.dropna(subset=[pct]).sort_values(pct, ascending=False).head(limit)
        for _, b in boards.iterrows():
            board, change = str(b[name]), float(b[pct])
            if report:
                report(board)
            try:
                comp = _resolve(ak, "stock_board_industry_cons_em")(symbol=board)
                key = next((k for k in ("代码", "股票代码", "证券代码") if k in comp), None)
                if comp is None or comp.empty or not key:
                    errors.append(f"{board} 行业成分股不可用")
                    continue
                for x in comp[key].dropna():
                    code = str(x).split(".")[0].zfill(6)
                    mapping[code] = (board, change)
            except Exception as e:
                errors.append(f"{board} 成分股查询失败：{type(e).__name__}")
    except Exception as e:
        errors.append("行业行情查询失败：" + type(e).__name__)
    return mapping, errors
