#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""输出中文硬约束 · 扫描器 / 守护。

硬约束
------
**所有端（桌面 GUI / 网页端 / 安卓 / 小程序 / CLI）所有用户可见输出必须用中文。**

「用户可见输出」= 人会读到的文本：
  * Python：传给 logger / log / _log / print / setText / setPlainText /
    setStatusText / setToolTip / setPlaceholderText / setWindowTitle /
    QMessageBox.* 的字符串，以及写进「用户可见命名」的变量；
  * webgui.py：内嵌 HTML 模板的文本节点 + JS 写入 DOM 的字符串；
  * CLI：argparse 的全部框架文本（usage / 位置参数 / 可选参数 / 各类报错）。

「必须中文」= 去掉白名单技术标识符后仍残留英文单词。
白名单只放**跨语言通用、不是自然语言**的标识（NER / ONNX / PDF / SHA256 …）。

不误伤的口径（这些不是「给人读的输出」）：
  * 纯标识符/枚举值（off、auto、onnx、keep…）——内部数据值；
  * `__XXX__` 模板占位符；
  * HTML 标签与实体（<span…>、&nbsp;）；
  * CSS / 选择器 / 属性名。

用法：
  python tests/zh_guard.py            # 打印违规清单 + 计数
  python tests/zh_guard.py --quiet    # 只出计数
