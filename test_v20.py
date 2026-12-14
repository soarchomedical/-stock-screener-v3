from __future__ import annotations
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
import base64, json, sys, types
import pandas as pd
import pytest
from auto_fallback import active_slot, BackupScanner
import auto_runner as a

TZ = ZoneInfo('Asia/Shanghai')
def at(h, m=0): return datetime(2026,12,10,h,m,tzinfo=TZ)

def make_data():
    return pd.DataFrame([{'代码': f'600{i:03d}', '名称':f'测试{i}',
        '最新价':10+i/10, '涨跌幅':3.0+i/50,'换手率':7.5,'量比':1.6,
        '成交额':6e8+i*2e7, '流通市值':1e10,
        '最高':10.1+i/10, '最低':9.9+i/10, '振幅':2.0,
        '今开':9.9+i/10, '昨收':9.9+i/10, '成交量':8000000,
        '行情来源':'测试'} for i in range(30)])

def mock(monkeypatch, dt):
    monkeypatch.setattr(a,'now_cn',lambda:dt)
    monkeypatch.setattr(a,'spot_snapshot',lambda: (make_data(),dt))
    monkeypatch.setattr(a,'snapshot_metadata',lambda:{'source':'模拟结构化快照'})
    monkeypatch.setattr(a,'tencent_candidate_quotes',lambda codes:({},[]))
    monkeypatch.setattr(a,'resolve_session_time',lambda meta,completed,wide,quotes:(dt, True,'本地模拟',[]))
    monkeypatch.setattr(a,'industry_mapping',lambda **kwargs: ({},['无可核验行业数据']))
    monkeypatch.setattr(a,'daily_hist',lambda code:None)
    monkeypatch.setattr(a,'minute_hist',lambda code,session_date=None:None)

def test_stage_and_fast_refresh(monkeypatch,tmp_path):
    assert a.phase_of(at(14,53))=='14:53决策检查'
    mock(monkeypatch,at(14,30)); prep=a.build_report(at(14,30),prior={})
    assert prep['version']=='2.0' and prep['state']=='preliminary' and not prep['lock_codes']
    mock(monkeypatch,at(14,40)); deep=a.build_report(at(14,40),prior=prep)
    assert len(deep['full_scores'])==15 and deep['deep_partial'] is False
    mock(monkeypatch,at(14,45)); locked=a.build_report(at(14,45),prior=deep)
    assert len(locked['lock_codes'])==15
    mock(monkeypatch,at(14,50)); final=a.build_report(at(14,50),prior=locked)
    assert final['lock_codes']==locked['lock_codes']
    assert final['deep_checked']==8 and final['deep_planned']==15 and final['deep_partial'] is True
    assert not final['actionable'] and final['final_watch']==[]
    path=tmp_path/'latest.json';a.store(final,path)
    assert a.previous_report('2026-12-10',path)['version']=='2.0'
    assert a.previous_report('2026-12-11',path)=={}
    assert a.build_report(at(15,1),prior=final)['state']=='outside_window'

def test_early_and_weekend_slots():
    assert active_slot(at(14,20)) is None
    assert active_slot(at(14,30)) == '2026-12-10:14:30准备'
    assert active_slot(at(14,43)) == '2026-12-10:14:39复核'
    assert active_slot(at(14,50)) == '2026-12-10:14:48决策预检'
    assert active_slot(at(14,51)) == '2026-12-10:14:51最终更新'
    assert active_slot(at(14,55)) is None
    assert active_slot(datetime(2026,12,12,14,40,tzinfo=TZ)) is None

def test_backup_one_job_per_slot(monkeypatch):
    import auto_fallback
    class FakeFuture:
        def done(self): return False
    class FakePool:
        def __init__(self):self.calls=0
        def submit(self, f, prior):self.calls+=1;return FakeFuture()
    b=BackupScanner(); b.pool.shutdown(wait=False)
    pool=FakePool();b.pool=pool
    b.poll(at(14,30),remote_current=False)
    b.poll(at(14,30),remote_current=False)
    b.poll(at(14,40),remote_current=False)
    assert pool.calls==1 # no duplicate while running

def test_grade_filter():
    x={'quote_verified':True,'models': {'A':{'applicable':True,'unknown':1,'passed':9,'risk_veto':False,'risk_status':'符合','checks':{'分时均价':{'status':'符合'},'尾盘量价':{'status':'符合'}}}}}
    assert not a.qualify(x)
    x['models']['A']['unknown']=0
    assert a.qualify(x)
    x['models']['A']['risk_status']='待核实'
    assert not a.qualify(x)
    x['models']['A']['risk_status']='符合'
    x['models']['A']['risk_veto']=True
    assert not a.qualify(x)

# Test panel pure logic with Streamlit decorators stubbed (CI installs Streamlit normally).
stub=types.ModuleType('streamlit')
stub.fragment=lambda **kwargs: (lambda f:f)
stub.cache_resource=lambda **kwargs: (lambda f:f)
sys.modules.setdefault('streamlit',stub)
import auto_panel as panel

