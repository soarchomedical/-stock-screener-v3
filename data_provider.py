"""AKShare data access V1.4: Eastmoney / Tencent / Sina with honest quote provenance.

The Sina fallback is intentionally *partial*: unknown turnover / volume-ratio /
free-float market cap remain NaN and must never be called passing metrics.
"""
from __future__ import annotations

from datetime import datetime, timedelta, date, time
from zoneinfo import ZoneInfo
from typing import Callable
import math
import re
import pandas as pd

TZ = ZoneInfo("Asia/Shanghai")
_LAST_SNAPSHOT_META: dict = {}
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


def exchange_symbol(code: str) -> str:
    code = str(code).zfill(6)
    return ("bj" if code.startswith(("4", "8", "92")) else
            "sh" if code.startswith("6") else "sz") + code


def trading_minutes(dt: datetime) -> int:
    """Completed minute slots in a standard full A-share trading day (max 240)."""
    t = dt.time()
    if t < time(9, 30):
        return 0
    if t < time(11, 30):
        return max(0, min(120, t.hour * 60 + t.minute - 570))
    if t < time(13):
        return 120
    if t < time(15):
        return 120 + min(120, t.hour * 60 + t.minute - 780)
    return 240


def plausible_exchange_clock(value: datetime) -> bool:
    """Only a plausible weekday exchange update can anchor intraday analysis.

    This deliberately does not claim to determine exchange holidays; those are
    checked separately against a fetched valid trading-day history where possible.
    """
    if not isinstance(value, datetime):
        return False
    current = now_cn()
    if value.tzinfo is not None:
        value = value.astimezone(TZ).replace(tzinfo=None)
    if value.weekday() >= 5 or value.date() > current.date() or value.date() < (current.date() - timedelta(days=10)):
        return False
    if not time(9, 15) <= value.time() <= time(16, 0):
        return False
    return value.replace(tzinfo=TZ) <= current + timedelta(minutes=3)


def resolve_session_time(metadata: dict, observed_at: datetime,
                         selected: pd.DataFrame, tencent_quotes: dict) -> tuple[datetime, bool, str, list[str]]:
    """Choose the trading session from cross-checked provider data, never a guessed date.

    A source-provided date must be a plausible exchange update. Otherwise, at
    least two selected stocks must agree with an independently timestamped
    Tencent price (within 1.2%). The resulting session may be historical, but
    cannot be labelled live merely because it was fetched now.
    """
    notes: list[str] = []
    observed = observed_at if observed_at.tzinfo else observed_at.replace(tzinfo=TZ)
    main_time = metadata.get('quote_at')
    if metadata.get('quote_timestamp_verified') and plausible_exchange_clock(main_time):
        q = main_time if main_time.tzinfo else main_time.replace(tzinfo=TZ)
        return q, True, '主行情源有效交易时间', notes
    if metadata.get('quote_timestamp_verified'):
        notes.append('主行情源时间不属于可确认交易时段，已拒绝用它判定尾盘行情')
    matches: list[datetime] = []
    for _, row in selected.iterrows():
        code = str(row.get('代码', '')).zfill(6)
        record = tencent_quotes.get(code)
        if not record:
            continue
        qt = record.get('报价时间')
        px = pd.to_numeric(row.get('最新价'), errors='coerce')
        ref_px = pd.to_numeric(record.get('最新价'), errors='coerce')
        if not plausible_exchange_clock(qt) or not pd.notna(px) or not pd.notna(ref_px) or px <= 0:
            continue
        if abs(float(ref_px) / float(px) - 1) > .012:
            continue
        matches.append(qt if qt.tzinfo else qt.replace(tzinfo=TZ))
    if len(matches) >= 2:
        dates = pd.Series([d.date() for d in matches]).value_counts()
        best_date = dates.index[0]
        if int(dates.iloc[0]) >= max(2, int(.7 * len(matches) + .999)):
            valid = [d for d in matches if d.date() == best_date]
            qt = max(valid)
            notes.append(f'采用腾讯独立报价校验的交易时间：{qt:%Y-%m-%d %H:%M:%S}；{len(valid)}只股票价格吻合')
            return qt, True, '腾讯报价时间+股票价格校验', notes
    notes.append('未取得可信的交易日时间，只能显示部分指标，不能认定为今日实时尾盘')
    return observed, False, '时间未知（仅观察）', notes


