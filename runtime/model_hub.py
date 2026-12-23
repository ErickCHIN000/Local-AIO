"""Hugging Face catalog and bounded, resumable downloads for Local AIO."""
from pathlib import Path, PurePosixPath
from contextvars import copy_context
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager
import threading
import time
import urllib.request
import urllib.parse
import urllib.error

HF = "https://huggingface.co"
HF_SECRET = "LOCAL_AIO_HF_TOKEN"
FORMATS = {"llama-cpp": "gguf", "basalt": "basalt", "strata": "strata"}
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")
REV = re.compile(r"[a-f0-9]{40}\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")
SPLIT = re.compile(r"(.+)-(\d{5})-of-(\d{5})\.(gguf|basalt|strata)$", re.I)
COMPANION = re.compile(r"(?:^|[-_. /])(?:mmproj|vision|dmtp\d*|mtp\d*|drafter|draft)(?=$|[-_. /])", re.I)
TOKEN_FILES = {"config.json","tokenizer.json","tokenizer_config.json","special_tokens_map.json",
               "generation_config.json","params.json","preprocessor_config.json","tekken.json",
               "tokenizer.model","vocab.json","merges.txt","chat_template.jinja","added_tokens.json"}
RATE = 55 * 1024**2
ACTIVE = {"queued","checking","downloading","verifying","pausing"}

class HubError(Exception):
    pass

class Paused(Exception):
    pass

class HFRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            p = urllib.parse.urlsplit(newurl)
            origin = urllib.parse.urlsplit(req.full_url)
            host = p.hostname or ""
            trusted = (host in {"huggingface.co", "hf.co"} or
                       host.endswith(".hf.co") or host.endswith(".huggingface.co"))
            if (p.scheme != "https" or not trusted or p.username is not None or
                    p.password is not None or p.port not in (None, 443)):
                raise ValueError("Untrusted redirect")
        except ValueError:
            raise HubError("Hugging Face redirected outside its trusted download hosts.") from None
        out = super().redirect_request(req, fp, code, msg, headers, newurl)
        if out is not None and (host, p.port or 443) != (origin.hostname, origin.port or 443):
            out.remove_header("Authorization")
        return out

OPENER = urllib.request.build_opener(HFRedirect())

def token():
    """Get the optional credential only through the active Hermes secret scope."""
    try:
        from agent.secret_scope import get_secret, UnscopedSecretError
    except ImportError:
        # Public repositories also work during an isolated validation/import.
        return None
    try:
        value = get_secret(HF_SECRET)
    except UnscopedSecretError:
        # Never fall back to another profile or another application's credential cache.
        raise HubError("Hugging Face credential scope unavailable. Reconnect to this Hermes profile.") from None
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or not re.fullmatch(r"hf_[A-Za-z0-9]+", value.strip()) or len(value)>512:
        raise HubError("Set a valid optional Hugging Face token in Hermes Plugins > Local AIO settings.") from None
    return value.strip()


def request(path, headers=None):
    # No caller-controlled Authorization or Host header; the credential belongs
    # exclusively to the fixed Hugging Face HTTPS origin. It is never persisted.
    if not isinstance(path,str) or not path.startswith("/") or path.startswith("//") or any(ord(c)<32 for c in path):
        raise HubError("Invalid Hugging Face request path.")
    headers = {"User-Agent":"Hermes-Local-AIO", "Accept-Encoding":"identity",
               **{k:v for k,v in (headers or {}).items() if k.lower() not in {"authorization", "host", "proxy-authorization"}}}
    key = token()
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        return OPENER.open(urllib.request.Request(HF + path, headers=headers), timeout=50)
    except urllib.error.HTTPError as exc:
        hint = (" For private or gated models, set the optional Hugging Face token in "
                "Hermes Plugins > Local AIO settings and accept any required license on Hugging Face."
                if exc.code in (401,403) else "")
        raise HubError(f"Hugging Face returned HTTP {exc.code}.{hint}") from None
    except (OSError, ValueError):
        raise HubError("Could not connect to Hugging Face. Check your connection and retry.") from None

def get_json(path):
    with request(path, {"Accept":"application/json"}) as r:
        data = r.read(24*1024**2+1)
        if len(data) > 24*1024**2:
            raise HubError("Hugging Face response is too large.")
        try:
            return json.loads(data)
        except ValueError:
            raise HubError("Invalid Hugging Face metadata.") from None

def provider_format(provider):
    if provider not in FORMATS:
        raise HubError("Select a supported runtime.")
    return FORMATS[provider]

