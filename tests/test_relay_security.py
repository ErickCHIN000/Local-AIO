"""Isolated mock HTTP relay; no model, GPU, or real Hermes config is used."""
import importlib.util
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name=="nt" and importlib.util.find_spec("psutil"),"Requires Windows Job Objects and psutil")
class RelayTests(unittest.TestCase):
    def test_mock_runtime_and_boundaries(self):
        tmp=tempfile.TemporaryDirectory(prefix="aio-relay-test-")
        self.addCleanup(tmp.cleanup)
        tmp=tmp.name
        d=Path(tmp)
        constants=types.ModuleType("hermes_constants")
        constants.get_hermes_home=lambda:d
        previous=sys.modules.get("hermes_constants")
        sys.modules["hermes_constants"]=constants
        try:
            host=runpy.run_path(str(ROOT/"runtime/engine_host.py"))
        finally:
            if previous is None:sys.modules.pop("hermes_constants",None)
            else:sys.modules["hermes_constants"]=previous
        self.addCleanup(host["SERVERS"].clear)
        self.addCleanup(host["shutdown"])
        host['ensure_server'].__globals__['DATA']=d
        host['KEYS']['llama-cpp']=('test',host['local_port']())
        backend=d/'mock_server.py'
        backend.write_text('''import json,sys,time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  self.send_response(200);self.end_headers();self.wfile.write(b'{}')
 def do_POST(self):
  q=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  assert q['model']=='native-test'
  self.send_response(200)
  if q.get('stream'):
   self.send_header('Content-Type','text/event-stream');self.end_headers()
   self.wfile.write(b'data: {"model":"native-test","choices":[{"delta":{"content":"PASS"}}]}\\n\\ndata: [DONE]\\n\\n')
  else:
   self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(json.dumps({'model':'native-test','choices':[{'message':{'content':'PASS'}}]}).encode())
ThreadingHTTPServer(('127.0.0.1',int(sys.argv[1])),H).serve_forever()
''')
        adapter=d/'adapter.py'
        adapter.write_text(f'''def build(root,install,config,port,work):
 return dict(command=[{sys.executable!r},{str(backend)!r},str(port)],cwd={str(d)!r},env=None,backend_model="native-test",health_path="/health",timeout=15,job_limit_bytes=256*1024**2)
''')
        host['ADAPTER']['llama-cpp']=str(adapter)
        host['reg']['rows']=lambda k,include_aliases=False:{'test-config':{'config':{'provider':k,'runtime_options':{}}},'test-config-2':{'config':{'provider':k,'runtime_options':{'max_context':1024}}}}
        host['reg']['lifecycle'].one=lambda k: {'path':str(d)}
        host['reg']['lifecycle'].adapter_root=lambda k,row: d
        host['reg']['prefs']=lambda:{k:{'idle_unload_minutes':0} for k in host['KEYS']}
        host['ensure_server']('llama-cpp')
        port=host['KEYS']['llama-cpp'][1]
        raw=json.dumps({'model':'test-config','messages':[]}).encode()
        bearer={'Authorization':'Bearer '+host['inference_key']('llama-cpp')}
        def rejected(headers):
            code,_=host['request_http'](port,'POST','/v1/chat/completions',raw,headers=headers)
            assert code in (400,401,403),code
            assert host['admin']('llama-cpp')['state']=='unloaded'
        rejected({'Content-Type':'application/json'})
        rejected({**bearer,'Content-Type':'text/plain'})
        rejected({**bearer,'Content-Type':'application/json','Origin':'null'})
        rejected({**bearer,'Content-Type':'application/json','Origin':'https://external.test'})
        rejected({**bearer,'Content-Type':'application/json','Host':'external.test'})
        code,_=host['request_http'](port,'GET','/v1/models');assert code==401
        code,_=host['request_http'](port,'GET','/v1/models',headers=bearer);assert code==200
        client='a'*64
        code,raw_challenge=host['request_http'](port,'GET','/aio/challenge',headers={'X-AIO-Client-Nonce':client})
        assert code==200
        nonce=json.loads(raw_challenge)['nonce']
        h={'X-AIO-Client-Nonce':client,'X-AIO-Server-Nonce':nonce,'X-AIO-Proof':host['_proof']('request','llama-cpp',client,nonce,'GET','/aio/status')}
        assert host['request_http'](port,'GET','/aio/status',headers=h)[0]==200
        assert host['request_http'](port,'GET','/aio/status',headers=h)[0]==403
        print('AUTH/CSRF/REPLAY tests passed')
        def post(model,stream=False):
            status,b=host['request_http'](port,'POST','/v1/chat/completions',json.dumps({'model':model,'messages':[{'role':'user','content':'test'}],'stream':stream}).encode(),timeout=25,headers={'Content-Type':'application/json','Authorization':'Bearer '+host['inference_key']('llama-cpp')})
            assert status==200,(status,b)
            return b
        with host["operations"]["acquire"](d,"llama-cpp"):
            status,_=host["request_http"](port,"POST","/v1/chat/completions",raw,headers={**bearer,"Content-Type":"application/json"})
            assert status==503,status
            assert host["admin"]("llama-cpp")["state"]=="unloaded"
        assert json.loads(post('test-config'))['model']=='test-config'
        a=host['admin']('llama-cpp');assert a['state']=='ready' and a['job']['limit_bytes']==256*1024**2,a
        assert b'test-config' in post('test-config',True)
        assert host['admin']('llama-cpp')['pid']==a['pid']
        assert json.loads(post('test-config-2'))['model']=='test-config-2'
        b=host['admin']('llama-cpp');assert b['pid']!=a['pid'] and b['runtime_log']!=a['runtime_log']
        assert host['admin']('llama-cpp','unload')['state']=='unloaded'
        assert b'PASS' in post('test-config')
        # Simulate clock for idle, verify a model isn't unloaded with setting 0.
        e=host['SERVERS']['llama-cpp'].engine
        e.last=time.monotonic()-1000
        time.sleep(2.3)
        assert host['admin']('llama-cpp')['state']=='ready'
        host['reg']['prefs']=lambda:{k:{'idle_unload_minutes':15} for k in host['KEYS']}
        time.sleep(2.3)
        assert host['admin']('llama-cpp')['state']=='unloaded'
        assert b'PASS' in post('test-config')
        with e.lock:e.busy=1
        try:
         try:host['admin']('llama-cpp','unload');raise AssertionError('busy unload allowed')
         except ValueError:pass
        finally:
         with e.lock:e.busy=0
        assert host['admin']('llama-cpp','unload')['state']=='unloaded'
        # A foreign listener claims service identity but cannot prove possession.
        from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
        class Fake(BaseHTTPRequestHandler):
          def do_GET(self):
            assert not self.headers.get('X-AIO-Control')
            self.send_response(200);self.end_headers()
            self.wfile.write(b'{"service":"local-aio","provider":"basalt","state":"ready","nonce":"a","proof":"a"}')
          def log_message(self,*a):pass
        rogue=ThreadingHTTPServer(('127.0.0.1',0),Fake)
        threading.Thread(target=rogue.serve_forever,daemon=True).start()
        host['KEYS']['basalt']=('test',rogue.server_address[1])
        try:
          try:host['ensure_server']('basalt');raise AssertionError('accepted fake listener')
          except ValueError:pass
          # Connected peer ownership check must reject a socket to a non-Job process.
          import socket
          conn=socket.create_connection(rogue.server_address)
          job=host['jobmod']['Job']()
          try:
            try:host['_verify_peer'](conn,job);raise AssertionError('foreign peer accepted')
            except RuntimeError:pass
          finally:job.close();conn.close()
          print('Foreign relay and foreign backend peer refused')
        finally:rogue.shutdown();rogue.server_close()
        print('PROXY TESTS PASS: real Job cap, normal/streaming, alias rewrite, reuse, switch, manual unload, automatic idle, zero disable, busy rejection, reload')



