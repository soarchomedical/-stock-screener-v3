"""Additional observations only; not a validated score or forecast."""
import pandas as pd
import math
from datetime import timedelta

def observe(minute, asof, pct=None, board_pct=None):
    result={}
    try:
        if pct is not None and board_pct is not None and math.isfinite(float(pct)) and math.isfinite(float(board_pct)):
            result['个股相对行业涨幅百分点']=round(float(pct)-float(board_pct),2)
    except (ValueError,TypeError): pass
    if minute is None or minute.empty or not {'时间','收盘','成交量'}.issubset(minute.columns):return result
    d=minute.copy();d['时间']=pd.to_datetime(d['时间'],errors='coerce'); d['收盘']=pd.to_numeric(d['收盘'],errors='coerce');d['成交量']=pd.to_numeric(d['成交量'],errors='coerce')
    t=pd.Timestamp(asof.replace(tzinfo=None));d=d[(d['时间'].dt.date==asof.date())&(d['时间']<=t)].sort_values('时间').drop_duplicates('时间')
    if d.empty or d['时间'].iloc[-1]<t-timedelta(minutes=2):return result
    # Compare equal 5-minute intervals only when each has all five bars.
    recent=d.tail(10)
    if len(recent)==10 and recent['成交量'].notna().all() and recent['时间'].diff().dropna().eq(pd.Timedelta(minutes=1)).all():
        prev=recent['成交量'].iloc[:5].sum();last=recent['成交量'].iloc[5:].sum()
        if prev>0:result['末5分钟相对前5分钟成交量倍数']=round(float(last/prev),2)
    for n in (5,15):
        z=d.tail(n+1)
        if len(z)==n+1 and z['时间'].diff().dropna().eq(pd.Timedelta(minutes=1)).all() and z['收盘'].notna().all() and z['收盘'].iloc[0]>0:
            result[f'末{n}分钟涨幅%']=round(float((z['收盘'].iloc[-1]/z['收盘'].iloc[0]-1)*100),2)
    return result
