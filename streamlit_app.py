"""Mobile Streamlit application with A/B research models and transparent evidence."""
from __future__ import annotations
from datetime import time
import pandas as pd
import streamlit as st

from screener import RULES, MODEL_LABELS, normalize_spot, shortlist, analyze, rank, export_table
from data_provider import now_cn, spot_snapshot, daily_hist, minute_hist, industry_mapping

st.set_page_config(page_title="尾盘选股 V3.0 · 双模型", page_icon="📈", layout="wide", initial_sidebar_state="collapsed")
st.markdown("""
<style>
.block-container {padding-top:1.05rem;padding-bottom:3rem;max-width:1120px}
h1 {font-size:1.8rem !important} h2 {font-size:1.2rem !important}
[data-testid="stMetric"] {border:1px solid rgba(120,120,120,.22);border-radius:12px;padding:10px}
[data-testid="stButton"] button {border-radius:11px;min-height:45px}
@media(max-width:640px){.block-container{padding:.9rem .7rem 3rem}h1{font-size:1.52rem !important}}
</style>
""", unsafe_allow_html=True)

st.title("📈 尾盘选股 V3.0 · 双模型")
st.caption("手机版 1.1 · A/B独立评分 · 相同数据来源 · 不接证券账户、不自动交易")

mode_label = st.radio("筛选模式", ["双模型对比", "A｜杨永兴公开规则参考版", "B｜V3.0优化版"],
                      horizontal=True, label_visibility="collapsed")
mode = "AB" if mode_label == "双模型对比" else mode_label[0]

with st.sidebar:
    st.header("筛选设置")
    top_count = st.slider("深度复核数量", 5, 20, 12)
    show_count = st.slider("展示每套名单数量", 3, 10, 5)
    board_count = st.slider("查询领涨行业数量", 0, 8, 4)
    include_bse = st.checkbox("包含北交所（A模型不适用）", value=False)
    st.divider()
    st.caption("两套模型均研究公开行情，不保证次日上涨。公开参考版并非杨永兴本人确认的官方原版。")
    st.caption("取数完成时间 ≠ 交易所逐股报价时间，免费接口可能延迟。")

with st.expander("📋 查看A/B两套筛选规则"):
    col_a, col_b = st.columns(2)
    for model, col in (("A", col_a), ("B", col_b)):
        with col:
            st.markdown("**" + MODEL_LABELS[model] + "**")
            st.caption("以下共10项，缺失数据保持待核实，不计为达标。")
            for name, rule in RULES[model]:
                st.caption(f"• {name}：{rule}")
    st.info("A模型：针对非ST主板；部分条件来自网络流传的版本，成交额及行业共振是我们的补充项。『近20日涨停』仅用单日涨幅≥9.5%作为近似，不能证明实际封板。B模型：自行制定的实验性宽筛规则。")

now = now_cn()
session = (time(9,30) <= now.time() <= time(11,30) or time(13) <= now.time() <= time(15))
market = "可能处于交易时段（节假日另核实）" if now.weekday() < 5 and session else "非连续交易时段或休市"
st.caption(f"北京时间：{now:%Y-%m-%d %H:%M:%S} · {market}")
st.warning("本工具调用AKShare公开行情接口，无法保证交易所级实时性。记录的是程序完成快照请求的时间。深度复核的日K、分钟线可能晚于快照获取。")

left, right = st.columns([3, 1])
with left:
    start = st.button("🔎 一键开始尾盘选股", type="primary", use_container_width=True)
with right:
    if st.button("清空", use_container_width=True):
        st.session_state.pop("report", None)
        st.session_state.pop("error", None)
        st.rerun()

if start:
    st.session_state.pop("report", None)
    st.session_state.pop("error", None)
    progress = st.progress(0)
    status = st.empty()
    try:
        status.info("1/3 查询A股市场快照…")
        raw, snapshot_at = spot_snapshot()
        universe = normalize_spot(raw, include_bse=include_bse)
        sample = shortlist(universe, count=top_count, model=mode)
        progress.progress(20)
        errors: list[str] = []
        items = []
        if not sample.empty:
            status.info("2/3 获取强势行业成分股…")
            board_map, board_errors = (industry_mapping(board_count) if board_count else ({}, ["未启用行业映射"]))
            errors.extend(board_errors)
            progress.progress(30)
            for i, (_, row) in enumerate(sample.iterrows(), 1):
                code = str(row["代码"])
                status.info(f"3/3 日K与分钟线核验：{i}/{len(sample)}  {row['名称']} ({code})")
                hist = mins = None
                try:
                    hist = daily_hist(code)
                except Exception as e:
                    errors.append(f"{code} 日K失败：{type(e).__name__}：{str(e)[:80]}")
                try:
                    mins = minute_hist(code)
                except Exception as e:
                    errors.append(f"{code} 分时失败：{type(e).__name__}：{str(e)[:80]}")
                board, pct = board_map.get(code, (None, None))
                items.append(analyze(row, hist, mins, board, pct, snapshot_at))
                progress.progress(30 + round(70 * i / len(sample)))
        st.session_state["report"] = {"time": snapshot_at, "total": len(universe),
                                       "items": items, "errors": errors, "model_run": mode}
        status.success("本次扫描结束 · 请查看A/B排序与缺失项")
    except Exception as e:
        st.session_state["error"] = f"{type(e).__name__}: {str(e)}"
        status.error("数据源不可用：没有输出假行情或模拟排名。")
        progress.empty()