def repo_id(repo):
    if not isinstance(repo,str) or not REPO.fullmatch(repo) or ".." in repo or any(x.endswith(".") for x in repo.split("/")):
        raise HubError("Enter a valid Hugging Face repository (owner/model).")
    return repo

def safe_name(name):
    if not isinstance(name,str) or len(name)>500 or "\\" in name or name.startswith("/") or not name:
        return False
    parts=name.split("/")
    if any(not p or p in (".","..") or p.endswith(("."," ")) or any(ord(c)<32 or c in '<>:"|?*' for c in p)
           or re.fullmatch(r"(?i)(?:con|prn|aux|nul|conin\$|conout\$|com[1-9\u00b9\u00b2\u00b3]|lpt[1-9\u00b9\u00b2\u00b3])",p.split(".",1)[0].rstrip(" ")) for p in parts):
        return False
    return True

def is_companion(name):
    return bool(COMPANION.search(name) or "imatrix" in name.lower())

def group_variants(rows, provider):
    ext = provider_format(provider)
    groups={}
    sidecars=[]
    required=[]
    for f in rows:
        name=f.get("rfilename","")
        if not safe_name(name):
            continue
        lower=name.lower()
        if provider=="strata" and PurePosixPath(lower).name in TOKEN_FILES and (
             "/" not in lower or lower.startswith("tokenizer/")):
            required.append(f)
        if not lower.endswith("."+ext):
            continue
        match=SPLIT.fullmatch(name)
        label=match[1]+"."+ext if match else name
        key=(label.lower(),int(match[3]) if match else 1)
        groups.setdefault(key,[]).append((int(match[2]) if match else 1,f))
    variants=[]
    for (label,count),files in groups.items():
        if count>500 or len(files)!=count or sorted(n for n,_ in files)!=list(range(1,count+1)):
            continue
        files=[f for _,f in sorted(files,key=lambda x:x[0])]
        # Refuse case-fold collisions on Windows.
        if len({f["rfilename"].lower() for f in files})!=len(files):
            continue
        first=files[0]["rfilename"]
        m=SPLIT.fullmatch(first)
        name=m[1]+"."+ext if m else first
        item={"id":hashlib.sha256(name.encode()).hexdigest()[:24], "label":name,
              "files":files}
        if "imatrix" in name.lower():
            continue
        # A Basalt pack may include MTP in its *main* filename.
        # Only clearly separate Basalt companion files are sidecars.
        base=PurePosixPath(name).name.lower()
        if provider=="strata":
            separate=is_companion(name)
        else:
            separate=bool(re.match(r"(?:mmproj|vision|dmtp\d*|mtp\d*|drafter|draft)(?:[-_.]|$)",base)
                          or re.search(r"(?:^|/)(?:mtp|dmtp|vision|mmproj|drafter)/",name.lower())
                          or re.search(r"[-_.](?:mmproj|vision|sidecar)\.",base))
        if separate:
            sidecars.append(item)
        else:
            variants.append(item)
    return sorted(variants,key=lambda x:x["label"].lower()), sorted(sidecars,key=lambda x:x["label"].lower()), required

def file_size(f):
    n=f.get("size")
    return n if type(n) is int and n>=0 else None

def file_digest(f):
    digest=(f.get("lfs") or {}).get("sha256")
    return digest if isinstance(digest,str) and SHA.fullmatch(digest) else None

def item_view(item):
    return {"id":item["id"],"label":item["label"],"files":[{"name":f["rfilename"],"size":file_size(f)} for f in item["files"]],
            "size":sum(file_size(f) or 0 for f in item["files"]) if all(file_size(f) is not None for f in item["files"]) else None}

def info(repo,revision=None):
    repo=repo_id(repo)
    if revision is not None and not REV.fullmatch(revision):
        raise HubError("Invalid model revision.")
    suffix="/revision/"+revision if revision else ""
    result=get_json("/api/models/"+urllib.parse.quote(repo,safe="/")+suffix+"?blobs=true")
    if not isinstance(result,dict) or not REV.fullmatch(result.get("sha","")) or not isinstance(result.get("siblings"),list):
        raise HubError("Model repository has no valid file metadata.")
    if revision and result["sha"]!=revision:
        raise HubError("Model revision changed. Reload the repository.")
    return result

def details(provider,repo):
    data=info(repo)
    variants,sidecars,required=group_variants(data["siblings"],provider)
    return {"repo":repo,"revision":data["sha"],"gated":bool(data.get("gated")),
            "variants":[item_view(x) for x in variants[:180]],"sidecars":[item_view(x) for x in sidecars[:60]],
            "required":[{"name":f["rfilename"],"size":file_size(f)} for f in required],
            "truncated":len(variants)>180 or len(sidecars)>60}

