"""r164：场景化隐名预设（默认完全不变，仅在显式 --preset 时生效）。

r155 / r160 调研结论：最高人民法院 2026-01-08 明确「上网裁判文书」场景中
当事人姓名、法人及其他组织名称作隐名，而依法履职的审判人员、法官助理、
书记员姓名与**案号不作隐名**，误隐「显属不当」；本工具 r93 既定立场则是
「执法案卷流转 / 对外提供」场景，CASE_NO 与 OFFICER_NAME 默认脱敏。两者是
**用途差异**，不是对错关系——本轮不回退 r93，只把差异做成显式可选预设，
并在 README / 报告里给出合规口径说明，避免用户把两个场景混用。

设计要点：
  * 预设通过动态过滤 config.DEFAULT_ENABLED 得到，不硬编码实体清单，
    未来增删实体类型时自动跟随；
  * 默认（不传 --preset）完全不碰 cfg，默认链路产物逐字节不变；
  * 只改内存中的 cfg.enabled / cfg.strategy，不新增配置字段、不落盘、
    不联网、不碰 GUI / 网页布局（GUI / 网页若需接入另立轮次）；
  * 说明文字只引用公开口径，**不作合规认定**。
"""
from __future__ import annotations

import argparse
from typing import Optional, Sequence

from .config import DEFAULT_ENABLED

# 上网文书公开场景：依法履职人员与案号保留（最高法 2026-01-08 口径）。
_PUBLIC_DOC_EXCLUDE = frozenset({"OFFICER_NAME", "OFFICER_ID", "CASE_NO"})

CASEFILE_ENABLED = tuple(DEFAULT_ENABLED)
PUBLIC_DOC_ENABLED = tuple(x for x in DEFAULT_ENABLED
                           if x not in _PUBLIC_DOC_EXCLUDE)

PRESETS = {
    "casefile": {
        "label": "执法案卷流转 / 对外提供（默认口径）",
        "enabled": CASEFILE_ENABLED,
        "strategy": None,       # 不覆盖用户显式选择的策略
        "desc": "案号、执法人员姓名与证号默认脱敏；沿用 r93 默认不可逆口径。",
    },
    "public_doc": {
        "label": "上网文书公开 / 信息公开",
        "enabled": PUBLIC_DOC_ENABLED,
        "strategy": "surname",  # 当事人公示隐名（保留姓氏 + 某，不可还原）
        "desc": "仅隐当事人与组织名；审判人员、法官助理、书记员姓名与案号保留。",
    },
}

COMPLIANCE_NOTE = """--- 合规口径说明（场景化隐名预设）---
  本次按「上网裁判文书 / 信息公开」场景配置：当事人姓名、法人及其他组织名称
  作隐名处理；依法履职的审判人员、法官助理、书记员姓名与案号予以保留
  （最高人民法院 2026-01-08 关于上网文书隐名的公开口径）。
  本预设仅适用于文书上网公开场景；执法案卷流转 / 对外提供请使用默认
  casefile 预设（该场景案号与执法人员姓名默认脱敏，r93 既定立场不回退）。
  两种场景用途不同，不存在谁更合规；本工具仅提供技术配置，不作合规认定，
  最终以主管部门要求与本单位制度为准。
"""


def apply_preset(cfg, name: str) -> None:
    """把预设应用到内存 cfg；未知预设明确报错（不静默忽略）。"""
    if not name:
        return
    p = PRESETS.get(name)
    if p is None:
        raise ValueError(f"未知隐名预设：{name}（可选 "
                         + " / ".join(PRESETS) + "）")
    cfg.enabled = list(p["enabled"])
    if p["strategy"]:
        cfg.strategy = p["strategy"]


def compliance_note(name: str) -> str:
    """仅 public_doc 预设附带口径说明；默认 casefile 返回空串（报告不变）。"""
    return COMPLIANCE_NOTE if name == "public_doc" else ""


def preset_lines() -> tuple:
    out = []
    for key, p in PRESETS.items():
        out.append(f"{key:12s} {p['label']}")
        out.append(f"             实体 {len(p['enabled'])} 类；策略 "
                   f"{p['strategy'] or '沿用用户选择'}；{p['desc']}")
    out.append("")
    out.append("默认不启用任何预设；两种场景用途不同，本工具不作合规认定。")
    return tuple(out)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="不动脱敏 presets",
        description="r164 场景化隐名预设：列出两种用途的口径（默认不启用）")
    ap.parse_args(argv)
    for line in preset_lines():
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
