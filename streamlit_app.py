"""Mobile Streamlit application with A/B research models and transparent evidence."""
from __future__ import annotations
from datetime import time, datetime, timedelta
import pandas as pd
import math
import streamlit as st

from screener import (RULES, MODEL_LABELS, normalize_spot, discovery_pool,
                      rerank_enriched, lock_candidate_list, score_changes, analyze, rank, export_table)
from auto_panel import render_auto_panel
from data_provider import (now_cn, spot_snapshot, daily_hist, minute_hist,
                           industry_mapping, snapshot_metadata, supplement_candidate,
                           tencent_candidate_quotes, merge_tencent_candidate, resolve_session_time, candidate_quote_verified)

st.set_page_config(page_title="超哥超级尾盘选股方案（10万变1000万）", page_icon="📈", layout="wide", initial_sidebar_state="collapsed")
st.markdown("""
<style>
.block-container {padding-top:2.6rem;padding-bottom:3rem;max-width:1120px}
h1 {font-size:1.7rem !important;line-height:1.5 !important;white-space:normal !important;overflow:visible !important;overflow-wrap:anywhere !important;padding-top:.15rem !important} h2 {font-size:1.2rem !important}
[data-testid="stMetric"] {border:1px solid rgba(120,120,120,.22);border-radius:12px;padding:10px}
[data-testid="stButton"] button {border-radius:11px;min-height:45px}
@media(max-width:640px){.block-container{padding:2.3rem .7rem 3rem}h1{font-size:1.32rem !important;line-height:1.55 !important}}
</style>
""", unsafe_allow_html=True)

st.title("📈 超哥超级尾盘选股方案（10万变1000万）")
st.caption("手机版 2.0 · 自动查看后台报告 / 手动复核备用 · A/B独立评分 · 相同数据来源 · 不接证券账户、不自动交易")

mode_label = st.radio("筛选模式", ["双模型对比", "A｜杨永兴公开规则参考版", "B｜V3.0优化版"],
                      horizontal=True, label_visibility="collapsed")
mode = "AB" if mode_label == "双模型对比" else mode_label[0]

with st.sidebar:
    st.header("筛选设置")
    top_count = st.slider("固定深度复核数量", 5, 25, 15)
    pool_size = st.slider("宽筛候选池规模", 100, 200, 160, step=20)
    show_count = st.slider("展示每套名单数量", 3, 10, 5)
    sector_enabled = st.checkbox("核查候选股所属行业及板块共振（不限前4名）", value=True)
    include_bse = st.checkbox("包含北交所（A模型不适用）", value=False)
    st.divider()
    st.caption("同一浏览器会话：14:45后首次核验时固定候选名单，后续刷新只更新这批股票；退出/重启后可能丢失。")
    if st.button("重新建立本日候选池", use_container_width=True):
        st.session_state.pop("fixed_pool", None)
        st.session_state.pop("previous_items", None)
        st.session_state.pop("report", None)
        st.rerun()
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
st.warning("V2.0第一阶段：GitHub定时任务 + 网页开启时自动备用扫描；14:53前尽力复核，迟到或过期的行情绝不显示为可交易信号。不自动下单。")
render_auto_panel()
with st.expander("次日持仓盈亏计算（仅本会话，不上传持仓）"):
    a,b,c=st.columns(3)
    cost=a.number_input("实际买入均价（元）",min_value=0.0,format="%.3f",key="private_cost")
    qty=b.number_input("持股数量",min_value=0,step=100,key="private_qty")
    price=c.number_input("参考卖出价（元）",min_value=0.0,format="%.3f",key="private_price")
    if cost>0 and price>0 and qty>0:
        st.metric("未扣费用的参考盈亏",f"{(price-cost)*qty:+,.2f} 元",f"{(price/cost-1)*100:+.2f}%")
    st.caption("不连接证券账户，不自动获取持仓，不构成卖出指令。交易成本和成交需另核对。")
with st.expander("历史筛选记录"):
    st.markdown("[GitHub 后台历史报告](https://github.com/soarchomedical/-stock-screener-v3/tree/reports-v18/reports/history)（首次成功发布 V2.0 后生成）。")
    st.caption("逐次保存候选、评分、风控与失败原因；当前还没有统计真实收益或回测胜率。网页备用记录仅保存在服务器本地，免费云重启可能丢失。")
st.divider()
st.caption("以下为手动扫描备用功能，自动报告出错时可自行复核。")

left, right = st.columns([3, 1])
with left:
    start = st.button("🔎 手动复核（备用）", type="primary", use_container_width=True)