def test_select_most_recent_today_report():
    a1={'version':'2.0','day':'2026-12-10','quote_verified':True,'quote_at':at(14,42).isoformat(),'full_scores':[]}
    a2={'version':'2.0','day':'2026-12-10','quote_verified':True,'quote_at':at(14,50).isoformat(),'full_scores':[{}]}
    selected, source=panel.choose_report(a1,a2,at(14,51))
    assert selected is a2 and source=='网页备用'
    old={'version':'2.0','day':'2026-12-09','quote_verified':True,'quote_at':at(14,50).isoformat()}
    selected,source=panel.choose_report(old,None,at(14,51))
    assert selected is None

def test_read_reports_fallback_and_newer_api():
    now=at(14,53)
    old={'version':'2.0','day':'2026-12-10','quote_at':at(14,35).isoformat(),'quote_verified':True}
    new={**old,'quote_at':at(14,52).isoformat()}
    class Response:
        def __init__(self,status,data):self.status_code=status;self.data=data
        def json(self):return self.data
    def mock_get(url,**kwargs):
        return Response(200, old) if 'raw.githubusercontent.com' in url else Response(200, {'encoding':'base64','content':base64.b64encode(json.dumps(new).encode()).decode()})
    doc,via,err=panel._read_report(now,get=mock_get)
    assert doc['quote_at']==new['quote_at'] and via=='api' and err is None
    def api_blocked(url,**kwargs):
        return Response(200,old) if 'raw.githubusercontent.com' in url else Response(403,{})
    doc,via,err=panel._read_report(now,get=api_blocked)
    assert doc is old and via=='raw' and '403' in err

def test_archive_preserves_previous_and_keeps_failure(tmp_path):
    from report_store import save_attempt,read
    path=tmp_path/'latest.json'
    good={"day":"2026-12-10","run_at":at(14,50).isoformat(),"quote_at":at(14,50).isoformat(),"quote_verified":True,"state":"ready","lock_codes":["600001"]}
    save_attempt(good,path)
    save_attempt({**good,"run_at":at(14,51).isoformat(),"quote_verified":False,"state":"error","lock_codes":[]},path)
    assert read(path)==good
    assert read(tmp_path/'last_attempt.json')['state']=='error'
    assert len(list((tmp_path/'history').rglob('*.json')))==2
    weekend={**good,"day":"2026-12-12","run_at":datetime(2026,12,12,7,0,tzinfo=TZ).isoformat(),"state":"outside_window"}
    save_attempt(weekend,path)
    assert read(path)==good

def test_deadline():
    from resident_scheduler import seconds_budget,due_slot
    assert seconds_budget(at(14,52))==57
    assert seconds_budget(at(14,53))==0
    assert due_slot(at(14,53)) is None

def test_risk_unknown_and_bad_price():
    from screener import _risk
    assert _risk(pd.Series({'最新价':10,'最高':None,'振幅':5})).status=='待核实'
    assert _risk(pd.Series({'最新价':11,'最高':10,'振幅':5})).status=='待核实'
    assert _risk(pd.Series({'最新价':10,'最高':10,'振幅':13})).status=='未达标'

def test_research_metrics_no_future():
    from research_metrics import observe
    times=pd.date_range('2026-12-10 14:35',periods=16,freq='min')
    d=pd.DataFrame({'时间':times,'收盘':[10+i/100 for i in range(16)],'成交量':[100]*16})
    r=observe(d,at(14,49),3,1)
    assert r['个股相对行业涨幅百分点']==2 and r['末5分钟相对前5分钟成交量倍数']==1
    assert '末15分钟涨幅%' not in r

def test_per_stock_timestamp(monkeypatch):
    import data_provider as dp
    monkeypatch.setattr(dp,'now_cn',lambda:at(14,51))
    row=pd.Series({'最新价':10,'时间戳':None})
    assert not dp.candidate_quote_verified(row,None,at(14,51))
    assert not dp.candidate_quote_verified(row,{'最新价':10,'报价时间':at(14,40)},at(14,51))
    assert not dp.candidate_quote_verified(row,{'最新价':10.1,'报价时间':at(14,51)},at(14,51))
    assert dp.candidate_quote_verified(row,{'最新价':10.01,'报价时间':at(14,51)},at(14,51))

def test_critical_tail_and_vwap():
    m={'applicable':True,'unknown':0,'passed':9,'risk_veto':False,'risk_status':'符合','checks':{'分时均价':{'status':'符合'},'尾盘量价':{'status':'符合'}}}
    x={'quote_verified':True,'models':{'A':m}}
    assert a.qualify(x)
    m['checks']['尾盘量价']['status']='未达标'
    assert not a.qualify(x)
    m['checks']['尾盘量价']['status']='符合'
    x['quote_verified']=False
    assert not a.qualify(x)

if __name__=='__main__':
    raise SystemExit(pytest.main([__file__,'-q']))
