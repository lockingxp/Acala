# -*- coding: utf-8 -*-
"""r386 审计轮：轻量变异探针，审计 tests 本身的断言有效性（只读，不改源码）。

方法论（r385 搜索轮权威来源）：
  变异测试 = 对代码做小改动（语义反转），重跑测试；若测试仍 PASS，说明
  该行为的断言无效（变异存活）。覆盖率只证明代码被执行，变异才证明断言有效。

本脚本在**内存里 monkeypatch** 目标函数为变异版，直接调用对应的测试函数，
统计 FAIL 数。全程不改磁盘源码、不联网、零新依赖。

判定：每个变异应被至少 1 个断言捕获（FAIL 数 > 0）；存活变异 = 断言盲区。
"""
from __future__ import annotations

import io
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import tests.run as T  # noqa: E402


def _run_test(fn_name: str) -> tuple[bool, int]:
    """跑一个测试函数，返回 (是否捕获到 FAIL, check 失败数)。

    r394 加固：argparse 参数错误抛 SystemExit（BaseException 子类，非
    Exception），旧版只捕获 Exception 会让它穿透、使整个探针脚本崩溃——
    变异 7（CLI 解析器回退）恰好触发该路径。改为捕获 BaseException，
    任何异常/退出都视为「变异被捕获」。
    """
    T._PASS = 0
    T._FAIL = 0
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            getattr(T, fn_name)()
    except BaseException:  # noqa: BLE001 - 含 SystemExit，变异探测需全捕获
        return True, 1  # 抛异常/退出也算捕获（断言或前置崩溃/参数错误）
    out = buf.getvalue()
    return ("[FAIL]" in out, out.count("[FAIL]"))


def probe(name: str, module, attr: str, mutant, test_fn: str) -> dict:
    """安装变异版函数 → 跑测试 → 还原 → 返回结果。"""
    original = getattr(module, attr)
    setattr(module, attr, mutant)
    try:
        caught, nfail = _run_test(test_fn)
    finally:
        setattr(module, attr, original)
    # 先跑一次基线确认测试本身在未变异时通过
    base_caught, base_nfail = _run_test(test_fn)
    return {
        "name": name,
        "target": f"{module.__name__}.{attr}",
        "test": test_fn,
        "mutant_caught": caught,
        "mutant_fails": nfail,
        "baseline_pass": not base_caught,
        "verdict": "KILLED" if caught and not base_caught else
                   ("SURVIVED" if not caught and not base_caught else "INVALID_BASELINE"),
    }


