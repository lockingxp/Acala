"""运行期可观测性（r171）：把「静默卡死」变成「可诊断的失败」。

背景
----
2026-11-12 桌面 exe 一次吞 2666 个文件时停在第 220 个 JPG：日志即时刷盘
（见 pipeline._append_log_file）却一行不再追加，windowed 打包又把
sys.stderr 丢进 devnull —— 没有异常、没有栈、没有心跳，事后连「内存换页
抖动」还是「onnxruntime / OpenMP barrier 死锁」都无法区分。

本模块补三件事，全部落在安装目录 log/ 下、随补丁（app/redact/*.py）分发：

  1. faulthandler 定时 dump 全线程 Python 栈 → 卡死堆栈.log；
  2. windowed 下把 sys.stderr 从 devnull 改落盘 → 诊断错误.log；
  3. 进度心跳（零原文：只写时间戳 / done / total / 阶段）→ 运行心跳.txt。

设计红线（对应两份卡死报告的落地约束）
--------------------------------------
  * 完全离线：只用标准库，零联网调用。
  * 零原文落盘：心跳不含文件名、路径或任何案卷内容；栈转储只含源码行与
    函数名（faulthandler 不 dump 局部变量值）。
  * 默认产物逐字节不变：不碰 pipeline 的处理逻辑，只在进度回调点旁路写
    心跳；不进热路径的判定分支（未启用时 beat() 第一行即返回）。
  * 不改变运行语义：stderr 用 tee 同时保留原流，不吞掉控制台输出。
  * 幂等 + 可关：RCS_DIAG=0 完全关闭；重复 start() 不叠加定时器。

开关
----
  RCS_DIAG=0            关闭全部诊断（默认开）
  RCS_DIAG_DUMP_SEC=N   栈转储间隔秒数（默认 300；0 = 只保留致命信号转储）

阶段取值（心跳唯一允许的第三方内容，保证不夹带原文）
----------------------------------------------------
  start / progress / done / stall
"""
from __future__ import annotations

import atexit
import faulthandler
import os
import re
import sys
import threading
import time
from typing import Optional, TextIO

# 模块级状态：多 worker 线程共享，访问均在锁内或为只读判定。
_LOCK = threading.Lock()
_STARTED = False
_ENABLED = True          # RCS_DIAG=0 时为 False
_HEARTBEAT_PATH: Optional[str] = None
_STACK_PATH: Optional[str] = None
_ERROR_PATH: Optional[str] = None
_TEE: Optional["_TeeStream"] = None
_ORIG_STDERR: Optional[TextIO] = None
# faulthandler 要求转储目标全程保持打开，必须模块级持有引用防 GC 关闭。
_STACK_FILE: Optional[TextIO] = None

_ALLOWED_PHASES = frozenset({"start", "progress", "done", "stall"})
_DEFAULT_DUMP_SEC = 300


def _log_dir() -> str:
    """与 pipeline._log_path 同口径：安装目录（或源码根）下的 log/。"""
    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "log")


