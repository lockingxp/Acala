# -*- coding: utf-8 -*-
"""r534：Windows 防火墙联网管控（GUI「禁止本项目联网」按钮的后端）。

完全离线是产品铁律：本模块提供「用 Windows 防火墙出站规则阻止本程序
联网」的系统级兜底——比代码自律更强，用户可一键开关、可在防火墙控制
面板核验与撤销。

规则名固定：不动脱敏_禁止联网（查询/删除/控制面板里都用它）。
实现：netsh advfirewall；无管理员权限时经 ShellExecuteW runas 触发 UAC，
提权命令写 UTF-8 BOM 的临时 ps1（PowerShell 5.1 无 BOM 会按 GBK 读中文）。
"""
import ctypes
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RULE_NAME = "不动脱敏_禁止联网"
_ELEVATE_TIMEOUT_S = 30


def exe_path() -> "str | None":
    """本程序 exe 绝对路径；非冻结（开发模式）返回 None。"""
    if getattr(sys, "frozen", False):
        return sys.executable
    return None


def rule_exists() -> bool:
    """查询出站阻止规则是否已存在（show 查询不需要管理员权限）。"""
    try:
        r = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             "name=%s" % RULE_NAME],
            capture_output=True, text=True, encoding="gbk",
            errors="replace", timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and RULE_NAME in (r.stdout or "")


def netsh_args(action: str, exe: "str | None") -> list:
    """构造 netsh 参数列表（action: add / delete）。"""
    if action == "add":
        return ["netsh", "advfirewall", "firewall", "add", "rule",
                "name=%s" % RULE_NAME, "dir=out", "action=block",
                "program=%s" % (exe or ""), "enable=yes", "profile=any"]
    return ["netsh", "advfirewall", "firewall", "delete", "rule",
            "name=%s" % RULE_NAME]


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run_elevated(args: list, expect: bool) -> "tuple[bool, str]":
    """经 UAC 提权执行 netsh 参数列表，轮询规则达到 expect 状态。

    返回 (是否成功, 用户可见中文消息)。
    """
    # UTF-8 BOM：PowerShell 5.1 对无 BOM 文件按系统 ANSI（GBK）解码，
    # 中文规则名会乱码导致规则名错位。
    # r537 审计：program= 值含空格（C:\Program Files\... 安装路径）时
    # PowerShell 按空格拆 token，netsh 会把路径截断——双引号包裹该值
    # （PowerShell 剥引号后 netsh argv 收到完整单元素；Windows 路径
    # 禁含 " 字符，无转义面）。
    quoted = []
    for a in args:
        if a.startswith("program=") and " " in a[len("program="):]:
            quoted.append('program="%s"' % a[len("program="):])
        else:
            quoted.append(a)
    # r933 安全修正：临时 ps1 改 mkstemp 独占创建（随机名+属主受限 ACL）。
    # 旧实现固定名 _budong_fw.ps1 写默认权限——提权瞬间可被同机其他用户
    # 预建/替换（TOCTOU），提权 PowerShell 会执行攻击者内容；且执行后不
    # 清理，残留可预测路径。mkstemp 排他创建消抢占面，finally 兜底删除。
    fd, _tmpname = tempfile.mkstemp(prefix="_budong_fw_", suffix=".ps1")
    ps1 = Path(_tmpname)
    with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as _fh:
        _fh.write(" ".join(quoted) + "\r\n")
    try:
        ret = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", "powershell.exe",
            '-NoProfile -ExecutionPolicy Bypass -File "%s"' % ps1,
            None, 0)  # SW_HIDE
        if ret <= 32:
            return False, ("未获得管理员权限（UAC 被取消或被系统策略"
                           "禁止），防火墙规则未修改。")
    except Exception as exc:
        return False, "提权启动失败：%s" % exc
    try:
        deadline = time.time() + _ELEVATE_TIMEOUT_S
        while time.time() < deadline:
            if rule_exists() == expect:
                return True, ("防火墙规则已生效。" if expect
                              else "防火墙规则已删除，联网恢复。")
            time.sleep(1)
        return False, ("已发起提权请求但 %d 秒内未检测到规则%s，"
                       "请确认 UAC 弹窗是否已确认。"
                       % (_ELEVATE_TIMEOUT_S, "生效" if expect else "删除"))
    finally:
        try:
            ps1.unlink()
        except OSError:
            pass


def block() -> "tuple[bool, str]":
    """添加出站阻止规则（禁止本 exe 联网）。返回 (ok, 中文消息)。"""
    exe = exe_path()
    if not exe:
        return False, "当前是开发模式（非 exe 运行），不适用防火墙管控。"
    if rule_exists():
        return True, "规则已存在，无需重复添加。"
    args = netsh_args("add", exe)
    if _is_admin():
        try:
            r = subprocess.run(args, capture_output=True, text=True,
                               encoding="gbk", errors="replace", timeout=30)
            if r.returncode == 0 and rule_exists():
                return True, "防火墙规则已生效。"
            return False, "netsh 执行失败：%s" % (
                (r.stderr or r.stdout or "")[-200:])
        except Exception as exc:
            return False, "netsh 执行异常：%s" % exc
    return _run_elevated(args, expect=True)


def unblock() -> "tuple[bool, str]":
    """删除出站阻止规则（恢复联网）。返回 (ok, 中文消息)。"""
    if not rule_exists():
        return True, "规则不存在，无需删除。"
    args = netsh_args("delete", None)
    if _is_admin():
        try:
            r = subprocess.run(args, capture_output=True, text=True,
                               encoding="gbk", errors="replace", timeout=30)
            if r.returncode == 0 and not rule_exists():
                return True, "防火墙规则已删除，联网恢复。"
            return False, "netsh 执行失败：%s" % (
                (r.stderr or r.stdout or "")[-200:])
        except Exception as exc:
            return False, "netsh 执行异常：%s" % exc
    return _run_elevated(args, expect=False)