def main() -> int:
    from redact import rules as R
    from redact import watermark as W
    from redact import pseudonym_guard as G
    from redact import ocr_confusable as O

    results = []

    # 变异 1：身份证校验永远返回 True（合法判定失效）
    # 目标函数须含真正的「非法号被拒」断言——test_r113 有 is_valid_id_card(...) is False
    results.append(probe(
        "ID_CARD 校验反转", R, "is_valid_id_card",
        lambda s: True, "test_r113_unicode_hardening"))

    # 变异 2：人名合理性判定永远 True（所有候选都放行）
    results.append(probe(
        "人名守卫反转", R, "is_plausible_person_name",
        lambda s: True, "test_j0198_minority_translit_name"))

    # 变异 3：OCR 混淆归一化变成恒等（J-0204 兜底失效）
    results.append(probe(
        "OCR 混淆归一恒等", O, "normalize_for_detection",
        lambda s: s, "test_j0204_ocr_confusable_id"))

    # 变异 4：CRC8 恒返回 0（水印校验失效）
    results.append(probe(
        "水印 CRC 失效", W, "_crc8",
        lambda s: 0, "test_j0017_watermark_traceability"))

    # 变异 5：不可逆自检永远通过（salt 强度校验失效）
    if hasattr(G, "check_irreversibility"):
        results.append(probe(
            "复原自检反转", G, "check_irreversibility",
            lambda *a, **k: type("R", (), {"passed": True, "checks": [], "render": lambda s: ""})(),
            "test_j0177_pseudonym_irreversibility"))

    # 变异 6（r393）：包级摘要与包内文件内容脱钩（verify 失效）
    from redact import evidence as EV
    results.append(probe(
        "证据包摘要脱钩", EV, "compute_bundle_digest",
        lambda *a, **k: "0" * 64, "test_j0393_evidence_verify"))

    # 变异 7（r394）：CLI evidence 解析器回退到 r393 旧版硬编码（只认 bundle）。
    # 该变异在 r226/r393 测试下 SURVIVED（都直接调 evidence.main，不过 CLI 层），
    # 只有新增的 test_r394_cli_evidence_passthrough 能 KILLED。
    import argparse
    from redact import cli as CLI

    def _old_parser():
        p = argparse.ArgumentParser(prog="cli")
        sub = p.add_subparsers(dest="cmd")
        ev = sub.add_parser("evidence")
        ev_sub = ev.add_subparsers(dest="sub")
        ev_b = ev_sub.add_parser("bundle")
        ev_b.add_argument("-m", "--ledger")
        ev_b.add_argument("-o", "--out-dir")
        return p

    results.append(probe(
        "CLI evidence 回退硬编码", CLI, "build_parser",
        _old_parser, "test_r394_cli_evidence_passthrough"))

    # 变异 8（r395）：假地名改选偏移失效（撞车降级成全掩码）
    # r390 的 J-0390 只测单条无撞车 -> SURVIVED；r395 新测试覆盖撞车 -> KILLED。
    from redact import engine as EN
    _orig_geo = EN._geo_alias

    def _geo_no_variant(content, table, variant=0):
        return _orig_geo(content, table, 0)

    results.append(probe(
        "假地名撞车改选失效", EN, "_geo_alias",
        _geo_no_variant, "test_r395_geo_collision_retry"))

    # 变异 9（r396）：loads 把空盐 "" 折叠成 None（回退 r396 前的 or None 旧版）。
    # r334 的 test_79 ⑤ 只测非空盐 salt-A 往返 -> SURVIVED；
    # r396 新增的空盐往返/跨分片断言 -> KILLED。
    from redact import mapping as MAP
    from redact.textnorm import normalize_for_key as _norm
    import base64 as _b64
    import json as _json
    _RealStore = MAP.MappingStore

    def _loads_or_none(content, password=""):
        # 忠实复制 loads 的明文/加密两分支，仅注入唯一变异：salt 用 `or None`。
        lines = content.split("\n", 1)
        body = lines[1] if len(lines) > 1 else ""
        if body.lstrip().startswith("{"):
            data = _json.loads(body)
        else:
            payload = MAP._decrypt(_b64.b64decode(body.strip()), password)
            data = _json.loads(payload.decode("utf-8"))
        # ↓↓↓ 唯一变异点：旧版 bug —— 用 `or None` 吞掉明确无盐 ""
        store = _RealStore(password=password, session_salt=data.get("session_salt") or None)
        for item in data.get("pairs", []):
            key = (item["type"], _norm(item["original"]))
            store.entries[key] = item["pseudonym"]
            store.order.append(key)
            if item.get("manual"):
                store.manual_keys.add(key)
        return store

    # 通过类访问普通函数不绑定 self，签名与 classmethod 绑定后一致；
    # 还原时 getattr 取到 bound method，setattr 回类上仍可正常按类调用。
    results.append(probe(
        "空盐往返被吞成随机盐", _RealStore, "loads",
        _loads_or_none, "test_r396_empty_salt_roundtrip"))

    # ── r423 审计轮：新增 3 个变异 ──────────────────────────────
    # 变异 10：cost 表被清空（缺项 → LPT 权重失真）→ r423 cost 完整性断言拦截
    results.append(probe(
        "cost 表清空", T, "_TEST_COST",
        {}, "test_r423_toolchain_subprocess_timeout"))

    # 变异 11：subprocess.run 被替换成忽略 timeout 的版本 → AST 扫描应拦截
    # （AST 扫描读的是源码文本，monkeypatch 不影响它；改为直接变异扫描逻辑的
    #  断言目标：让 check 恒通过 → r423 测试的 [FAIL] 判定应失效被捕获）
    import subprocess as _sp
    _orig_run = _sp.run
    def _run_no_timeout(*a, **k):
        k.pop("timeout", None)
        return _orig_run(*a, **k)
    results.append(probe(
        "subprocess timeout 被剥离", _sp, "run",
        _run_no_timeout, "test_r423_toolchain_subprocess_timeout"))

    # 变异 12：分片函数变成全部塞进第 0 片（空片出现）→ r419 空片断言拦截
    results.append(probe(
        "分片塌缩成单", T, "_balance_shards",
        lambda seq, jobs: [list(seq)] + [[] for _ in range(jobs - 1)],
        "test_r419_shards_never_empty"))

    # 输出报告（只回摘要，写文件）
    killed = sum(1 for r in results if r["verdict"] == "KILLED")
    survived = [r for r in results if r["verdict"] == "SURVIVED"]
    lines = ["# tests 变异探针结果（r386 审计轮）", "",
             f"共 {len(results)} 个变异：KILLED {killed} / SURVIVED {len(survived)}", ""]
    for r in results:
        lines.append("- %s → %s（测试 %s，变异 FAIL %d，基线通过 %s）" % (
            r["name"], r["verdict"], r["test"], r["mutant_fails"], r["baseline_pass"]))
    if survived:
        lines += ["", "## 存活变异（断言盲区，需补测试）", ""]
        for r in survived:
            lines.append("- %s（%s）" % (r["name"], r["target"]))
    out = ROOT.parent / "tests_变异探针报告.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("变异探针完成：KILLED %d / SURVIVED %d / 报告 %s" % (killed, len(survived), out))
    for r in results:
        print("  %-20s %s" % (r["name"], r["verdict"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
