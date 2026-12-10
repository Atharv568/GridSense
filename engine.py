"""Server-owned virtual meter and control engine. No physical GPIO or MQTT commands."""
import math
import sqlite3
import json
import threading
import time
import uuid
from pathlib import Path

LOADS = [
 ('lights','Essential lighting','Lighting',80,.96,4,True),('pc','Workstation','Computer',350,.95,3,True),('ac','Air conditioner','AC',1200,.91,2,True),('fan','Ceiling fan','Fan',120,.88,1,True),('heater','Auxiliary heater','Heater',900,1,0,False),('fridge','Refrigerator','Fridge',180,.85,3,False),('router','Wi-Fi router','Router',15,.9,4,False)]
PRIORITIES=['Lowest','Low','Medium','High','Critical']
COMPRESSORS={'ac','fridge'}

class Engine:
    def __init__(self, path):
        self.lock=threading.RLock(); self.closed=threading.Event(); self.revision=int(time.time()*1000); self.epoch=uuid.uuid4().hex
        self.db=sqlite3.connect(str(path),check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('CREATE TABLE IF NOT EXISTS workspace (id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL); CREATE TABLE IF NOT EXISTS readings (t INTEGER PRIMARY KEY, data TEXT NOT NULL);')
        saved=self.db.execute('SELECT state FROM workspace WHERE id=1').fetchone()
        if saved:
            self.s=json.loads(saved[0]); self.s['running']=False
            if [d['id'] for d in self.s['devices']] != [row[0] for row in LOADS]:
                self.db.close(); raise ValueError('Database appliance inventory mismatch. Use a fresh seven-appliance database.')
            self.s['history']=[json.loads(row[0]) for row in self.db.execute('SELECT data FROM readings ORDER BY t')]
            self.log('Server restarted; simulation paused. Stored workspace restored.','info','System'); self.commit()
        else: self.reset()
        self.next_tick=time.monotonic(); self.worker=None
    def total(self): return sum(d['w'] for d in self.s['devices'] if d['on'])
    def device(self,id):
        for d in self.s['devices']:
            if d['id']==id: return d
        raise ValueError('Unknown appliance')
    def log(self,msg,kind='info',category='System'):
        self.s['events'].insert(0,dict(t=self.s['t'],msg=msg,kind=kind,category=category)); self.s['events']=self.s['events'][:500]
    def reading(self,t,watts):
        p=sum(watts); q=sum(w*math.tan(math.acos(d['pf'])) for w,d in zip(watts,self.s['devices'])); a=math.hypot(p,q)/230
        return dict(t=t,watts=watts,p=p,a=round(a,6),pf=round(p/(230*a),6) if a else None)
    def sample(self):
        r=self.reading(self.s['t'],[d['w'] if d['on'] else 0 for d in self.s['devices']]); h=self.s['history']
        if h and h[-1]['t']==r['t']: h[-1]=r
        else: h.append(r)
        self.s['history']=h[-2881:]
    def reset(self):
        self.epoch=uuid.uuid4().hex
        devices=[dict(id=id,name=n,short=short,w=w,pf=pf,priority=p,on=on,node=f'NODE-{i+1:02}',desired=on,shed=False,pending=None,lock=0) for i,(id,n,short,w,pf,p,on) in enumerate(LOADS)]
        self.s=dict(t=0,limit=2200,reserve=150,auto=True,restore=True,tariff=8,speed=1200,acDelay=3,devices=devices,history=[],events=[],lastShed=-99,lastRestore=-99,over=False,risk=None,running=False)
        for t in range(-1440,0):
            a=(t+1440)/1440*math.tau; minute=(720+t)%1440; hour=minute/60
            base=[80,220+60*math.sin(a*3),750+270*math.sin(a*2+.9)+110*math.sin(a*9),90+15*math.sin(a*5),900 if (-t)%180>165 else 0]
            extra=[180 if minute%60<25 else 0,15]
            if t>=-15:
                desired=1750+t*43; k=desired/1750; base=[80,350*k,1200*k,120*k,0]; base[2]+=desired-sum(base); extra=[0]*2
            self.s['history'].append(self.reading(t,[max(0,round(v)) for v in base+extra]))
        self.sample(); self.log('Virtual gateway initialized; 7 meter nodes available.','good'); self.log('Loaded 24 hours of simulated historical readings.','info','Analytics'); self.log('Automatic load shedding and restoration enabled.','info','Automation'); self.commit(reset=True)
    def off(self,d,reason):
        if not d['on']: return
        if d['id']=='pc':
            if not d['pending']:
                d['pending']=dict(until=self.s['t']+1,reason=reason); self.log('Workstation: graceful shutdown requested; waiting for simulated ACK.','warn','Protection')
            return
        d['on']=False; d['shed']=reason=='auto'
        if d['id'] in COMPRESSORS:
            d['lock']=self.s['t']+self.s['acDelay']; self.log(f"{d['name']}: restart interlock set for {self.s['acDelay']} simulated minutes.",'warn','Protection')
        self.log(f"{d['name']}: {'shed automatically' if reason=='auto' else 'switched off'} ({d['w']} W).",'warn' if reason=='auto' else 'info','Automation' if reason=='auto' else 'Control')
    def on(self,d,reason):
        if d['pending']: self.log('PC restart rejected: shutdown pending.','warn','Protection'); return False
        if d['id'] in COMPRESSORS and self.s['t']<d['lock']:
            self.log(f"{d['name']}: restart blocked: {d['lock']-self.s['t']} min remaining.",'warn','Protection'); return False
        if not d['on']:
            d['on']=True; d['shed']=False; self.log(f"{d['name']}: {'restored' if reason=='auto' else 'switched on'} ({d['w']} W).",'good','Automation' if reason=='auto' else 'Control')
        return True
    def evaluate(self,restore=False):
        s=self.s; p=self.total()
        if p>s['limit']:
            if not s['over']: self.log(f"Measured overload: {p:,} W > {s['limit']:,} W limit.",'bad','Protection')
            s['over']=True
            if s['auto']:
                s['lastShed']=s['t']; candidates=sorted((d for d in s['devices'] if d['on'] and d['priority']<4 and not d['pending']),key=lambda d:d['priority'])
                for d in candidates:
                    if self.total()<=s['limit']: break
                    self.off(d,'auto')
        elif restore and s['auto'] and s['restore'] and s['t']-s['lastShed']>=2 and s['t']-s['lastRestore']>=1:
            for d in sorted((d for d in s['devices'] if d['shed'] and d['desired'] and not d['on']),key=lambda d:-d['priority']):
                if d['id'] in COMPRESSORS and s['t']<d['lock']: continue
                if self.total()+d['w']<=s['limit']-s['reserve'] and self.on(d,'auto'):
                    s['lastRestore']=s['t']; break
        if self.total()<=s['limit'] and s['over']:
            s['over']=False; self.log(f'Measured demand returned to {self.total():,} W.','good','Protection')
        self.sample()
    def tick(self):
        self.s['t']+=1
        for d in self.s['devices']:
            if d['pending'] and self.s['t']>=d['pending']['until']:
                d['on']=False; d['shed']=d['pending']['reason']=='auto'; d['pending']=None; self.log('PC: simulated shutdown ACK received; virtual relay opened.','good','Protection')
        self.evaluate(True)
    def forecast(self,n=15,w=8,extra=0):
        h=self.s['history'][-w:]; mx=sum(r['t'] for r in h)/len(h); my=sum(r['p'] for r in h)/len(h); den=sum((r['t']-mx)**2 for r in h); slope=sum((r['t']-mx)*(r['p']-my) for r in h)/den if den else 0
        f=[dict(t=self.s['t']+i,p=max(0,self.total()+i*slope+(extra if i else 0))) for i in range(n+1)]
        return dict(f=f,slope=slope,peak=max(r['p'] for r in f),cross=next((r for r in f if r['p']>self.s['limit']),None))
    def period(self,n):
        h=[r for r in self.s['history'] if self.s['t']-n<r['t']<=self.s['t']]; kwh=[sum(r['watts'][i] for r in h)/60000 for i in range(len(LOADS))]
        return dict(kwh=kwh,energy=sum(kwh),peak=max((r['p'] for r in h),default=0),avg=sum(r['p'] for r in h)/max(1,len(h)))
    def commit(self,reset=False):
        risk=self.forecast()['peak']>self.s['limit']
        if risk!=self.s['risk']:
            if risk: self.log('15-minute forecast indicates possible limit exceedance.','warn','Forecast')
            elif self.s['risk'] is not None: self.log('15-minute forecast returns below configured limit.','good','Forecast')
            self.s['risk']=risk
        with self.db:
            if reset:
                self.db.execute('DELETE FROM readings'); rows=self.s['history']
            else: rows=self.s['history'][-1:]
            self.db.executemany('INSERT OR REPLACE INTO readings VALUES (?,?)',[(r['t'],json.dumps(r,separators=(',',':'))) for r in rows]); self.db.execute('DELETE FROM readings WHERE t<?',(self.s['t']-2880,))
            self.db.execute('INSERT OR REPLACE INTO workspace VALUES (1,?)',(json.dumps({k:v for k,v in self.s.items() if k!='history'},separators=(',',':')),))
        self.revision+=1
    def command(self,action,payload):
        s=self.s; msg='Updated'
        if action=='reset': self.reset(); return 'Workspace reset for all clients'
        if action=='step': self.tick()
        elif action=='run':
            if type(payload.get('running')) is not bool: raise ValueError('running must be boolean')
            s['running']=payload['running']; self.next_tick=time.monotonic()+s['speed']/1000; self.log('Simulation '+('started' if s['running'] else 'paused')+'.'); msg='Simulation '+('started' if s['running'] else 'paused')
        elif action=='control':
            d=self.device(payload.get('id')); desired=payload.get('on')
            if type(desired) is not bool: raise ValueError('on must be boolean')
            if d['pending']: msg='Shutdown pending; wait for acknowledgement'
            elif desired:
                d['desired']=True
                if not self.on(d,'manual'): d['desired']=False; msg='Restart blocked by protection interlock'
            else:
                d['desired']=False
                if d['shed']: d['shed']=False; self.log(f"{d['name']}: restoration request cancelled.",'info','Control')
                else: self.off(d,'manual')
            self.evaluate()
        elif action=='priority':
            d=self.device(payload.get('id')); p=payload.get('priority')
            if type(p) is not int or not 0<=p<=4: raise ValueError('Priority must be 0–4')
            d['priority']=p; self.log(f"{d['name']}: priority changed to {PRIORITIES[p]}.",'info','Control'); self.evaluate(); msg='Priority updated'
        elif action=='setting':
            key=payload.get('key'); v=payload.get('value')
            valid=(key in ('auto','restore') and type(v) is bool) or (key=='limit' and type(v) is int and 500<=v<=10000 and v%100==0) or (key=='reserve' and type(v) is int and 100<=v<=500 and v%50==0) or (key=='tariff' and type(v) in (int,float) and 0<=v<=100) or (key=='speed' and type(v) is int and v in (400,1200,2500)) or (key=='acDelay' and type(v) is int and v in (3,5,10))
            if not valid: raise ValueError('Invalid setting or value')
            s[key]=v; self.log(f'Setting {key} updated to {v}.','info','Settings'); self.evaluate(); msg='Setting updated'
            if key=='speed': self.next_tick=time.monotonic()+v/1000
        elif action=='scenario':
            name=payload.get('name')
            if name=='heater':
                d=self.device('heater'); d['desired']=True; self.on(d,'manual'); self.log('Scenario: auxiliary heater requested (900 W).','info','Test'); msg='Overload scenario evaluated'
            elif name=='ac':
                d=self.device('ac')
                if not d['on'] and s['t']>=d['lock']: self.on(d,'manual')
                d['desired']=False; self.off(d,'manual'); self.on(d,'manual'); msg='AC restart interlock evaluated'
            elif name=='pc':
                d=self.device('pc'); d['desired']=False; self.off(d,'manual'); msg='Advance one minute for simulated ACK' if d['pending'] else 'Switch workstation on first'
            elif name=='recovery':
                s['limit']=3500; self.log('Scenario: capacity set to 3,500 W. Advance time to evaluate restoration.','info','Test'); msg='Capacity set; advance simulation time'
            else: raise ValueError('Unknown scenario')
            self.evaluate()
        else: raise ValueError('Unknown command')
        self.commit(); return msg
    def snapshot(self,n=15,w=8,extra=0,epoch=None,cursor=None):
        result=dict(**self.s,revision=self.revision,epoch=self.epoch,forecastDefault=self.forecast(),forecastSelected=self.forecast(n,w,extra),periods={str(k):self.period(k) for k in (60,360,1440)})
        h=self.s['history']; result['historyStart']=h[0]['t']
        if epoch==self.epoch and cursor is not None and h[0]['t']<=cursor<=h[-1]['t']:
            result['history']=[r for r in h if r['t']>=cursor]; result['historyDelta']=True
        return result
    def start(self):
        def loop():
            while not self.closed.wait(.05):
                with self.lock:
                    if self.s['running'] and time.monotonic()>=self.next_tick:
                        self.tick(); self.commit(); self.next_tick=time.monotonic()+self.s['speed']/1000
        self.worker=threading.Thread(target=loop,daemon=True); self.worker.start()
    def close(self):
        self.closed.set()
        if self.worker: self.worker.join()
        with self.lock: self.db.close()