with right:
    if st.button("清空", use_container_width=True):
        st.session_state.pop("report", None)
        st.session_state.pop("error", None)
        st.session_state.pop("fixed_pool", None)
        st.session_state.pop("previous_items", None)
        st.rerun()

if start:
    st.session_state.pop("report", None)
    st.session_state.pop("error", None)
    progress = st.progress(0)
    status = st.empty()
    try:
        status.info("1/4 获取全市场快照，建立分层宽筛池…")
        raw, snapshot_at = spot_snapshot()
        meta = snapshot_metadata()
        universe = normalize_spot(raw, include_bse=include_bse)
        meta["field_availability"] = {
            k: int(pd.to_numeric(universe[k], errors="coerce").notna().sum())
            for k in ("换手率", "量比", "流通市值")
        }
        wide = discovery_pool(universe, count=pool_size, model=mode)
        meta["wide_total"] = len(wide)
        # Preserve a day-locked set, not a continuously changing top-15.
        old_lock = st.session_state.get("fixed_pool")
        if old_lock and (old_lock["day"] != snapshot_at.date().isoformat()
                         or old_lock["mode"] != mode
                         or old_lock["count"] != top_count):
            st.session_state.pop("fixed_pool", None)
            old_lock = None
            st.session_state.pop("previous_items", None)
        status.info("2/4 分批获取腾讯补全数据，按五项基础指标重新排序…")
        # Refresh locked members even if they are no longer present in today's
        # wide pre-pool; the UI must not silently discard yesterday's leaders.
        target_codes = list(dict.fromkeys(wide["代码"].astype(str).tolist() +
                                            (old_lock["codes"] if old_lock else [])))
        quotes, tencent_errors = {}, []
        for offset in range(0, len(target_codes), 40):
            part, issues = tencent_candidate_quotes(target_codes[offset:offset+40])
            quotes.update(part)
            tencent_errors.extend(issues)
        progress.progress(20)
        # First cross-check independently dated Tencent prices against the wide pool.
        scan_asof, session_verified, session_origin, date_notes = resolve_session_time(
            meta, snapshot_at, wide, quotes)
        meta["session_verified"] = session_verified
        meta["session_origin"] = session_origin
        meta["session_notes"] = date_notes
        errors = list(tencent_errors)
        if not session_verified:
            errors.append("交易日期未核实：日K、分钟线和板块的时点评分保持待核实")

        def enrich(record):
            row, notes = merge_tencent_candidate(record, quotes.get(str(record["代码"])),
                                                 scan_asof, verified_date=session_verified)
            row["补算说明"] = notes
            return row

        broad_enriched = pd.DataFrame([enrich(row) for _, row in wide.iterrows()])
        if broad_enriched.empty:
            broad_enriched = wide.copy()
        # Important: only NOW truncate to the 15 deep-analysis positions.
        dynamic_top = rerank_enriched(broad_enriched, count=top_count, model=mode)
        dynamic_codes = dynamic_top["代码"].astype(str).tolist()
        meta["enriched_coverage"] = {
            k: int(pd.to_numeric(broad_enriched[k], errors="coerce").notna().sum())
            for k in ("换手率", "量比", "流通市值")
        }
        fixed_codes, new_lock = lock_candidate_list(
            old_lock, dynamic_codes, snapshot_at, scan_asof,
            session_verified, mode, top_count)
        if new_lock:
            st.session_state["fixed_pool"] = new_lock
        locked = new_lock is not None
        lock_time = new_lock["captured"] if new_lock else scan_asof
        meta["locked"] = locked
        meta["lock_time"] = lock_time
        meta["dynamic_candidates"] = dynamic_codes
        meta["new_watch"] = [code for code in dynamic_codes if code not in fixed_codes]
        meta["fallen_from_dynamic"] = [code for code in fixed_codes if code not in dynamic_codes]
        meta["lock_codes"] = list(fixed_codes)

        # Source prices/volume must always come from the CURRENT scan; never
        # re-use the frozen timestamp's stale quotes as current information.
        now_rows = {str(row["代码"]): row for _, row in universe.iterrows()}
        select_rows = []
        missing_codes = []
        for code in fixed_codes:
            src = now_rows.get(code)
            if src is None:
                missing_codes.append(code)
                continue
            select_rows.append(enrich(src))
        sample = pd.DataFrame(select_rows)
        meta["quote_missing_codes"] = missing_codes
        progress.progress(34)
        status.info("3/4 核验固定候选股所属行业…")
        board_map, board_errors = (industry_mapping(candidate_codes=sample["代码"].astype(str).tolist(),
                               asof=scan_asof) if session_verified and sector_enabled and not sample.empty
                                   else ({}, ["交易日期未核实、无候选股或未启用行业核验"]))
        errors.extend(board_errors)
        meta["industry_coverage"] = f"{len(board_map)}/{len(sample)}只候选股（多来源核验）"
        progress.progress(40)
        items = []
        for i, (_, row) in enumerate(sample.iterrows(), 1):
            code = str(row["代码"])
            status.info(f"4/4 日K、分钟线及双模型核验：{i}/{len(sample)}  {row['名称']}（{code}）")
            hist = mins = None
            try:
                if session_verified:
                    hist = daily_hist(code)
            except Exception as exc:
                errors.append(f"{code} 日K失败：{type(exc).__name__}：{str(exc)[:80]}")
            try:
                if session_verified:
                    mins = minute_hist(code, session_date=scan_asof.date())
            except Exception as exc:
                errors.append(f"{code} 分时失败：{type(exc).__name__}：{str(exc)[:80]}")
            row, notes = supplement_candidate(row, hist, scan_asof,
                        trusted_quote_date=session_verified)
            row["补算说明"] = row.get("补算说明", []) + notes
            board, pct = board_map.get(code, (None, None))
            item = analyze(row, hist, mins, board, pct, scan_asof)
            if not session_verified or not candidate_quote_verified(row, quotes.get(code), scan_asof):
                for model_score in item["模型"].values():
                    model_score["风控警示"] = True
                    if model_score["等级"] == "A级候选": model_score["等级"] = "逐股报价待核实"
            items.append(item)
            progress.progress(40 + round(60*i/max(1,len(sample))))
        previous = st.session_state.get("previous_items")
        changes = []
        if previous and previous["day"] == snapshot_at.date().isoformat() and previous["mode"] == mode:
            changes = score_changes(previous["items"], items)
        st.session_state["previous_items"] = {
            "day": snapshot_at.date().isoformat(), "mode": mode, "items": items,
        }
        st.session_state["report"] = {"time": snapshot_at, "quote_asof": scan_asof,
                     "meta": meta, "total": len(universe), "items": items,
                     "errors": errors, "model_run": mode, "changes": changes}
        status.success("扫描完成：宽筛补数后排序；固定候选池已更新本轮评分")
    except Exception as exc:
        st.session_state["error"] = f"{type(exc).__name__}: {str(exc)}"
        status.error("数据源不可用：没有输出假行情或模拟排名。")
        progress.empty()