class _TeeStream:
    """同时写「原 stderr」与日志文件的轻量代理。

    windowed 打包下原 stderr 指向 devnull；tee 后 Python 层异常与第三方
    native 组件打印到 stderr 的诊断信息会同时落盘，不再被静默吞掉。
    所有写操作收窄到 OSError/ValueError，绝不让日志问题打断脱敏主流程。

    r938（J-0328，补读报告坐实）：落盘侧对 Windows 盘符路径做替换
    （→ <path>）——traceback 的 File "C:\\...\\张三案卷.docx" 行会携带
    输入文件名（含人名案号），与「产物零明文」口径有张力。只脱敏 sink
    （诊断错误.log），原 stderr（控制台）保持原样便于现场排障。
    """

    # 盘符路径：至少一级目录分隔（排除裸 C:\ 单盘根——那无文件名信息）。
    # 注意字符类内用 \n/\r 真换行转义（raw string 的 \\n 会误排除字母 n/r）。
    _PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\n\r\"']*?[\\/][^\n\r\"']*")

    def __init__(self, original: TextIO, sink: TextIO):
        self._original = original
        self._sink = sink
        self._lock = threading.Lock()

    def write(self, data: str) -> int:
        with self._lock:
            try:
                self._original.write(data)
            except (OSError, ValueError):
                pass
            try:
                n = self._sink.write(self._PATH_RE.sub("<path>", data))
                self._sink.flush()
            except (OSError, ValueError):
                n = len(data)
        return n

    def flush(self) -> None:
        with self._lock:
            for stream in (self._original, self._sink):
                try:
                    stream.flush()
                except (OSError, ValueError):
                    pass

    def isatty(self) -> bool:
        try:
            return bool(self._original.isatty())
        except (OSError, ValueError):
            return False

    def fileno(self) -> int:
        # faulthandler / 部分库需要真实 fd；始终返回原流的 fd。
        return self._original.fileno()

    @property
    def encoding(self) -> str:
        return getattr(self._original, "encoding", "utf-8") or "utf-8"

    @property
    def errors(self) -> str:
        return getattr(self._original, "errors", "replace") or "replace"

    def writelines(self, lines) -> None:  # noqa: ANN001 - 兼容 TextIO 协议
        for line in lines:
            self.write(line)

    def writable(self) -> bool:
        return True

    def __getattr__(self, name: str):
        # 第三方库可能访问 name / mode / closed / buffer 等 TextIO 属性，
        # 一律透传给原流，避免 AttributeError 打断脱敏主流程。
        return getattr(self._original, name)

    def close_sink(self) -> None:
        with self._lock:
            try:
                self._sink.close()
            except (OSError, ValueError):
                pass


def _read_bool_off(name: str) -> bool:
    """读取「关闭」型环境变量：0/false/no/off 视为关闭。"""
    raw = os.environ.get(name, "").strip().lower()
    return raw in {"0", "false", "no", "off"}


def _dump_interval() -> int:
    raw = os.environ.get("RCS_DIAG_DUMP_SEC", "").strip()
    if not raw:
        return _DEFAULT_DUMP_SEC
    try:
        value = int(raw)
    except ValueError:
        return _DEFAULT_DUMP_SEC
    return max(0, value)


def start() -> bool:
    """安装诊断设施（幂等）。返回是否真正启用；任何失败都静默降级。

    调用点：redact/cli.py 的 main() 开头 —— GUI 双击、CLI、web 三条入口
    都经过它，因此可随补丁送达已发行的 exe，无需重新打包。
    """
    global _STARTED, _ENABLED, _HEARTBEAT_PATH, _STACK_PATH, _ERROR_PATH
    global _TEE, _ORIG_STDERR, _STACK_FILE

    with _LOCK:
        if _STARTED:
            return _ENABLED
        _STARTED = True

        if _read_bool_off("RCS_DIAG"):
            _ENABLED = False
            return False
        _ENABLED = True

        try:
            d = _log_dir()
            os.makedirs(d, exist_ok=True)
            _HEARTBEAT_PATH = os.path.join(d, "运行心跳.txt")
            _STACK_PATH = os.path.join(d, "卡死堆栈.log")
            _ERROR_PATH = os.path.join(d, "诊断错误.log")
        except OSError:
            # 安装目录不可写（如只读介质）→ 全部降级，不影响脱敏。
            _ENABLED = False
            return False

        # ① stderr 落盘（tee 保留原流，不改运行语义）
        try:
            sink = open(_ERROR_PATH, "a", encoding="utf-8", errors="replace")
            original = sys.stderr
            if original is None:
                # 极端情形：未经 main._ensure_streams() 直接进入本模块。
                original = open(os.devnull, "w", encoding="utf-8", errors="replace")
            _ORIG_STDERR = original            # type: ignore[assignment]
            _TEE = _TeeStream(original, sink)  # type: ignore[arg-type]
            sys.stderr = _TEE                  # type: ignore[assignment]
        except (OSError, ValueError):
            _TEE = None
            _ORIG_STDERR = None

        # ② faulthandler：致命信号转储 + 定时全线程栈转储
        try:
            _STACK_FILE = open(_STACK_PATH, "a", encoding="utf-8", errors="replace")
            faulthandler.enable(file=_STACK_FILE, all_threads=True)
            interval = _dump_interval()
            if interval > 0:
                faulthandler.dump_traceback_later(
                    interval, repeat=True, file=_STACK_FILE
                )
        except (OSError, ValueError, RuntimeError):
            # 某些嵌入环境禁止注册信号处理器；此时仍有心跳与 stderr 兜底。
            pass
        # r358：atexit 注册必须独立——若与上同处一个 try，faulthandler 任一
        # 步骤抛错就会跳过注册，导致退出期 stderr tee 永久不恢复。
        try:
            atexit.register(_shutdown)
        except (RuntimeError, ValueError):
            pass

        beat(0, 0, "start")
        return True


