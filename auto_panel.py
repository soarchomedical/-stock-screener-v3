"""V1.9 dual-path report reader + active-webpage backup scanner.

The only purpose is research. There is no trading API or auto-order logic.
"""
from __future__ import annotations
import base64
import json
from datetime import datetime, time
from zoneinfo import ZoneInfo
import pandas as pd
import requests
import streamlit as st
from auto_fallback import BackupScanner
from report_store import read
import os
from pathlib import Path

TZ = ZoneInfo("Asia/Shanghai")
API_URL = ("https://api.github.com/repos/soarchomedical/"
           "-stock-screener-v3/contents/reports/latest.json?ref=reports-v18")
RAW_URL = ("https://raw.githubusercontent.com/soarchomedical/"
           "-stock-screener-v3/refs/heads/reports-v18/reports/latest.json")


def _time(s):
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=TZ)
    except (TypeError, ValueError, AttributeError):
        return None


def _read_report(now: datetime | None = None, get=None):
    """Try original file first to avoid API IP limit, then GitHub API.

    Never confuse a stale cached snapshot with current market information.
    """
    now = now or datetime.now(TZ)
    get = get or requests.get
    nonce = int(now.timestamp() // 30)
    errors = []
    raw_doc = None
    try:
        r = get(RAW_URL, params={"v": nonce}, timeout=4,
                headers={"Cache-Control": "no-cache", "User-Agent": "ChaogeResearch/2.0"})
        if r.status_code == 200:
            doc = r.json()
            if isinstance(doc, dict) and doc.get("version") in ("1.8", "1.9", "2.0"):
                raw_doc = doc
                raw_at = _time(doc.get("quote_at"))
                if raw_at and doc.get("day") == now.date().isoformat() \
                        and 0 <= (now - raw_at).total_seconds() <= 90:
                    return doc, "raw", None
                # Outside the decision window, do not repeatedly query API.
                if not (now.weekday() < 5 and time(14, 25) <= now.time() < time(14, 57)):
                    return doc, "raw", None
            else:
                errors.append("原始文件报告格式不符合预期")
        else:
            errors.append(f"原始文件HTTP {r.status_code}")
    except (requests.RequestException, json.JSONDecodeError, ValueError) as exc:
        errors.append("原始文件读取失败：" + type(exc).__name__)
    try:
        r = get(API_URL, params={"v": nonce}, timeout=4,
                headers={"Accept": "application/vnd.github+json", "User-Agent": "ChaogeResearch/2.0"})
        if r.status_code == 200:
            payload = r.json()
            if payload.get("encoding") == "base64":
                doc = json.loads(base64.b64decode(payload["content"].replace("\n", "")))
                if isinstance(doc, dict) and doc.get("version") in ("1.8", "1.9", "2.0"):
                    api_at = _time(doc.get("quote_at"))
                    raw_at = _time(raw_doc.get("quote_at")) if raw_doc else None
                    if not raw_doc or (api_at and (not raw_at or api_at > raw_at)):
                        return doc, "api", None
                    return raw_doc, "raw", None
            errors.append("GitHub API返回报告格式异常")
        else:
            errors.append(f"GitHub API HTTP {r.status_code}")
    except (requests.RequestException, json.JSONDecodeError, ValueError, KeyError) as exc:
        errors.append("GitHub API读取失败：" + type(exc).__name__)
    if raw_doc:
        return raw_doc, "raw", "；".join(errors) if errors else None
    return None, None, "；".join(errors)


def choose_report(remote: dict | None, local: dict | None, now: datetime):
    today = now.date().isoformat()
    options = []
    for kind, item in (("GitHub后台", remote), ("网页备用", local)):
        if not isinstance(item, dict) or item.get("day") != today:
            continue
        qt = _time(item.get("quote_at"))
        rt = _time(item.get("run_at"))
        # Full scoring and a newer snapshot are both useful; never prefer
        # yesterday's report to today's, or an unverified snapshot to a verified.
        score = (bool(item.get("quote_verified")),
                 bool(qt and 0 <= (now-qt).total_seconds() <= 120),
                 item.get("version")=="2.0",
                 bool(item.get("full_scores")),
                 qt.timestamp() if qt else 0,
                 rt.timestamp() if rt else 0)
        options.append((score, item, kind))
    if not options:
        return None, None
    _, item, kind = max(options, key=lambda x: x[0])
    return item, kind


def _candidate_rows(items):
    rows = []
    for e in items[:5]:
        models = e.get("models", {})
        scores = [(m, d) for m, d in models.items() if d.get("applicable")]
        sel = max(scores, key=lambda v: (v[1].get("passed", 0), -v[1].get("unknown", 10)),
                  default=("—", {}))
        rows.append({"代码": e.get("code", ""), "股票": e.get("name", ""),
                     "参考报价": e.get("price"), "涨幅%": e.get("pct"),
                     "模型": sel[0], "符合": sel[1].get("passed", "—"),
                     "待核": sel[1].get("unknown", "—"),
                     "独立风险警示": "是" if sel[1].get("risk_veto") else "否" if sel[1].get("risk_status")=="符合" else "待核"})
    return rows


@st.cache_resource(show_spinner=False)
def _backup_engine():
    return BackupScanner()


@st.fragment(run_every="30s")
def render_auto_panel():
    now = datetime.now(TZ)
    st.subheader("🕒 今日自动尾盘报告 · V2.0第一阶段")
    if now.weekday() < 5 and now.time() < time(14, 53):
        rem = max(0, int((datetime.combine(now.date(), time(14, 53), tzinfo=TZ) - now).total_seconds()))
        st.caption(f"北京时间 {now:%H:%M:%S} · 距14:53目标决策时点约{rem//60}分{rem%60}秒 · 每30秒更新")
    else:
        st.caption(f"北京时间 {now:%H:%M:%S} · 超出/不在决策窗口，不能使用旧报价追单")
    remote, route, why = _read_report(now)
    if os.environ.get("TAIL_REPORT_DIR"):
        resident = read(Path(os.environ["TAIL_REPORT_DIR"]) / "latest.json")
        chosen, _ = choose_report(remote, resident, now)
        if chosen is resident: remote, route = resident, "常驻服务器"
    qt = _time(remote.get("quote_at")) if remote else None
    backend_good = bool(remote and remote.get("day") == now.date().isoformat()
                        and remote.get("version")=="2.0" and remote.get("quote_verified") and remote.get("full_scores")
                        and qt and 0 <= (now - qt).total_seconds() <= 90)
    local_state = _backup_engine().poll(now, remote_current=backend_good, prior=remote)
    doc, origin = choose_report(remote, local_state.get("report"), now)
    if local_state["running"]:
        st.info(f"网页备用扫描正在运行（{local_state['slot']}）。此通道只在网页保持连接时工作。")
    elif local_state.get("error"):
        st.warning("网页备用扫描异常：" + local_state["error"])
    if why:
        st.caption("GitHub读取提示：" + why + "；已尝试检查网页备用结果。")
    if doc is None:
        st.warning("今天尚未获得可核实的自动扫描报告。可使用下方手动复核；不能用昨日结果买入。")
        return
    quote_at = _time(doc.get("quote_at"))
    run_at = _time(doc.get("run_at"))
    if not quote_at or not doc.get("quote_verified"):
        st.warning(f"报告来源：{origin}。今日报告未核实交易日/报价时间。")
        with st.expander("自动任务诊断"):
            for e in doc.get("errors", [])[:8]: st.caption("• " + str(e))
        return
    lag = (now - quote_at).total_seconds()
    st.caption(f"报告来源：{origin} · 阶段：{doc.get('phase','—')} · 启动：{run_at:%H:%M:%S} · 报价：{quote_at:%H:%M:%S} · 数据源：{doc.get('source','未知')}")
    stale = lag > 120 or lag < 0
    if stale: st.warning(f"行情距页面时间相差约{lag/60:.1f}分钟，超过允许范围，只可复盘观察。")
    full = doc.get("full_scores") or []
    final = doc.get("final_watch") or []
    within = (time(14, 50) <= now.time() < time(14, 55)) and now.weekday() < 5
    safe = within and not stale and doc.get("version")=="2.0" and doc.get("actionable") and doc.get("state") == "ready"
    if safe:
        st.success("已取得当日完整核验的重点观察股；仍需自行核对实时买卖盘，并由你决定是否交易。")
    else:
        st.warning("本轮尚未满足完整、及时的决策条件；展示内容只供观察，不能视为即时买入信号。")
    st.caption(f"深度复核完成：{doc.get('deep_checked',len(full))}/{doc.get('deep_planned',len(doc.get('lock_codes', [])) or len(full))}只；锁定候选：{len(doc.get('lock_codes', []))}只。")
    if final:
        st.markdown("**完整核验重点观察（最多3只）**")
        st.dataframe(pd.DataFrame(_candidate_rows(final)),hide_index=True,use_container_width=True)
    elif full:
        st.markdown("**已分析股票（未形成合格最终名单）**")
        st.dataframe(pd.DataFrame(_candidate_rows(full)),hide_index=True,use_container_width=True)
    else:
        st.caption("只有初步候选，尚未完成日K、分时及板块复核。")
        if doc.get("preliminary"):
            st.dataframe(pd.DataFrame(_candidate_rows(doc["preliminary"])),hide_index=True,use_container_width=True)
    research = [{"代码": x.get("code"), "名称": x.get("name"), **x.get("research", {})} for x in full if x.get("research")]
    if research:
        with st.expander("新增量价与相对强度研究指标（不参与评分）"):
            st.dataframe(pd.DataFrame(research), hide_index=True,use_container_width=True)
    with st.expander("自动任务与数据诊断"):
        st.caption("GitHub自动运行并不保证准点；网页备用扫描仅在连接保持时有效。")
        for e in doc.get("errors", [])[:12]: st.caption("• " + str(e))