def _parse_quote_times(values: pd.Series) -> tuple[datetime | None, bool]:
    """Accept dates actually carried by the provider, not fetch completion times."""
    parsed = []
    for v in values.dropna().head(100):
        try:
            if isinstance(v, (int, float)) or (isinstance(v, str) and v.strip().isdigit()):
                raw_num = str(v).strip().split('.')[0]
                if len(raw_num) == 14 and raw_num.startswith(('202','203')):
                    dt = pd.Timestamp(datetime.strptime(raw_num, '%Y%m%d%H%M%S'))
                elif len(raw_num) == 8 and raw_num.startswith(('202','203')):
                    dt = pd.Timestamp(datetime.strptime(raw_num, '%Y%m%d'))
                else:
                    n = float(v)
                    unit = 'ms' if n > 1e11 else 's' if n > 1e9 else None
                    dt = pd.to_datetime(n, unit=unit, errors='coerce', utc=True).tz_convert(TZ) if unit else pd.NaT
            else:
                dt = pd.to_datetime(v, errors='coerce')
            if pd.isna(dt):
                continue
            obj = dt.to_pydatetime()
            if obj.tzinfo is not None:
                obj = obj.astimezone(TZ).replace(tzinfo=None)
            if plausible_exchange_clock(obj):
                parsed.append(obj)
        except (ValueError, TypeError, OverflowError):
            continue
    if not parsed:
        return None, False
    # Reject a mixed-date feed, which is unsafe to call a single snapshot.
    dates = pd.Series([d.date() for d in parsed]).value_counts()
    if dates.iloc[0] / len(parsed) < .90:
        return None, False
    return max(d for d in parsed if d.date() == dates.index[0]), True


def snapshot_metadata() -> dict:
    return dict(_LAST_SNAPSHOT_META)


