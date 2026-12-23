"""Cross-process admission lease for one AIO engine.

A request holds the lease from before loading until its response completes.
Install/update/uninstall owns the same lease across the entire operation.
Windows releases a byte-range lock automatically if its process dies.
"""
import ctypes as C
import ctypes.wintypes as W
import os
from pathlib import Path
import runpy
import stat
import threading

_auth=runpy.run_path(str(Path(__file__).with_name("relay_auth.py")))
_KEYS={"strata","basalt","llama-cpp"}

class Lease:
    def __init__(self,fd):
        self._fd=fd
        self._thread_lock=threading.Lock()
    def close(self):
        with self._thread_lock:
            fd=self._fd
            if fd is None:return
            self._fd=None
            try:
                if os.name=="nt":
                    import msvcrt
                    os.lseek(fd,0,os.SEEK_SET)
                    msvcrt.locking(fd,msvcrt.LK_UNLCK,1)
                else:
                    import fcntl
                    fcntl.flock(fd,fcntl.LOCK_UN)
            finally:os.close(fd)
    def __enter__(self):return self
    def __exit__(self,*exc):self.close()

def _open(path):
    if os.name!="nt":
        fd=os.open(path,os.O_RDWR|getattr(os,"O_NOFOLLOW",0))
        try:
            info=os.fstat(fd)
            if info.st_nlink!=1 or not stat.S_ISREG(info.st_mode) or info.st_size!=1:
                raise ValueError("Invalid or linked AIO operation lock")
            return fd
        except BaseException:os.close(fd);raise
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
    # Allow other contenders to open the file, but never share deletion.
    # OPEN_REPARSE_POINT ensures validation applies to the exact file handle.
    handle=k.CreateFileW(str(path),0xC0000000,3,None,3,0x00200000,None)
    if handle==C.c_void_p(-1).value:raise C.WinError(C.get_last_error())
    try:
        info=FileInfo()
        if not k.GetFileInformationByHandle(handle,C.byref(info)):raise C.WinError(C.get_last_error())
        if info.attrs&(0x400|0x10) or info.links!=1 or info.high or info.low!=1:
            raise ValueError("Invalid or linked AIO operation lock")
        fd=msvcrt.open_osfhandle(handle,os.O_RDWR|os.O_BINARY)
        handle=None
        return fd
    finally:
        if handle:k.CloseHandle(handle)

def acquire(data,key):
    if key not in _KEYS:raise ValueError("Unknown engine")
    folder=Path(data)/"operation-locks"
    _auth["_check_directory"](folder)
    folder.mkdir(parents=True,exist_ok=True)
    _auth["_check_directory"](folder)
    path=folder/(key+".lock")
    try:_auth["_create_private"](path,b"0")
    except FileExistsError:pass
    try:fd=_open(path)
    except PermissionError as exc:raise RuntimeError("Runtime is busy; retry after the active operation finishes") from exc
    try:
        if os.name=="nt":
            import msvcrt
            os.lseek(fd,0,os.SEEK_SET)
            msvcrt.locking(fd,msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        raise RuntimeError("Runtime is busy; retry after the active operation finishes") from exc
    except BaseException:
        os.close(fd);raise
    return Lease(fd)
