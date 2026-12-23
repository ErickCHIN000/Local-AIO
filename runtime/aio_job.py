"""Windows job ownership. No child can outlive the AIO host process."""
import ctypes as C
import ctypes.wintypes as W
import subprocess as S
K=C.WinDLL("kernel32",use_last_error=True)
N=C.WinDLL("ntdll")
for name,ret,args in (
 ("CreateJobObjectW",W.HANDLE,[C.c_void_p,W.LPCWSTR]),
 ("SetInformationJobObject",W.BOOL,[W.HANDLE,C.c_int,C.c_void_p,W.DWORD]),
 ("QueryInformationJobObject",W.BOOL,[W.HANDLE,C.c_int,C.c_void_p,W.DWORD,C.c_void_p]),
 ("AssignProcessToJobObject",W.BOOL,[W.HANDLE,W.HANDLE]),
 ("CloseHandle",W.BOOL,[W.HANDLE])):
    fn=getattr(K,name);fn.restype=ret;fn.argtypes=args
N.NtResumeProcess.argtypes=[W.HANDLE];N.NtResumeProcess.restype=C.c_long
class Basic(C.Structure):
    _fields_=[("ProcessTime",C.c_longlong),("JobTime",C.c_longlong),("Flags",W.DWORD),("MinWS",C.c_size_t),("MaxWS",C.c_size_t),("Active",W.DWORD),("Affinity",C.c_size_t),("Priority",W.DWORD),("Scheduling",W.DWORD)]
class IO(C.Structure):
    _fields_=[(f"f{i}",C.c_ulonglong) for i in range(6)]
class Ext(C.Structure):
    _fields_=[("Basic",Basic),("IO",IO),("ProcessLimit",C.c_size_t),("JobLimit",C.c_size_t),("PeakProcess",C.c_size_t),("PeakJob",C.c_size_t)]
class Memory(C.Structure):
    _fields_=[("length",W.DWORD),("load",W.DWORD)]+[(x,C.c_ulonglong) for x in ("total","avail","commit","freecommit","virt","freevirt","extended")]
def check(ok):
    if not ok:raise C.WinError(C.get_last_error())
def memory():
    x=Memory();x.length=C.sizeof(x);check(K.GlobalMemoryStatusEx(C.byref(x)))
    return x.avail//1048576,x.freecommit//1048576
class Job:
    def __init__(self,limit=None):
        self.h=K.CreateJobObjectW(None,None);check(self.h)
        try:
            x=Ext();x.Basic.Flags=0x2000
            if limit:x.Basic.Flags|=0x200;x.JobLimit=limit
            check(K.SetInformationJobObject(self.h,9,C.byref(x),C.sizeof(x)))
            if limit and not (0<=limit-self.metrics()["limit_bytes"]<65536):
                raise OSError("Windows did not apply the memory cap")
        except BaseException:self.close();raise
    def spawn(self,args,**kw):
        kw["creationflags"]=kw.get("creationflags",0)|0x4|S.CREATE_NO_WINDOW
        p=S.Popen(args,**kw)
        try:
            check(K.AssignProcessToJobObject(self.h,int(p._handle)))
            if N.NtResumeProcess(int(p._handle)):raise OSError("Could not resume owned runtime")
            return p
        except BaseException:p.kill();p.wait();raise
    def metrics(self):
        x=Ext();check(K.QueryInformationJobObject(self.h,9,C.byref(x),C.sizeof(x),None))
        return {"limit_bytes":x.JobLimit,"peak_job_commit_bytes":x.PeakJob}
    def close(self):
        if self.h:check(K.CloseHandle(self.h));self.h=None
