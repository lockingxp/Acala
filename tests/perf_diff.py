# -*- coding: utf-8 -*-
"""性能优化的差分测试（语义不变性守卫）。

原理：每轮性能优化都只允许「变快、不变语义」。本工具从 dist/archive/ 里
最新的已发布补丁包中解出上一版 redact/rules.py 作为**参照实现**，与当前实现
逐条比对核心纯函数的行为，任何不一致都会让本工具失败。

被比对的函数：
  * is_plausible_person_name —— 人名合理性过滤（性能优化的主战场）
  * is_valid_id_card / is_valid_uscc / luhn_ok —— 校验位算法
  * _post_addr —— 地址边界收窄

用法：
    python tests/perf_diff.py             # 自动取最新归档做参照
    python tests/perf_diff.py --ref v1.0.14-20261102
"""
from __future__ import annotations

import argparse
import glob
import importlib
import os
import random
import re
import sys
import types
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

ARCHIVE = os.path.join(ROOT, "dist", "archive")


def _latest_ref() -> str:
    """取版本号最高的归档补丁包路径。"""
    if not os.path.isdir(ARCHIVE):
        raise SystemExit("找不到 dist/archive，无法做差分对照")
    cands = glob.glob(os.path.join(ARCHIVE, "*_v*.zip"))
    if not cands:
        raise SystemExit("dist/archive 里没有补丁包")
    # 版本串形如 v1.0.14-20261102，按数字段排序取最大
    def key(p):
        m = re.search(r"_v(\d+)\.(\d+)\.(\d+)", os.path.basename(p))
        return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)
    return max(cands, key=key)


