"""AKShare data access v1.3: Eastmoney first, current Sina fallback for A-share snapshots.

The Sina fallback is intentionally *partial*: unknown turnover / volume-ratio /
free-float market cap remain NaN and must never be called passing metrics.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Callable
import math
import pandas as pd

TZ = ZoneInfo("Asia/Shanghai")
# Avoid hammering Eastmoney after its server explicitly rate-limits this IP.
_EM_BLOCKED_UNTIL: datetime | None = None

def _em_blocked() -> bool:
    return _EM_BLOCKED_UNTIL is not None and now_cn() < _EM_BLOCKED_UNTIL

def _record_em_failure(exc: Exception) -> None:
    global _EM_BLOCKED_UNTIL
    s = type(exc).__name__ + " " + str(exc)
    if any(token in s.lower() for token in ("ratelimit", "remote end closed", "push2", "429")):
        _EM_BLOCKED_UNTIL = now_cn() + timedelta(minutes=20)



def now_cn() -> datetime:
    return datetime.now(TZ)


def _ak():
    try:
        import akshare as ak
    except ImportError as e:
        raise RuntimeError("没有安装AKShare，请在requirements.txt中检查依赖。") from e
    return ak


def _resolve(ak, *names):
    for name in names:
        f = getattr(ak, name, None)
        if callable(f):
            return f
    raise RuntimeError("当前AKShare版本未提供对应接口：" + ", ".join(names))


_REQUIRED_COLUMNS = (
    "代码", "名称", "最新价", "涨跌幅", "成交额", "换手率",
    "量比", "流通市值", "振幅", "最高", "最低", "今开",
)


def _normalize_source_columns(raw: pd.DataFrame, source: str) -> pd.DataFrame:
    if not isinstance(raw, pd.DataFrame) or raw.empty:
        raise RuntimeError(f"{source}返回空行情")
    df = raw.copy()
    rename = {
        "code": "代码", "symbol": "代码", "name": "名称", "trade": "最新价",
        "changepercent": "涨跌幅", "amount": "成交额", "turnoverratio": "换手率",
        "nmc": "流通市值", "high": "最高", "low": "最低", "open": "今开",
        "latest": "最新价", "price": "最新价", "现价": "最新价",
        "成交金额": "成交额", "流通市值(元)": "流通市值",
    }
    # Do not overwrite known Chinese column names if alternate names coexist.
    for old, new in rename.items():
        if old in df.columns and new not in df.columns:
            df.rename(columns={old: new}, inplace=True)
    for field in _REQUIRED_COLUMNS:
        if field not in df.columns:
            df[field] = math.nan
    if df["代码"].isna().all() or df["最新价"].isna().all():
        raise RuntimeError(f"{source}没有代码或价格字段，无法安全使用")
    for col in ("最新价", "涨跌幅", "成交额"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    if df["最新价"].gt(0).sum() == 0 or df["成交额"].gt(0).sum() == 0:
        raise RuntimeError(f"{source}没有有效成交报价")
    if df["涨跌幅"].notna().sum() == 0:
        raise RuntimeError(f"{source}涨跌幅全部缺失")
    df["行情来源"] = source
    return df


def spot_snapshot() -> tuple[pd.DataFrame, datetime]:
    """Fetch a new live-request snapshot, never fabricate a fallback quote.

    Eastmoney has more fields but its push2 backend may rate-limit cloud IPs.
    The Sina fallback lacks some screening metrics; leave those missing.
    """
    ak = _ak()
    errors = []
    for function_name, source in (
        ("stock_zh_a_spot_em", "东方财富"),
        ("stock_zh_a_spot_sina", "新浪财经（备用，部分指标缺失）"),
    ):
        if function_name.endswith("_em") and _em_blocked():
            errors.append("东方财富: 当前IP处于限流冷却期，跳过重复请求")
            continue
        f = getattr(ak, function_name, None)
        if not callable(f):
            errors.append(f"{source}: AKShare版本没有{function_name}")
            continue
        try:
            d = _normalize_source_columns(f(), source)
            return d, now_cn()  # retrieval completion time, not exchange timestamp
        except Exception as exc:
            if function_name.endswith("_em"):
                _record_em_failure(exc)
            errors.append(f"{source}: {type(exc).__name__}: {str(exc)[:115]}")
    raise RuntimeError(
        "东方财富与新浪备用接口均不可用。不要连续快速点击重试；云服务器可能受到限流。"
        " 详细原因：" + " | ".join(errors)
    )


def daily_hist(symbol: str) -> pd.DataFrame:
    """Use Eastmoney; if it fails, try Sina daily data without inventing values."""
    ak = _ak()
    now = now_cn()
    start = (now - timedelta(days=120)).strftime("%Y%m%d")
    end = now.strftime("%Y%m%d")
    errors = []
    if not _em_blocked():
        try:
            f = _resolve(ak, "stock_zh_a_hist_em")
            d = f(symbol=symbol, period="daily", start_date=start, end_date=end, adjust="")
            if not isinstance(d, pd.DataFrame) or d.empty:
                raise RuntimeError("日K数据为空")
            return d
        except Exception as exc:
            _record_em_failure(exc)
            errors.append(f"东方财富:{type(exc).__name__}")
    else:
        errors.append("东方财富: 限流冷却期已跳过")
    # Sina's data are in English in some AKShare releases.
    exchange = "sh" if symbol.startswith(("6", "9")) else "bj" if symbol.startswith(("4", "8")) else "sz"
    for fn_name in ("stock_zh_a_hist_sina", "stock_zh_a_daily_sina", "stock_zh_a_daily"):
        fn = getattr(ak, fn_name, None)
        if not callable(fn):
            continue
        try:
            d = fn(symbol=exchange + symbol, start_date=start, end_date=end, adjust="")
            if not isinstance(d, pd.DataFrame) or d.empty:
                raise RuntimeError("日K数据为空")
            d = d.rename(columns={"date":"日期", "day":"日期", "close":"收盘",
                                  "open":"开盘", "high":"最高", "low":"最低",
                                  "volume":"成交量"})
            if "日期" not in d.columns or "收盘" not in d.columns:
                raise RuntimeError("备用日K缺少日期或收盘字段")
            return d
        except Exception as exc:
            errors.append(f"新浪日K:{type(exc).__name__}")
    raise RuntimeError("日K历史源不可用：" + " | ".join(errors))


def minute_hist(symbol: str) -> pd.DataFrame:
    """Try Eastmoney, then Sina 1-minute bars with verified column/unit mapping.

    Sina's volume is shares, converted to 100-share lots for the screener's
    VWAP calculation. Minute history is never fabricated for closed markets.
    """
    ak = _ak()
    errors: list[str] = []
    today = now_cn().strftime("%Y-%m-%d")
    if not _em_blocked():
        try:
            f = _resolve(ak, "stock_zh_a_hist_min_em")
            d = f(symbol=symbol, start_date=f"{today} 09:30:00",
                  end_date=f"{today} 15:01:00", period="1", adjust="")
            if not isinstance(d, pd.DataFrame) or d.empty:
                raise RuntimeError("东方财富分钟行情为空")
            return d
        except Exception as exc:
            _record_em_failure(exc)
            errors.append("东财分钟线：" + type(exc).__name__)
    else:
        errors.append("东财分钟线：限流冷却")

    exchange = "sh" if symbol.startswith(("6", "9")) else "bj" if symbol.startswith(("4", "8", "9")) else "sz"
    for name in ("stock_zh_a_hist_min_sina", "stock_zh_a_minute"):
        f = getattr(ak, name, None)
        if not callable(f):
            continue
        try:
            d = f(symbol=exchange + symbol, period="1", adjust="")
            if not isinstance(d, pd.DataFrame) or d.empty:
                raise RuntimeError("新浪1分钟行情为空")
            d = d.rename(columns={"day":"时间", "open":"开盘", "high":"最高", 
                                  "low":"最低", "close":"收盘", 
                                  "volume":"成交量", "amount":"成交额"})
            if any(field not in d.columns for field in ("时间", "收盘", "成交量", "成交额")):
                raise RuntimeError("新浪分钟线缺少时间/价格/成交量/成交额")
            d["时间"] = pd.to_datetime(d["时间"], errors="coerce")
            d = d[d["时间"].dt.strftime("%Y-%m-%d") == today].copy()
            if d.empty:
                raise RuntimeError("新浪最新分钟线并非今天的数据")
            # Sina volume is in shares; normalize to lots (100 shares) as
            # required by the existing screener _minute_checks VWAP formula.
            d["成交量"] = pd.to_numeric(d["成交量"], errors="coerce") / 100.0
            d["成交额"] = pd.to_numeric(d["成交额"], errors="coerce")
            d["收盘"] = pd.to_numeric(d["收盘"], errors="coerce")
            return d
        except Exception as exc:
            errors.append("新浪分钟线：" + type(exc).__name__ + " " + str(exc)[:80])
    raise RuntimeError("1分钟行情源不可用：" + " | ".join(errors))


def industry_mapping(limit: int = 4, report: Callable[[str], None] | None = None) -> tuple[dict[str, tuple[str, float]], list[str]]:
    """Industry data unavailable must become 'unknown', not a failed score."""
    if _em_blocked():
        return {}, ["东方财富处于限流冷却期，行业板块指标待核实"]
    ak = _ak()
    errors: list[str] = []
    mapping: dict[str, tuple[str, float]] = {}
    try:
        boards = _resolve(ak, "stock_board_industry_name_em")()
        if not isinstance(boards, pd.DataFrame) or boards.empty:
            return {}, ["行业排行不可用"]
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
                if comp is None or comp.empty:
                    errors.append(f"{board} 行业成分股为空")
                    continue
                key = next((k for k in ("代码", "股票代码", "证券代码") if k in comp), None)
                if not key:
                    errors.append(f"{board} 无成分股代码字段")
                    continue
                for value in comp[key].dropna():
                    code = str(value).split(".")[0].zfill(6)
                    mapping[code] = (board, change)
            except Exception as exc:
                errors.append(f"{board} 成分股失败：{type(exc).__name__}")
    except Exception as exc:
        _record_em_failure(exc)
        errors.append("行业行情失败：" + type(exc).__name__)
    return mapping, errors
