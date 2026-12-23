"""Loopback OpenAI relay with per-engine model residency and owned process trees."""
import atexit
import ctypes as C
import ctypes.wintypes as W
import re
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import runpy
import secrets
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT=Path(__file__).resolve().parents[1]
reg=runpy.run_path(str(ROOT/"runtime/provider_registry.py"))
jobmod=runpy.run_path(str(ROOT/"runtime/aio_job.py"))
DATA=reg["DATA"]
auth=runpy.run_path(str(ROOT/"runtime/relay_auth.py"))
operations=runpy.run_path(str(ROOT/"runtime/operation_lock.py"))
KEYS=reg["KEYS"]
ADAPTER={"llama-cpp":"serve_llama.py","strata":"serve_strata.py","basalt":"serve_basalt.py"}
SERVERS={}
LOCK=threading.RLock()
MAX_BODY=32*1024*1024
MAX_ADMIN_BODY=1024*1024
MAX_CONNECTIONS=16
HEADER_TIMEOUT=15
BODY_TIMEOUT=30
CHALLENGE_TTL=30
HEX64=re.compile(r"[0-9a-f]{64}\Z")

def token():
    return auth["token"](DATA)

def _proof(*parts):
    return auth["proof"](DATA,*parts)

def _matches(value,expected):
    return isinstance(value,str) and HEX64.fullmatch(value) is not None and hmac.compare_digest(value,expected)

def inference_key(key):
    return auth["inference_key"](DATA,key)

# Runtime processes only need OS/runtime environment, never Hermes provider
# credentials or the user's unrelated environment variables.
_RUNTIME_ENV = {
    "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATH", "PATHEXT",
    "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA",
    "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMW6432", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "OS", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432",
    "PYTHONUTF8", "PYTHONNOUSERSITE", "STRATA_KEEP_LEFTOVERS", "STRATA_RUNTIME_DIR",
    "STRATA_COMPONENTS_DIR", "STRATA_PROFILE_DIR", "STRATA_DATA_DIR",
}
def runtime_env(values=None):
    source = os.environ if values is None else values
    return {k:v for k,v in source.items() if k.upper() in _RUNTIME_ENV}

def sample(plan, startup=False):
    prefix="min_start_" if startup else "min_"
    v=plan.get(prefix+"free_vram_mib")
    ram=plan.get(prefix+"free_system_ram_mib")
    commit=plan.get(prefix+"free_system_commit_mib")
    if v:
        out=subprocess.check_output(["nvidia-smi","--query-gpu=memory.free","--format=csv,noheader,nounits"],text=True,timeout=8,creationflags=subprocess.CREATE_NO_WINDOW,env=runtime_env())
        gpu=int(out.splitlines()[0].strip())
        if gpu<v:raise RuntimeError(f"Free VRAM {gpu} MiB below {v} MiB guard")
    if ram or commit:
        a,c=jobmod["memory"]()
        if ram and a<ram:raise RuntimeError(f"Free system RAM {a} MiB below {ram} MiB guard")
        if commit and c<commit:raise RuntimeError(f"Free system commit {c} MiB below {commit} MiB guard")

def local_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0));return s.getsockname()[1]

def request_http(port,method,path,body=None,timeout=3,headers=None,max_bytes=None):
    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=timeout)
    try:
        conn.request(method,path,body,headers or {})
        resp=conn.getresponse()
        data=resp.read() if max_bytes is None else resp.read(max_bytes+1)
        if max_bytes is not None and len(data)>max_bytes:raise ValueError("AIO response exceeds size limit")
        return resp.status,data
    finally:conn.close()

