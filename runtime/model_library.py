"""Read-only local model discovery and independent editable config documents."""
from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import re
import runpy
import subprocess
import threading
import uuid

FORMATS={"llama-cpp":"gguf","basalt":"basalt","strata":"strata"}
MAX_ENTRIES=25000
validate_preset=runpy.run_path(str(Path(__file__).resolve().parent/"preset_validation.py"))["validate"]
IDENT=re.compile(r"[a-f0-9]{32}\Z")
CONFIG_FILE=re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}-[a-f0-9]{12}\.json\Z")


def linked(path):
    return path.is_symlink() or bool(getattr(path.lstat(),"st_file_attributes",0)&0x400)


def atomic_json(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    try:
        with tmp.open("x",encoding="utf-8") as out:
            out.write(json.dumps(data,indent=2,ensure_ascii=False)+"\n")
        os.replace(tmp,path)
    finally:
        if tmp.is_file():tmp.unlink()


def read_json(path,limit=512*1024):
    if linked(path) or path.stat().st_size>limit:
        raise ValueError("Invalid or oversized AIO JSON file.")
    def object_pairs(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ValueError("Duplicate JSON key: "+key)
            result[key]=value
        return result
    def invalid_constant(value):
        raise ValueError("Non-finite JSON number: "+value)
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=object_pairs,
                      parse_constant=invalid_constant)


def slug(value,limit=64):
    return re.sub(r"[^A-Za-z0-9_-]+","-",value).strip("-_")[:limit] or "model"


def display_name(value):
    if not isinstance(value,str):
        raise ValueError("Display name must be text.")
    value=value.strip()
    if value and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,79}",value):
        raise ValueError("Use 1-80 letters, digits, spaces, or . _ ( ) + -.")
    return value


def legacy_name(model, data):
    return slug(model["name"],60)+"--"+slug(data["name"],55)+"--"+data["config_id"]


def model_names(model,data):
    legacy=legacy_name(model,data)
    name=display_name(data.get("display_name","")) or legacy
    history=data.get("previous_display_names",[])
    if not isinstance(history,list) or len(history)>64:
        raise ValueError("Invalid display name history.")
    names=list(dict.fromkeys([name,legacy,*[display_name(x) for x in history]]))
    if "" in names:raise ValueError("Empty historical display name.")
    return name,names


def normalized(path):
    return os.path.normcase(str(Path(path).resolve()))


def within(root,path):
    root=Path(root).resolve()
    p=Path(path)
    if not p.resolve().is_relative_to(root):
        raise ValueError("Path is outside the configured folder.")
    # Do not open or write through links within AIO data.
    rel=p.absolute().relative_to(root.absolute())
    cur=root
    for part in rel.parts:
        cur=cur/part
        if cur.exists() and linked(cur):
            raise ValueError("Linked path is not supported.")
    return p


def valid_magic(path,provider):
    try:
        if linked(path) or path.stat().st_size<16:
            return False
        with path.open("rb") as f: header=f.read(8)
        if provider=="llama-cpp":return header[:4] in (b"GGUF",b"FUGG")
        if provider=="basalt":return header==b"BASALTMF"
        return header.startswith(b"STRATA\0")
    except OSError:
        return False


def starter_options(provider):
    """Editable defaults for newly created presets only (never migrate old files)."""
    if provider == "llama-cpp":
        return {"ctx_size":65536,"gpu_layers":"auto","fit":True,
                "vram_reserve_mib":6144,"vision":False,"draft":False}
    if provider == "basalt":
        return {"max_context":65536,"gpu":0,"max_running":1,
                "vram_reserve_mib":6144,"ram_reserve_mib":8192,
                "vision":"off","spec":0}
    if provider == "strata":
        # Nano adapter's proven budget/admission defaults, not a low-memory preset.
        return {"max_context":65536,"vram_gib":17.25,"ram_gib":50,
                "vision":False,"draft":False,
                "windows_job_commit_limit_bytes":70000000000,
                "memory_guard":{"min_free_vram_mib":8192,
                                "min_free_system_ram_mib":10240,
                                "min_free_system_commit_mib":10240}}
    raise ValueError("Unknown model engine.")

