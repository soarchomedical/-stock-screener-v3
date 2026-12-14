"""Automatic tail-session research, no trading or synthetic quotes.

This runner is designed for GitHub Actions. It writes a transparent JSON status
that Streamlit can poll without keeping Streamlit itself awake.
"""
from __future__ import annotations

import json
import math
import os
import sys
from datetime import datetime, time
from pathlib import Path
from typing import Any

import pandas as pd

from data_provider import (now_cn, spot_snapshot, snapshot_metadata,
                           resolve_session_time, tencent_candidate_quotes,
                           merge_tencent_candidate, supplement_candidate,
                           industry_mapping, daily_hist, minute_hist)
from report_store import atomic_write, save_attempt
from research_metrics import observe
from screener import (normalize_spot, discovery_pool, rerank_enriched,
                      analyze, rank)

ROOT = Path(__file__).resolve().parent
DEST = Path(os.environ.get("TAIL_REPORT_DIR", str(ROOT / "reports"))) / "latest.json"
MAX_DEEP = 15
WIDE_COUNT = 160


def phase_of(ts: datetime) -> str:
    hhmm = ts.hour * 60 + ts.minute
    if hhmm < 14 * 60 + 40:
        return "14:30备选池"
    if hhmm < 14 * 60 + 45:
        return "14:40基础复核"
    if hhmm < 14 * 60 + 50:
        return "14:45尾盘复核"
    if hhmm < 14 * 60 + 53:
        return "14:50临近决策"
    if hhmm < 14 * 60 + 55:
        return "14:53决策检查"
    return "超时/收盘复盘"


def safefloat(v: Any) -> float | None:
    try:
        f = float(v)
        return round(f, 6) if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def previous_report(date: str, path: Path = DEST) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf8"))
        return d if d.get("day") == date and d.get("version") in ("1.8", "1.9", "2.0") else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def clean_row(it: dict) -> dict:
    models: dict[str, Any] = {}
    for m in ("A", "B"):
        k = it["模型"][m]
        models[m] = {
            "passed": k["符合"], "failed": k["未达标"],
            "unknown": k["待核实"], "grade": k["等级"],
            "risk_veto": bool(k["风控警示"]), "risk_status": it["风险单项"].status, "applicable": bool(k["适用"]),
            "checks": {n: {"status": c.status, "detail": str(c.actual)}
                       for n, c in k["检查"].items()},
        }
    return {
        "code": str(it["代码"]), "name": str(it["名称"]),
        "price": safefloat(it.get("现价")), "pct": safefloat(it.get("涨跌幅")),
        "turnover": safefloat(it.get("换手率")),
        "volume_ratio": safefloat(it.get("量比")),
        "amount_billion": safefloat(it.get("成交额亿")),
        "free_cap_billion": safefloat(it.get("流通市值亿")),
        "board": it.get("板块", "—"), "board_pct": safefloat(it.get("板块涨幅")),
        "source": it.get("行情来源", "未知"), "models": models,
        "research": it.get("观察指标", {}), "risk_status": it["风险单项"].status, "quote_verified": bool(it.get("逐股时间核实", False)),
    }


def qualify(it: dict) -> bool:
    """Only all-verified 9+/10 with no independent risk veto and no unknown.

    Note: this is a research shortlist, *not* a buy order/recommendation.
    """
    return it.get("quote_verified") is True and any(x["applicable"] and x["unknown"] == 0 and x["passed"] >= 9
               and not x["risk_veto"] and x.get("risk_status") == "符合"
               and all(x.get("checks", {}).get(k, {}).get("status") == "符合"
                       for k in ("分时均价", "尾盘量价"))
               for x in it["models"].values())


def store(report: dict, path: Path = DEST) -> None:
    atomic_write(report, path)


