"""正则安全守卫：嵌套量词检测（r613 / J-0241，零依赖、纯标准库）。

背景
----
用户自定义正则（custom_patterns）由用户在 config.json / GUI 自写，
标准库 ``re`` 对灾难性回溯（如 ``(a+)+$``）无超时保护：实测 27 字符
输入即 >3s、30 字符指数级挂死。Presidio 用 ``regex`` 模块的 timeout=
参数解决，但本项目 C1 完全离线（离线 wheel 五包均无 regex）、C5 无
重型依赖——引入新依赖需重新分发 wheel，成本不可接受。

取舍
----
改走**预防式**守卫：在规则入库时检测嵌套量词结构并拒绝——这是
灾难性回溯的必要结构（同一子模式被重复量化）。实测真阳性
``(a+)+`` / ``(x+)*`` / ``(a{2,})+`` / ``((a+)+)+`` 全中，
安全模式 ``[A-Z]{3}\\d{4}`` / ``(?:AB|CD)+`` / ``(a|b)+c`` 全不中。
代价：``([A-Z]{2}\\d{3})+`` 这类**有界**嵌套也会被拒（保守），
但用户领域规则（项目代号/编号）无此形态，且拒绝是可见的、
在录入时即提示，不是运行期静默挂死。

``sre_parse`` 在 Python 3.11+ 标为 deprecated 但仍可用（3.13 实测）；
用 ``getattr(op, "name", str(op))`` 而非枚举对象身份比较（3.13 的
re._constants._NamedIntConstant 与 sre_constants 常量身份不同）。
"""
from __future__ import annotations

import warnings

__all__ = ["has_nested_repeat"]


def has_nested_repeat(pattern: str) -> bool:
    """规则是否含嵌套量词（灾难性回溯的必要结构）。

    解析失败（非法正则）返回 False——调用方另有 compile 校验，本函数
    只负责安全性判定，不重复语法检查。
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            import sre_parse
            parsed = sre_parse.parse(pattern)
    except Exception:
        return False

    def op_name(op) -> str:
        return getattr(op, "name", str(op))

    def walk(seq, depth: int = 0) -> bool:
        for op, arg in seq:
            name = op_name(op)
            if name == "SUBPATTERN":
                if walk(arg[3], depth + 1):
                    return True
            elif name in ("MAX_REPEAT", "MIN_REPEAT"):
                # 重复体内还有重复（含 SUBPATTERN 包裹）→ 嵌套。
                if walk(arg[2], depth + 1):
                    return True
                if depth > 0:
                    return True
        return False

    return walk(parsed)