def search(provider,query="",page=1):
    ext=provider_format(provider)
    query=query.strip()
    if len(query)>180 or not 1<=page<=4:
        raise HubError("Search query or page out of range.")
    if query.startswith(HF+"/"):
        parsed=urllib.parse.urlsplit(query)
        query="/".join(parsed.path.strip("/").split("/")[:2])
    if "/" in query:
        data=info(query)
        variants,_,_=group_variants(data["siblings"],provider)
        return {"models":[summary(data,len(variants))] if variants else [],"has_more":False}
    # Tagged HF results plus untagged/name-match fallback, verified by files, not tags.
    limit=30*page
    params={"limit":limit,"full":"true","sort":"downloads","direction":-1}
    tagged={**params,"filter":ext}
    if query:
        tagged["search"]=query
    results=get_json("/api/models?"+urllib.parse.urlencode(tagged))
    fallback={**params,"search":query or ext}
    extra=get_json("/api/models?"+urllib.parse.urlencode(fallback))
    if not isinstance(results,list) or not isinstance(extra,list):
        raise HubError("Unexpected Hugging Face catalog response.")
    models={}
    for data in results+extra:
        rid=data.get("id","")
        if rid in models or not REPO.fullmatch(rid):
            continue
        variants,_,_=group_variants(data.get("siblings",[]),provider)
        if variants:
            models[rid]=summary(data,len(variants))
    rows=sorted(models.values(),key=lambda r:(-r["downloads"],-r["likes"],r["repo"].lower()))
    return {"models":rows[:limit],"has_more":page<4 and (len(results)>=limit or len(extra)>=limit or len(rows)>limit)}

def summary(data,count):
    return {"repo":data.get("id") or data.get("modelId"),"downloads":data.get("downloads") or 0,
            "likes":data.get("likes") or 0,"variants":count,"gated":bool(data.get("gated"))}

def local_path(path):
    path=Path(path)
    if not path.is_absolute() or (os.name=="nt" and not re.fullmatch(r"[A-Za-z]:",path.drive)):
        raise HubError("Model destination must be a local absolute drive path.")
    if any(not safe_name(part) for part in path.parts[1:]):
        raise HubError("Unsafe model destination path.")
    for item in reversed([path,*path.parents]):
        try:st=item.lstat()
        except FileNotFoundError:continue
        if stat.S_ISLNK(st.st_mode) or getattr(st,"st_file_attributes",0)&0x400:
            raise HubError("Model destination contains a linked path.")
    return path


def guarded(root, relative):
    if not safe_name(relative):
        raise HubError("Unsafe repository file path.")
    root=local_path(root)
    path=local_path(root.joinpath(*relative.split("/")))
    if not path.resolve().is_relative_to(root.resolve()):
        raise HubError("Model destination escapes the configured folder.")
    return path


def staging_stat(path):
    local_path(path)
    st=path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
        raise HubError("Model staging file is not a regular, single-linked file.")
    return st


@contextmanager
def staging_file(path, expected):
    # Never truncate or append before checking the actual opened file identity.
    local_path(path)
    try:st=staging_stat(path)
    except FileNotFoundError:st=None
    flags=os.O_RDWR | getattr(os,"O_BINARY",0) | getattr(os,"O_NOFOLLOW",0)
    if st is None:
        if expected:raise HubError("Model staging file disappeared during download.")
        flags|=os.O_CREAT | os.O_EXCL
    fd=os.open(path,flags,0o600)
    try:
        with os.fdopen(fd,"r+b") as stream:
            fd=None
            actual=os.fstat(stream.fileno())
            seen=staging_stat(path)
            if (not stat.S_ISREG(actual.st_mode) or actual.st_nlink!=1 or
                    not os.path.samestat(actual,seen) or
                    (st is not None and not os.path.samestat(actual,st)) or actual.st_size!=expected):
                raise HubError("Model staging file changed during download.")
            yield stream
            seen=staging_stat(path)
            actual=os.fstat(stream.fileno())
            if not os.path.samestat(actual,seen) or actual.st_nlink!=1:
                raise HubError("Model staging file changed during download.")
    finally:
        if fd is not None:os.close(fd)


def content_hash(f):
    digest=file_digest(f)
    if digest:return ("sha256",digest)
    oid=f.get("blobId")
    if isinstance(oid,str) and REV.fullmatch(oid):return ("git-blob",oid)
    return None


