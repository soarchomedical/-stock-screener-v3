"""Read-only 30-second Streamlit monitor for scheduled GitHub research reports.

Does not send orders, schedule jobs, or pretend that fetched time is exchange time.
"""
from __future__ import annotations

import base64
import json
import math
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import streamlit as st

TZ = ZoneInfo("Asia/Shanghai")
REPORT_URL = ("https://api.github.com/repos/soarchomedical/"
              "-stock-screener-v3/contents/reports/latest.json?ref=reports-v18")


def _read_report():
    # A nonce avoids caching the previous run as the current result. GitHub's
    # anonymous per-IP API rate limit is why polling is only every 45 seconds.
    nonce = int(datetime.now(TZ).timestamp() // 45)
    res = requests.get(REPORT_URL, params={"v": nonce}, timeout=6,
                       headers={"Accept": "application/vnd.github+json",
                                "User-Agent": "ChaogeTailResearch/1.8",
                                "Cache-Control": "no-cache"})
    if res.status_code == 404:
        return None, "尚未发现后台自动报告；需要先部署并启用GitHub定时任务。"
    if res.status_code == 403:
        return None, "GitHub公共报告读取达到限额或被限制，请稍后刷新。"
    res.raise_for_status()
    payload = res.json()
    if isinstance(payload, dict) and payload.get("encoding") == "base64":
        raw = base64.b64decode(payload["content"].replace("\n", ""))
        value = json.loads(raw)
    elif isinstance(payload, dict) and "version" in payload:
        value = payload
    else:
        return None, "报告格式异常，不能展示为最新结果。"
    return value, None


def _time(s):
    try:
        v = datetime.fromisoformat(s)
        return v if v.tzinfo else v.replace(tzinfo=TZ)
    except (TypeError, ValueError):
        return None


def _candidate_rows(items):
    rows = []
    for e in items[:5]:
        models = e.get("models", {})
        scores = [(m, d) for m, d in models.items() if d.get("applicable")]
        selected = max(scores, key=lambda v: (v[1].get("passed", 0), -v[1].get("unknown", 10)),
                       default=("—", {}))
        rows.append({"代码": e.get("code", ""), "股票": e.get("name", ""),
                     "报价": e.get("price"), "涨幅%": e.get("pct"),
                     "模型": selected[0], "符合": selected[1].get("passed", "待核"),
                     "待核": selected[1].get("unknown", "待核")})
    return rows


@st.fragment(run_every="45s")
def render_auto_panel():
    now = datetime.now(TZ)
    st.subheader("🕒 今日自动尾盘报告")
    today = now.date().isoformat()
    decision_at = datetime.combine(now.date(), time(14, 53), tzinfo=TZ)
    if now.weekday() < 5 and now.time() < time(14, 53):
        remaining = max(0, int((decision_at - now).total_seconds() // 60))
        st.caption(f"北京时间 {now:%H:%M:%S} · 距目标决策时点约{remaining}分钟 · 页面自动检查后台结果（45秒一次）")
    else:
        st.caption(f"北京时间 {now:%H:%M:%S} · 已到或超过14:53，仅以经过验证的报价作为依据")
    try:
        doc, why = _read_report()
    except (requests.RequestException, json.JSONDecodeError, ValueError) as exc:
        doc, why = None, f"暂时无法读取后台报告：{type(exc).__name__}"
    if why:
        st.info(why)
        st.caption("手机网页可以提前打开，但云端休眠、网络断开或后台定时任务延迟时，不能保证准点生成结果。")
        return
    if doc.get("version") != "1.8" or doc.get("day") != today:
        st.warning("后台尚未生成今天的报告。页面显示的历史数据不得作为今天的买入依据。")
        return
    run_at, quote_at = _time(doc.get("run_at")), _time(doc.get("quote_at"))
    if not run_at or not quote_at or not doc.get("quote_verified"):
        st.error("后台未能确认当日有效报价时间；不能输出可用的尾盘交易名单。")
        with st.expander("查看诊断"):
            for problem in doc.get("errors", [])[:8]:
                st.caption("• " + str(problem))
        return
    lag = (now - quote_at).total_seconds()
    st.caption(f"阶段：{doc.get('phase','—')} | 后台运行 {run_at:%H:%M:%S} | 已核对行情时间 {quote_at:%H:%M:%S} | 来源：{doc.get('source','未知')}")
    if lag > 180:
        st.warning(f"行情距现在约{lag/60:.1f}分钟，超过3分钟；仅供复盘观察，不作为当前交易时点的价格。")
    if doc.get("state") in ("unverified", "stale", "error", "outside_window"):
        st.error("后台未能取得可确认的当日有效行情，今天不生成交易候选指令。")
        return
    full = doc.get("full_scores", [])
    final = doc.get("final_watch", [])
    if now.time() < time(14, 53):
        st.info("当前为阶段性候选，14:53前还可能调整；请勿当作最终买入名单。")
    elif not doc.get("actionable") or lag > 180:
        st.warning("14:53决策结果未按时完成或报价已过期。不能视为准点可执行信号。")
    else:
        st.success("后台已生成当日有效时段内的重点观察名单；下单仍需人工核对实时盘口和风险。")
    if final:
        st.markdown("**完整指标重点观察（最多3只）**")
        st.dataframe(pd.DataFrame(_candidate_rows(final)), use_container_width=True,
                     hide_index=True)
    elif full:
        st.warning("目前没有通过完整评分与独立风控的A级候选；以下仅为研究观察，不凑票。")
        st.dataframe(pd.DataFrame(_candidate_rows(full)), use_container_width=True,
                     hide_index=True)
    else:
        st.caption("正在准备或更新初筛池，暂无深度评分。")
    if doc.get("lock_codes"):
        st.caption(f"当天固定候选池：{len(doc['lock_codes'])}只；重筛只更新评分，不静默换名单。")
    with st.expander("自动运行诊断"):
        st.caption("计划节点14:30 / 14:40 / 14:45 / 14:50 / 14:53（北京时间）。GitHub任务可能延迟，实际执行时间以报告为准。")
        for problem in doc.get("errors", [])[:12]:
            st.caption("• " + str(problem))