def base_report(now: datetime) -> dict:
    return {
        "version": "2.0", "day": now.date().isoformat(),
        "phase": phase_of(now), "run_at": now.isoformat(timespec="seconds"),
        "quote_at": None, "quote_verified": False, "source": "—", "state": "starting",
        "lock_codes": [], "preliminary": [], "full_scores": [],
        "final_watch": [], "errors": [], "actionable": False,
        "notice": "研究观察名单，绝非自动买入指令。所有时间为北京时间。",
        "deep_partial": False, "deep_planned": 0, "deep_checked": 0,
    }


def build_report(now: datetime | None = None, *, prior: dict | None = None) -> dict:
    now = now or now_cn()
    prior = prior if prior is not None else previous_report(now.date().isoformat())
    out = base_report(now)
    # Do not treat off-hours runs as current trading research.
    if now.weekday() >= 5 or not (time(14, 25) <= now.time() <= time(15, 0)):
        out["state"] = "outside_window"
        out["errors"].append("当前不在A股尾盘执行窗口；没有生成伪实时买入信号。")
        return out
    try:
        raw, completed_at = spot_snapshot()
        snapshot = snapshot_metadata()
        out["source"] = snapshot.get("source", "—")
        universe = normalize_spot(raw)
        wide = discovery_pool(universe, count=WIDE_COUNT, model="AB")
        if wide.empty:
            raise RuntimeError("初筛结果为空，不能生成候选名单")
        old_lock = (prior.get("lock_codes") or []) if prior.get("day") == out["day"] else []
        ids = list(dict.fromkeys(wide["代码"].astype(str).tolist() + old_lock))
        quotes: dict[str, dict] = {}
        errors: list[str] = []
        for i in range(0, len(ids), 40):
            result, issues = tencent_candidate_quotes(ids[i:i + 40])
            quotes.update(result); errors.extend(issues)
        session, verified, origin, notes = resolve_session_time(
            snapshot, completed_at, wide, quotes)
        out["quote_at"] = session.isoformat(timespec="seconds") if verified else None
        out["quote_verified"] = bool(verified)
        out["errors"].extend(errors + list(notes))
        if not verified or session.date() != now.date():
            out["state"] = "unverified"
            out["errors"].append("行情交易日无法核实：拒绝输出可用于当日决策的名单。")
            return out
        # Preserve session-time snapshot regardless of how long API calls take.
        age = (now_cn() - session).total_seconds()
        if age > 180 or age < -120:
            out["state"] = "stale"
            out["errors"].append(f"报价时间与当前相差{age:.0f}秒，超过允许范围。")
            return out

        rows = []
        for _, rec in wide.iterrows():
            row, _notes = merge_tencent_candidate(rec, quotes.get(str(rec["代码"])),
                                                  session, verified_date=True)
            rows.append(row)
        broad = pd.DataFrame(rows)
        top = rerank_enriched(broad, count=MAX_DEEP, model="AB")
        dynamic = top["代码"].astype(str).tolist()
        out["preliminary"] = [{"code": str(r["代码"]), "name": str(r["名称"]),
                               "price": safefloat(r["最新价"]),
                               "pct": safefloat(r["涨跌幅"])}
                              for _, r in top.iterrows()]
        if old_lock:
            # Once frozen, scores move but candidates do not silently change.
            locked = old_lock
        elif session.time() >= time(14, 45):
            locked = dynamic
        else:
            locked = []
        out["lock_codes"] = locked
        out["new_watch"] = [v for v in dynamic if v not in locked] if locked else []
        if now.time() < time(14, 33):
            out["state"] = "preliminary"
            return out

        selected = locked if locked else dynamic
        # Preserve the frozen 15-stock universe, but prioritize up to eight
        # names for the late rapid recheck. Mark it as partial coverage.
        if now.time() >= time(14, 47) and len(selected) > 8:
            out["deep_partial"] = True
            out["deep_planned"] = len(selected)
            prior_rows = {v.get("code"):v for v in prior.get("full_scores", [])}
            def priority(code):
                models = prior_rows.get(code, {}).get("models", {}).values()
                return max(((int(not m.get("risk_veto", True)), m.get("passed", 0), -m.get("unknown",10))
                            for m in models if m.get("applicable")), default=(-1,0,-10))
            selected = sorted(selected, key=priority, reverse=True)[:8]
        else:
            out["deep_partial"] = False
            out["deep_planned"] = len(selected)
        bycode = {str(row["代码"]): row for _, row in universe.iterrows()}
        selected_rows = []
        for code in selected:
            src = bycode.get(code)
            if src is None:
                out["errors"].append(f"{code} 未在最新全市场快照出现")
                continue
            row, _notes = merge_tencent_candidate(src, quotes.get(code), session,
                                                  verified_date=True)
            selected_rows.append(row)
        if not selected_rows:
            out["state"] = "no_verified_candidates"
            return out
        # Sector APIs may be unavailable. Never fill absent sector data with guessed +0.5%.
        try:
            board_map, board_errors = industry_mapping(candidate_codes=selected,
                                                       asof=session, max_seconds=18)
            out["errors"].extend(board_errors)
        except Exception as exc:
            board_map = {}
            out["errors"].append(f"行业接口失败：{type(exc).__name__}")

        analyzed = []
        for row in selected_rows:
            code = str(row["代码"])
            hist = mins = None
            try:
                hist = daily_hist(code)
            except Exception as exc:
                out["errors"].append(f"{code} 日K不可用：{type(exc).__name__}")
            try:
                mins = minute_hist(code, session_date=session.date())
            except Exception as exc:
                out["errors"].append(f"{code} 分时不可用：{type(exc).__name__}")
            row, _notes = supplement_candidate(row, hist, session, trusted_quote_date=True)
            board, pct = board_map.get(code, (None, None))
            item = analyze(row, hist, mins, board, pct, session)
            from data_provider import candidate_quote_verified
            item["逐股时间核实"] = candidate_quote_verified(row, quotes.get(code), session)
            item["观察指标"] = observe(item.get("minute"), session, item.get("涨跌幅"), pct)
            analyzed.append(item)

        out["full_scores"] = [clean_row(v) for v in analyzed]
        out["deep_checked"] = len(analyzed)
        sorted_items: list[dict] = []
        for model in ("A", "B"):
            sorted_items.extend(rank(analyzed, model))
        bycode = {str(i["代码"]): i for i in sorted_items}
        ordered = [clean_row(i) for i in bycode.values()]
        def quality(item):
            return max(((m["passed"], -m["unknown"]) for m in item["models"].values()
                        if m["applicable"] and not m["risk_veto"] and m["risk_status"]=="符合"), default=(-1,-10))
        ordered.sort(key=lambda item: (quality(item), item.get("code","")), reverse=True)
        good = [x for x in ordered if qualify(x)]
        out["final_watch"] = good[:3]
        out["state"] = "ready" if good else "no_complete_qualified"
        if not good:
            out["errors"].append("本轮没有符合完整核验要求的重点候选，不凑票。")
        # If workflow finishes late, it is explicitly not decision-ready.
        finished = now_cn()
        out["finished_at"] = finished.isoformat(timespec="seconds")
        late = not (time(14, 50) <= finished.time() < time(14, 53))
        fresh = 0 <= (finished - session).total_seconds() <= 120
        out["actionable"] = bool(good and not late and fresh and verified and finished.date()==now.date())
        if late:
            out["errors"].append("本次报告未在14:50—14:53目标输出窗口内完成，不作为当日及时交易提示。")
        elif not fresh:
            out["errors"].append("报告产生时数据已超过2分钟或时间异常，不能作为当前盘口依据。")
        return out
    except Exception as exc:
        out["state"] = "error"
        out["errors"].append(f"自动运行失败：{type(exc).__name__}: {str(exc)[:180]}")
        return out


def main() -> int:
    now = now_cn()
    previous = previous_report(now.date().isoformat())
    report = build_report(now, prior=previous)
    save_attempt(report, DEST)
    print(json.dumps({"state": report["state"], "day": report["day"],
                      "phase": report["phase"], "count": len(report["final_watch"]),
                      "errors": len(report["errors"]), "actionable": report["actionable"]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