"""
from __future__ import annotations

import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REDACT = os.path.join(ROOT, "redact")

# ------------------------------------------------------------------ 白名单

TECH_TOKENS = [
    "ONNX", "NER", "OCR", "PDF", "DOCX", "DOC", "XLSX", "XLS", "PPTX", "PPT",
    "OFD", "CSV", "HTML", "RTF", "EML", "XML", "SVG", "GIF", "JSON", "YAML",
    "SHA256", "SHA1", "MD5", "HTTP", "HTTPS", "URL", "URI", "API", "CLI",
    "GUI", "CPU", "GPU", "RAM", "USB", "UTF8", "UTF-8", "GB", "MB", "KB",
    "TB", "ID", "IP", "TLS", "SSL", "WSL", "PySide6", "PyInstaller",
    "Pillow", "pypdf", "onnxruntime", "rapidocr", "thulac", "PyPA", "CVE",
    "PIP", "PDFium", "P0", "P1", "P2", "Windows", "Linux", "macOS",
    "Android", "iOS", "WebView", "Qt", "OOXML", "VML", "BMP", "TIFF",
    "WEBP", "MP4", "PySide", "Zipline", "TOML", "INI", "TSV", "PyPA",
]

OUTPUT_CALLS = {
    "logger", "log", "_log", "_review_log", "print", "setText", "setPlainText",
    "setStatusText", "setToolTip", "setPlaceholderText", "setWindowTitle",
    "setLabelText", "setHtml", "information", "warning", "critical",
    "question", "setBuddy", "setPlaceholder", "title", "_send",
}

USER_NAME_HINT = re.compile(
    r"(msg|text|label|title|hint|status|desc|note|tip|caption|warn|err|"
    r"reason|summary|detail|comment|placeholder|help)", re.I)

CJK = re.compile(r"[一-鿿]")
ASCII_LETTER = re.compile(r"[A-Za-z]")
IDENT_ONLY = re.compile(r"^[A-Za-z0-9_.\-]+$")          # 纯标识符/枚举值
PLACEHOLDER = re.compile(r"^__[A-Z0-9_]+__$")           # __XXX__ 模板占位符
HTML_TAG = re.compile(r"^<[^>]+>$")                      # HTML 标签
HTML_ENTITY = re.compile(r"^&[a-z]+;$")                  # &nbsp; 等实体

# argparse 框架自带的英文（硬约束：必须全部中文化）
ARGPARSE_EN = [
    "usage:", "positional arguments:", "options:", "optional arguments:",
    "show this help message and exit",
    "the following arguments are required:", "unrecognized arguments:",
    "invalid choice:", "expected one argument", "ambiguous option:",
    "error:",
]


def _strip_tech(s: str) -> str:
    for tok in TECH_TOKENS:
        s = re.sub(re.escape(tok), " ", s)
    s = re.sub(r"[A-Za-z]:\\[^\s\"']*", " ", s)
    s = re.sub(r"\bhttps?://\S+", " ", s)
    s = re.sub(r"\b[\w./\\-]*\.(py|md|json|zip|txt|html|exe|docx|xlsx|pdf)\b",
               " ", s, flags=re.I)
    s = re.sub(r"\b[0-9a-f]{8,}\b", " ", s, flags=re.I)
    s = re.sub(r"\bv?\d+(\.\d+)*\b", " ", s)
    s = re.sub(r"[%{}\[\]<>|*_=~^#$@\\/`]+", " ", s)
    return s


def _is_english(s: str) -> bool:
    """去掉技术成分后是否仍残留英文单词。"""
    rest = _strip_tech(s)
    return bool(re.findall(r"[A-Za-z]{2,}", rest))


def _is_not_output_text(s: str) -> bool:
    """判定是否「不是给人读的输出」（内部值/占位符/标签/实体）。"""
    v = s.strip()
    if not v:
        return True
    if PLACEHOLDER.match(v):
        return True
    if HTML_TAG.match(v):
        return True
    # 去掉 HTML 实体后若只剩符号（&nbsp;·&nbsp; 之类）→ 非文本
    bare = re.sub(r"&[a-zA-Z]+;", "", v)
    if bare and not ASCII_LETTER.search(bare) and not CJK.search(bare):
        return True
    if HTML_ENTITY.match(v):
        return True
    # HTTP 头值（text/html; charset=utf-8 等）是协议字段，非用户可见文案。
    if re.match(r"^[a-z]+/[a-z0-9.+-]+(;\s*[a-z]+\s*=\s*[a-z0-9-]+)*$", v):
        return True
    # CSS 声明串（color:#8b98ab;font-size:11px;）是样式而非文案——r436 样式
    # 常量化后模块级赋值被 assign 规则误报；全小写属性名+无空格判定。
    parts = [p.strip() for p in v.split(";") if p.strip()]
    if parts and all(re.match(r"^[a-z-]+:[^:;]+$", p) for p in parts):
        return True
    # 纯标识符（下拉框内部取值、级别常量、决策枚举）
    if IDENT_ONLY.match(v) and " " not in v and not CJK.search(v):
        return True
    return False


def scan_py(path: str) -> list:
    out = []
    try:
        src = open(path, encoding="utf-8").read()
        tree = ast.parse(src)
    except Exception as exc:
        return [(0, f"<parse error: {exc}>", "PARSE")]

    def check(node, kind):
        val = None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
        elif isinstance(node, ast.Constant) and isinstance(node.value, bytes):
            # b'{"ok":false,"error":"..."}' —— API 返回体同样面向用户
            try:
                val = node.value.decode("utf-8")
            except UnicodeDecodeError:
                return
        if val is None:
            return
        if not val.strip() or not ASCII_LETTER.search(val):
            return
        if CJK.search(val):
            return
        if _is_not_output_text(val):
            return
        if _is_english(val):
            out.append((node.lineno, val.strip()[:120], kind))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            fname = f.attr if isinstance(f, ast.Attribute) else (
                f.id if isinstance(f, ast.Name) else "")
            if fname in OUTPUT_CALLS:
                for a in list(node.args) + [k.value for k in node.keywords]:
                    check(a, f"call:{fname}")
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                name = t.id if isinstance(t, ast.Name) else ""
                if name and USER_NAME_HINT.search(name):
                    check(node.value, f"assign:{name}")
        elif isinstance(node, ast.Dict):
            # {"ok": False, "error": "..."} —— 直接面向用户的错误文案
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == "error":
                    check(v, "dict:error")
    return out


def _page_template(path: str) -> str:
    """取 webgui.py 内嵌 HTML 模板（PAGE = r\"\"\"...\"\"\"）文本。"""
    src = open(path, encoding="utf-8").read()
    m = re.search(r'PAGE\s*=\s*r?"""(.*?)"""', src, flags=re.S)
    return m.group(1) if m else ""


