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
    from redact.formats import output_audit as OA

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
    # r502 审计：r489 假名引擎独立后，生成器实际调用的是 pseudonym 模块内的
    # _geo_alias（engine 只剩门面 re-export，patch 它是死引用 → 必然存活）。
    from redact import pseudonym as PS
    _orig_geo = PS._geo_alias

    def _geo_no_variant(content, table, variant=0):
        return _orig_geo(content, table, 0)

    results.append(probe(
        "假地名撞车改选失效", PS, "_geo_alias",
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

    # ── r423 审计轮：新增 3 个变异（r427 修正目标错配）──────────
    # 变异 10：成本表本地化后，权威是 cost_model.load_costs（本地实测>内置默认）。
    # 旧探针 monkeypatch T._TEST_COST 却指向 AST 静态扫描测试，必然存活——
    # r427 改为变异 cost_model.load_costs 返回空，由 r424 本地化测试捕获。
    import cost_model as _CM
    results.append(probe(
        "成本本地加载失效", _CM, "load_costs",
        lambda defaults, seq: {}, "test_r424_cost_model_localized"))

    # 变异 11：混合架构的 CPU 密集集被清空 → r424 守护应拦截。
    # 旧探针 monkeypatch subprocess.run 却指向 AST 源码扫描测试（运行时
    # monkeypatch 不影响静态扫描），必然存活——r427 改为变异 _CPU_BOUND。
    # r502 审计：_tests_ole_shard 用 `from _harness import *` 把名字拷进
    # 自己的命名空间，patch tests.run 的属性够不着 → 必须patch测试模块自身。
    import _tests_ole_shard as _SH
    results.append(probe(
        "CPU 密集集合被清空", _SH, "_CPU_BOUND",
        frozenset(), "test_r424_cost_model_localized"))

    # 变异 12：分片函数变成全部塞进第 0 片（空片出现）→ r419 空片断言拦截
    # r502 审计：同变异 11，patch 测试模块命名空间的拷贝绑定。
    results.append(probe(
        "分片塌缩成单", _SH, "_balance_shards",
        lambda seq, jobs: [list(seq)] + [[] for _ in range(jobs - 1)],
        "test_r419_shards_never_empty"))

    # ── r468 审计轮：新增 3 个变异 ──────────────────────────────
    # 变异 13：salvage 恒拒（回退 v1.0.233「整段拒绝」行为）→
    # r468 的「ORG 收窄/ADDRESS 脏键收窄」断言拦截（FN 泄漏复活即 FAIL）。
    results.append(probe(
        "噪声 salvage 恒拒", R, "_org_strip_prefix_noise",
        lambda name, min_len=4: None, "test_r468_noise_salvage"))

    # 变异 14：salvage 恒等（脏键原样放行，守卫失效）→
    # r468 的「不含执行人/名下位于」反脏键断言拦截。
    results.append(probe(
        "噪声 salvage 恒等", R, "_org_strip_prefix_noise",
        lambda name, min_len=4: name, "test_r468_noise_salvage"))

    # 变异 15（r755 审计轮替换）：原「院停漏察」（_extend_case_prefix 停集合
    # 去掉「察」）经实证为**等价变异**——r696 后置钳制层已接管该场景，patch
    # 后引擎输出不变（BASELINE == MUTATED），任何断言都无法 KILLED，导致
    # verify 门禁 survived!=0 永久 FAIL。替换为 r755 共享映射表假阳性根治的
    # 有效变异：collision_keys 回退为 r498 旧口径（仅 DATE/AMOUNT 假名），
    # 由 test_r755 断言②「假名碰撞降 suspect」拦截（实测基线 0 FAIL /
    # 变异 1 FAIL，KILLED）。
    def _build_context_collision_r498(mapping):
        entries = getattr(mapping, "entries", {})
        keys: set = set()
        pseudos: dict = {}
        iso: set = set()
        for (etype, key), value in entries.items():
            if not isinstance(key, str) or len(key) < OA._MIN_KEY_LEN:
                continue
            keys.add(key)
            if isinstance(value, str) and value:
                pseudo = OA.normalize_for_key(value)
                pseudos.setdefault(key, set()).add(pseudo)
                if etype in ("DATE", "AMOUNT"):
                    iso.add(pseudo)
        all_pseudos: set = set()
        for values in pseudos.values():
            all_pseudos.update(values)
        collision = frozenset(k for k in keys if k in iso)
        return OA.AuditContext(
            tuple(sorted(keys, key=len, reverse=True)),
            {k: frozenset(v) for k, v in pseudos.items()},
            collision, frozenset(all_pseudos))

    results.append(probe(
        "共享碰撞口径回退", OA, "build_audit_context",
        _build_context_collision_r498, "test_r755_shared_map_pseudo_collision"))

    # 变异 16（r469 审计轮）：键卫生守卫失效（恒 False）→
    # r469 的三条 prose 脏键「不命中」断言拦截。
    results.append(probe(
        "键卫生守卫失效", R, "_org_key_hygiene_bad",
        lambda name: False, "test_r469_org_key_hygiene"))

    # ── r470 审计轮：新增 5 个变异 ──────────────────────────────
    # 变异 17：日期残留正则回退（去数字锚 lookahead）→
    # r470「日照市首字不被日期残留剥掉」断言拦截。
    import re as _re
    results.append(probe(
        "日期残留回退", R, "_LEAD_DATE_RESIDUE_RE",
        _re.compile(r"^[\dA-Za-z年月日时分秒（）()\-一二三四五六七八九十百千万零〇]+"),
        "test_r470_fuzz_fn_fixes"))

    # 变异 18：LEAF2 新区划头回退（加回镇/乡/街道）→
    # r470「村里集镇镇名不被截断」断言拦截。
    results.append(probe(
        "LEAF2 头表回退", R, "_ADDR_OVERMATCH_LEAF2_RE",
        _re.compile(r"(?<=[村屯寨组队])[一-龥]{1,3}(?:省|市|区|县|镇|乡|街道)"),
        "test_r470_fuzz_fn_fixes"))

    # 变异 19：hygiene salvage 恒拒（回退 r469「整段拒绝」行为）→
    # r470「与前缀/被告前缀 salvage 命中」断言拦截（FN 泄漏复活即 FAIL）。
    results.append(probe(
        "hygiene salvage 恒拒", R, "_org_strip_hygiene_noise",
        lambda name: None, "test_r470_fuzz_fn_fixes"))

    # 变异 20：hygiene salvage 恒等（脏键原样放行）→
    # r470「prose 脏键仍拒绝」断言拦截。
    results.append(probe(
        "hygiene salvage 恒等", R, "_org_strip_hygiene_noise",
        lambda name: name, "test_r470_fuzz_fn_fixes"))

    # 变异 21：后缀尾验回退（去「XX中心」通用分支）→
    # r470 中心类 salvage 命中断言拦截（「物流中心」类 FN 复活即 FAIL）。
    results.append(probe(
        "后缀尾验去中心", R, "_ORG_SUFFIX_TAIL_RE",
        _re.compile("(?:" + R._ORG_SUFFIX_RE.rsplit("|", 1)[0] + r")$"),
        "test_r470_fuzz_fn_fixes"))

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
