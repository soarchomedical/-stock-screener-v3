"""Optional independent scheduler. Run on an always-on Linux host, not Streamlit Cloud.
One process per slot, bounded by the decision deadline. No brokerage connection.
"""
from datetime import datetime,time
from zoneinfo import ZoneInfo
from pathlib import Path
import os, subprocess, sys, time as clock
from report_store import read, save_attempt, atomic_write
TZ=ZoneInfo('Asia/Shanghai')
ROOT=Path(__file__).resolve().parent
DEST=Path(os.environ.get('TAIL_REPORT_DIR',str(ROOT/'reports')))/'latest.json'
SLOTS=[(14,30),(14,35),(14,40),(14,45),(14,48),(14,51)]

def due_slot(now):
    if now.weekday()>=5 or not time(14,30)<=now.time()<time(14,53): return None
    past=[(h,m) for h,m in SLOTS if now.time()>=time(h,m)]
    return f'{now.date()}:{past[-1][0]:02d}:{past[-1][1]:02d}' if past else None

def seconds_budget(now):
    end=now.replace(hour=14,minute=53,second=0,microsecond=0)
    return max(0,min(110,int((end-now).total_seconds())-3))

def run_one(now):
    budget=seconds_budget(now)
    if budget<8: return
    try:
        subprocess.run([sys.executable,str(ROOT/'auto_runner.py')],cwd=ROOT,check=True,timeout=budget)
    except (subprocess.TimeoutExpired,subprocess.CalledProcessError) as exc:
        doc={'version':'2.0','day':now.date().isoformat(),'run_at':now.isoformat(), 'state':'timeout' if isinstance(exc,subprocess.TimeoutExpired) else 'error', 'quote_verified':False,'actionable':False,'errors':[f'常驻任务失败：{type(exc).__name__}'],'lock_codes':[],'full_scores':[],'final_watch':[]}
        save_attempt(doc,DEST)

def main():
    marker=DEST.parent/'scheduler_slot.json'
    while True:
        now=datetime.now(TZ); slot=due_slot(now)
        if slot and read(marker).get('slot')!=slot:
            atomic_write({'slot':slot},marker)
            run_one(now)
        clock.sleep(5)
if __name__=='__main__':main()