def scan_webgui(path: str) -> list:
    out = []
    page = _page_template(path)
    if not page:
        return out
    # 1) HTML 文本节点（先剔掉 <style>/<script>，否则 CSS/JS 语法会被当文本）
    html_only = re.sub(r"<style\b.*?</style>", " ", page, flags=re.S | re.I)
    html_only = re.sub(r"<script\b.*?</script>", " ", html_only, flags=re.S | re.I)
    for m in re.finditer(r">([^<>]{2,300})<", html_only):
        val = m.group(1).strip()
        line = html_only[:m.start()].count("\n") + 42
        if not val or not ASCII_LETTER.search(val) or CJK.search(val):
            continue
        if re.match(r"^[\w-]+\s*=", val):
            continue
        if _is_not_output_text(val):
            continue
        if _is_english(val):
            out.append((line, val[:120], "web-text"))
    # 2) JS 写入 DOM 的字符串
    js = "\n".join(re.findall(r"<script\b.*?>(.*?)</script>", page, flags=re.S | re.I))
    pats = [
        r"\.textContent\s*=\s*'((?:[^'\\\n]|\\.)*)'",
        r"\.textContent\s*=\s*\"((?:[^\"\\\n]|\\.)*)\"",
        r"\.innerHTML\s*=\s*'((?:[^'\\\n]|\\.)*)'",
        r"\.innerHTML\s*=\s*\"((?:[^\"\\\n]|\\.)*)\"",
        r"\.value\s*=\s*'((?:[^'\\\n]|\\.)*)'",
        r"\.value\s*=\s*\"((?:[^\"\\\n]|\\.)*)\"",
        r"htmlEscape\('((?:[^'\\\n]|\\.)*)'",
        r"htmlEscape\(\"((?:[^\"\\\n]|\\.)*)\"",
    ]
    for pat in pats:
        for m in re.finditer(pat, js):
            val = m.group(1)
            if not val.strip() or not ASCII_LETTER.search(val) or CJK.search(val):
                continue
            if _is_not_output_text(val):
                continue
            if _is_english(val):
                out.append((js[:m.start()].count("\n") + 42, val.strip()[:120],
                            "web-js"))
    return out


def scan_argparse() -> list:
    """CLI argparse 框架文本必须全中文（含 --help 与报错）。"""
    out = []
    try:
        sys.path.insert(0, ROOT)
        from redact.cli import build_parser
        parser = build_parser()
    except Exception as exc:
        return [(0, f"<import error: {exc}>", "ARGPARSE")]
    texts = {"--help": parser.format_help()}
    for act in parser._subparsers._group_actions if parser._subparsers else []:
        for name, sp in act.choices.items():
            texts[f"{name} --help"] = sp.format_help()
    for label, text in texts.items():
        for en in ARGPARSE_EN:
            if en in text:
                out.append((0, f"[{label}] 仍含英文框架文本：{en}", "ARGPARSE"))
    # r359：error() 的默认英文报错永不出现在 --help 文本里——必须实测
    # parse_args 的失败路径，否则 ARGPARSE_EN 里那批报错词是死规则。
    import contextlib
    import io as _io
    err_cases = [
        ["redact"],                       # 缺必填 -i
        ["redact", "-i", "x", "--strategy", "bogus"],   # invalid choice
        ["redact", "-i", "x", "--pdf-dpi", "abc"],      # invalid int value
        ["bogus"],                        # 未知子命令
        ["redact", "-i", "x", "--mask-keep-head"],      # expected one argument
    ]
    for argv in err_cases:
        buf = _io.StringIO()
        try:
            with contextlib.redirect_stderr(buf):
                parser.parse_args(argv)
        except SystemExit:
            pass
        except Exception:
            continue
        err_text = buf.getvalue()
        for en in ARGPARSE_EN:
            if en in err_text:
                out.append((0, f"[argv={argv}] 报错仍含英文：{en}", "ARGPARSE"))
    return out


def scan_all() -> list:
    total = []
    for dp, _d, fs in os.walk(REDACT):
        for fn in sorted(fs):
            if not fn.endswith(".py"):
                continue
            p = os.path.join(dp, fn)
            rel = os.path.relpath(p, ROOT)
            # r359：webgui.py 的 Python 后端（_send 的 JSON error 等）与
            # PAGE 前端模板是两套独立可见文本，必须都扫（此前只扫前端，
            # 8 处英文 error 串长期漏检）。
            hits = scan_webgui(p) if fn == "webgui.py" else []
            hits = list(hits) + scan_py(p)
            for ln, txt, kind in hits:
                total.append((rel, ln, txt, kind))
    total.extend(("redact/cli.py", ln, txt, kind)
                 for ln, txt, kind in scan_argparse())
    return total


def main() -> int:
    quiet = "--quiet" in sys.argv
    total = scan_all()
    if not quiet:
        by_file = {}
        for rel, ln, txt, kind in total:
            by_file.setdefault(rel, []).append((ln, txt, kind))
        for rel in sorted(by_file):
            print(f"\n=== {rel}  ({len(by_file[rel])} 处) ===")
            for ln, txt, kind in sorted(by_file[rel])[:200]:
                print(f"  L{ln:<5} [{kind}]  {txt}")
    print(f"\n合计违规：{len(total)} 处，涉及 {len({t[0] for t in total})} 个文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
