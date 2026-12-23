"""Locally generated, purpose-separated relay credentials; not vendor auth."""
import ctypes as C
import ctypes.wintypes as W
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

HEX64=re.compile(r"[0-9a-f]{64}\Z")

def _linked(path):
    return path.is_symlink() or bool(getattr(path.lstat(),"st_file_attributes",0)&0x400)

def _create_private(path,value):
    if os.name!="nt":
        fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,"wb") as f:f.write(value)
        return
    # Explicit protected Windows DACL: the file owner and SYSTEM only.
    # Do not alter the containing directory's security policy.
    import msvcrt
    k=C.WinDLL("kernel32",use_last_error=True)
    a=C.WinDLL("advapi32",use_last_error=True)
    a.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes=[W.LPCWSTR,W.DWORD,C.POINTER(C.c_void_p),C.c_void_p]
    a.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype=W.BOOL
    k.CreateFileW.argtypes=[W.LPCWSTR,W.DWORD,W.DWORD,C.c_void_p,W.DWORD,W.DWORD,W.HANDLE]
    k.CreateFileW.restype=W.HANDLE
    k.CloseHandle.argtypes=[W.HANDLE];k.CloseHandle.restype=W.BOOL
    k.LocalFree.argtypes=[C.c_void_p];k.LocalFree.restype=C.c_void_p
    class Security(C.Structure):
        _fields_=[("length",W.DWORD),("descriptor",C.c_void_p),("inherit",W.BOOL)]
    descriptor=C.c_void_p()
    if not a.ConvertStringSecurityDescriptorToSecurityDescriptorW("D:P(A;;GA;;;OW)(A;;GA;;;SY)",1,C.byref(descriptor),None):
        raise C.WinError(C.get_last_error())
    try:
        security=Security(C.sizeof(Security),descriptor,False)
        handle=k.CreateFileW(str(path),0x40000000,0,C.byref(security),1,0x80,None)
        if handle==C.c_void_p(-1).value:
            error=C.get_last_error()
            if error in {80,183}:raise FileExistsError(str(path))
            raise C.WinError(error)
        try:fd=msvcrt.open_osfhandle(handle,os.O_WRONLY|os.O_BINARY)
        except BaseException:k.CloseHandle(handle);raise
        with os.fdopen(fd,"wb") as f:f.write(value)
    finally:k.LocalFree(descriptor)

def _check_directory(data):
    if not data.is_absolute():raise ValueError("AIO data directory must be absolute")
    # Refuse all linked/reparse ancestors before creating or reading anything.
    for part in (*reversed(data.parents),data):
        if part.exists() and _linked(part):raise ValueError("AIO data directory is linked")

def _read_private(path):
    if os.name != "nt":
        fd=os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0))
        with os.fdopen(fd,"rb") as f:
            info=os.fstat(f.fileno())
            if info.st_nlink!=1 or not stat.S_ISREG(info.st_mode):
                raise ValueError("AIO control key is linked or not a regular file")
            return f.read(65)
    import msvcrt
    k=C.WinDLL("kernel32",use_last_error=True)
    k.CreateFileW.argtypes=[W.LPCWSTR,W.DWORD,W.DWORD,C.c_void_p,W.DWORD,W.DWORD,W.HANDLE]
    k.CreateFileW.restype=W.HANDLE
    k.CloseHandle.argtypes=[W.HANDLE];k.CloseHandle.restype=W.BOOL
    class FileInfo(C.Structure):
        _fields_=[("attrs",W.DWORD),("created",W.FILETIME),("accessed",W.FILETIME),
                  ("written",W.FILETIME),("serial",W.DWORD),("high",W.DWORD),("low",W.DWORD),
                  ("links",W.DWORD),("index_high",W.DWORD),("index_low",W.DWORD)]
    k.GetFileInformationByHandle.argtypes=[W.HANDLE,C.POINTER(FileInfo)]
    k.GetFileInformationByHandle.restype=W.BOOL
    # Never follow the final path's reparse point. Refuse sharing with writers
    # or deleters while validating and reading the same kernel file handle.
    handle=k.CreateFileW(str(path),0x80000000,1,None,3,0x00200000,None)
    if handle==C.c_void_p(-1).value:
        error=C.get_last_error()
        if error in {5,32,33}:raise PermissionError("Local AIO key is temporarily unavailable")
        raise C.WinError(error)
    try:
        info=FileInfo()
        if not k.GetFileInformationByHandle(handle,C.byref(info)):raise C.WinError(C.get_last_error())
        if info.attrs&(0x400|0x10) or info.links!=1:
            raise ValueError("AIO control key is linked or not a regular file")
        if info.high or info.low>64:raise ValueError("Invalid local AIO credential size")
        fd=msvcrt.open_osfhandle(handle,os.O_RDONLY|os.O_BINARY)
        handle=None
        with os.fdopen(fd,"rb") as f:return f.read(65)
    finally:
        if handle:k.CloseHandle(handle)

def token(data):
    data=Path(data)
    _check_directory(data)
    data.mkdir(parents=True,exist_ok=True)
    _check_directory(data)
    # The previous raw-token protocol used runtime-control.key. Use a new key
    # namespace, so old protocol exposure cannot authenticate the new relay.
    path=data/"runtime-control-v2.key"
    try:_create_private(path,secrets.token_hex(32).encode("ascii"))
    except FileExistsError:pass
    for _ in range(12):
        try:
            raw=_read_private(path)
            value=raw.decode("ascii")
            if HEX64.fullmatch(value):return value
            if raw:raise ValueError("Invalid local AIO credential")
        except PermissionError:
            # Another AIO process may be completing the exclusive creation.
            pass
        time.sleep(.05)
    raise RuntimeError("AIO control key unavailable")

def proof(data,*parts):
    payload=json.dumps(parts,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
    return hmac.new(bytes.fromhex(token(data)),payload,hashlib.sha256).hexdigest()

def inference_key(data,key):
    return proof(data,"inference",key)