class ModelLibrary:
    def __init__(self,settings,hf):
        self.settings=settings
        self.hf=hf
        self.lock=threading.RLock()
        self.sources_file=settings.data/"model-sources.json"
        self.config_root=settings.data/"configs"

    def provider(self,key):
        if key not in FORMATS:raise ValueError("Unknown model engine.")
        return key

    def sources(self):
        with self.lock:
            if not self.sources_file.is_file():return {k:[] for k in FORMATS}
            data=read_json(self.sources_file)
            if not isinstance(data,dict):raise ValueError("Invalid model-sources.json.")
            result={}
            for k in FORMATS:
                rows=data.get(k,[])
                if not isinstance(rows,list) or any(not isinstance(x,str) or not Path(x).is_absolute() for x in rows):
                    raise ValueError("Invalid external model folder list.")
                result[k]=rows[:32]
            return result

    def add_source(self,provider,folder):
        self.provider(provider)
        path=Path(folder.strip().strip('"'))
        if not path.is_absolute() or not path.is_dir():
            raise ValueError("Choose an existing absolute model folder.")
        path=path.resolve()
        with self.lock:
            sources=self.sources()
            if normalized(path) not in {normalized(x) for x in sources[provider]}:
                if len(sources[provider])>=32:raise ValueError("Too many linked folders.")
                sources[provider].append(str(path))
                atomic_json(self.sources_file,sources)
        return self.scan(provider)

    def remove_source(self,provider,folder):
        self.provider(provider)
        # Only unlink the saved reference; never touch the model directory.
        with self.lock:
            sources=self.sources()
            match=next((x for x in sources[provider] if normalized(x)==normalized(folder)),None)
            if match is None:raise ValueError("Folder is not linked.")
            sources[provider].remove(match)
            atomic_json(self.sources_file,sources)
        return self.scan(provider)

    def receipts(self,provider):
        found={}
        folder=self.settings.data/"downloads"
        if not folder.is_dir():return found
        for path in list(folder.glob("*.json"))[:10000]:
            try:
                data=read_json(path)
                if data.get("provider")!=provider:continue
                target=Path(data["target"])
                if not target.is_absolute():continue
                for f in data.get("files",[]):
                    name=f.get("name","")
                    if not self.hf["safe_name"](name) or not name.lower().endswith("."+FORMATS[provider]):continue
                    full=target.joinpath(*name.split("/"))
                    if full.is_file() and full.stat().st_size==f.get("size"):
                        found[normalized(full)]={"repo":data.get("repo"),"target":str(target)}
            except (OSError,ValueError,TypeError,KeyError,AttributeError):continue
        return found

    def scan_root(self,provider,root,warnings):
        if not root.is_dir():
            warnings.append("Folder not found: "+str(root));return []
        root=root.resolve()
        rows=[]
        count=0
        ext="."+FORMATS[provider]
        def walk_error(exc):
            warnings.append("Some folders could not be read.")
        for current, dirs, files in os.walk(root,followlinks=False,onerror=walk_error):
            parent=Path(current)
            permitted=[]
            for d in dirs:
                try:
                    if not linked(parent/d):permitted.append(d)
                except OSError:continue
            dirs[:]=permitted
            count+=1+len(files)
            if count>MAX_ENTRIES:
                warnings.append("Scan limit reached in "+str(root));break
            for name in files:
                if not name.lower().endswith(ext):continue
                path=parent/name
                if not valid_magic(path,provider):continue
                try:
                    rel=path.relative_to(root).as_posix()
                    if not self.hf["safe_name"](rel):continue
                    rows.append({"rfilename":rel,"size":path.stat().st_size})
                except OSError:continue
        variants,_,_=self.hf["group_variants"](rows,provider)
        result=[]
        for v in variants:
            files=[root.joinpath(*f["rfilename"].split("/")) for f in v["files"]]
            key=hashlib.sha256((provider+"|"+normalized(files[0])).encode()).hexdigest()[:32]
            label=PurePosixPath(v["label"]).stem
            result.append({"id":key,"provider":provider,"name":label,
                           "path":str(files[0]),"folder":str(files[0].parent),
                           "files":[str(f) for f in files],"size":sum(f["size"] for f in v["files"])})
        return result

    def scan(self,provider):
        self.provider(provider)
        folder=self.settings.get()["effective_paths"][provider]
        links=self.sources()[provider]
        receipt=self.receipts(provider)
        roots=[folder,*links]
        # Include prior AIO downloads if stored outside the current configured folder.
        for value in receipt.values():
            target=Path(value["target"]).resolve()
            if not any(target.is_relative_to(Path(root).resolve()) for root in roots):
                roots.append(str(target))
        warnings=[];results={}
        seen=set()
        for raw in roots:
            root=Path(raw)
            canon=normalized(root)
            if canon in seen:continue
            seen.add(canon)
            for row in self.scan_root(provider,root,warnings):
                source=receipt.get(normalized(row["path"]))
                row["source"]="downloaded" if source else "detected"
                row["repo"]=source.get("repo") if source else None
                row["configs"]=self.configs(row)
                results[row["id"]]=row
        return {"models":sorted(results.values(),key=lambda r:(r["name"].lower(),r["path"].lower())),
                "folder":folder,"linked_folders":links,"config_root":str(self.config_root),
                "warnings":list(dict.fromkeys(warnings))}

    def find(self,provider,ident):
        if not IDENT.fullmatch(ident):raise ValueError("Invalid model identifier.")
        row=next((x for x in self.scan(provider)["models"] if x["id"]==ident),None)
        if row is None:raise ValueError("Model is missing. Scan its folder again.")
        return row

    def config_dir(self,row):
        folder=self.config_root/row["provider"]/(slug(row["name"],64)+"-"+row["id"][:12])
        # The data directory is persistent even when runtimes are removed.
        return within(self.settings.data,folder)

    def validate_profile(self,row,data,path=None,install=None,adapter_root=None):
        if path is not None:
            within(self.settings.data,Path(path))
        context=validate_preset(row,data,path,install,adapter_root)
        model_names(row,data)
        return context

    def configs(self,row):
        folder=self.config_dir(row)
        if not folder.is_dir():return []
        result=[]
        for p in sorted(folder.glob("*.json"),key=lambda p:p.name.lower()):
            if not CONFIG_FILE.fullmatch(p.name):continue
            name=p.stem
            try:
                data=read_json(p)
                if isinstance(data,dict) and isinstance(data.get("name"),str):
                    name=data["name"]
                context=self.validate_profile(row,data,p)
                label=display_name(data.get("display_name",""))
                result.append({"file":p.name,"name":name,"display_name":label,"path":str(p),
                               "valid":True,"context_length":context})
            except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError) as exc:
                result.append({"file":p.name,"name":name,"path":str(p),"valid":False,
                               "error":str(exc) or "Invalid saved configuration."})
        return result

    def create_config(self,provider,ident,name):
        row=self.find(provider,ident)
        name=name.strip()
        if not name or len(name)>80 or any(ord(c)<32 for c in name):
            raise ValueError("Enter a config name (1â€“80 characters).")
        with self.lock:
            existing=self.configs(row)
            if any(x["name"].casefold()==name.casefold() for x in existing):
                raise ValueError("A config with this name already exists for this model.")
            folder=self.config_dir(row)
            folder.mkdir(parents=True,exist_ok=True)
            config_id=uuid.uuid4().hex[:12]
            path=within(self.settings.data,folder/(slug(name,64)+"-"+config_id+".json"))
            # This is the editable preset document, not a runtime launch config yet.
            atomic_json(path,{"schema_version":1,"config_id":config_id,"name":name,
                              "provider":provider,"model_id":ident,"model_path":row["path"],
                              "model_files":row["files"],"runtime_options":starter_options(provider)})
        return self.scan(provider)

    def set_display_name(self,provider,ident,filename,value):
        if not CONFIG_FILE.fullmatch(filename):raise ValueError("Invalid config file.")
        value=display_name(value)
        with self.lock:
            scan=self.scan(provider)
            if scan["warnings"]:raise ValueError("Scan is incomplete; reconnect model folders before renaming.")
            row=next((m for m in scan["models"] if m["id"]==ident),None)
            if row is None:raise ValueError("Model is missing. Scan its folder again.")
            path=within(self.settings.data,self.config_dir(row)/filename)
            if not any(c["valid"] and c["file"]==filename for c in row["configs"]):
                raise ValueError("Invalid or missing configuration.")
            data=read_json(path)
            old=display_name(data.get("display_name",""))
            if value==old:return scan
            for model in scan["models"]:
                for item in model["configs"]:
                    if not item["valid"] or item["path"]==str(path):continue
                    other=read_json(Path(item["path"]))
                    _,aliases=model_names(model,other)
                    if value and any(value.casefold()==a.casefold() for a in aliases):
                        raise ValueError("This display name is already used by another configuration.")
            history=data.get("previous_display_names",[])
            if not isinstance(history,list):raise ValueError("Invalid display name history.")
            if old:
                history=list(dict.fromkeys([*history,old]))
            if len(history)>64:raise ValueError("Too many previous display names.")
            data["display_name"]=value
            data["previous_display_names"]=history
            model_names(row,data)
            atomic_json(path,data)
        return self.scan(provider)

    def open_folder(self,provider=None,ident=None):
        if provider is None and ident is None:
            path=within(self.settings.data,self.config_root)
        elif provider and ident:
            path=self.config_dir(self.find(provider,ident))
        else:
            raise ValueError("Invalid config folder request.")
        path.mkdir(parents=True,exist_ok=True)
        self.show_folder(path)
        return {"opened":True,"path":str(path)}

    def open_config(self,provider,ident,filename):
        if not CONFIG_FILE.fullmatch(filename):raise ValueError("Invalid config file.")
        row=self.find(provider,ident)
        path=within(self.settings.data,self.config_dir(row)/filename)
        if not path.is_file():raise ValueError("Config file is missing.")
        self.show_json(path)
        return {"opened":True,"path":str(path)}

    def show_folder(self,path):
        os.startfile(str(path))

    def show_json(self,path):
        # Open a text editor rather than execute config contents or shell strings.
        notepad=Path(os.environ.get("SystemRoot",r"C:\Windows"))/"System32"/"notepad.exe"
        subprocess.Popen([str(notepad),str(path)],shell=False,env={k:v for k,v in os.environ.items() if k.upper() in {"SYSTEMROOT","WINDIR","SYSTEMDRIVE","PATH","COMSPEC","TEMP","TMP","USERPROFILE","HOMEDRIVE","HOMEPATH","APPDATA","LOCALAPPDATA","PROGRAMDATA","PROGRAMFILES","PROGRAMFILES(X86)"}})