if st.session_state.get("error"):
    st.error(st.session_state["error"])
    st.info("可以重试；如果长期失败，需测试备用数据接口或正式授权行情API。")

report = st.session_state.get("report")
if not report:
    st.subheader("如何使用")
    st.write("先选择 **双模型对比**（推荐）或单个模型，点击 **一键开始尾盘选股**。系统按基础5项初筛，随后对入围股票做日K、分钟线和板块核验。")
    st.info("14:45–14:55更适合判断尾盘形态；上午运行时尾盘指标会自动保持『待核实』。模型评分仅供研究，不能代替当时的可成交报价。")
    st.stop()

stamp = report["time"]
if (now_cn() - stamp).total_seconds() > 180:
    st.warning("本次扫描结果已经保存超过3分钟，并没有自动刷新。点击按钮重新查询。")

st.subheader("本次扫描概况")
cols = st.columns(3)
cols[0].metric("有效股票报价", f"{report['total']:,}")
cols[1].metric("深度复核", len(report["items"]))
cols[2].metric("快照获取完成", stamp.strftime("%H:%M:%S"))
st.caption(f"快照请求完成时间：{stamp:%Y-%m-%d %H:%M:%S}（北京时间），并非逐股交易所时间戳。")
if not report["items"]:
    st.info("本次没有股票进入宽松初筛范围。")
else:
    show_models = ["A", "B"] if mode == "AB" else [mode]
    if report["model_run"] != mode:
        st.info("目前页面切换了模式，显示使用同一轮已获得的数据；若需改变初筛范围，请重新扫描。")

    if "A" in show_models and "B" in show_models:
        st.subheader("同股 A/B 评分对照")
        comparison = []
        for s in report["items"]:
            a, b = s["模型"]["A"], s["模型"]["B"]
            comparison.append({"代码": s["代码"], "名称": s["名称"],
                               "股价": s["现价"], "涨幅%": s["涨跌幅"],
                               "A达标": f"{a['符合']}/10" if a["适用"] else "不适用",
                               "A未核": a["待核实"] if a["适用"] else "—",
                               "A评级": a["等级"], "B达标": f"{b['符合']}/10",
                               "B未核": b["待核实"], "B评级": b["等级"]})
        st.dataframe(pd.DataFrame(comparison), hide_index=True, use_container_width=True)
        st.caption("各模型判定标准不同：不能把A分数和B分数直接视为收益率或概率，也不能简单认定更高分的模型更好。")

    for model in show_models:
        st.subheader("📌 " + MODEL_LABELS[model])
        candidates = rank(report["items"], model)
        if not candidates:
            st.info("当前深度复核池没有适用该模型的股票。A模型只评估非ST主板。")
            continue
        rows = export_table(candidates, model)
        cols = st.columns(3)
        cols[0].metric("适用股票", len(candidates))
        cols[1].metric("完成10项复核", sum(s["模型"][model]["待核实"] == 0 for s in candidates))
        cols[2].metric("A级候选", sum(s["模型"][model]["等级"] == "A级候选" for s in candidates))
        table_cols = ["代码", "名称", "现价", "涨幅%", "换手率%", "量比", "成交额亿元", "流通市值亿元",
                      "符合", "未达标", "待核实或不适用", "等级", "风控警示"]
        st.dataframe(rows[table_cols].head(show_count), hide_index=True, use_container_width=True)
        st.download_button("📥 下载" + model + "模型完整评分CSV", rows.to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"尾盘{model}模型_{stamp:%Y%m%d_%H%M}.csv", mime="text/csv",
                           key=f"dl_{model}", use_container_width=True)
        st.caption("排序规则：达标项多优先；同分优先缺失更少、未达标项更少。缺失项不会被算为符合。")
        for i, s in enumerate(candidates[:show_count], 1):
            m = s["模型"][model]
            with st.expander(f"{i}. {s['名称']}（{s['代码']}）  {m['符合']}/10 · 未达标{m['未达标']} · 待核{m['待核实']}", expanded=(i == 1)):
                aa, bb, cc = st.columns(3)
                aa.metric("股价", f"{s['现价']:.2f}")
                bb.metric("涨幅", f"{s['涨跌幅']:+.2f}%")
                cc.metric("量比", f"{s['量比']:.2f}")
                st.caption(f"{m['等级']} · 行业：{s['板块']} · 数据快照完成：{s['取数完成时间']}")
                detail = []
                for name, req in RULES[model]:
                    ch = m["检查"][name]
                    detail.append({"指标": name, "条件": req, "结果": ch.status, "当前数据": ch.actual})
                st.dataframe(pd.DataFrame(detail), hide_index=True, use_container_width=True)
                if m["待核实"]:
                    st.warning(f"有{m['待核实']}项尚未核实/不适用，目前只是已确认通过{m['符合']}项，不是完整评分。")
                if m["风控警示"]:
                    st.error("独立风险过滤未通过：当日振幅过大或高点回撤偏大。")
                mins = s.get("minute")
                if isinstance(mins, pd.DataFrame) and not mins.empty and "时间" in mins and "收盘" in mins:
                    st.line_chart(mins[["时间", "收盘"]].dropna().set_index("时间"), height=170)

if report["errors"]:
    with st.expander(f"🔧 数据接口诊断（{len(report['errors'])}条）"):
        for msg in report["errors"]:
            st.caption("• " + msg)
st.divider()
st.caption("研究版 · 免费AKShare数据可能延迟、封禁或缺字段；并非实时交易授权数据。A为网络公开流传的参考规则而非本人官方确认方法；B是未经回测的实验模型。不提供自动下单。")