def _job_owns_pid(job,pid):
    if not job or not job.h or not pid:return False
    # IsProcessInJob checks the kernel's actual job membership (including
    # grandchildren), not a potentially stale or incomplete parent PID chain.
    k=jobmod["K"]
    k.OpenProcess.argtypes=[W.DWORD,W.BOOL,W.DWORD]
    k.OpenProcess.restype=W.HANDLE
    k.IsProcessInJob.argtypes=[W.HANDLE,W.HANDLE,C.POINTER(W.BOOL)]
    k.IsProcessInJob.restype=W.BOOL
    process=k.OpenProcess(0x1000,False,pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:return False
    try:
        member=W.BOOL()
        return bool(k.IsProcessInJob(process,job.h,C.byref(member)) and member.value)
    finally:k.CloseHandle(process)

def _verify_peer(sock,job):
    import psutil
    # Verify the *connected* peer owns the reverse established TCP tuple.
    # A check of LISTEN alone has a close/rebind race before connect().
    local=sock.getsockname()[:2];peer=sock.getpeername()[:2]
    if local[0]!="127.0.0.1" or peer[0]!="127.0.0.1":
        raise RuntimeError("Unexpected runtime socket endpoint")
    for _ in range(3):
        rows=psutil.net_connections(kind="tcp")
        matches=[row for row in rows if row.status==psutil.CONN_ESTABLISHED
                 and tuple(row.laddr)==peer and tuple(row.raddr)==local]
        if matches:
            if len(matches)==1 and _job_owns_pid(job,matches[0].pid):return
            raise RuntimeError("Runtime TCP peer does not belong to the owned process tree")
        time.sleep(.02)
    raise RuntimeError("Could not confirm runtime TCP peer ownership")

class RelayServer(ThreadingHTTPServer):
    allow_reuse_address=False
    request_queue_size=MAX_CONNECTIONS
    def __init__(self,*args,**kwargs):
        self.slots=threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.challenges={}
        self.challenge_lock=threading.Lock()
        super().__init__(*args,**kwargs)
    def server_bind(self):
        if hasattr(socket,"SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()
    def process_request(self,request,address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        try:super().process_request(request,address)
        except BaseException:
            self.slots.release()
            raise
    def process_request_thread(self,request,address):
        try:super().process_request_thread(request,address)
        finally:self.slots.release()
    def issue_challenge(self,client_nonce):
        if not HEX64.fullmatch(client_nonce):raise ValueError("Invalid control nonce")
        server_nonce=secrets.token_hex(32)
        with self.challenge_lock:
            now=time.monotonic()
            self.challenges={k:v for k,v in self.challenges.items() if v[1]>now}
            if len(self.challenges)>=MAX_CONNECTIONS*4:raise ValueError("Too many pending control challenges")
            self.challenges[server_nonce]=(client_nonce,now+CHALLENGE_TTL)
        return {"nonce":server_nonce,"proof":_proof("challenge",self.engine.key,client_nonce,server_nonce)}
    def consume_challenge(self,client_nonce,server_nonce,method,path,proof):
        if not HEX64.fullmatch(client_nonce) or not HEX64.fullmatch(server_nonce):return False
        if not _matches(proof,_proof("request",self.engine.key,client_nonce,server_nonce,method,path)):return False
        with self.challenge_lock:
            stored=self.challenges.pop(server_nonce,None)
            return bool(stored and stored[0]==client_nonce and stored[1]>time.monotonic())

class Engine:
    def __init__(self,key):
        self.key=key;self.lock=threading.RLock();self.request_lock=threading.Lock()
        self.job=None;self.proc=None;self.port=None;self.plan=None;self.model=None;self.fingerprint=None
        self.busy=0;self.last=time.monotonic();self.error=None;self.state="unloaded";self.last_log=None
        self.closed=threading.Event()
        self.watcher=threading.Thread(target=self.watch,daemon=True,name="aio-watch-"+key)
        self.watcher.start()
    def status(self):
        with self.lock:
            return {"service":"local-aio","provider":self.key,"state":self.state,"model":self.model,
                    "busy":self.busy,"pid":self.proc.pid if self.proc and self.proc.poll() is None else None,
                    "error":self.error,"idle_seconds":round(time.monotonic()-self.last),"runtime_log":self.last_log,
                    "job":self.job.metrics() if self.job else None}
    def stop(self, force=False):
        with self.lock:
            if self.busy and not force:raise RuntimeError("Model is processing a request. Retry after it finishes.")
            if self.job:
                self.job.close()
                self.job=None
            if self.proc:
                try:self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:raise RuntimeError("Runtime tree did not stop")
            self.proc=self.port=self.plan=self.model=self.fingerprint=None
            self.state="unloaded";self.last=time.monotonic()
    def watch(self):
        while not self.closed.wait(2):
            try:
                with self.lock:
                    if not self.proc:continue
                    if self.proc.poll() is not None:
                        self.error=self.error or "Runtime exited with code "+str(self.proc.returncode)
                        self.stop(True);continue
                    minutes=reg["prefs"]()[self.key]["idle_unload_minutes"]
                    if not self.busy and minutes and time.monotonic()-self.last>=minutes*60:
                        self.stop();continue
                    plan=self.plan
                if plan:
                    try:sample(plan)
                    except Exception as exc:
                        with self.lock:
                            if self.plan is plan:
                                self.error=str(exc)
                                print("Local AIO guard: "+self.error,flush=True)
                                self.stop(True)
            except Exception as exc:
                self.error=str(exc)
    def connect_backend(self,port,timeout):
        # Hold the job handle stable throughout peer validation.
        with self.lock:
            if not self.proc or not self.job or self.port!=port:
                raise RuntimeError("Runtime is no longer available")
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=timeout)
            try:
                conn.connect()
                _verify_peer(conn.sock,self.job)
                return conn
            except BaseException:
                conn.close()
                raise
    def health(self,port,path):
        conn=self.connect_backend(port,3)
        try:
            conn.request("GET",path)
            response=conn.getresponse()
            if len(response.read(MAX_ADMIN_BODY+1))>MAX_ADMIN_BODY:raise RuntimeError("Runtime health response exceeds size limit")
            return response.status
        finally:conn.close()
    def ensure(self, model):
        rows=reg["rows"](self.key,include_aliases=True)
        if model not in rows:raise ValueError("Saved configuration missing; scan models again.")
        installed=reg["lifecycle"].one(self.key)
        config=rows[model]["config"]
        fingerprint=hashlib.sha256(json.dumps([installed,{k:v for k,v in config.items() if k not in ("display_name","previous_display_names")}],sort_keys=True).encode()).hexdigest()
        with self.lock:
            if self.proc and self.proc.poll() is None and self.fingerprint==fingerprint and self.state=="ready":
                return self.port,self.plan["backend_model"]
            self.stop(True)
            self.error=None;self.state="starting";self.model=model
            self.port=local_port()
            work=DATA/"serve"/self.key/fingerprint[:24]
            auth["_check_directory"](work)
            work.mkdir(parents=True,exist_ok=True)
            auth["_check_directory"](work)
            self.last_log=str(work/("runtime-"+secrets.token_hex(16)+".log"))
            build=runpy.run_path(str(ROOT/"runtime"/ADAPTER[self.key]))["build"]
            plan=build(reg["lifecycle"].adapter_root(self.key,installed),installed,config,self.port,work)
            sample(plan,True)
            self.job=jobmod["Job"](plan.get("job_limit_bytes"))
            self.plan=plan
            # No request contents or credentials are logged by this relay.
            with Path(self.last_log).open("x",encoding="utf-8") as log:
                self.proc=self.job.spawn(plan["command"],cwd=plan["cwd"],env=runtime_env(plan.get("env")),stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL)
            proc=self.proc;port=self.port
        end=time.monotonic()+plan.get("timeout",180)
        while time.monotonic()<end:
            if proc.poll() is not None:raise RuntimeError(self.error or f"Engine exited during startup (code {proc.returncode}); see runtime_log in AIO status.")
            try:
                status=self.health(port,plan.get("health_path","/health"))
                if 200<=status<300:
                    with self.lock:
                        if self.proc is not proc:raise RuntimeError(self.error or "Runtime stopped")
                        self.state="ready";self.fingerprint=fingerprint
                    return port,plan["backend_model"]
            except (OSError,http.client.HTTPException):pass
            time.sleep(.5)
        raise RuntimeError("Runtime did not become ready; see runtime_log in AIO status.")

class Handler(BaseHTTPRequestHandler):
    protocol_version="HTTP/1.0"
    def setup(self):
        self.request.settimeout(HEADER_TIMEOUT)
        super().setup()
    def log_message(self,*args):pass
    def origin_ok(self):
        # No foreign or null browser origins and no DNS-rebound Host header.
        expected=f"127.0.0.1:{self.server.server_address[1]}"
        return self.headers.get_all("Host")==[expected] and self.headers.get_all("Origin") in (None,["http://"+expected])
    def reject_untrusted(self):
        if not self.origin_ok():
            self.json(403,{"error":{"message":"Foreign Host or Origin rejected"}})
            return True
        return False
    def inference_authorized(self):
        supplied=self.headers.get_all("Authorization")
        return supplied is not None and len(supplied)==1 and supplied[0].startswith("Bearer ") and _matches(supplied[0][7:],inference_key(self.engine.key))
    def body(self):
        # Reject ambiguous lengths/transfer encodings before reading any body.
        lengths=self.headers.get_all("Content-Length")
        if self.headers.get_all("Transfer-Encoding") or lengths is None or len(lengths)!=1 or not re.fullmatch(r"[0-9]{1,10}",lengths[0]):
            raise ValueError("Invalid request length")
        size=int(lengths[0])
        if not 0<size<=MAX_BODY:raise ValueError("Invalid request size")
        if self.headers.get_all("Content-Type") is None or len(self.headers.get_all("Content-Type"))!=1 or self.headers.get_content_type()!="application/json":
            raise ValueError("Expected application/json")
        deadline=time.monotonic()+BODY_TIMEOUT
        data=bytearray()
        while len(data)<size:
            remaining=deadline-time.monotonic()
            if remaining<=0:raise TimeoutError("Request body timed out")
            self.connection.settimeout(min(HEADER_TIMEOUT,remaining))
            block=self.rfile.read1(min(65536,size-len(data)))
            if not block:raise ValueError("Incomplete request body")
            data.extend(block)
        self.connection.settimeout(HEADER_TIMEOUT)
        return json.loads(data)
    def do_OPTIONS(self):
        self.json(403,{"error":{"message":"Cross-origin requests are not allowed"}})
    @property
    def engine(self):return self.server.engine
    def json(self,code,body):
        raw=json.dumps(body).encode()
        self.send_response(code);self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(raw)));self.end_headers();self.wfile.write(raw)
    def control(self):
        client=self.headers.get("X-AIO-Client-Nonce","")
        challenge=self.headers.get("X-AIO-Server-Nonce","")
        proof=self.headers.get("X-AIO-Proof","")
        if self.headers.get_all("Transfer-Encoding") or self.headers.get("Content-Length","0")!="0":
            self.json(400,{"error":{"message":"Unexpected control body"}})
            return
        if not self.server.consume_challenge(client,challenge,self.command,self.path,proof):
            self.json(403,{"error":{"message":"Control authentication failed"}})
            return
        try:
            if self.command=="POST":
                self.engine.stop();self.engine.error=None
            body=self.engine.status();code=200
        except Exception as exc:
            body={"error":{"message":str(exc)}};code=409
        self.json(code,{"result":body,"proof":_proof("response",self.engine.key,client,challenge,self.command,self.path,code,body)})
    def do_GET(self):
        try:
            if self.reject_untrusted():return
            if self.path=="/aio/challenge":
                try:return self.json(200,self.server.issue_challenge(self.headers.get("X-AIO-Client-Nonce","")))
                except ValueError:return self.json(400,{"error":{"message":"Control challenge refused"}})
            if self.path=="/aio/status":return self.control()
            if self.path=="/v1/models":
                if not self.inference_authorized():return self.json(401,{"error":{"message":"Authentication required"}})
                return self.json(200,{"object":"list","data":[{"id":m,"object":"model","owned_by":"local-aio"} for m in reg["rows"](self.engine.key)]})
            if self.path=="/health":return self.json(200,{"status":"ok","service":"local-aio"})
            self.json(404,{"error":{"message":"Not found"}})
        except Exception as exc:self.json(500,{"error":{"message":str(exc)}})
    def do_POST(self):
        eng=self.engine
        if self.reject_untrusted():return
        if self.path=="/aio/unload":return self.control()
        if self.path!="/v1/chat/completions":return self.json(404,{"error":{"message":"Not found"}})
        if not self.inference_authorized():return self.json(401,{"error":{"message":"Authentication required"}})
        # Only one generation per engine: queue callers without racing a model switch.
        sent=False;conn=None
        try:
            try:
                request=self.body()
                if not isinstance(request,dict) or not isinstance(request.get("model"),str):raise ValueError("Missing model")
            except (ValueError,TimeoutError):
                return self.json(400,{"error":{"message":"Invalid or timed-out JSON request"}})
            with eng.request_lock,operations["acquire"](DATA,eng.key):
                with eng.lock:eng.busy+=1
                try:
                    requested=request["model"]
                    port,backend=eng.ensure(requested)
                    request["model"]=backend
                    conn=eng.connect_backend(port,900)
                    conn.request("POST","/v1/chat/completions",json.dumps(request).encode(),{"Content-Type":"application/json","Accept":"text/event-stream" if request.get("stream") else "application/json"})
                    resp=conn.getresponse()
                    self.send_response(resp.status);self.send_header("Content-Type",resp.getheader("Content-Type","application/json"));self.end_headers();sent=True
                    if request.get("stream") and "text/event-stream" in resp.getheader("Content-Type",""):
                        for line in iter(resp.readline,b""):
                            if line.startswith(b"data:"):
                                try:
                                    obj=json.loads(line[5:]);obj["model"]=requested
                                    line=b"data: "+json.dumps(obj,ensure_ascii=False).encode()+b"\n"
                                except (ValueError,TypeError):pass
                            self.wfile.write(line);self.wfile.flush()
                    else:
                        raw=resp.read()
                        try:
                            obj=json.loads(raw)
                            if isinstance(obj,dict) and "model" in obj:obj["model"]=requested;raw=json.dumps(obj).encode()
                        except ValueError:pass
                        self.wfile.write(raw)
                except (BrokenPipeError,ConnectionResetError):
                    # A disconnected client must not leave generation running.
                    eng.stop(True);raise
                except Exception as exc:
                    with eng.lock:eng.error=str(exc);eng.stop(True)
                    raise
                finally:
                    if conn:conn.close()
                    with eng.lock:eng.busy-=1;eng.last=time.monotonic()
        except (BrokenPipeError,ConnectionResetError):pass
        except Exception as exc:
            if not sent:
                try:self.json(503,{"error":{"message":str(exc),"type":"local_aio_error"}})
                except OSError:pass