def verified_digest(path,f,pause=None):
    expected=content_hash(f)
    if expected is None:
        raise HubError("Hugging Face did not provide a verifiable content hash.")
    local_path(path)
    try:st=path.lstat()
    except FileNotFoundError:return None
    if not stat.S_ISREG(st.st_mode) or st.st_size!=file_size(f):return None
    sha=hashlib.sha256()
    git=hashlib.sha1(("blob "+str(st.st_size)+"\0").encode()) if expected[0]=="git-blob" else None
    with path.open("rb") as stream:
        actual=os.fstat(stream.fileno())
        if not os.path.samestat(actual,st) or actual.st_size!=st.st_size:return None
        while True:
            if pause and pause.is_set():raise Paused()
            buf=stream.read(4*1024**2)
            if not buf:break
            sha.update(buf)
            if git:git.update(buf)
        after=os.fstat(stream.fileno())
        local_path(path)
        seen=path.lstat()
        if (not os.path.samestat(after,seen) or after.st_size!=st.st_size or
                after.st_mtime_ns!=st.st_mtime_ns):return None
    observed=git.hexdigest() if git else sha.hexdigest()
    return sha.hexdigest() if observed==expected[1] else None


def verify(path,f,pause=None):
    return verified_digest(path,f,pause) is not None


