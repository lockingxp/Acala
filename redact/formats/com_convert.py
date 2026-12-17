"""老式 Office → 新格式转换核心（r441：工具链 convert.py 能力与产品互补合并）。

设计要点
--------
工程工具链 ``convert.py`` 已具备「worker 子进程 + 超时杀进程 + COM 瞬态重试
+ DispatchEx 独立实例」四类能力，但它是独立工具、运行在工程机上；产品是
PyInstaller exe，用户机没有 Python，不能直接 spawn 它。本模块把这些能力
**移植进产品包**，worker 走产品自己的 CLI exe（复用 batch_runner 的
``_child_base_cmd`` 定位逻辑），从而：

  * COM 打开损坏文件可能永久挂住调用进程——worker 子进程超时即杀，
    主流程不卡死（工具链 r413 教训）；r941：worker 连同其拉起的 WPS/Word
    COM server 进程放同一 Job Object 一井终止（不杀会泄漏无窗口 wps.exe
    僵尸——单日实测累积 52 个/5.6GB——且毒化后续 COM 调用）；
  * DispatchEx 启动独立 COM 实例，避免并发转换时 Dispatch 单例互相 Quit；
  * COM 瞬态错误（RPC 服务器不可用）自动重试，超时文件不重试；
  * 转换失败返回 False，调用方回退到既有字节码等长替换路径（不破坏旧行为）。

对外接口
--------
``convert_one(src, dst, kind="word") -> (成功, 是否超时)``  单文件转换（含超时/重试）
``worker_main(argv) -> int``                    CLI 隐藏子命令 ``convert-one`` 的入口
``cli_base_cmd() -> List[str]``                 spawn 子进程的命令基（源码/冻结兼容）

零新增依赖：win32com 已随包；源码态未装 pywin32 时返回 False 走回退。
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

# 单文件转换超时（秒）：WPS/Word 打开异常文件可能挂死，超时即 kill worker。
DEFAULT_TIMEOUT = 120.0
# COM 瞬态错误重试次数（超时文件不重试）。
DEFAULT_RETRY = 1

# 目标格式：Word → docx（FileFormat=16）；docx → doc（0，转换回写）；
# Excel → xlsx（51）；PPT → pptx（24）。
_FILE_FORMAT = {"word": 16, "word-back": 0, "sheet": 51, "presentation": 24}

# r819（e2e 实测失败根因）：COM 转换产物 docProps/core.xml 的
# dcterms:created/modified 由 Word/WPS 在保存时写入**当前时间**——同一
# 输入每次转换字节不同，击穿「默认链路产物逐字节不变」可复现门禁
# （dist/_r109_e2e_check 实测两次摘要不同，唯一差异文件即转换件）。
# 归一为固定值；zip 其余部件（含 ZipInfo 时间）原样复制，失败不抛
# （转换产物可用性优先于元数据归一）。
_CORE_TS_RE = re.compile(
    rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:(?:created|modified)>)")
_FIXED_TS = b"2000-01-01T00:00:00Z"


def _normalize_core_timestamps(dst: str) -> None:
    """r819：COM 转换产物存在多处**每次保存都不同**的随机元数据——
    Word/WPS 写入：
      · docProps/core.xml 的 dcterms:created/modified（当前时间）；
      · word/settings.xml 与 *.xml 的 w:rsid w:val="XXXXXXXX"（编辑会话
        随机 rsid，Word 每次保存重摇）；
      · word/document.xml 的 w14:paraId="XXXXXXXX"（段落随机 ID）；
      · docProps/custom.xml 的 vt:lpwstr 32 位十六进制 GUID
        （KSOProductBuildVer 类构建指纹）。
    不归一则同一输入每次转换字节不同，击穿产物逐字节可复现门禁
    （e2e 实测两次摘要不同、唯一差异文件即转换件）。rsid/paraId/GUID 均为
    编辑会话派生的非语义元数据，剥离不影响文档内容与版式；zip 其余部件
    （含 ZipInfo 时间）原样复制，失败不抛（可用性优先）。
    """
    _RSID_RE = re.compile(rb'\s+w:rsid w:val="[0-9A-Fa-f]+"')
    _PARAID_RE = re.compile(rb'\s+w14:paraId="[0-9A-Fa-f]+"')
    _GUID_RE = re.compile(rb'([0-9A-Fa-f]{32})_?\d*')
    try:
        with zipfile.ZipFile(dst, "r") as zin:
            items = [(i, zin.read(i.filename)) for i in zin.infolist()]
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
            for info, data in items:
                low = info.filename.lower()
                if low.endswith("docprops/core.xml"):
                    data = _CORE_TS_RE.sub(
                        lambda m: m.group(1) + _FIXED_TS + m.group(2), data)
                elif low.endswith("docprops/custom.xml"):
                    data = _GUID_RE.sub(b"0000000000000000000000000000", data)
                elif low.endswith(".xml"):
                    data = _RSID_RE.sub(b"", data)
                    data = _PARAID_RE.sub(b"", data)
                    # settings.xml 的 rsid 是独立自闭合元素 <w:rsid w:val=".."/>
                    data = re.sub(rb'<w:rsid w:val="[0-9A-Fa-f]+"/>', b"", data)
                zout.writestr(info, data)
    except Exception:
        pass


def _dispatch_app(kind: str):
    """DispatchEx 启动独立 COM 实例（并发安全），返回 (app, documents)。"""
    import win32com.client  # type: ignore

    progids = {
        "word": ("KWPS.Application", "Word.Application"),
        "word-back": ("KWPS.Application", "Word.Application"),
        "sheet": ("KET.Application", "Excel.Application"),
        "presentation": ("KWPP.Application", "PowerPoint.Application"),
    }[kind]
    last = None
    for progid in progids:
        try:
            app = win32com.client.DispatchEx(progid)
            app.Visible = False
            try:
                app.DisplayAlerts = 0
            except Exception:
                pass
            docs = (app.Documents if kind in ("word", "word-back")
                    else app.Workbooks if kind == "sheet"
                    else app.Presentations)
            return app, docs
        except Exception as exc:  # 该 progid 不可用，试下一个
            last = exc
            continue
    raise RuntimeError(f"无可用 COM 引擎（{', '.join(progids)}）：{last}")


def convert_one_inprocess(src: str, dst: str, kind: str = "word") -> bool:
    """进程内单文件转换（供 worker 子进程调用；主流程不要直接调）。"""
    if os.name != "nt":
        return False
    app = None
    try:
        app, docs = _dispatch_app(kind)
        doc = docs.Open(os.path.abspath(src), ReadOnly=True)
        try:
            doc.SaveAs2(os.path.abspath(dst), FileFormat=_FILE_FORMAT[kind])
        finally:
            doc.Close(False)
        if os.path.isfile(dst):
            # r819：转换产物时间戳归一（Word 写入当前时间会破坏字节可复现）
            _normalize_core_timestamps(dst)
        return os.path.isfile(dst)
    finally:
        if app is not None:
            try:
                app.Quit()
            except Exception:
                pass


def cli_base_cmd() -> List[str]:
    """spawn 子进程的命令基（与 batch_runner 同口径）。

    冻结态 GUI 是 windowed exe（stdout→devnull），走同目录 console 兄弟
    ``走马楼_CLI.exe``；冻结态 CLI 自身即入口。源码态用 ``-m redact.cli``。
    """
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        # windowed GUI 进程改走 console 兄弟（stdout 可读、无黑窗抢占焦点）
        if exe.stem not in ("走马楼_CLI",):
            sib = exe.with_name("走马楼_CLI.exe")
            if sib.is_file():
                return [str(sib)]
        return [sys.executable]
    return [sys.executable, "-m", "redact.cli"]



# ---------------------------------------------------------------------------
# r941（J-0315 顺带挖出的产品 bug）：worker 子进程超时 kill 后，它经 COM
# 拉起的 WPS/Word LocalServer32 进程**不会随之退出**——实测每次转换尝试
# 泄漏 1-2 个无窗口 wps.exe 僵尸（本机单日累积 52 个、5.6GB 内存），且
# 挂死的 WPS 实例会毒化后续所有 COM 调用（全部超时）。
# 修法：Windows Job Object（KILL_ON_JOB_CLOSE + 超时显式 TerminateJobObject）——
# worker 连同其拉起的 COM server 一井终止。ctypes 标准库实现，零新依赖。
# ---------------------------------------------------------------------------
if os.name == "nt":
    import ctypes
    from ctypes import wintypes as _wt

    _JOB_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _JobObjectExtendedLimitInformation = 9

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BASIC_LIMIT_INFO(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", _wt.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", _wt.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", _wt.DWORD),
            ("SchedulingClass", _wt.DWORD)]

    class _EXT_LIMIT_INFO(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BASIC_LIMIT_INFO),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t)]

    _k32 = ctypes.windll.kernel32

    def _job_create_for(proc) -> object | None:
        """把子进程放进 KILL_ON_JOB_CLOSE 的 Job；失败返回 None（退化为旧行为）。"""
        try:
            job = _k32.CreateJobObjectW(None, None)
            info = _EXT_LIMIT_INFO()
            info.BasicLimitInformation.LimitFlags |= _JOB_LIMIT_KILL_ON_JOB_CLOSE
            if not _k32.SetInformationJobObject(
                    job, _JobObjectExtendedLimitInformation,
                    ctypes.byref(info), ctypes.sizeof(info)):
                _k32.CloseHandle(job)
                return None
            if not _k32.AssignProcessToJobObject(job, int(proc._handle)):
                _k32.CloseHandle(job)
                return None
            return job
        except Exception:
            return None

    def _job_terminate(job) -> None:
        try:
            _k32.TerminateJobObject(job, 1)
        except Exception:
            pass
        try:
            _k32.CloseHandle(job)
        except Exception:
            pass

    # ---- r941：无窗口 Office 进程清理（COM server 由 DCOM 拉起，不在
    # worker 的 Job 内，Job terminate 杀不到——实测单日泄漏 52 个
    # wps.exe/5.6GB。判据：无主窗口 = 挂起的 COM server；用户交互实例
    # 必有主窗口。仅杀「本次 worker 拉起的」+「遗弃超 5 分钟的」，
    # 不碰用户已开实例与并行转换的活跃 server。）
    _OFFICE_IMAGES = {"wps.exe", "et.exe", "wpp.exe", "winword.exe",
                      "wpspdf.exe"}
    _ORPHAN_MIN_AGE_S = 300.0

    class _PROCESSENTRY32W(ctypes.Structure):
        # x64 实测布局：szExeFile 前有 4 字节隐式填充、整体 568 字节
        # （dwSize 按 sizeof 传即可；按 560 传 Process32FirstW 报 err 24）。
        _fields_ = [("dwSize", _wt.DWORD),
                    ("cntUsage", _wt.DWORD),
                    ("th32ProcessID", _wt.DWORD),
                    ("_pad0", _wt.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t),
                    ("cntThreads", _wt.DWORD),
                    ("th32ParentProcessID", _wt.DWORD),
                    ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", _wt.DWORD),
                    ("_pad1", _wt.DWORD),
                    ("szExeFile", _wt.WCHAR * 260)]

    _TH32CS_SNAPPROCESS = 0x2

    def _all_pids_by_image() -> dict:
        out = {}
        snap = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snap == -1 or snap == 0xFFFFFFFFFFFFFFFF:
            return out
        try:
            pe = _PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(pe)
            ok = _k32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                out.setdefault(pe.szExeFile.lower(), []).append(pe.th32ProcessID)
                ok = _k32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            _k32.CloseHandle(snap)
        return out

    _user32 = ctypes.windll.user32

    def _pid_has_main_window(pid: int) -> bool:
        found = []
        _WNDENUMPROC = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HWND, _wt.LPARAM)

        def _cb(hwnd, lparam):
            wpid = _wt.DWORD()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value == pid and _user32.IsWindowVisible(hwnd):
                if _user32.GetWindowTextLengthW(hwnd) > 0:
                    found.append(hwnd)
                    return False
            return True

        _user32.EnumWindows(_WNDENUMPROC(_cb), 0)
        return bool(found)

    def _pid_age_s(pid: int) -> float:
        import time as _t
        k32 = _k32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return -1.0
        try:
            ft_create = _wt.FILETIME()
            ft_exit = _wt.FILETIME()
            ft_kernel = _wt.FILETIME()
            ft_user = _wt.FILETIME()
            if not k32.GetProcessTimes(h, ctypes.byref(ft_create),
                                       ctypes.byref(ft_exit),
                                       ctypes.byref(ft_kernel),
                                       ctypes.byref(ft_user)):
                return -1.0
            created = (ft_create.dwHighDateTime << 32) | ft_create.dwLowDateTime
            now = _t.time()
            # FILETIME 是 1601 起 100ns；转 Unix 秒
            unix_created = created / 1e7 - 11644473600.0
            return now - unix_created
        finally:
            k32.CloseHandle(h)

    def _reap_orphan_office(before: set) -> int:
        """杀掉本次新拉起 + 遗弃超时的无窗口 Office 进程，返回清理数。"""
        killed = 0
        now_pids = _all_pids_by_image()
        for img in _OFFICE_IMAGES:
            for pid in now_pids.get(img, ()):
                if pid in before:
                    continue  # worker 启动前已存在：用户实例或并行转换
                if _pid_has_main_window(pid):
                    continue  # 有主窗口 = 用户交互实例，绝杀错
                age = _pid_age_s(pid)
                if 0 <= age < _ORPHAN_MIN_AGE_S and pid not in before:
                    # 新进程且无窗口：本次 worker 的 COM server
                    h = _k32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
                    if h:
                        _k32.TerminateProcess(h, 1)
                        _k32.CloseHandle(h)
                        killed += 1
                elif age >= _ORPHAN_MIN_AGE_S:
                    # 遗弃僵尸（非活跃转换——活跃转换 120s 内必超时）
                    h = _k32.OpenProcess(0x0001, False, pid)
                    if h:
                        _k32.TerminateProcess(h, 1)
                        _k32.CloseHandle(h)
                        killed += 1
        return killed
else:  # 非 Windows：无 Job 概念，helper 置空
    def _job_create_for(proc):
        return None

    def _job_terminate(job) -> None:
        pass

    def _reap_orphan_office(before):
        return 0


def _run_worker(src: str, dst: str, kind: str, timeout: float) -> str:
    """返回 ok / timeout / fail 三态（r446：超时必须与失败区分）。"""
    cmd = cli_base_cmd() + ["convert-one", "--src", src, "--dst", dst,
                            "--kind", kind]
    # r537：源码态 worker 用 -m redact.cli 定位模块，依赖 cwd 在包父目录——
    # 工程工具链脚本（real_case_e2e 等）从项目根启动时 cwd 不对，worker
    # 必然 ModuleNotFoundError，健壮路径恒 fail 全落到进程内 Dispatch
    # 兜底（王玉勇卷实测两个小 .doc 因此回退字节码路径）。cwd 固定包父目录。
    cwd = str(Path(__file__).resolve().parents[2]) if not getattr(
        sys, "frozen", False) else None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    # r941：起点快照——超时清理只杀「本次拉起」的 COM server，不碰既有实例
    before: set = set()
    if os.name == "nt":
        try:
            for img, pids in _all_pids_by_image().items():
                if img in _OFFICE_IMAGES:
                    before.update(p for p in pids
                                  if not _pid_has_main_window(p))
        except Exception:
            before = set()
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", cwd=cwd,
            creationflags=flags,
        )
    except OSError:
        return "fail"
    job = _job_create_for(proc)
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # r941：先终止整个 Job（连带杀掉 worker 直拉子进程），再清理
            # DCOM 拉起的 WPS/Word COM server（不在 Job 内），最后确保
            # worker 本体退出。
            if job is not None:
                _job_terminate(job)
                job = None
            try:
                _reap_orphan_office(before)
            except Exception:
                pass
            proc.kill()
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            return "timeout"
    finally:
        if job is not None:
            try:
                _k32.CloseHandle(job)
            except Exception:
                pass
    if proc.returncode != 0:
        return "fail"
    # r446 P1：仅 isfile 不足以判成功——0 字节/半写入的产物会被当成功，
    # 主进程据此跳过字节码回退路径，故障文件带着空产物流向下游。
    try:
        if not os.path.isfile(dst) or os.path.getsize(dst) <= 0:
            return "fail"
        if kind in ("word", "sheet", "presentation") and zipfile.is_zipfile(dst):
            with zipfile.ZipFile(dst) as z:
                if z.testzip() is not None:
                    return "fail"
    except OSError:
        return "fail"
    return "ok"


def convert_one(src: str, dst: str, kind: str = "word",
                timeout: float = DEFAULT_TIMEOUT,
                retries: int = DEFAULT_RETRY,
                log=None) -> Tuple[bool, bool]:
    """转换一个文件：worker 子进程 + 超时 kill + 瞬态错误重试。

    Returns: ``(成功, 是否超时)``。r446：超时必须与普通失败区分——超时文件
    大概率是 COM 打开时挂死，调用方若再开进程内 COM（无超时）会直接把主流程
    拖死；应回退到字节码替换路径。超时文件不重试（与工具链 convert.py 同
    口径：超时重试大概率仍超时，白等 2×timeout）。绝不抛异常到主流程。
    """
    if os.name != "nt":
        return False, False
    state = _run_worker(src, dst, kind, timeout)
    attempt = 0
    while state == "fail" and attempt < retries:
        attempt += 1
        time.sleep(0.5 * attempt)  # 给 COM 服务器恢复间隔
        state = _run_worker(src, dst, kind, timeout)
    if log:
        log(f"格式转换{'成功' if state == 'ok' else '失败（回退原格式处理）'}"
            f"：{Path(src).name}{f'，重试 {attempt} 次' if attempt else ''}"
            f"{'，超时未重试' if state == 'timeout' else ''}")
    return state == "ok", state == "timeout"


def worker_main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI 隐藏子命令 ``convert-one`` 的入口（由子进程调用）。"""
    p = argparse.ArgumentParser(prog="convert-one")
    p.add_argument("--src", required=True)
    p.add_argument("--dst", required=True)
    p.add_argument("--kind", default="word", choices=list(_FILE_FORMAT))
    args = p.parse_args(list(argv) if argv is not None else None)
    try:
        return 0 if convert_one_inprocess(args.src, args.dst, args.kind) else 1
    except Exception:
        return 1
