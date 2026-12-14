"""Dual-model A-share research screener. No synthetic price data or order placement.

Model A draws on *online circulated* one-night-hold rules attributed to Yang Yongxing;
it is not a verified verbatim reconstruction. User additions: liquidity/sector checks.
Model B is the user's experimental V3.0, not an empirically validated system.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo
import math
import pandas as pd

CN_TZ = ZoneInfo("Asia/Shanghai")
BILLION = 100_000_000

RULES = {
    "A": [
        ("涨幅", "3%–5%"),
        ("换手率", "5%–10%"),
        ("量比", ">1"),
        ("流通市值", "50亿–200亿元"),
        ("成交额", "≥3亿元（补充流动性条件）"),
        ("日K趋势", "现价>MA5>MA10>MA20（趋势代理）"),
        ("分时均价", "现价≥当日VWAP"),
        ("板块共振", "行业涨幅≥0.5%（补充条件）"),
        ("尾盘量价", "14:30后不走弱、回撤≤0.8%"),
        ("近20日涨停", "近20个完整交易日有≥9.5%涨幅（主板近似）"),
    ],
    "B": [
        ("涨幅", "1%–4%"),
        ("换手率", "3%–12%"),
        ("量比", "≥1.2"),
        ("流通市值", "50亿–500亿元"),
        ("成交额", "≥3亿元"),
        ("日K趋势", "现价>前5日MA5及前10日MA10"),
        ("分时均价", "现价≥当日VWAP"),
        ("板块共振", "行业涨幅≥0.5%"),
        ("尾盘量价", "14:30后不走弱、回撤≤0.8%"),
        ("风险过滤", "振幅≤8%且从当日高点回撤≤2%"),
    ],
}
MODEL_LABELS = {"A": "A｜杨永兴公开规则参考版", "B": "B｜V3.0优化版"}


@dataclass(frozen=True)
class Check:
    status: str  # 符合 / 未达标 / 待核实 / 不适用
    actual: str


def number(x: Any) -> float:
    if x is None:
        return math.nan
    try:
        return float(str(x).replace(",", "").replace("%", "").strip())
    except (ValueError, TypeError):
        return math.nan


def valid(x: Any) -> bool:
    return math.isfinite(number(x))


def indicator(x: Any, lo: float, hi: float | None = None, strict_lo: bool = False) -> Check:
    v = number(x)
    if not math.isfinite(v):
        return Check("待核实", "数据缺失")
    hit = (v > lo if strict_lo else v >= lo) and (hi is None or v <= hi)
    return Check("符合" if hit else "未达标", f"{v:.2f}")


def normalize_spot(raw: pd.DataFrame, include_bse: bool = False) -> pd.DataFrame:
    if raw is None or raw.empty:
        raise ValueError("行情源没有返回报价，不能使用历史或演示数据替代。")
    must = ["代码", "名称", "最新价", "涨跌幅", "换手率", "量比", "成交额", "流通市值"]
    missing = [key for key in must if key not in raw.columns]
    if missing:
        raise ValueError("缺少必要行情字段：" + "、".join(missing))
    d = raw.copy()
    d["代码"] = d["代码"].astype(str).str.extract(r"(\d{6})", expand=False)
    d["名称"] = d["名称"].astype(str)
    for col in ["最新价", "涨跌幅", "换手率", "量比", "成交额", "流通市值", "振幅", "最高", "最低", "今开", "昨收", "成交量"]:
        if col not in d.columns:
            d[col] = math.nan
        d[col] = d[col].map(number)
    d["成交额亿"] = d["成交额"] / BILLION
    d["流通市值亿"] = d["流通市值"] / BILLION
    prefix = ("0", "3", "6", "4", "8", "9") if include_bse else ("0", "3", "6")
    d = d[d["代码"].notna() & d["代码"].str.startswith(prefix)]
    d = d[~d["名称"].str.contains(r"ST|退|\*|^N|^C", regex=True, case=False, na=False)]
    d = d[(d["最新价"] > 0) & (d["成交额"] > 0)].drop_duplicates("代码")
    if d.empty:
        raise ValueError("过滤无效报价之后没有可分析的股票。")
    return d.reset_index(drop=True)


def _five_numeric(row: pd.Series, model: str) -> dict[str, Check]:
    if model == "A":
        params = {"涨幅": ("涨跌幅", 3, 5, False), "换手率": ("换手率", 5, 10, False),
                  "量比": ("量比", 1, None, True), "流通市值": ("流通市值亿", 50, 200, False),
                  "成交额": ("成交额亿", 3, None, False)}
    elif model == "B":
        params = {"涨幅": ("涨跌幅", 1, 4, False), "换手率": ("换手率", 3, 12, False),
                  "量比": ("量比", 1.2, None, False), "流通市值": ("流通市值亿", 50, 500, False),
                  "成交额": ("成交额亿", 3, None, False)}
    else:
        raise ValueError("未知模型，必须为A或B")
    checks = {name: indicator(row.get(field), low, high, strict)
              for name, (field, low, high, strict) in params.items()}
    if row.get('量比来源') and checks['量比'].status != '待核实':
        old = checks['量比']
        checks['量比'] = Check(old.status, f"{old.actual}（{row['量比来源']}）")
    return checks


def shortlist(frame: pd.DataFrame, count: int = 12, model: str = "AB") -> pd.DataFrame:
    """Candidate discovery: use union of A/B to avoid eliminating near-misses."""
    if frame.empty:
        return frame.copy()
    d = frame[(frame["涨跌幅"] >= 0.5) & (frame["涨跌幅"] <= 7) & (frame["成交额亿"] >= 1)].copy()
    if d.empty:
        return d
    models = ["A", "B"] if model == "AB" else [model]
    for m in models:
        d[f"{m}基础符合"] = d.apply(lambda r: sum(c.status == "符合" for c in _five_numeric(r, m).values()), axis=1)
    d["入围分"] = d[[f"{m}基础符合" for m in models]].max(axis=1)
    d["涨幅距离"] = d["涨跌幅"].apply(lambda v: min(abs(v - 4), abs(v - 2.5)))
    d["量比排序"] = d["量比"].clip(lower=0, upper=6).fillna(0)
    return d.sort_values(["入围分", "涨幅距离", "量比排序", "成交额亿"],
                         ascending=[False, True, False, False]).head(count).reset_index(drop=True)



def discovery_pool(frame: pd.DataFrame, count: int = 160, model: str = "AB") -> pd.DataFrame:
    """Select a diversified *wide* pool before auxiliary quote fields are fetched.

    Works with a Sina snapshot which has no turnover/volume-ratio/float-cap.
    Unlike the old top-15 shortlist, this avoids an early hard cut at a single
    target percentage. The cap is disclosed: it is not exhaustive full-market
    screening unless the primary source contains all five numeric fields.
    """
    if frame.empty:
        return frame.copy()
    count = max(15, int(count))
    d = frame[(frame["涨跌幅"] >= .5) & (frame["涨跌幅"] <= 7)
              & (frame["成交额亿"] >= 1)].copy()
    if d.empty:
        return d
    # Stable, broad per-interval allocation, avoiding overfitting to 4.00%.
    # Each band is balanced between liquidity and proximity to that band center.
    bands = [(0.5, 1.5), (1.5, 2.5), (2.5, 3.5), (3.5, 4.5),
             (4.5, 5.5), (5.5, 7.00001)]
    chunks: list[pd.DataFrame] = []
    allocated = set()
    per_band = max(1, count // len(bands))
    for lo, hi in bands:
        seg = d[(d["涨跌幅"] >= lo) & (d["涨跌幅"] < hi)].copy()
        if seg.empty:
            continue
        center = (lo + hi) / 2
        seg["_abs_pct"] = (seg["涨跌幅"] - center).abs()
        # Distribute half of the positions towards liquidity and the rest
        # towards near-center percent moves. Stable code tie breakers.
        by_liq = seg.sort_values(["成交额亿", "_abs_pct", "代码"],
                                 ascending=[False, True, True])
        by_center = seg.sort_values(["_abs_pct", "成交额亿", "代码"],
                                    ascending=[True, False, True])
        half = max(1, per_band // 2)
        merged = pd.concat([by_liq.head(half), by_center.head(per_band)]).drop_duplicates("代码")
        block = merged.head(per_band)
        chunks.append(block)
        allocated.update(block["代码"].astype(str).tolist())
    result = pd.concat(chunks) if chunks else d.iloc[0:0].copy()
    remaining = count - len(result)
    if remaining > 0:
        spare = d[~d["代码"].isin(allocated)].copy()
        spare["_balance"] = (spare["涨跌幅"] - 3.3).abs()
        # Use a second liquidity-aware pass to fill underpopulated bands.
        spare = spare.sort_values(["成交额亿", "_balance", "代码"],
                                  ascending=[False, True, True])
        result = pd.concat([result, spare.head(remaining)])
    return result.drop(columns=["_abs_pct", "_balance"], errors="ignore").reset_index(drop=True)


def rerank_enriched(frame: pd.DataFrame, count: int = 15, model: str = "AB") -> pd.DataFrame:
    """Re-rank after supplementing the five basic numerical fields.

    A/B mode reserves coverage for both A (main board only) and B, so one
    model cannot crowd all of the other model's shortlist positions out.
    Missing data never become passing conditions. This is *not* full scoring;
    full 10-check assessment is still done later in analyze().
    """
    if frame.empty:
        return frame.copy()
    d = frame.copy()
    models = ["A", "B"] if model == "AB" else [model]
    for m in models:
        values = [_five_numeric(row, m) for _, row in d.iterrows()]
        d[f"{m}基础符合"] = [sum(v.status == "符合" for v in checks.values())
                           for checks in values]
        d[f"{m}基础待核"] = [sum(v.status in ("待核实", "不适用") for v in checks.values())
                           for checks in values]
        d[f"{m}基础未达标"] = [sum(v.status == "未达标" for v in checks.values())
                             for checks in values]
    d["宽筛资格"] = ((d["涨跌幅"] >= .5) & (d["涨跌幅"] <= 7)
                    & (d["成交额亿"] >= 1))
    d["涨幅距离"] = d["涨跌幅"].apply(lambda v: min(abs(v - 4), abs(v - 2.5)))
    d["量比排序"] = pd.to_numeric(d["量比"], errors="coerce").clip(lower=0, upper=6).fillna(0)

    def order(one):
        return d.sort_values(["宽筛资格", f"{one}基础符合", f"{one}基础待核",
                              f"{one}基础未达标", "量比排序", "成交额亿", "涨幅距离", "代码"],
                             ascending=[False, False, True, True, False, False, True, True],
                             kind="mergesort")

    if model != "AB":
        singles = order(model)
        if model == "A":
            singles = singles[singles["代码"].astype(str).str.startswith(("00", "001", "60"))]
        return singles.head(count).reset_index(drop=True)
    a = order("A")
    a = a[a["代码"].astype(str).str.startswith(("00", "001", "60"))]
    b = order("B")
    # Deduplicate while keeping a balanced representation from each model.
    chosen, seen = [], set()
    quotas = [(a, max(1, count // 2)), (b, count - max(1, count // 2))]
    for table, quota in quotas:
        taken = 0
        for code in table["代码"].astype(str):
            if code in seen:
                continue
            chosen.append(code); seen.add(code); taken += 1
            if taken >= quota:
                break
    # When A and B overlap, refill the unoccupied places with the best
    # remaining candidates instead of reducing the deep review count.
    if len(chosen) < count:
        fallback = d.copy()
        fallback["_max_pass"] = fallback[["A基础符合", "B基础符合"]].max(axis=1)
        fallback["_min_unk"] = fallback[["A基础待核", "B基础待核"]].min(axis=1)
        fallback = fallback.sort_values(["宽筛资格", "_max_pass", "_min_unk", "成交额亿", "代码"],
                                       ascending=[False, False, True, False, True], kind="mergesort")
        for code in fallback["代码"].astype(str):
            if code not in seen:
                chosen.append(code);seen.add(code)
            if len(chosen) == count:
                break
    table = d.set_index("代码", drop=False)
    return table.loc[chosen[:count]].reset_index(drop=True)


def lock_candidate_list(existing: dict | None, current_codes: list[str],
                        snapshot_at: datetime, quote_at: datetime, quote_verified: bool,
                        mode: str, count: int) -> tuple[list[str], dict | None]:
    """Lock a verified day's first post-14:45 shortlist in this session.

    The lock is deliberately not persisted between browser/server sessions. If
    reopened, the UI must disclose its new capture time rather than pretend
    an old 14:45 list survived. No stale quote values are saved here.
    """
    day = snapshot_at.date().isoformat()
    if (existing and existing.get("day") == day and existing.get("mode") == mode
            and existing.get("count") == count):
        return list(existing["codes"]), existing
    lock = None
    codes = list(dict.fromkeys(map(str, current_codes)))[:count]
    if (quote_verified and quote_at.date() == snapshot_at.date()
            and quote_at.time() >= time(14, 45)):
        lock = {"day": day, "mode": mode, "count": count,
                "codes": list(codes), "captured": quote_at}
    return codes, lock


def score_changes(previous: list[dict], current: list[dict]) -> list[dict[str, str]]:
    """Visible per-model changes, retaining unchanged membership for the day."""
    before = {str(x["代码"]): x for x in previous}
    changed = []
    for x in current:
        code = str(x["代码"])
        old = before.get(code)
        if old is None:
            changed.append({"代码": code, "名称": str(x["名称"]), "变化": "本次首次出现"})
            continue
        for m in ("A", "B"):
            old_check = old["模型"][m]["检查"]
            new_check = x["模型"][m]["检查"]
            diffs = [f"{key}:{old_check[key].status}→{new_check[key].status}"
                     for key in new_check if key in old_check
                     and old_check[key].status != new_check[key].status]
            if diffs:
                changed.append({"代码": code, "名称": str(x["名称"]),
                                "变化": f"{m}模型 " + "；".join(diffs)})
    return changed

def _previous_days(hist: pd.DataFrame | None, asof: datetime) -> pd.DataFrame:
    if hist is None or hist.empty or "日期" not in hist or "收盘" not in hist:
        return pd.DataFrame()
    d = hist.copy()
    d["日期"] = pd.to_datetime(d["日期"], errors="coerce")
    d["收盘"] = pd.to_numeric(d["收盘"], errors="coerce")
    d = d[(d["日期"].dt.date < asof.date()) & d["日期"].notna() & d["收盘"].notna()]
    return d.sort_values("日期").drop_duplicates("日期")


def _daily_checks(hist: pd.DataFrame | None, quote: float, asof: datetime) -> tuple[Check, Check]:
    d = _previous_days(hist, asof)
    if len(d) < 10 or not valid(quote):
        u = Check("待核实", "缺少至少10个完整交易日日K")
        return u, u
    p = d["收盘"]
    ma5, ma10 = (float(p.tail(n).mean()) for n in (5, 10))
    daily_b = Check("符合" if quote > ma5 and quote > ma10 else "未达标",
                    f"现价 {quote:.2f} / MA5 {ma5:.2f} / MA10 {ma10:.2f}")
    if len(p) < 20:
        daily_a = Check("待核实", "A模型需要20个完整交易日日K")
    else:
        ma20 = float(p.tail(20).mean())
        daily_a = Check("符合" if quote > ma5 > ma10 > ma20 else "未达标",
                        f"现价 {quote:.2f} / MA5 {ma5:.2f} / MA10 {ma10:.2f} / MA20 {ma20:.2f}")
    return daily_a, daily_b


def _limit_up_check(hist: pd.DataFrame | None, asof: datetime, symbol: str) -> Check:
    if not (symbol.startswith(("00", "001", "60"))):
        return Check("不适用", "该参考模型的9.5%近似阈值仅限非ST主板；创业板/科创板不适用")
    d = _previous_days(hist, asof)
    if len(d) < 21:
        return Check("待核实", "需要至少21个完整交易日的收盘价")
    # Standard main-board limit is around 10%; >=9.5% is a proxy, NOT exchange limit-up confirmation.
    changes = d["收盘"].pct_change().tail(20) * 100
    # Avoid marking missing comparisons as fails.
    if changes.isna().any():
        return Check("待核实", "涨停基因历史数据不完整")
    hits = int((changes >= 9.5).sum())
    return Check("符合" if hits else "未达标", f"近20日≥9.5%单日涨幅 {hits} 次（近似，不等于封板）")


def _minute_checks(minute: pd.DataFrame | None, quote: float, asof: datetime) -> tuple[Check, Check, pd.DataFrame | None]:
    unknown = Check("待核实", "没有有效当日1分钟数据")
    if minute is None or minute.empty or any(k not in minute for k in ("时间", "收盘", "成交量", "成交额")):
        return unknown, unknown, None
    d = minute.copy()
    d["时间"] = pd.to_datetime(d["时间"], errors="coerce")
    for k in ("收盘", "成交量", "成交额", "最高"):
        if k not in d:
            d[k] = math.nan
        d[k] = pd.to_numeric(d[k], errors="coerce")
    cutoff = pd.Timestamp(asof.replace(tzinfo=None))
    d = d[(d["时间"].dt.date == asof.date()) & (d["时间"] <= cutoff) & d["收盘"].notna()].sort_values("时间").drop_duplicates("时间", keep="last")
    if d.empty:
        return Check("待核实", "分钟线日期不同，或超出快照时间"), unknown, None
    session = (time(9, 30) <= asof.time() <= time(11, 30) or time(13) <= asof.time() <= time(15))
    if session and d["时间"].max() < cutoff - timedelta(minutes=2):
        late = Check("待核实", "分钟数据落后快照超过2分钟")
        return late, late, d
    good = d[(d["成交量"] > 0) & (d["成交额"] > 0)]
    if len(good) < 8 or not valid(quote):
        vwap = Check("待核实", "有效分钟成交样本不足")
    else:
        # AKShare stock_zh_a_hist_min_em: shares in lots(100), amount in CNY.
        calc = float(good["成交额"].sum() / (good["成交量"].sum() * 100))
        if not (quote * 0.65 <= calc <= quote * 1.35):
            vwap = Check("待核实", "分时成交单位异常，不能可靠计算VWAP")
        else:
            vwap = Check("符合" if quote >= calc else "未达标", f"累计VWAP {calc:.2f}")
    tail = d[d["时间"].dt.time >= time(14, 30)]
    if asof.time() < time(14, 45):
        tail_check = Check("待核实", "14:45前不计算尾盘走势")
    elif len(tail) < 8 or tail["时间"].max().time() < time(14, 40):
        tail_check = Check("待核实", "14:30后分钟数据不足")
    else:
        first, last = float(tail.iloc[0]["收盘"]), float(tail.iloc[-1]["收盘"])
        highs = tail["最高"].dropna()
        peak = float(highs.max() if not highs.empty else tail["收盘"].max())
        chg = (last / first - 1) * 100 if first > 0 else math.nan
        retreat = (1 - last / peak) * 100 if peak > 0 else math.nan
        passed = valid(chg) and valid(retreat) and chg >= 0 and retreat <= 0.8
        tail_check = Check("符合" if passed else "未达标", f"14:30后 {chg:+.2f}%，高点回落 {retreat:.2f}%")
    return vwap, tail_check, d


def _risk(row: pd.Series) -> Check:
    px, high, amp = (number(row.get(k)) for k in ("最新价", "最高", "振幅"))
    if not all(valid(x) for x in (px, high, amp)) or not (0 < px <= high and amp >= 0):
        return Check("待核实", "无有效振幅或当日最高价")
    pb = (1 - px / high) * 100
    return Check("符合" if amp <= 8 and pb <= 2 else "未达标", f"振幅 {amp:.2f}% / 高点回撤 {pb:.2f}%")


def analyze(row: pd.Series, hist: pd.DataFrame | None, minute: pd.DataFrame | None,
            board_name: str | None, board_pct: float | None, asof: datetime) -> dict[str, Any]:
    """One data acquisition -> scores for BOTH model A and B."""
    px = number(row.get("最新价"))
    da, db = _daily_checks(hist, px, asof)
    vwap, tail, minute_used = _minute_checks(minute, px, asof)
    if valid(board_pct):
        pct = number(board_pct)
        industry = Check("符合" if pct >= 0.5 else "未达标", f"{board_name} {pct:+.2f}%")
    else:
        industry = Check("待核实", "未获取该股对应的行业涨幅；不默认不达标")
    risk = _risk(row)
    common = {"分时均价": vwap, "板块共振": industry, "尾盘量价": tail}
    scores = {}
    for model in ("A", "B"):
        checks = dict(_five_numeric(row, model))
        checks["日K趋势"] = da if model == "A" else db
        checks.update(common)
        checks["近20日涨停" if model == "A" else "风险过滤"] = (
            _limit_up_check(hist, asof, str(row["代码"])) if model == "A" else risk)
        assert len(checks) == 10
        meets = sum(x.status == "符合" for x in checks.values())
        fail = sum(x.status == "未达标" for x in checks.values())
        unknown = sum(x.status in ("待核实", "不适用") for x in checks.values())
        if unknown:
            grade = "待补齐"  # never assign A/B on partial evidence
        elif meets >= 9:
            grade = "A级候选"
        elif meets >= 7:
            grade = "B级观察"
        elif meets >= 5:
            grade = "C级备选"
        else:
            grade = "D级排除"
        # Separate safety veto: do not silently convert an otherwise decent score into a buy signal.
        warning = (risk.status != "符合")
        if warning and grade == "A级候选":
            grade = "风控排除" if risk.status == "未达标" else "风控待核实"
        applicable = model == "B" or str(row["代码"]).startswith(("00", "001", "60"))
        if not applicable:
            grade = "模型不适用（非主板）"
        scores[model] = {"检查": checks, "符合": meets, "未达标": fail, "待核实": unknown,
                         "等级": grade, "风控警示": warning, "适用": applicable}
    return {"代码": str(row["代码"]), "名称": str(row["名称"]), "现价": px,
            "涨跌幅": number(row.get("涨跌幅")), "换手率": number(row.get("换手率")),
            "量比": number(row.get("量比")), "成交额亿": number(row.get("成交额亿")),
            "流通市值亿": number(row.get("流通市值亿")), "板块": board_name or "—",
            "板块涨幅": board_pct, "风险单项": risk, "minute": minute_used,
            "模型": scores, "取数完成时间": asof.isoformat(timespec="seconds"),
            "行情来源": row.get('行情来源', '未知'),
            "补算说明": row.get('补算说明', [])}


def rank(items: list[dict[str, Any]], model: str) -> list[dict[str, Any]]:
    if model not in ("A", "B"):
        raise ValueError("排序必须选择A或B")
    def k(s):
        v = s["模型"][model]
        return (-int(v["风控警示"]), v["符合"], -v["待核实"], -v["未达标"], number(s["量比"]) if valid(s["量比"]) else 0)
    applicable = [s for s in items if s["模型"][model]["适用"]]
    return sorted(applicable, key=k, reverse=True)


def export_table(items: list[dict[str, Any]], model: str) -> pd.DataFrame:
    out = []
    for s in rank(items, model):
        m = s["模型"][model]
        line = {"模型": MODEL_LABELS[model], "代码": s["代码"], "名称": s["名称"],
                "现价": s["现价"], "涨幅%": s["涨跌幅"], "换手率%": s["换手率"],
                "量比": s["量比"], "成交额亿元": s["成交额亿"],
                "流通市值亿元": s["流通市值亿"], "符合": m["符合"], "未达标": m["未达标"],
                "待核实或不适用": m["待核实"], "等级": m["等级"],
                "风控警示": "是" if m["风控警示"] else "否", "取数完成时间": s["取数完成时间"]}
        for name, _ in RULES[model]:
            c = m["检查"][name]
            line[name + "-结果"] = c.status
            line[name + "-依据"] = c.actual
        out.append(line)
    return pd.DataFrame(out)