def beat(done: int, total: int, phase: str = "progress") -> None:
    """写一行心跳（原子替换）。未启用时第一行即返回，不进热路径。

    Args:
        done: 已完成文件数（纯整数，非原文）。
        total: 总文件数（纯整数）。
        phase: 阶段枚举，非法值一律归一为 progress，防止夹带任意字符串。
    """
    if not _ENABLED or not _STARTED or _HEARTBEAT_PATH is None:
        return
    safe_phase = phase if phase in _ALLOWED_PHASES else "progress"
    line = "%.3f|%d|%d|%s\n" % (time.time(), int(done), int(total), safe_phase)
    # r358：tmp 名带线程 ident——同进程内多个 worker 线程若并发 beat，
    # 各写各的临时文件就不会互相覆盖（此前共用 pid 名会争用，os.replace
    # 失败被吞，丢心跳）。读方仍只看最终路径，os.replace 原子性不变。
    tmp = "%s.%d.%d.tmp" % (_HEARTBEAT_PATH, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8", errors="replace") as fh:
            fh.write(line)
            fh.flush()
        os.replace(tmp, _HEARTBEAT_PATH)
    except (OSError, ValueError):
        try:
            os.remove(tmp)
        except OSError:
            pass


def finish(done: int, total: int) -> None:
    """批处理正常收尾心跳，便于外部看门狗区分「结束」与「卡住」。"""
    beat(done, total, "done")


def status() -> dict:
    """返回当前诊断状态（供测试与 GUI 关于页只读查询，不含原文）。"""
    with _LOCK:
        return {
            "started": _STARTED,
            "enabled": _ENABLED,
            "heartbeat": _HEARTBEAT_PATH or "",
            "stack": _STACK_PATH or "",
            "error": _ERROR_PATH or "",
        }


def _shutdown() -> None:
    """进程退出时取消定时转储、恢复 stderr；栈文件交给 OS 回收。

    r358：不在这里 close _STACK_FILE——cancel_dump_traceback_later() 只取消
    后续调度，不保证正在进行的 dump 线程已写完。若在 cancel 后立刻 close，
    会与 dump 线程的写竞态，丢掉最后一次栈（而最后一次栈恰恰最可能记录了
    退出前的异常）。faulthandler 要求转储目标全程保持打开，模块级引用持有到
    进程结束即可，OS 会在进程退出时回收所有 fd。
    """
    global _TEE, _ORIG_STDERR
    try:
        faulthandler.cancel_dump_traceback_later()
    except (RuntimeError, ValueError):
        pass
    with _LOCK:
        if _TEE is not None:
            if _ORIG_STDERR is not None:
                sys.stderr = _ORIG_STDERR  # type: ignore[assignment]
            _TEE.close_sink()
            _TEE = None
            _ORIG_STDERR = None
    # 刻意不 close _STACK_FILE：保留模块级引用直到进程退出。
