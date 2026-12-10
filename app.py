#!/usr/bin/env python3
"""GridSense Pro local HTTP/JSON server. Python 3.9+, standard library only."""
import argparse
import gzip
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from engine import Engine
from power_control import PowerControl
from vision import VisionEngine
from vision_auth import VisionAuth
from vision_api import VisionAPI
from occupancy_control import OccupancyControl

ROOT=Path(__file__).resolve().parent

def make_server(host,port,db,power=None):
    engine=Engine(db)
    power=power or PowerControl(Path(db).parent / "power-admin.json")
    vision = VisionEngine()
    auth = VisionAuth(ROOT / 'data/vision-admin.json')
    vision_api = VisionAPI(vision, auth)
    occupancy = OccupancyControl(engine, vision)
    class Handler(BaseHTTPRequestHandler):
        def send_bytes(self, data, content_type, status=200):
            compressed=len(data)>1024 and 'gzip' in self.headers.get('Accept-Encoding','')
            if compressed: data=gzip.compress(data,compresslevel=3)
            self.send_response(status); self.send_header('Content-Type',content_type); self.send_header('Content-Length',str(len(data))); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Vary','Accept-Encoding')
            if compressed: self.send_header('Content-Encoding','gzip')
            self.end_headers()
            try: self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError): pass
        def send_json(self,obj,status=200): self.send_bytes(json.dumps(obj,separators=(',',':'),allow_nan=False).encode(),'application/json; charset=utf-8',status)
        def do_GET(self):
            if urlsplit(self.path).path == '/api/vision/occupancy/status':
                self.send_json(occupancy.status())
                return
            if vision_api.get(self): return
            u=urlsplit(self.path)
            if u.path in ('/','/index.html'): self.send_bytes((ROOT/'templates/index.html').read_bytes(),'text/html; charset=utf-8'); return
            if u.path=='/api/power': self.send_json({'available':power.available()}); return
            if u.path=='/api/health': self.send_json({'status':'ok','mode':'simulation','service':'GridSense Pro'}); return
            if u.path!='/api/state': self.send_json({'error':'Not found'},404); return
            try:
                q=parse_qs(u.query); n=int(q.get('horizon',['15'])[0]); w=int(q.get('window',['8'])[0]); extra=int(q.get('extra',['0'])[0]); rev=int(q.get('since',['-1'])[0]); epoch=q.get('epoch',[''])[0]; cursor=int(q['cursor'][0]) if 'cursor' in q else None;
                if n not in (5,15,30) or w not in (8,15,30) or not 0<=extra<=1500: raise ValueError('Invalid forecast parameters')
                with engine.lock:
                    self.send_json({'unchanged':True,'revision':rev} if rev==engine.revision and epoch==engine.epoch else engine.snapshot(n,w,extra,epoch,cursor))
            except ValueError as e: self.send_json({'error':str(e)},400)
        def do_POST(self):
            if self.path == '/api/vision/occupancy/config':
                if not vision_api.authorized(self):
                    self.send_json({'error':'Authentication required'},401)
                    return

                origin = self.headers.get('Origin')
                if origin != 'http://' + self.headers.get('Host',''):
                    self.send_json({'error':'Invalid origin'},403)
                    return

                try:
                    length = int(self.headers.get('Content-Length','0'))
                    if not 0 < length <= 2048:
                        raise ValueError('Invalid request size')

                    if self.headers.get_content_type() != 'application/json':
                        raise ValueError('Expected JSON')

                    body = json.loads(self.rfile.read(length))

                    if not isinstance(body,dict):
                        raise ValueError('Invalid configuration')

                    enabled = body.get('enabled')
                    delay = body.get('delay',120)
                    selected = body.get('selected',['lights','fan'])

                    if type(enabled) is not bool:
                        raise ValueError('Invalid enabled value')

                    if type(delay) is not int or delay not in (60,120,300,600):
                        raise ValueError('Invalid vacancy delay')

                    if not isinstance(selected,list):
                        raise ValueError('Invalid appliance selection')

                    if any(type(x) is not str or x not in ('lights','fan') for x in selected):
                        raise ValueError('Unsupported appliance')

                    with occupancy.lock:
                        occupancy.delay = delay
                        occupancy.selected = set(selected)
                        occupancy.configure(enabled)

                    self.send_json(occupancy.status())

                except (ValueError,TypeError) as e:
                    self.send_json({'error':str(e)},400)

                return

            if vision_api.post(self): return
            if self.path not in ('/api/command','/api/power'): self.send_json({'error':'Not found'},404); return
            # Same-origin browser commands only; no CORS. LAN is still a trusted demo network.
            origin=self.headers.get('Origin')
            if origin and origin!='http://'+self.headers.get('Host',''):
                self.send_json({'error':'Cross-origin command rejected'},403); return
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=8192 or self.headers.get_content_type()!='application/json': raise ValueError('Expected small JSON request')
                body=json.loads(self.rfile.read(length));
                if self.path=='/api/power':
                    if not isinstance(body,dict): raise ValueError('Invalid power body')
                    def prepare():
                        with engine.lock:
                            engine.command('run',{'running':False})
                    status,msg=power.request(body.get('action'),body.get('password'),prepare)
                    self.send_json({'message':msg} if status==202 else {'error':msg},status); return
                if not isinstance(body,dict) or not isinstance(body.get('payload',{}),dict): raise ValueError('Invalid command body')
                with power.lock:
                    if power.pending: self.send_json({'error':'System power action is scheduled'},409); return
                    with engine.lock:
                        msg=engine.command(
                            body.get('action'),
                            body.get('payload',{})
                        )
                        if body.get('action') == 'control':
                            occupancy.manual_override(
                                body.get('payload',{}).get('id')
                            )
                self.send_json({'ok':True,'message':msg})
            except (ValueError,TypeError,KeyError) as e: self.send_json({'error':str(e)},400)
        def log_message(self,fmt,*args):
            if not self.path.startswith('/api/state'): super().log_message(fmt,*args)
    server=ThreadingHTTPServer((host,port),Handler); server.engine=engine; engine.start(); server.vision=vision; vision.start(); server.occupancy=occupancy; occupancy.start(); return server

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--host',default='0.0.0.0'); p.add_argument('--port',type=int,default=8080); p.add_argument('--db',default=str(ROOT/'data/gridsense-7.db')); a=p.parse_args(); Path(a.db).parent.mkdir(parents=True,exist_ok=True)
    server=make_server(a.host,a.port,a.db)
    print(f'GridSense Pro listening on http://{a.host}:{a.port} (simulation only)',flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.occupancy.stop(); server.vision.stop(); server.server_close(); server.engine.close()
