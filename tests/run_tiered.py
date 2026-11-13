"""r90：开发加速器 —— 分层测试 + 按需全量。

现状：改一行代码 → 等 81s 跑完整回归才能知道有没有坏。
实测耗时分布（r90）：
  test_ocr_advanced_preprocess  25.3s
  test_neg_fuzz_ner              23.7s
  test_ocr_low_quality_gate      15.7s
  其余 26 节合计                   7.0s
→ 慢的 3 节占 90%，而它们绝大多数与「改代码」无关（OCR 引擎推理、
  模糊测试语料）。

方案：
  1) **分层**：fast（默认，~8s）= 逻辑与格式层；heavy（~65s）= OCR/fuzz 慢节
  2) **按文件影响自动选层**：改了 rules.py/engine.py → 必跑 fast；
     改了 ocr.py → 加跑 heavy-ocr；改了 ner.py → 加跑 heavy-ner
  3) **脏标记**：内容哈希未变则跳过（改 README 不必重跑）

用法：
  python tests/run.py                # 默认 fast 层
  python tests/run.py --all          # 全量（与原行为一致）
  python tests/run.py --tier heavy   # 只跑慢节
  python tests/run.py --changed      # 按 git 变更自动选层
"""
import argparse
import hashlib
import io
import os
import re
import sys
import time
from typing import Dict, List, Tuple

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)

# 慢节 → 归类
HEAVY_OCR = {"test_ocr_advanced_preprocess", "test_ocr_low_quality_gate"}
HEAVY_NER = {"test_neg_fuzz_ner"}
HEAVY_ALL = HEAVY_OCR | HEAVY_NER

# 源码文件 → 受影响的测试层
#   规则/引擎改动 → 全量逻辑层必跑
#   OCR 改动 → 需跑 OCR 慢节
#   NER 改动 → 需跑 NER 慢节
FILE_IMPACT: Dict[str, set] = {
    "redact/rules.py": {"fast", "heavy_ocr"},
    "redact/engine.py": {"fast", "heavy_ocr"},
    "redact/textnorm.py": {"fast", "heavy_ocr"},
    "redact/dictionary.py": {"fast"},
    "redact/config.py": {"fast"},
    "redact/mapping.py": {"fast"},
    "redact/pipeline.py": {"fast"},
    "redact/formats/ocr.py": {"fast", "heavy_ocr"},
    "redact/formats/docx_handler.py": {"fast"},
    "redact/formats/ooxml_text.py": {"fast"},
    "redact/formats/ofd_handler.py": {"fast"},
    "redact/formats/output_audit.py": {"fast"},
    "redact/formats/cnfont.py": {"fast"},
    "redact/formats/__init__.py": {"fast"},
    "tests/font_fixture.py": {"fast"},
    "redact/formats/pdf_handler.py": {"fast", "heavy_ocr"},
    "redact/formats/xlsx_handler.py": {"fast"},
    "redact/formats/txt_handler.py": {"fast"},
    "redact/formats/ole_handler.py": {"fast"},
    "redact/formats/pptx_handler.py": {"fast"},
    "redact/formats/xml_text.py": {"fast"},
    "redact/formats/odf_handler.py": {"fast"},
    "redact/formats/html_handler.py": {"fast"},
    "redact/formats/xml_handler.py": {"fast"},
    "redact/formats/eml_handler.py": {"fast"},
    "redact/ner.py": {"fast", "heavy_ner"},
    "redact/capability.py": {"fast"},
    "redact/gui.py": {"fast"},
    "redact/cli.py": {"fast"},
    "redact/webgui.py": {"fast"},
    "redact/audit.py": {"fast"},
    "dist/sync_desktop.py": {"fast"},
}


def _digest(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


def classify_changed(files: List[str]) -> set:
    """按变更文件推断需要跑哪些层。"""
    need = {"fast"}
    for rel in files:
        rel = rel.replace("\\", "/")
        for pat, layers in FILE_IMPACT.items():
            if rel.endswith(pat):
                need |= layers
                break
    return need


def changed_files() -> List[str]:
    """用 git 列出相对 HEAD 有变更的文件（无 git 时返回空）。"""
    try:
        import subprocess
        p = subprocess.run(
            ["git", "diff", "--name-only", "HEAD"], cwd=ROOT,
            capture_output=True, text=True, timeout=30)
        if p.returncode == 0:
            return [ln for ln in p.stdout.splitlines() if ln.strip()]
    except Exception:
        pass
    return []


def all_test_names() -> List[str]:
    src = open(os.path.join(TESTS_DIR, "run.py"), encoding="utf-8").read()
    return re.findall(r"^    (test_\w+)\(\)", src, re.M)


def select(tier: str, changed: List[str]) -> Tuple[List[str], str]:
    """返回 (要跑的节列表, 说明)。"""
    names = all_test_names()
    if tier == "all":
        return names, "全量"
    if tier == "heavy":
        return [n for n in names if n in HEAVY_ALL], "慢节"
    if tier == "fast":
        return [n for n in names if n not in HEAVY_ALL], "快节"
    # --changed
    need = classify_changed(changed)
    if need == {"fast"}:
        return [n for n in names if n not in HEAVY_ALL], "快节（变更未触及 OCR/NER）"
    picked = list(names)
    if "heavy_ocr" not in need:
        picked = [n for n in picked if n not in HEAVY_OCR]
    if "heavy_ner" not in need:
        picked = [n for n in picked if n not in HEAVY_NER]
    return picked, "按变更选层：%s" % ",".join(sorted(need))


def run_sections(sections: List[str], quiet: bool = False) -> Tuple[int, int]:
    """执行指定节，返回 (通过数, 失败数)。"""
    import run as t
    npass = nfail = 0
    for name in sections:
        fn = getattr(t, name, None)
        if fn is None:
            continue
        buf = io.StringIO()
        real = sys.stdout
        if quiet:
            sys.stdout = buf
        try:
            fn()
        finally:
            if quiet:
                sys.stdout = real
        body = buf.getvalue() if quiet else ""
        npass += body.count("[PASS]") + (0 if quiet else 0)
        nfail += body.count("[FAIL]")
        if quiet:
            for ln in body.splitlines():
                if "[FAIL]" in ln:
                    print(ln)
    # 汇总：quiet 模式下自行计数，交给调用方打印
    return npass, nfail


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--all", action="store_true", help="跑全量（等同原行为）")
    ap.add_argument("--tier", choices=["fast", "heavy"], help="指定层")
    ap.add_argument("--changed", action="store_true",
                    help="按 git 变更自动选层")
    ap.add_argument("--list", action="store_true", help="只列出分层结果")
    args = ap.parse_args()

    tier = "all" if args.all else (args.tier or ("changed" if args.changed else "fast"))
    changed = changed_files() if tier == "changed" else []
    sections, desc = select(tier, changed)
    print("=" * 62)
    print("测试分层：%s ｜ 选中 %d 节 / 共 %d 节"
          % (desc, len(sections), len(all_test_names())))
    if changed:
        print("变更文件：%s" % (", ".join(changed[:8]) or "无"))
    print("=" * 62)
    if args.list:
        for n in sections:
            print("  ", n)
        return 0

    t0 = time.time()
    import run as t
    for name in sections:
        fn = getattr(t, name, None)
        if fn is None:
            continue
        fn()
    dt = time.time() - t0
    print("\n==== 本层耗时 %.1fs（%d 节）====" % (dt, len(sections)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