class ModelHub:
    def __init__(self,settings):
        self.settings=settings
        self.lock=threading.RLock()
        self.job={"state":"idle"}
        self.pause=threading.Event()
        self.last=None

    def status(self):
        with self.lock:return dict(self.job)

    def change(self,**values):
        with self.lock:self.job.update(values)

    def start(self,provider,repo,revision,variant,sidecars):
        provider_format(provider);repo_id(repo)
        if not REV.fullmatch(revision) or not re.fullmatch(r"[a-f0-9]{24}",variant) or len(sidecars)>24 or any(not re.fullmatch(r"[a-f0-9]{24}",s) for s in sidecars):
            raise HubError("Invalid model selection.")
        with self.lock:
            if self.job["state"] in ACTIVE:
                raise HubError("A model download is already active.")
            folder=self.settings.get()["effective_paths"][provider]
            self.last=(provider,repo,revision,variant,list(sidecars),folder)
            self.job={"state":"queued","provider":provider,"repo":repo,"downloaded":0,"total":0,
                      "target":folder,"message":"Checking selected files."}
            self.pause.clear()
            threading.Thread(target=copy_context().run,args=(self.run,*self.last),daemon=True,name="aio-hf-download").start()
            return self.status()

    def stop(self):
        if self.status()["state"] not in ACTIVE:
            raise HubError("No active model download.")
        self.pause.set()
        self.change(state="pausing",message="Pausing. Partial files will be kept.")
        return self.status()

    def resume(self):
        with self.lock:
            if self.job["state"] not in ("paused","failed") or not self.last:
                raise HubError("No resumable model download.")
            # Keep the exact original revision, files and destination, even if settings changed.
            self.job.update(state="queued",message="Resuming selected files.",speed=0)
            self.pause.clear()
            threading.Thread(target=copy_context().run,args=(self.run,*self.last),daemon=True,name="aio-hf-resume").start()
            return self.status()

    def run(self,provider,repo,revision,variant,sidecars,folder):
        try:
            self.change(state="checking")
            meta=info(repo,revision)
            variants,companions,required=group_variants(meta["siblings"],provider)
            selected=next((x for x in variants if x["id"]==variant),None)
            if not selected:raise HubError("Selected quantization is not available at this revision.")
            companion_map={x["id"]:x for x in companions}
            if any(x not in companion_map for x in sidecars):raise HubError("Invalid companion selection.")
            files=selected["files"]+[f for s in sidecars for f in companion_map[s]["files"]]+required
            files=list({f["rfilename"]:f for f in files}.values())
            if any(file_size(f) is None for f in files):
                raise HubError("File size missing from Hugging Face; download not started.")
            if len({f["rfilename"].lower() for f in files})!=len(files):
                raise HubError("Repository contains conflicting Windows file names.")
            if any(content_hash(f) is None for f in files):
                raise HubError("Hugging Face did not provide a verifiable content hash for every selected file. Download not started.")
            root=local_path(folder)
            root.mkdir(parents=True,exist_ok=True)
            target=guarded(root,repo)
            if target.exists() and not target.is_dir():raise HubError("Model destination is not a directory.")
            target.mkdir(parents=True,exist_ok=True)
            total=sum(file_size(f) for f in files)
            jobs=[]
            verified={}
            done=0
            self.change(total=total,downloaded=0,target=str(target),label=selected["label"],file_count=len(files))
            for f in files:
                if self.pause.is_set():raise Paused()
                name=f["rfilename"]
                dest=guarded(target,name)
                partial=guarded(target,name+"."+revision[:12]+".aio-part")
                size=file_size(f)
                if dest.exists():
                    self.change(state="verifying",current_file=name,downloaded=done)
                    digest=verified_digest(dest,f,self.pause)
                    if not digest:
                        raise HubError("Existing file differs from selected revision; will not overwrite: "+name)
                    verified[name]=digest
                    done+=size
                else:
                    try:have=staging_stat(partial).st_size
                    except FileNotFoundError:have=0
                    if have>size:raise HubError("Partial file is larger than the selected revision: "+name)
                    jobs.append((f,dest,partial,have))
            needed=sum(file_size(f)-have for f,_,_,have in jobs)
            if shutil.disk_usage(target).free<needed+16*1024**2:
                raise HubError("Not enough free disk space for this selection.")
            for f,dest,partial,have in jobs:
                if self.pause.is_set():raise Paused()
                name=f["rfilename"];size=file_size(f)
                dest.parent.mkdir(parents=True,exist_ok=True)
                self.change(state="downloading",current_file=name,downloaded=done+have,speed=0)
                self.transfer(repo,revision,f,partial,have,done)
                self.change(state="verifying",downloaded=done+size,speed=0)
                digest=verified_digest(partial,f,self.pause)
                if not digest:
                    # Only discard the owned, invalid staging file, never an existing model.
                    staging_stat(partial)
                    partial.unlink()
                    raise HubError("File verification failed. Retry to download a fresh copy: "+name)
                if dest.exists():raise HubError("Destination appeared during download; will not overwrite.")
                staging_stat(partial)
                guarded(target,name)
                partial.rename(dest)
                verified[name]=digest
                done+=size
            # Store manifest in Hermes data, independent of the weight location.
            data=local_path(self.settings.data/"downloads")
            data.mkdir(parents=True,exist_ok=True)
            receipt={"provider":provider,"repo":repo,"revision":revision,"variant":variant,"label":selected["label"],
                     "target":str(target),"files":[{"name":f["rfilename"],"size":file_size(f),"sha256":verified[f["rfilename"]]} for f in files]}
            ident=hashlib.sha256((provider+repo+revision+variant+str(target)).encode()).hexdigest()
            path=data/(ident+".json")
            with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=data,prefix=".aio-receipt-",delete=False) as stream:
                tmp=Path(stream.name)
                json.dump(receipt,stream,indent=2)
            try:
                local_path(data)
                os.replace(tmp,path)
            finally:
                tmp.unlink(missing_ok=True)
            self.change(state="complete",downloaded=total,total=total,speed=0,message="Download complete. Sizes and content checksums verified.",current_file=None)
        except Paused:
            self.change(state="paused",speed=0,message="Paused. Resume to continue from the saved partial files.")
        except HubError as exc:self.change(state="failed",speed=0,message=str(exc))
        except Exception as exc:
            # Do not expose bearer tokens, signed CDN URLs, or arbitrary remote error text.
            self.change(state="failed",speed=0,message="Download stopped: "+type(exc).__name__+". Check the folder and connection, then retry.")

    def transfer(self,repo,revision,f,partial,have,done):
        size=file_size(f)
        if have==size and partial.is_file():
            staging_stat(partial)
            return
        url="/"+repo+"/resolve/"+revision+"/"+urllib.parse.quote(f["rfilename"],safe="/")
        headers={"Range":f"bytes={have}-"} if have else {}
        with request(url,headers) as r:
            prior=have
            if have:
                if r.status==206:
                    expected=f"bytes {have}-"
                    if not r.headers.get("Content-Range","").startswith(expected):
                        raise HubError("Hugging Face returned an incorrect resume range.")
                elif r.status==200:
                    have=0 # Server ignored Range; restart this file, never append full response.
                else:raise HubError("Could not resume this file.")
            start=time.monotonic();transferred=0
            with staging_file(partial,prior) as fd:
                if have:fd.seek(have)
                else:fd.truncate(0)
                while True:
                    if self.pause.is_set():raise Paused()
                    buf=r.read(1024**2)
                    if not buf:break
                    transferred+=len(buf)
                    if have+transferred>size:raise HubError("Server sent more bytes than expected.")
                    fd.write(buf)
                    delay=transferred/RATE-(time.monotonic()-start)
                    if delay>0 and self.pause.wait(delay):raise Paused()
                    elapsed=max(.001,time.monotonic()-start)
                    self.change(downloaded=done+have+transferred,speed=round(transferred/elapsed))
            if have+transferred!=size:raise HubError("Incomplete download. Resume to continue.")

