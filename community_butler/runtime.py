"""Owned model process; on Windows a job object prevents orphan inference servers."""
import ctypes
import os
import subprocess
from pathlib import Path


class ModelProcess:
    def __init__(self, executable, model, logfile):
        self.process = None
        self.job = None
        self.log = open(logfile, "ab")
        command = [str(executable), "-m", str(model), "--host", "127.0.0.1", "--port", "8766",
                   "--no-webui", "-c", "4096", "-t", "4", "-np", "1", "--alias", "local"]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.process = subprocess.Popen(command, stdout=self.log, stderr=self.log, creationflags=flags)
        if os.name == "nt":
            self._own_windows_process()

    def _own_windows_process(self):
        from ctypes import wintypes as w
        size = ctypes.c_size_t
        class Basic(ctypes.Structure):
            _fields_ = [("ProcessUserTime",ctypes.c_int64),("JobUserTime",ctypes.c_int64),("LimitFlags",w.DWORD),
                        ("MinimumWorkingSetSize",size),("MaximumWorkingSetSize",size),("ActiveProcessLimit",w.DWORD),
                        ("Affinity",size),("PriorityClass",w.DWORD),("SchedulingClass",w.DWORD)]
        class IO(ctypes.Structure):
            _fields_ = [(name,ctypes.c_uint64) for name in ("ReadOperationCount","WriteOperationCount","OtherOperationCount","ReadTransferCount","WriteTransferCount","OtherTransferCount")]
        class Extended(ctypes.Structure):
            _fields_=[("BasicLimitInformation",Basic),("IoInfo",IO),("ProcessMemoryLimit",size),("JobMemoryLimit",size),("PeakProcessMemoryUsed",size),("PeakJobMemoryUsed",size)]
        kernel=ctypes.WinDLL("kernel32",use_last_error=True)
        kernel.CreateJobObjectW.restype=w.HANDLE
        kernel.SetInformationJobObject.argtypes=[w.HANDLE,ctypes.c_int,ctypes.c_void_p,w.DWORD]
        kernel.AssignProcessToJobObject.argtypes=[w.HANDLE,w.HANDLE]
        kernel.CloseHandle.argtypes=[w.HANDLE]
        handle=kernel.CreateJobObjectW(None,None)
        info=Extended();info.BasicLimitInformation.LimitFlags=0x2000
        if not handle or not kernel.SetInformationJobObject(handle,9,ctypes.byref(info),ctypes.sizeof(info)) or not kernel.AssignProcessToJobObject(handle,w.HANDLE(int(self.process._handle))):
            if handle:kernel.CloseHandle(handle)
            self.close()
            raise RuntimeError("无法管理本地模型子进程；已停止启动以避免遗留后台进程")
        self.job=handle

    def close(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:self.process.kill();self.process.wait(timeout=3)
        if self.job:
            from ctypes import wintypes
            kernel=ctypes.WinDLL("kernel32",use_last_error=True)
            kernel.CloseHandle.argtypes=[wintypes.HANDLE]
            kernel.CloseHandle(self.job);self.job=None
        self.log.close()


def discover_llm(config):
    root=Path(config["models_dir"])/"llm"
    executable=Path(config["llm_executable"]) if config.get("llm_executable") else root/"bin"/"llama-server.exe"
    model=Path(config["llm_file"]) if config.get("llm_file") else root/"qwen2.5-1.5b-instruct-q4_k_m.gguf"
    return (executable,model) if executable.is_file() and model.is_file() else None