if st.session_state.get("error"):
    st.error(st.session_state["error"])
    st.info("可以重试；如果长期失败，需测试备用数据接口或正式授权行情API。")

report = st.session_state.get("report")
if not report:
    st.subheader("如何使用")
    st.write("先扩展100–200只宽筛池，批量补齐换手率/量比/流通市值，再按5项指标排序截取深度核验股。14:45后首次有效扫描固定候选池，后续扫描追踪同批股票。")
    st.info("14:45–14:55更适合判断尾盘形态；上午运行时尾盘指标会自动保持『待核实』。模型评分仅供研究，不能代替当时的可成交报价。")
    st.stop()

stamp = report["time"]
if not report["meta"].get("session_verified", False) or not 0 <= (now_cn() - report["quote_asof"]).total_seconds() <= 120:
    st.warning("本次行情时间未核实或超过2分钟，仅供复盘。点击按钮重新查询。")

st.subheader("本次扫描概况")
cols = st.columns(3)
cols[0].metric("有效股票报价", f"{report['total']:,}")
cols[1].metric("深度复核", len(report["items"]))
cols[2].metric("快照获取完成", stamp.strftime("%H:%M:%S"))
meta = report.get('meta', {})
st.caption(f"两段选股：全市场{report['total']}只 → 分层宽筛{meta.get('wide_total',0)}只 → 腾讯批量补数 → 重新排序 → 固定{len(meta.get('lock_codes',[]))}只深度复核。")
quote_at = meta.get('quote_at')
st.caption(f"请求完成时间：{stamp:%Y-%m-%d %H:%M:%S}（北京时间）；主来源：{meta.get('source','未知')}。")
if meta.get('session_verified') and isinstance(report.get('quote_asof'), datetime):
    st.info(f"已核对研究行情日：{report['quote_asof']:%Y-%m-%d %H:%M:%S}（{meta.get('session_origin','来源待核')}）。不是采集请求时间。")
    if report['quote_asof'].date() != stamp.date():
        st.warning('这是上一交易日的历史行情快照，不能作为当前交易日尾盘买入信号。')
else:
    st.warning('没有取得可交叉核实的交易日行情时间：当前仅用于观察，不作为实时尾盘判断。')