def admin(key,action="status",require_listener=False):
    if action not in {"status","unload"}:raise ValueError("Unknown control action")
    port=KEYS[key][1]
    client=secrets.token_hex(32)
    try:
        code,body=request_http(port,"GET","/aio/challenge",headers={"X-AIO-Client-Nonce":client},timeout=5,max_bytes=MAX_ADMIN_BODY)
    except ConnectionRefusedError:
        if require_listener:raise ValueError("AIO relay port unavailable")
        return {"service":"local-aio","provider":key,"state":"unloaded","busy":0,"pid":None}
    try:
        challenge=json.loads(body)
        server_nonce=challenge["nonce"]
        if (code!=200 or not isinstance(server_nonce,str) or not HEX64.fullmatch(server_nonce)
                or not _matches(challenge.get("proof"),_proof("challenge",key,client,server_nonce))):
            raise ValueError("AIO port occupied by an unverified service")
        method,path=("GET" if action=="status" else "POST"),"/aio/"+action
        code,body=request_http(port,method,path,body=None if action=="status" else b"",
                headers={"X-AIO-Client-Nonce":client,"X-AIO-Server-Nonce":server_nonce,
                         "X-AIO-Proof":_proof("request",key,client,server_nonce,method,path)},
                timeout=15,max_bytes=MAX_ADMIN_BODY)
        envelope=json.loads(body);result=envelope["result"]
        if not _matches(envelope["proof"],_proof("response",key,client,server_nonce,method,path,code,result)):
            raise ValueError("Unauthenticated runtime control response")
        if code!=200:raise ValueError(result.get("error",{}).get("message","AIO control failed"))
        if result.get("service")!="local-aio" or result.get("provider")!=key:raise ValueError("AIO port occupied by another service")
        return result
    except (KeyError,TypeError,AttributeError,json.JSONDecodeError) as exc:
        raise ValueError("AIO port occupied by an unverified service") from exc

def ensure_server(key):
    with LOCK:
        if key in SERVERS:
            if not SERVERS[key].thread.is_alive():raise RuntimeError("AIO relay no longer running")
            return
        # Bind exclusively first; a different AIO process can be accepted only
        # after cryptographic mutual authentication, never by claiming a service name.
        try:server=RelayServer(("127.0.0.1",KEYS[key][1]),Handler)
        except OSError:
            admin(key,require_listener=True)
            return
        server.engine=Engine(key);SERVERS[key]=server
        server.thread=threading.Thread(target=server.serve_forever,daemon=True,name="aio-server-"+key)
        server.thread.start()

def shutdown():
    for server in list(SERVERS.values()):
        server.engine.closed.set()
        server.engine.stop(True)
        server.shutdown()
        server.server_close()
        server.thread.join(timeout=3)
        server.engine.watcher.join(timeout=10)
atexit.register(shutdown)