def _normalize_source_columns(raw: pd.DataFrame, source: str) -> pd.DataFrame:
    if not isinstance(raw, pd.DataFrame) or raw.empty:
        raise RuntimeError(f"{source}返回空行情")
    df = raw.copy()
    # Tencent's ranking API may change column names/units. Never guess whether
    # an ambiguous amount or market-cap value denotes yuan, 10k yuan or 100m yuan.
    rename = {
        "code": "代码", "symbol": "代码", "name": "名称", "trade": "最新价",
        "changepercent": "涨跌幅", "turnoverratio": "换手率", "nmc": "流通市值",
        "high": "最高", "low": "最低", "open": "今开", "latest": "最新价",
        "price": "最新价", "现价": "最新价", "成交金额": "成交额",
        "流通市值(元)": "流通市值", "change_pct": "涨跌幅",
        "volume_ratio": "量比", "turnover_rate": "换手率",
    }
    if source.startswith('新浪'):
        rename['amount'] = '成交额'  # AKShare Sina: amount in CNY
    if source.startswith('东方'):
        rename['amount'] = '成交额'
    for old, new in rename.items():
        if old in df.columns and new not in df.columns:
            df.rename(columns={old: new}, inplace=True)
    for field in _REQUIRED_COLUMNS + ("昨收", "成交量", "时间戳"):
        if field not in df.columns:
            df[field] = math.nan
    if df["代码"].isna().all() or df["最新价"].isna().all():
        raise RuntimeError(f"{source}没有代码或价格字段")
    for col in ("最新价", "涨跌幅", "成交额"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    if df["最新价"].gt(0).sum() == 0 or df["成交额"].gt(0).sum() == 0:
        raise RuntimeError(f"{source}缺少单位已确认的有效成交额/价格")
    if df["涨跌幅"].notna().sum() == 0:
        raise RuntimeError(f"{source}涨跌幅全部缺失")
    df['行情来源'] = source
    # Sina daily quote volume is in shares; mark unit explicitly.
    df['成交量单位'] = '股' if source.startswith('新浪') else '手' if source.startswith('东方') else '未知'
    return df


def spot_snapshot() -> tuple[pd.DataFrame, datetime]:
    """Try verified quote formats in order, without synthetic scores or prices."""
    global _LAST_SNAPSHOT_META
    ak = _ak()
    errors = []
    for function_name, source in (
        ('stock_zh_a_spot_em', '东方财富'),
        ('stock_zh_a_spot_sina', '新浪财经（备用，部分指标缺失）'),
        ('stock_zh_a_spot_tx', '腾讯财经（最后备选，格式需核实）'),
    ):
        if function_name.endswith('_em') and _em_blocked():
            errors.append('东方财富: IP限流冷却期')
            continue
        f = getattr(ak, function_name, None)
        if not callable(f):
            errors.append(f'{source}: 当前AKShare没有{function_name}')
            continue
        try:
            d = _normalize_source_columns(f(), source)
            if len(d) < 100:
                raise RuntimeError('全市场数据不足100只，拒绝当作完整行情')
            completed = now_cn()
            quote_at, verified = _parse_quote_times(d['时间戳'])
            _LAST_SNAPSHOT_META = {
                'source': source, 'request_finished': completed,
                'quote_at': quote_at, 'quote_timestamp_verified': verified,
                'field_availability': {col: int(pd.to_numeric(d[col], errors='coerce').notna().sum())
                                       for col in ('换手率','量比','流通市值')},
                'attempts': errors[:],
            }
            return d, completed
        except Exception as exc:
            if function_name.endswith('_em'):
                _record_em_failure(exc)
            errors.append(f'{source}: {type(exc).__name__}: {str(exc)[:90]}')
    _LAST_SNAPSHOT_META = {'attempts': errors}
    raise RuntimeError('所有行情接口均不可用；请检查诊断。' + ' | '.join(errors))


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
            d.attrs["行情来源"] = "东方财富"
            d.attrs["成交量单位"] = "手"
            return d
        except Exception as exc:
            _record_em_failure(exc)
            errors.append(f"东方财富:{type(exc).__name__}")
    else:
        errors.append("东方财富: 限流冷却期已跳过")
    # Sina's data are in English in some AKShare releases.
    exchange = exchange_symbol(symbol)[:2]
    for fn_name in ("stock_zh_a_hist_sina"):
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
            d.attrs["行情来源"] = "新浪财经"
            d.attrs["成交量单位"] = "股"
            return d
        except Exception as exc:
            errors.append(f"新浪日K:{type(exc).__name__}")
    tx = getattr(ak, 'stock_zh_a_hist_tx', None)
    if callable(tx):
        try:
            try:
                d = tx(symbol=exchange_symbol(symbol), period='daily', start_date=start, end_date=end, adjust='')
            except TypeError:
                d = tx(symbol=exchange_symbol(symbol), start_date=start, end_date=end, adjust='')
            if not isinstance(d, pd.DataFrame) or d.empty:
                raise RuntimeError('腾讯日K返回空表')
            d = d.rename(columns={'date':'日期','day':'日期','close':'收盘',
                                  'open':'开盘','high':'最高','low':'最低','volume':'成交量'})
            if '日期' not in d.columns or '收盘' not in d.columns:
                raise RuntimeError('腾讯日K缺少日期或收盘价')
            d.attrs['行情来源'] = '腾讯财经'
            d.attrs['成交量单位'] = '股'
            return d
        except Exception as exc:
            errors.append('腾讯日K:' + type(exc).__name__ + ' ' + str(exc)[:65])
    else:
        errors.append('腾讯日K: 当前AKShare未提供stock_zh_a_hist_tx')
    raise RuntimeError("日K历史源不可用：" + " | ".join(errors))


def minute_hist(symbol: str, session_date: date | None = None) -> pd.DataFrame:
    """Try Eastmoney, then Sina 1-minute bars with verified column/unit mapping.

    Sina's volume is shares, converted to 100-share lots for the screener's
    VWAP calculation. Minute history is never fabricated for closed markets.
    """
    ak = _ak()
    errors: list[str] = []
    today = (session_date or now_cn().date()).strftime("%Y-%m-%d")
    if not _em_blocked():
        try:
            f = _resolve(ak, "stock_zh_a_hist_min_em")
            d = f(symbol=symbol, start_date=f"{today} 09:30:00",
                  end_date=f"{today} 15:01:00", period="1", adjust="")
            if not isinstance(d, pd.DataFrame) or d.empty:
                raise RuntimeError("东方财富分钟行情为空")
            d.attrs["行情来源"] = "东方财富"
            d.attrs["成交量单位"] = "手"
            return d
        except Exception as exc:
            _record_em_failure(exc)
            errors.append("东财分钟线：" + type(exc).__name__)
    else:
        errors.append("东财分钟线：限流冷却")

    exchange = "sh" if symbol.startswith(("6", "9")) else "bj" if symbol.startswith(("4", "8", "9")) else "sz"
    for name in ("stock_zh_a_hist_min_sina",):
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
            d = d[d["时间"].dt.date <= date.fromisoformat(today)].copy()
            if d.empty or not (d["时间"].dt.strftime("%Y-%m-%d") == today).any():
                raise RuntimeError("新浪分钟线缺少对应交易日的数据")
            # Sina volume is in shares; normalize to lots (100 shares) as
            # required by the existing screener _minute_checks VWAP formula.
            d["成交量"] = pd.to_numeric(d["成交量"], errors="coerce") / 100.0
            d["成交额"] = pd.to_numeric(d["成交额"], errors="coerce")
            d["收盘"] = pd.to_numeric(d["收盘"], errors="coerce")
            d.attrs["行情来源"] = "新浪财经"
            d.attrs["成交量单位"] = "手"
            return d
        except Exception as exc:
            errors.append("新浪分钟线：" + type(exc).__name__ + " " + str(exc)[:80])
    raise RuntimeError("1分钟行情源不可用：" + " | ".join(errors))


def _industry_code_set(frame: pd.DataFrame) -> set[str]:
    """Require actual constituent stock codes; never infer membership from board name."""
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return set()
    key = next((k for k in ("代码", "股票代码", "证券代码", "stock_code", "symbol", "code")
                if k in frame.columns), None)
    if key is None:
        return set()
    out = set()
    for value in frame[key].dropna():
        # Some data sources accidentally parse stock codes as integers/floats.
        if isinstance(value, (int, float)) and math.isfinite(float(value)) and float(value).is_integer():
            numeric = str(int(value))
            if 1 <= len(numeric) <= 6:
                out.add(numeric.zfill(6))
            continue
        item = str(value).strip()
        match = re.search(r"(?<!\d)(\d{6})(?!\d)", item)
        if match:
            out.add(match.group(1))
        elif item.isdigit() and len(item) <= 6:
            out.add(item.zfill(6))
    return out


def _valid_sector_pct(value) -> float | None:
    """AKShare board percent fields are percentage points; reject ambiguous data."""
    try:
        v = float(str(value).strip().replace("%", "").replace(",", ""))
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and -30 <= v <= 30 else None


def _sector_rows(df: pd.DataFrame, *, sina: bool):
    """Enumerate ALL boards, without sorting/truncating by percent change."""
    if not isinstance(df, pd.DataFrame) or df.empty:
        return []
    name_col = next((x for x in (("板块", "板块名称", "行业名称", "名称") if sina else
                                ("板块名称", "行业名称", "名称")) if x in df.columns), None)
    pct_col = next((x for x in ("涨跌幅", "涨跌幅(%)", "涨幅") if x in df.columns), None)
    label_col = next((x for x in ("label", "板块代码", "代码") if x in df.columns), None) if sina else None
    if not name_col or not pct_col or (sina and not label_col):
        return []
    rows=[]
    for _,r in df.iterrows():
        pct=_valid_sector_pct(r.get(pct_col))
        nm=str(r.get(name_col, '')).strip()
        lab=str(r.get(label_col, '')).strip() if sina else nm
        if nm and lab and pct is not None and nm.lower() not in ('nan', 'none'):
            rows.append((nm, lab, pct))
    return rows


def industry_mapping(limit: int = 0, report: Callable[[str], None] | None = None,
                     *, candidate_codes=None, asof: datetime | None = None,
                     max_seconds: float = 27.0) -> tuple[dict[str, tuple[str, float]], list[str]]:
    """Candidate-driven sector mapping, never top-N leaderboard filtering.

    Eastmoney: use complete industry list + individual industry classification;
    verify actual constituents when available. Sina: get ALL industry quotes and
    verify membership via same-provider stock_sector_detail. No fabricated sector
    membership or percentage. Bounded work avoids runaway Streamlit scans.
    """
    import time as _time
    errors: list[str] = []
    targets = {str(c).strip().zfill(6) for c in (candidate_codes or []) if re.fullmatch(r"\d{1,6}", str(c).strip())}
    if not targets:
        return {}, ["未传入候选股代码，无法做逐股板块核实"]
    if asof is None:
        return {}, ["没有已确认的行情交易时间，行业共振保持待核实"]
    asof = asof if asof.tzinfo else asof.replace(tzinfo=TZ)
    current = now_cn()
    # Sector snapshots have no reliable exchange timestamp. Do not merge them
    # with a previous trading day or a historical snapshot.
    if asof.date() != current.date() or abs((current - asof).total_seconds()) > 120:
        return {}, ["行情与行业报价不在同一交易日或相差超过2分钟，拒绝跨时段评分"]
    if current.weekday() >= 5 or current.time() < time(9, 25) or current.time() > time(15, 10):
        return {}, ["当前不在交易日时段，行业指数无法与本轮报价可靠同步"]

    start = _time.monotonic()
    from pathlib import Path
    import os
    from report_store import read, atomic_write
    cache_path = Path(os.environ.get('TAIL_CACHE_DIR','/tmp/chaoge-v20-cache')) / current.date().isoformat() / 'industry_membership.json'
    cached = read(cache_path)
    memberships = cached.get('memberships', {}) if cached.get('day') == current.date().isoformat() else {}
    result: dict[str, tuple[str,float]] = {}
    ak = _ak()
    # Try Eastmoney only when its IP has not been rate-limited.
    if not _em_blocked():
        try:
            allboards = _resolve(ak, "stock_board_industry_name_em")()
            board_rows = _sector_rows(allboards, sina=False)
            board_pcts = {name: pct for name, _label, pct in board_rows}
            for code in targets:
                known = memberships.get(code, {})
                if known.get('provider')=='em' and known.get('name') in board_pcts:
                    result[code] = (known['name'], board_pcts[known['name']])
            lookup = getattr(ak, "stock_individual_info_em", None)
            cons = getattr(ak, "stock_board_industry_cons_em", None)
            if not board_pcts:
                errors.append("东财行业列表无有效板块名称/涨幅字段")
            elif not callable(lookup):
                errors.append("东财缺少个股所属行业查询接口")
            else:
                # Only inspect candidate stocks, not arbitrary top-gainer boards.
                by_name: dict[str, set[str]] = {}
                for code in sorted(targets - set(result)):
                    if _time.monotonic() - start > max_seconds * .55:
                        errors.append("东财逐股行业核验达到时间上限，切换新浪补齐")
                        break
                    try:
                        info = lookup(symbol=code)
                        if not isinstance(info, pd.DataFrame) or info.empty:
                            continue
                        name = None
                        # Individual_info_em normally returns columns 'item' / 'value'.
                        item_col = next((x for x in ("item", "项目", "指标") if x in info.columns), None)
                        val_col = next((x for x in ("value", "值", "数据") if x in info.columns), None)
                        if item_col and val_col:
                            f = info[info[item_col].astype(str).str.contains("行业", na=False)]
                            if not f.empty:
                                name = str(f.iloc[0][val_col]).strip()
                        elif "行业" in info.columns:
                            name = str(info.iloc[0]["行业"]).strip()
                        if not name or name not in board_pcts or not callable(cons):
                            continue
                        if name not in by_name:
                            members = cons(symbol=name)
                            by_name[name] = _industry_code_set(members)
                        if code in by_name[name]:
                            result[code] = (name, board_pcts[name])
                            memberships[code] = {"provider":"em","name":name}
                            if report:
                                report(f"东财行业核实：{code} {name}")
                    except Exception as exc:
                        _record_em_failure(exc)
                        errors.append(f"东财{code}行业归属查询失败：{type(exc).__name__}")
                        if _em_blocked():
                            break
        except Exception as exc:
            _record_em_failure(exc)
            errors.append(f"东方财富行业列表不可用：{type(exc).__name__}")
    else:
        errors.append("东方财富IP限流，改走新浪行业核实")

    missing = targets - set(result)
    if missing and _time.monotonic() - start < max_seconds:
        try:
            sector_spot = _resolve(ak, "stock_sector_spot")
            sector_detail = _resolve(ak, "stock_sector_detail")
            board_rows = _sector_rows(sector_spot(indicator="新浪行业"), sina=True)
            if not board_rows:
                errors.append("新浪行业列表缺少名称、label或涨跌幅字段")
            else:
                by_label = {label:(name,pct) for name,label,pct in board_rows}
                for code in list(missing):
                    known = memberships.get(code,{})
                    if known.get('provider')=='sina' and known.get('label') in by_label:
                        name,pct = by_label[known['label']]
                        result[code] = (f"{name}（新浪行业）",pct); missing.discard(code)
                checked=0
                for name, label, pct in board_rows:
                    if not missing or _time.monotonic()-start > max_seconds:
                        break
                    try:
                        members = _industry_code_set(sector_detail(sector=label))
                        checked += 1
                        for code in (missing & members):
                            result[code] = (f"{name}（新浪行业）", pct)
                            memberships[code] = {"provider":"sina","label":label}
                            if report:
                                report(f"新浪行业核实：{code} {name}")
                        missing -= members
                    except Exception as exc:
                        if checked < 3:
                            errors.append(f"新浪行业成分接口失败（{name}）：{type(exc).__name__}")
                if missing:
                    errors.append(f"新浪扫描{checked}/{len(board_rows)}个行业，尚有{len(missing)}只候选股未核实（可考虑扩大查询时间）")
        except Exception as exc:
            errors.append(f"新浪行业来源不可用：{type(exc).__name__}: {str(exc)[:80]}")
    if not result:
        errors.append("本轮没有确认任何候选股的所属行业和行业涨幅，板块共振不计分")
    try:
        atomic_write({'day': current.date().isoformat(), 'memberships': memberships}, cache_path)
    except (OSError,ValueError): pass
    return result, errors


def supplement_candidate(row: pd.Series, hist: pd.DataFrame | None, asof: datetime,
                         *, trusted_quote_date: bool) -> tuple[pd.Series, list[str]]:
    """Fill fields only when their units and dates are justified.

    Use Sina share volume + 5 historical complete days to compute a transparent
    *estimated* volume ratio. Do not invent float shares or market capitalisation.
    """
    row = row.copy()
    notes: list[str] = []
    if pd.isna(row.get('振幅', math.nan)):
        prev, high, low = (pd.to_numeric(row.get(k), errors='coerce')
                           for k in ('昨收','最高','最低'))
        if all(pd.notna(x) and x > 0 for x in (prev,high,low)):
            row['振幅'] = round((high-low)/prev*100, 4)
            notes.append('振幅=（最高-最低）/昨收×100，按同源报价计算')
    source = str(row.get('行情来源',''))
    quote_volume = pd.to_numeric(row.get('成交量'), errors='coerce')
    if (trusted_quote_date and source.startswith('新浪') and hist is not None and
            not hist.empty and str(hist.attrs.get('行情来源','')).startswith('新浪') and
            (not pd.notna(row.get('量比', math.nan))) and
            pd.notna(quote_volume) and quote_volume > 0 and trading_minutes(asof) >= 30):
        d = hist.copy()
        if '日期' in d and '成交量' in d:
            d['日期'] = pd.to_datetime(d['日期'], errors='coerce')
            d['成交量'] = pd.to_numeric(d['成交量'], errors='coerce')
            prev = d[(d['日期'].dt.date < asof.date()) & (d['成交量'] > 0)].sort_values('日期').tail(5)
            if len(prev) == 5 and prev['成交量'].mean() > 0:
                # Same-source per-day volume units cancel in the ratio.
                ratio = (quote_volume * 240 / trading_minutes(asof)) / float(prev['成交量'].mean())
                if .01 <= ratio <= 100:
                    row['量比'] = round(ratio, 3)
                    row['量比来源'] = '同源成交量估算（非券商实时量比）'
                    notes.append(f'量比按当前成交量与前5完整交易日均量及已交易分钟估算：{ratio:.2f}')
    if pd.isna(row.get('流通市值', math.nan)):
        notes.append('流通市值未获可靠流通股本/实时市值，保持待核实')
    if pd.isna(row.get('换手率', math.nan)):
        notes.append('换手率未获可靠流通股本，保持待核实')
    return row, notes


# Tencent's public multi-symbol quote endpoint is a best-effort optional
# enrichment. The schema indexes and conversions are independently documented,
# but cloud-IP availability, licensing, and long-term stability are not promised.
# Missing/contradictory values never count as met criteria.

def tencent_candidate_quotes(codes: list[str], timeout: float = 7.0) -> tuple[dict[str, dict], list[str]]:
    if not codes:
        return {}, []
    try:
        import requests
    except ImportError:
        return {}, ['没有requests依赖，跳过腾讯个股补数']
    symbols = [exchange_symbol(str(c)) for c in dict.fromkeys(codes)]
    try:
        response = requests.get('https://qt.gtimg.cn/q=' + ','.join(symbols), timeout=timeout,
                                headers={'User-Agent':'Mozilla/5.0'})
        response.raise_for_status()
        body = response.content.decode('gb18030', errors='replace')
    except Exception as exc:
        return {}, [f'腾讯个股行情不可用：{type(exc).__name__}']
    out: dict[str, dict] = {}
    for sym, blob in re.findall(r'v_((?:sh|sz|bj)\d{6})\s*=\s*"([^"]*)"', body):
        f = blob.split('~')
        if len(f) <= 49:
            continue
        def num(i):
            try:
                x = float(f[i].strip())
                return x if math.isfinite(x) else math.nan
            except (IndexError, ValueError, TypeError):
                return math.nan
        code=sym[2:]
        px, prev = num(3), num(4)
        if not (px > 0 and prev > 0 and abs(px/prev - 1) < .5):
            continue
        if len(f)>40 and f[40].strip().upper() in ('S','D'):
            continue
        try:
            quoted_at = datetime.strptime(f[30][:14],'%Y%m%d%H%M%S').replace(tzinfo=TZ)
        except (ValueError,IndexError):
            continue
        if not date(2020,1,1) <= quoted_at.date() <= now_cn().date():
            continue
        turnover, ratio, cmcap, amplitude = num(38), num(49), num(44), num(43)
        out[code] = {
            '最新价': px, '报价时间': quoted_at,
            '换手率': turnover if 0 <= turnover <= 100 else math.nan,
            '量比': ratio if .01 <= ratio <= 100 else math.nan,
            '流通市值': cmcap*1e8 if 0 < cmcap < 500000 else math.nan,
            '振幅': amplitude if 0 <= amplitude <= 100 else math.nan,
            '来源': '腾讯行情qt.gtimg.cn（字段44亿元×1e8）',
        }
    return out, [] if out else ['腾讯行情没有返回可验证的个股字段/交易日期']


def merge_tencent_candidate(row: pd.Series, other: dict | None,
                            reference: datetime, verified_date: bool) -> tuple[pd.Series, list[str]]:
    row = row.copy()
    if not other:
        return row, []
    qt = other.get('报价时间')
    if not verified_date or not isinstance(qt,datetime):
        return row, ['来源报价时间尚未核实，不跨源合并腾讯指标']
    ref = reference if reference.tzinfo else reference.replace(tzinfo=TZ)
    secs = abs((qt-ref).total_seconds())
    if qt.date()!=ref.date() or secs>120:
        return row, ['腾讯与主来源行情日期/时间不一致，未合并（避免时间错配）']
    px = pd.to_numeric(row.get('最新价'), errors='coerce')
    if not pd.notna(px) or px<=0 or abs(other['最新价']/px-1) > .012:
        return row, ['腾讯与主来源价格不一致，未合并']
    notes=[]
    for key in ('换手率','量比','流通市值','振幅'):
        value=pd.to_numeric(other.get(key), errors='coerce')
        old=pd.to_numeric(row.get(key), errors='coerce')
        if pd.isna(old) and pd.notna(value):
            row[key]=float(value)
            if key == '流通市值':
                row['流通市值亿'] = float(value) / 1e8
            notes.append(f'{key}：腾讯补数（{qt:%m-%d %H:%M:%S}），双来源价差<=1.2%')
    return row,notes


def candidate_quote_verified(row, other, reference):
    """Per-stock timestamp, or independently timestamped matching price; never batch inference alone."""
    single, ok = _parse_quote_times(pd.Series([row.get("时间戳")]))
    if ok and single and single.date()==reference.date() and abs((single-reference).total_seconds())<=90:
        return True
    if not other: return False
    qt=other.get("报价时间")
    px=pd.to_numeric(row.get("最新价"),errors="coerce")
    ref=pd.to_numeric(other.get("最新价"),errors="coerce")
    return bool(isinstance(qt,datetime) and qt.date()==reference.date() and
                abs((qt-reference).total_seconds())<=90 and pd.notna(px) and pd.notna(ref) and
                px>0 and abs(ref/px-1)<=.003)

# Cache only completed historical bars. Never cache today's minute/quote/sector return as live.
_daily_hist_uncached = daily_hist
def daily_hist(symbol: str) -> pd.DataFrame:
    import os, json
    from pathlib import Path
    from report_store import atomic_write, read
    root=Path(os.environ.get('TAIL_CACHE_DIR','/tmp/chaoge-v20-cache'))
    code=str(symbol)
    if not re.fullmatch(r'\d{6}',code): raise ValueError('invalid stock code')
    today=now_cn().date()
    path=root/today.isoformat()/f'{code}.json'
    hit=read(path)
    if hit.get('rows') and hit.get('day')==today.isoformat():
        d=pd.DataFrame(hit['rows']); d.attrs.update(hit.get('attrs',{})); return d
    d=_daily_hist_uncached(code)
    if isinstance(d,pd.DataFrame) and '日期' in d and '收盘' in d:
        dates=pd.to_datetime(d['日期'],errors='coerce')
        past=d[dates.dt.date < today].copy()
        if len(past)>=21:
            past['日期']=pd.to_datetime(past['日期']).dt.strftime('%Y-%m-%d')
            try: atomic_write({'day':today.isoformat(),'attrs':dict(d.attrs),'rows':json.loads(past.to_json(orient='records'))},path)
            except (OSError,ValueError,TypeError): pass
    return d