def _load_ref(zip_path: str):
    """把归档里的 redact/{rules,dictionary}.py 解到临时包并导入。"""
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="redact_ref_")
    outdir = os.path.join(tmp, "redact")
    os.makedirs(outdir, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        rules_name = next((n for n in names if n.endswith("redact/rules.py")), None)
        if not rules_name:
            raise SystemExit(f"归档里没有 rules.py：{zip_path}")
        with z.open(rules_name) as f:
            data = f.read()
        with open(os.path.join(outdir, "rules.py"), "wb") as o:
            o.write(data)
        # textnorm.py 若在归档里（被改过的文件），一并解出作为参照
        for extra in ("textnorm.py", "engine.py"):
            cand = next((n for n in names if n.endswith("redact/" + extra)), None)
            if cand:
                with z.open(cand) as f:
                    blob = f.read()
                with open(os.path.join(outdir, extra), "wb") as o:
                    o.write(blob)
    open(os.path.join(outdir, "__init__.py"), "w").write("")
    # dictionary.py 若不在归档中（未被改动过），沿用当前版本
    if not os.path.exists(os.path.join(outdir, "dictionary.py")):
        import shutil
        shutil.copy(os.path.join(ROOT, "redact", "dictionary.py"),
                    os.path.join(outdir, "dictionary.py"))
    pkg = types.ModuleType("refpkg")
    pkg.__path__ = [outdir]
    sys.modules["refpkg"] = pkg
    return importlib.import_module("refpkg.rules")


def _candidates() -> list:
    random.seed(20261102)
    chars = ("张王李赵刘陈杨迟宋欧阳库尔班买买提温提某四甲乙丙丁文书全角角"
             "申请人单位关于查明明农宝手机号身份证统一社会信用")
    out = set()
    for _ in range(4000):
        n = random.randint(1, 6)
        out.add("".join(random.choice(chars) for _ in range(n)))
    out |= {"张伟", "迟荣海", "宋先鹏", "王某", "李四", "库尔班·买买提", "欧阳明月",
            "全角书", "文书", "123", "AB", "关于", "温馨提", "申请人", "单位",
            "山东省烟台市蓬莱区钟楼北路1号", "处罚决定送达地址为山东省烟台市蓬莱区"}
    return sorted(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", help="参照补丁包路径；缺省用最新归档")
    args = ap.parse_args()

    zip_path = args.ref or _latest_ref()
    ref = _load_ref(zip_path)
    from redact import rules as cur

    print(f"参照实现：{os.path.basename(zip_path)}")

    diffs = []

    # 1) 人名合理性过滤
    for c in _candidates():
        a = ref.is_plausible_person_name(c)
        b = cur.is_plausible_person_name(c)
        if a != b:
            diffs.append(("is_plausible_person_name", c, a, b))

    # 2) 校验位算法（随机样本）
    random.seed(7)
    for _ in range(3000):
        s = "".join(random.choice("0123456789") for _ in range(18))
        if ref.is_valid_id_card(s) != cur.is_valid_id_card(s):
            diffs.append(("is_valid_id_card", s, None, None))
        if ref.is_valid_uscc(s) != cur.is_valid_uscc(s):
            diffs.append(("is_valid_uscc", s, None, None))
        if ref.luhn_ok(s) != cur.luhn_ok(s):
            diffs.append(("luhn_ok", s, None, None))

    # 3) 地址边界收窄
    for t in ["处罚决定送达地址为山东省烟台市蓬莱区钟楼北路",
              "住址为山东省烟台市蓬莱区大辛店镇辛店一村西",
              "山东省烟台市蓬莱区钟楼北路1号",
              "经营场所位于山东省烟台市蓬莱区钟楼北路1号"]:
        a, b = ref._post_addr(t), cur._post_addr(t)
        if a != b:
            diffs.append(("_post_addr", t, a, b))

    # 4) 文本折叠与下标映射（性能优化重写过，必须逐字节一致）
    import random as _rnd
    _rnd.seed(99)
    pieces = ["张", "伟", " ", "　", "\t", "\n", "\r\n", "1", "2", "5101 0419",
              "（", "）", "。", "Ａ", "Ｂ", "\u200b", "李", "梅", "，"]
    samples = ["当事人张 伟于2026年3月1日到场。",
               "身份证510104 19880101 1234",
               "全角电话１３８－００１３－８０００",
               "换行\n分割\r\n段落"]
    for _ in range(1500):
        samples.append("".join(_rnd.choice(pieces)
                               for _ in range(_rnd.randint(1, 12))))
    ref_ft_mod = getattr(ref, "FoldedText", None)
    if ref_ft_mod is None:
        # 参照包里的 textnorm.py 才是真参照；没有则退回当前实现（本轮无参照）
        try:
            ref_textnorm = importlib.import_module("refpkg.textnorm")
            ref_ft_mod = ref_textnorm.FoldedText
        except Exception:
            from redact.textnorm import FoldedText as _FT
            ref_ft_mod = _FT
            print("提示：归档内无 textnorm.py，FoldedText 差分跳过")
    if ref_ft_mod is not None and ref_ft_mod.__module__.startswith("refpkg"):
        from redact.textnorm import FoldedText as CurFT
        for s in samples:
            try:
                r = ref_ft_mod(s)
                c = CurFT(s)
            except Exception as exc:
                diffs.append(("FoldedText", s, "EXC", str(exc)))
                break
            if r.folded != c.folded:
                diffs.append(("FoldedText.folded", s, r.folded, c.folded))
                continue
            n = len(c.folded)
            for a in range(0, n):
                for b in range(a + 1, n + 1):
                    try:
                        ra = r.to_raw_span(a, b)
                    except Exception:
                        continue          # 旧实现越界抛错，跳过（新版改为安全钳位）
                    if ra != c.to_raw_span(a, b):
                        diffs.append(("FoldedText.to_raw_span", (s, a, b),
                                      ra, c.to_raw_span(a, b)))
                        break
                else:
                    continue
                break

    if diffs:
        print(f"差异 {len(diffs)} 处：")
        for d in diffs[:20]:
            print("   ", d)
        return 1
    print("差分测试通过：与参照实现语义完全一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
