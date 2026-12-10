#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自我迭代⑤：测试门禁。全量 tests / 变异探针 / e2e digest 三关。

任一关不过 → result.json 记 FAIL，不推进下一轮。e2e digest 变化须人工确认
是预期改动后更新基线（本脚本只报告，不自动改基线）。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "self_improve" / "runs"
_VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
# 环境重置后本机无 .venv（依赖装在系统 Python），硬编码路径致门禁
# FileNotFoundError；有 .venv 仍优先用它（ZJL 环境行为不变），否则回退
# 当前解释器。纯向后兼容 fallback，不改变有 venv 环境的执行路径。
PY = _VENV_PY if _VENV_PY.is_file() else Path(sys.executable)


def _run(cmd: list[str], timeout: int = 900) -> tuple[int, str]:
    """跑子进程，返回 (rc, 合并输出尾部)。"""
    p = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace",
                       cwd=str(ROOT), timeout=timeout)
    return p.returncode, (p.stdout or "")[-2000:] + (p.stderr or "")[-500:]


def verify(round_no: int, fast: bool = False) -> dict[str, Any]:
    """执行测试门禁，返回 result dict。

    Args:
        round_no: 轮次号
        fast: True=只跑快层（--tier=fast）。2026-11-22 用户「减少全量回归」
            铁律：纯迭代工具链改动（产品代码零改）时只跑快层；有产品代码
            改动仍须全量。默认 False 保持全量门禁不变。

    Returns:
        result dict，含三关 rc 与摘要、总判定 pass/fail
    """
    checks: dict[str, Any] = {}

    def _full_tests() -> tuple[int, str]:
        cmd = [str(PY), "tests/run.py"] + (["--tier=fast"] if fast else [])
        rc_, out_ = _run(cmd)
        return rc_, out_

    rc, out = _full_tests()
    m = re.search(r"(\d+) 通过 / (\d+) 失败 / (\d+) 跳过", out)
    fail_count = int(m.group(2)) if m else -1
    # 首轮实证：全量测试存在偶发 1 FAIL（已知 test_r119 随机性），重跑即消失。
    # 门禁不能靠单次结果判死——对偶发失败复核一次，两次都失败才算真回归。
    retried = False
    if fail_count > 0:
        retried = True
        rc, out = _full_tests()
        m = re.search(r"(\d+) 通过 / (\d+) 失败 / (\d+) 跳过", out)
    fail_lines = [ln.strip() for ln in out.splitlines() if "[FAIL]" in ln]
    checks["full_tests"] = {"rc": rc,
                            "pass": int(m.group(1)) if m else -1,
                            "fail": int(m.group(2)) if m else -1,
                            "fail_names": fail_lines[:10],
                            "retried": retried}

    rc2, out2 = _run([str(PY), "tests/mutation_probe.py"], timeout=300)
    # 只数「行尾」的判定词；汇总行形如 "KILLED 9 / SURVIVED 0" 若用裸
    # findall 会把汇总行里的 "SURVIVED" 也计一次，造成假阳性存活。
    killed = len(re.findall(r"KILLED\s*$", out2, re.M))
    survived = len(re.findall(r"SURVIVED\s*$", out2, re.M))
    checks["mutation"] = {"rc": rc2, "killed": killed, "survived": survived}

    rc3, out3 = _run([str(PY), "dist/_r109_e2e_check.py"], timeout=300)
    dm = re.search(r"默认链路\s+产物 SHA256:\s*([0-9a-f]{8})", out3)
    checks["e2e"] = {"rc": rc3, "digest": dm.group(1) if dm else "?"}

    overall = (checks["full_tests"]["rc"] == 0
               and checks["full_tests"]["fail"] == 0
               and checks["mutation"]["survived"] == 0
               and checks["e2e"]["rc"] == 0)
    result = {"round": round_no, "checks": checks,
              "tier": "fast" if fast else "full",
              "overall": "PASS" if overall else "FAIL"}
    rdir = RUNS / f"r{round_no:03d}"
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> int:
    """CLI 入口。

    Returns:
        0 三关全过 / 1 有关卡失败
    """
    ap = argparse.ArgumentParser(description="自我迭代⑤：测试门禁")
    ap.add_argument("--round", type=int, required=True)
    ap.add_argument("--fast", action="store_true",
                    help="只跑快层（纯迭代工具链改动、产品零改时用；有产品改动必须全量）")
    args = ap.parse_args()
    r = verify(args.round, fast=args.fast)
    c = r["checks"]
    print(f"[{'PASS' if r['overall']=='PASS' else 'FAIL'}] 第 {args.round} 轮门禁："
          f"全量 {c['full_tests']['pass']}/{c['full_tests']['fail']} | "
          f"变异 {c['mutation']['killed']}K/{c['mutation']['survived']}S | "
          f"e2e {c['e2e']['digest']}")
    return 0 if r["overall"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