for note in meta.get('session_notes', []):
    st.caption('日期核验：' + note)
if meta.get("locked"):
    st.info(f"本会话今日固定候选池建立于 {meta['lock_time']:%H:%M:%S}；之后重复扫描只复核这些股票，动态新入围股票单独列出。")
else:
    st.warning("当前尚未锁定尾盘池（未到14:45或交易日期尚未核实）。下次扫描仍会重新形成初筛名单。")
if meta.get("new_watch"):
    with st.expander(f"新增观察股（{len(meta['new_watch'])}只，未替换固定候选池）"):
        st.write("、".join(meta['new_watch']))
if meta.get("fallen_from_dynamic"):
    st.caption("原固定池中本轮不在动态前列（继续跟踪而不自动剔除）：" + "、".join(meta["fallen_from_dynamic"]))
if meta.get("quote_missing_codes"):
    st.error("当前行情快照缺失的固定候选股（未沿用旧价格）：" + "、".join(meta["quote_missing_codes"]))
if report.get("changes"):
    with st.expander(f"与上轮相比的指标变化（{len(report['changes'])}条）"):
        st.dataframe(pd.DataFrame(report["changes"]), hide_index=True, use_container_width=True)
if meta.get("enriched_coverage"):
    v=meta["enriched_coverage"]
    st.caption("宽筛池腾讯补全后覆盖："+"、".join(f"{k} {n}/{meta['wide_total']}只" for k,n in v.items()))
if meta.get("industry_coverage"):
    st.caption("板块共振数据覆盖：" + meta["industry_coverage"] + "；只对归属与行业涨幅均确认的股票打分。")
fields = meta.get('field_availability',{})
if fields:
    st.caption('原始主行情字段覆盖（不含补齐数据）：' + '、'.join(f'{k} {v}/{report["total"]}只' for k,v in fields.items()))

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
        st.caption("同一轮固定候选池内排名可随指标改变，不会静默更换名单；缺失不算符合。推算量比不同于券商量比。")
        unknown_items = []
        for q in candidates:
            for n, c in q['模型'][model]['检查'].items():
                if c.status in ('待核实','不适用'):
                    unknown_items.append(n)
        if unknown_items:
            counts = pd.Series(unknown_items).value_counts()
            st.caption('常见待核实：' + '、'.join(f'{k}（{v}只）' for k,v in counts.head(5).items()))
        for i, s in enumerate(candidates[:show_count], 1):
            m = s["模型"][model]
            with st.expander(f"{i}. {s['名称']}（{s['代码']}）  {m['符合']}/10 · 未达标{m['未达标']} · 待核{m['待核实']}", expanded=(i == 1)):
                aa, bb, cc = st.columns(3)
                aa.metric("股价", f"{s['现价']:.2f}")
                bb.metric("涨幅", f"{s['涨跌幅']:+.2f}%")
                cc.metric("量比", f"{s['量比']:.2f}" if math.isfinite(s['量比']) else '待核实')
                st.caption(f"{m['等级']} · 行业：{s['板块']} · 数据源：{s.get('行情来源','未知')} · 行情参考时间：{s['取数完成时间']}")
                if s.get('补算说明'):
                    st.caption('补算/缺口：' + '；'.join(s['补算说明']))
                detail = []
                for name, req in RULES[model]:
                    ch = m["检查"][name]
                    detail.append({"指标": name, "条件": req, "结果": ch.status, "当前数据": ch.actual})
                st.dataframe(pd.DataFrame(detail), hide_index=True, use_container_width=True)
                if m["待核实"]:
                    st.warning(f"有{m['待核实']}项尚未核实/不适用，目前只是已确认通过{m['符合']}项，不是完整评分。")
                if m["风控警示"]:
                    st.error("独立风险或逐股报价未通过核验：检查振幅、高点回撤及报价时间。")
                mins = s.get("minute")
                if isinstance(mins, pd.DataFrame) and not mins.empty and "时间" in mins and "收盘" in mins:
                    st.line_chart(mins[["时间", "收盘"]].dropna().set_index("时间"), height=170)

if report["errors"]:
    with st.expander(f"🔧 数据接口诊断（{len(report['errors'])}条）"):
        for msg in report["errors"]:
            st.caption("• " + msg)
st.divider()
st.caption("研究版 · 免费AKShare数据可能延迟、限流或缺字段。固定候选池只保存在当前Streamlit浏览器会话，重开页面/云端休眠后可能重置；如首次在15:00运行，不会伪称14:45锁定。非正式实时授权行情，无自动下单。")
