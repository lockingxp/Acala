"""
命令行入口。

    main.py gui
    main.py redact  -i <文件或文件夹> [-i ...] [选项]
    main.py restore -i <文件或文件夹> -m <映射表> [-p 密码]
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from typing import List, Optional, Sequence

from .config import ENTITY_LABELS, RedactConfig
# r415：pipeline 不在顶层导入——types/help/presets 等只读命令此前被动加载
# 整条 pipeline 链（engine/formats/mapping/jieba/Qt），实测冷启动 3.02s 中
# 1.24s（41%）是这份无用加载。仅在 redact/restore 两个函数内部局部导入，
# 主命令行为与产物逐字节不变。Qt 预加载（redact/__init__.py）属 DLL 冲突
# 红线，不在本次优化范围。


class ChineseArgumentParser(argparse.ArgumentParser):
    """r202 复核：将 argparse 自动生成的英文框架文本中文化，满足 zh_guard 门禁。

    argparse 在运行时（而非源码）拼出 usage:/options:/positional arguments:/
    show this help message and exit 等英文，zh_guard 对 --help 输出做硬性扫描。
    此处仅在最终渲染字符串上做等价替换，不改任何解析逻辑，零行为风险。
    """

    _USAGE = "用法："
    _OPTIONS = "可选参数："
    _OPTIONAL = "可选参数："          # 旧版 Python 用 "optional arguments:"
    _POSITIONAL = "位置参数："
    _REQUIRED = "必填参数："
    _EXIT = "显示此帮助信息并退出"

    # r359：argparse 运行时拼出的英文报错（--help 已中文化但 error() 未覆盖）。
    # 按顺序逐条替换，覆盖 invalid choice / choose from / 缺参 / 类型错误等。
    _ERR_MAP = (
        (r"the following arguments are required: ", "缺少必需参数："),
        (r"unrecognized arguments: ", "无法识别的参数："),
        (r"invalid choice: ", "无效取值："),
        (r"ambiguous option: ", "选项有歧义："),
        (r"expected one argument$", "需要一个参数值"),
        (r"expected at least one argument$", "至少需要一个参数值"),
        (r"expected at most one argument$", "最多接受一个参数值"),
        (r"invalid \w+ value: ", "参数值非法："),
        (r"^argument ", "参数 "),
    )

    def format_usage(self) -> str:
        return super().format_usage().replace("usage:", self._USAGE)

    def format_help(self) -> str:
        text = super().format_help()
        return (
            text.replace("usage:", self._USAGE)
                .replace("options:", self._OPTIONS)
                .replace("optional arguments:", self._OPTIONAL)
                .replace("positional arguments:", self._POSITIONAL)
                .replace("required arguments:", self._REQUIRED)
                .replace("show this help message and exit", self._EXIT)
        )

    def error(self, message: str) -> None:  # type: ignore[override]
        """r359：argparse 默认 error() 输出整句英文，违反中文硬约束。

        只替换最终呈现给用户的字符串，不改解析逻辑；(choose from ...) 在
        invalid choice 替换后仍残留英文，单独处理。self.exit(2, ...) 保持
        argparse 原语义（退出码 2）。
        """
        for pat, zh in self._ERR_MAP:
            message = re.sub(pat, zh, message)
        message = message.replace("choose from", "可选值：")
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}：参数错误：{message}\n")


def build_parser() -> argparse.ArgumentParser:
    # r139：模板表是纯本地数据，供 --material-profile 的 choices 校验使用。
    from . import material

    p = ChineseArgumentParser(
        prog="走马楼",
        description="走马楼：doc/docx/wps/PDF/xlsx/扫描件/图片，本地离线运行",
    )
    sub = p.add_subparsers(dest="cmd", parser_class=ChineseArgumentParser)

    sub.add_parser("gui", help="启动图形界面（PySide6）")

    sub.add_parser("materials",
                   help="列出跨行业材料模板与人工复核建议（纯本地查询，不处理文件）")

    w = sub.add_parser("web", help="启动网页界面（浏览器拖放，零额外依赖）")
    w.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    w.add_argument("--port", type=int, default=8723, help="监听端口，默认 8723")
    w.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")

    r = sub.add_parser("redact", help="执行脱敏")
    r.add_argument("-i", "--input", action="append", required=True,
                   help="待处理的文件或文件夹，可重复传入")
    r.add_argument("-s", "--strategy", default="pseudonym",
                   choices=["pseudonym", "mask", "per_type", "surname",
                            "placeholder"],
                   help="pseudonym=假名替换(默认，可还原)；mask=等长遮罩(不可逆)；"
                        "per_type=按类型分别配置；surname=公示隐名(保留姓氏+某，不可还原)；"
                        "placeholder=类型占位符(人名1/地址1/电话1/机构1，可读优先，"
                        "版式会跳，.doc/OFD 不支持)")
    r.add_argument("-e", "--entities", default="",
                   help="要脱敏的实体类型，逗号分隔。留空=默认(不含日期/金额/账号)")
    r.add_argument("--all-entities", action="store_true",
                   help="连日期/金额/账号一起脱敏（会让脱敏稿失去案情要素，慎用）")
    r.add_argument("--mask-char", default="＊", help="遮罩字符，默认 ＊")
    r.add_argument("--detect-seals", action="store_true",
                   help="报告疑似红色印章区域数量（只提示、不改动图像）")
    r.add_argument("--face-mode", default="off",
                   choices=["off", "report", "mask"],
                   help="人脸处理：off=关闭(默认)；report=只报告疑似人脸区域；"
                        "mask=报告并在输出副本上像素级涂黑（不可逆，可能盖住正文）")
    r.add_argument("--mask-keep-head", type=int, default=None,
                   help="遮罩保留头部字符数（覆盖各类型默认）")
    r.add_argument("--mask-keep-tail", type=int, default=None,
                   help="遮罩保留尾部字符数（覆盖各类型默认；执法证号强制为 0）")
    r.add_argument("--no-recursive", action="store_true", help="不递归子目录")
    r.add_argument("--no-ocr", action="store_true", help="关闭 OCR（扫描件将跳过）")
    # r363：三类格式默认跳过；--process-* 显式纳入（保留 --skip-* 兼容旧脚本）
    r.add_argument("--skip-images", action="store_true", default=True,
                   help="忽略图片文件（默认即忽略，保留此参数兼容旧脚本）")
    r.add_argument("--skip-pdf", action="store_true", default=True,
                   help="忽略 PDF 文件（默认即忽略，保留此参数兼容旧脚本）")
    r.add_argument("--skip-ofd", action="store_true", default=True,
                   help="忽略 OFD 文件（默认即忽略，保留此参数兼容旧脚本）")
    r.add_argument("--process-images", action="store_true",
                   help="纳入图片文件处理（OCR/涂黑），默认跳过")
    r.add_argument("--process-pdf", action="store_true",
                   help="纳入 PDF 文件处理，默认跳过")
    r.add_argument("--process-ofd", action="store_true",
                   help="纳入 OFD 文件处理，默认跳过")
    r.add_argument("--ner", default="auto",
                   help="中文 NER 档位（r332 起只有两级后端）："
                        "auto（自适应：按本机可用提交额度与 CPU 档次在两级间选择，默认）/ "
                        "dict（仅内置词典，零依赖、常驻最小）/ "
                        "jieba（词典+jieba 分词，MIT 纯本地，识别更稳）/ "
                        "off（关闭 NER，只跑规则层）。"
                        "旧值 fast/full/onnx/thulac 自动映射到 jieba，不报错")
    r.add_argument("--use-com", action="store_true",
                   help="doc 走本机已装的 WPS/Word 转换（更干净，但较慢）")
    r.add_argument("--pdf-mode", default="clean", choices=["clean", "raster", "overlay"],
                   help="PDF 处理模式：clean=真清洗，删除原文本绘制指令并重绘"
                        "脱敏文本（默认，底层不留原文）；raster=整页光栅化像素级"
                        "涂黑（最彻底、不可逆、体积大）；overlay=仅覆盖层遮罩"
                        "（保留原始矢量文本层，但底层文本仍在）")
    r.add_argument("--pdf-dpi", type=int, default=None,
                   help="光栅化模式分辨率；留空则按物理内存自动选择 180/200/240（r73，推荐）")
    r.add_argument("--officers", default="",
                   help="执法人员姓名，逗号分隔；这些姓名在任何位置都强制脱敏")
    r.add_argument("--whitelist", default="", help="白名单词，逗号分隔，不脱敏")
    r.add_argument("--blacklist", default="",
                   help="强制脱敏词（黑名单），逗号分隔；命中强制脱敏并优先于白名单")
    r.add_argument("--blacklist-file", default="",
                   help="强制脱敏词库文件（UTF-8，每行一个词，# 注释）；与 --blacklist 合并生效")
    r.add_argument("--no-verify-output", action="store_true",
                   help="关闭产物残留自检（默认开启：写盘后重新抽文本核对原文是否残留）")
    r.add_argument("--ocr-sidecar", action="store_true",
                   help="扫描型 PDF 脱敏稿旁再输出一个 OCR 文字版"
                        "（<名>_脱敏_OCR.txt，文本已脱敏且写盘前检查原文残留；"
                        "文字页本身有文本层不重复导出；不影响独立图片）")
    r.add_argument("--ocr-sidecar-images", action="store_true",
                   help="独立图片（jpg/png 等证据材料）脱敏稿旁再输出一个 OCR 文字版；"
                        "与 --ocr-sidecar 互相独立，默认关。案卷图片通常无需转文字，"
                        "仅在确需检索图片文字时开启")
    r.add_argument("--material-routing", action="store_true",
                   help="按文件名识别材料类型并额外启用该类高频可选实体"
                        "（r139 起覆盖司法/政务/医疗/金融/教育/人事/不动产/物流/科研等"
                        "14 个行业共 27 类模板；只增不减，默认关）")
    r.add_argument("--material-profile", default="",
                   choices=sorted(material.PROFILES),
                   help="手动指定材料模板 key（需同时开启 --material-routing）；"
                        "用于文件名不含关键词的跨行业材料，可选值见 materials 子命令")
    r.add_argument("--formula-transform", action="store_true",
                   help="金额/日期公式变形脱敏：同一案卷内所有金额共用同一系数、"
                        "所有普通日期共用同一整年平移量，保留比例与间隔关系；"
                        "自动启用金额与日期识别，替换串严格等长，默认关")
    r.add_argument("--write-mapping", action="store_true",
                   help="生成脱敏映射表，并在报告中写入「原文 -> 替换值」节选"
                        "（默认关闭：产物不可还原，也不另存一份原文清单）")
    r.add_argument("-p", "--password", default="",
                   help="映射表加密密码，可留空（仅 --write-mapping / "
                        "--reuse-mapping 时有效）")
    r.add_argument("--reuse-mapping", default="",
                   help="沿用历史映射表（跨批次复用）：载入该表继续脱敏并写回，"
                        "同一当事人的假值在各批之间保持一致；须与 --password "
                        "（该表原密码）同用")
    r.add_argument("--json-report", default="",
                   help="r163：额外写出机器可读 JSON 报告到指定路径（默认关，"
                        "只含计数/状态/文件哈希，零原文零假名，不改动默认产物）")
    r.add_argument("--audit-ledger", default="",
                   help="r222：向指定 JSONL 台账追加一条本次处理记录（默认关，"
                        "append-only + 链式哈希防篡改，只含时间/策略快照/计数/"
                        "哈希，零原文零假名；不写入输出树，不改动默认产物）")
    from .presets import PRESETS as _PRESETS
    r.add_argument("--preset", default="", choices=tuple(_PRESETS),
                   help="r164：场景化隐名预设（默认不启用；casefile=案卷流转 / "
                        "public_doc=上网文书公开，两者用途不同，不作合规认定）")
    r.add_argument("--config-json", default="",
                   help="r173：从 JSON 载入 RedactConfig（大批量分片子进程间传配置；"
                        "普通用户无需使用）")
    r.add_argument("--batch-shard", action="store_true",
                   help="r173：强制启用大批量短生命周期子进程分片（默认大批量自动启用）")
    r.add_argument("--no-batch-shard", action="store_true",
                   help="r173：关闭大批量自动分片，强制进程内处理")
    r.add_argument("--no-pseudonym-randomize", action="store_true",
                   help="r341：关闭假名批次间随机化，退回确定性假名（同原文任何批次"
                        "同假名，便于跨批对照/复现历史产物）；默认开启随机化")
    r.add_argument("--batch-shard-threshold", type=int, default=100,
                   help="r196：大批量自动分片阈值（文件总数 ≥ 此值启用短生命周期"
                        "子进程分片）；默认 100（较原 200 更保守），--no-batch-shard "
                        "时本参数无效；可用 config.json 的 batch_shard_threshold 覆盖")
    r.add_argument("--batch-shard-size-mb", type=float, default=1024.0,
                   help="r197：大批量自动分片「尺寸维度」阈值（输入总字节 ≥ 此值 "
                        "MB 也启用短生命周期子进程分片）；默认 1024（1GB）。专治少数"
                        "巨型扫描件按数量不触发分片却留在父进程累积内存的退化；"
                        "可用 config.json 的 batch_shard_size_mb 覆盖")
    # r362：新增配置入口（全部中文文案，遵守输出中文硬约束）
    r.add_argument("--no-report", action="store_true",
                   help="不生成落盘的脱敏报告文件（命令行仍显示报告，默认生成）")
    r.add_argument("--block-secret", action="store_true",
                   help="J-0309：含密级标识（绝密/机密/秘密/内部资料/工作秘密）的文件"
                        "直接阻断不脱敏不外发；默认不阻断，仅在报告告警")
    r.add_argument("--date-unified-shift", action="store_true",
                   help="J-0331：同批所有日期统一偏移同一 N 天（N 由任务盐确定性"
                        "派生）——绝对日期隐藏但批内时间线间隔保留（执法时限可核）；"
                        "默认关（逐日期独立漂移，抗链接性更强）")
    # r427：与产品默认值对齐——RedactConfig.redact_filenames 默认 True（r002 修），
    # 旧 CLI 用 store_true 默认 False 直接覆盖，导致 CLI 路径文件名明文泄漏。
    # 改为正向默认 True + 反向 --no-redact-filenames，互斥组保证不同时传。
    fn_g = r.add_mutually_exclusive_group()
    fn_g.add_argument("--redact-filenames", action="store_true", default=True,
                      help="对文件名与文件夹名中的敏感实体一并脱敏（默认开）")
    fn_g.add_argument("--no-redact-filenames", action="store_false",
                      dest="redact_filenames",
                      help="不脱敏文件名（仅加后缀保留原名；文件名含敏感信息时有泄漏风险）")
    r.add_argument("--max-workers", type=int, default=0,
                   help="单进程内文件级并发线程数，0 为自动按机器分档（默认 0）")
    r.add_argument("--batch-workers", type=int, default=1,
                   help="分片模式并发子进程数，默认 1；0 为自动按机器分档"
                        "（≤4 核 1 路、5-8 核 2 路或 1 路、>8 核 4 路或 2 路）；"
                        "调大提升吞吐但增加内存占用")
    r.add_argument("--no-loose-detection", action="store_true",
                   help="关闭宽松识别（变形电话正则、证件语境强制替换校验位不过的号、"
                        ".doc 低文本度段落识别）；默认开启。仅关闭这三项策略性识别，"
                        "业务词保护/地址清洗/证件生日确定性/二进制守卫始终生效")

    s = sub.add_parser("restore", help="按映射表还原（仅供内部核对）")
    s.add_argument("-i", "--input", action="append", required=True)
    s.add_argument("-m", "--mapping", required=True)
    s.add_argument("-p", "--password", default="")

    a = sub.add_parser("audit", help="审计脱敏输出：核验原文敏感串是否残留（r77）")
    a.add_argument("-i", "--input", required=True,
                   help="脱敏输出所在的根目录（含 *_脱敏 文件 + 脱敏映射表.map）")
    a.add_argument("--password", default="",
                   help="映射表口令（若加密）")
    a.add_argument("--whitelist", default="",
                   help="额外白名单词，逗号分隔（如 县人民法院）")
    a.add_argument("--no-run", action="store_true",
                   help="审计已有 *_脱敏 输出（不重跑脱敏）")
    a.add_argument("--out", default="",
                   help="文本报告输出路径")
    a.add_argument("--json-out", default="",
                   help="JSON 报告输出路径")
    a.add_argument("--title", default="走马楼审计报告",
                   help="报告标题")

    g = sub.add_parser(
        "integrity",
        help="生成/校验脱敏产物离线完整性清单与结构化审计档案（r151，纯标准库、零联网）")
    g.add_argument("-i", "--input", required=True,
                   help="脱敏输出根目录（其下所有普通文件纳入清单）")
    g.add_argument("--verify", action="store_true",
                   help="校验模式：复算并比对已有清单（默认生成模式）")
    g.add_argument("--actor", default="",
                   help="审计主体代号（可选，默认「未署名」，不采集系统/用户信息）")
    g.add_argument("--out", default="",
                   help="清单输出路径（默认 <输出根>/脱敏完整性清单.json）")
    g.add_argument("--manifest", default="",
                   help="校验模式下指定清单路径（默认 <输出根>/脱敏完整性清单.json）")
    g.add_argument("--json-out", default="",
                   help="把校验结论另存为 JSON（可选）")

    pc = sub.add_parser("pseudonym-check",
                        help="假名复原规则性自检：验证假名不可从替换值反推（J-0177，只读）")
    pc.add_argument("--salt", default="", help="任务随机盐（十六进制）；不传则读映射表")
    pc.add_argument("--mapping", default="", help="映射表文件路径（可选，校验盐一致性）")

    cc = sub.add_parser("conflict-check",
                        help="假名冲突与别名检测：不同原文共用假名 / 同人被拆多假名（J-0175，只读）")
    cc.add_argument("mapping", help="映射表文件路径")
    cc.add_argument("--password", default="", help="映射表口令（若加密）")

    mr = sub.add_parser("mosaic-risk",
                        help="马赛克效应再识别风险告知：按材料集合评估准标识符组合（J-0176，只读）")
    mr.add_argument("files", nargs="*", help="脱敏产物文本文件（可多个）")

    ic = sub.add_parser("identifiability-check",
                        help="可识别性自检：准标识符组合唯一性 k=1 检测（J-0033，只读）")
    ic.add_argument("files", nargs="*", help="脱敏产物文本文件（可多个）")

    sub.add_parser("presets",
                   help="r164：列出场景化隐名预设（案卷流转 / 上网文书公开）及口径")


    sub.add_parser("types", help="列出所有实体类型")

    # r441：格式转换 worker（隐藏子命令）——由 com_convert 以子进程 spawn，
    # 超时即 kill，避免 COM 打开损坏文件挂死主流程。不对外暴露。
    cv = sub.add_parser("convert-one", help=argparse.SUPPRESS)
    cv.add_argument("--src", required=True)
    cv.add_argument("--dst", required=True)
    cv.add_argument("--kind", default="word",
                    choices=("word", "word-back", "sheet", "presentation"))

    wm = sub.add_parser(
        "watermark",
        help="脱敏产物隐形溯源水印（J-0017，纯文本零宽字符）")
    wm.add_argument("action", choices=("embed", "extract", "strip"),
                    help="embed=嵌入 / extract=提取 / strip=移除")
    wm.add_argument("-i", "--input", required=True, help="输入文本文件路径")
    wm.add_argument("-o", "--output", default="", help="输出文本文件路径（embed/strip 用）")
    wm.add_argument("--recipient", default="", help="接收者标识（embed 用）")
    wm.add_argument("--at", default="", help="可选时间戳（embed 用）")

    rt = sub.add_parser(
        "retention",
        help="映射表保管期限与到期安全销毁（J-0201）")
    rt.add_argument("action", choices=("set", "check", "destroy"),
                    help="set=设置期限 / check=检查状态 / destroy=到期销毁")
    rt.add_argument("-m", "--mapping", required=True, help="映射表文件路径（.map）")
    rt.add_argument("-p", "--password", default="", help="映射表口令（若加密）")
    rt.add_argument("--days", type=int, default=90, help="保管天数（set 用，默认 90）")
    rt.add_argument("--force", action="store_true", help="未到期也强制销毁（destroy 用）")
    rt.add_argument("--reason", default="到期销毁", help="销毁原因（写入留痕）")
    rt.add_argument("--log", default="", help="销毁留痕 JSONL 路径（destroy 用）")

    st = sub.add_parser(
        "stats",
        help="统计映射表分类型实体数（只读，零原文，r218）")
    st.add_argument("-m", "--mapping", required=True,
                    help="映射表文件路径（.map）")
    st.add_argument("-p", "--password", default="",
                    help="映射表口令（若加密）")
    st.add_argument("--json", default="",
                    help="可选：把统计写成 JSON 文件（原子写）")

    lg = sub.add_parser(
        "ledger",
        help="校验/导出脱敏处理审计台账（链式哈希，r222）")
    lg.add_argument("-m", "--ledger", required=True,
                    help="台账文件路径（.jsonl）")
    lg.add_argument("--verify", action="store_true",
                    help="校验链式哈希完整性（默认动作）")
    lg.add_argument("--export", default="",
                   help="把台账复制为只读证据副本到该路径（先校验后复制）")

    # r394：evidence 子命令改为 REMAINDER 透传，消除与 evidence.build_parser()
    # 的重复定义。r393 曾在此硬编码 bundle 子解析器，导致 evidence.py 新增的
    # verify 子命令在主 CLI 被 argparse 拦截（"无效取值：'verify'"），桌面 exe
    # 的审计员无法校验证据包。透传后参数原样交 evidence.main()，单一真相源。
    ev = sub.add_parser(
        "evidence",
        help="合规审计证据包：bundle 组装 / verify 校验（参数透传，零原文，默认关）")
    ev.add_argument("rest", nargs=argparse.REMAINDER,
                    help="透传给 evidence 子命令（bundle/verify）及其参数；"
                         "留空显示其子命令帮助")
    return p


def _parse_entities(text: str, include_all: bool) -> List[str]:
    from .config import DEFAULT_ENABLED

    if text.strip():
        wanted = [x.strip().upper() for x in text.split(",") if x.strip()]
        unknown = [w for w in wanted if w not in ENTITY_LABELS]
        if unknown:
            print("未知的实体类型：%s" % ", ".join(unknown), file=sys.stderr)
            print("可用类型：%s" % ", ".join(ENTITY_LABELS), file=sys.stderr)
            raise SystemExit(2)
        return wanted
    if include_all:
        return list(ENTITY_LABELS.keys())
    return list(DEFAULT_ENABLED)


def main(argv: Optional[Sequence[str]] = None) -> int:
    # r171：GUI 双击 / CLI / web 三条入口都经过这里，故在此统一安装诊断
    # 设施（faulthandler 全线程栈转储 + stderr 落盘 + 进度心跳）。放在
    # app/redact/*.py 才能随补丁送达已发行 exe；main.py 不在补丁覆盖内。
    # RCS_DIAG=0 可完全关闭，任何失败都静默降级，不影响原有行为。
    try:
        from . import diagnostics
        diagnostics.start()
    except ImportError as exc:
        # start() 内部已收窄所有 IO/信号异常；此处只可能是模块导入失败。
        print(f"诊断模块不可用（不影响脱敏）：{exc}", file=sys.stderr)

    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.cmd:
        # 双击 exe（不带参数）默认打开图形界面；与 main.py 文档约定一致。
        from .gui import launch

        return launch()

    if args.cmd == "materials":
        # r139：纯本地查询，不读取任何文件、不联网、不启动处理。
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass
        from . import material

        print("跨行业材料模板：行业 | key | 材料类型 | 识别策略 | 建议人工复核")
        lines = material.profile_lines()
        for sector in material.sectors():
            print(f"\n[{sector}]")
            for line in lines:
                if line.split(" | ", 1)[0] == sector:
                    print("  " + line)
        print(f"\n共 {len(material.PROFILES)} 类模板 / {len(material.sectors())} 个行业。")
        print("自动判定：--material-routing；手动指定：--material-profile <key>。")
        print("提示：模板只额外启用可选实体，人工复核项不保证自动覆盖。")
        return 0

    if args.cmd == "types":
        from .config import DEFAULT_ENABLED as _DEF

        print("%-16s %s" % ("类型", "说明"))
        for k, v in ENTITY_LABELS.items():
            mark = "" if k in _DEF else "  (默认关闭)"
            print("%-16s %s%s" % (k, v, mark))
        return 0

    if args.cmd == "convert-one":
        from .formats.com_convert import worker_main

        return worker_main(argv[1:])

    if args.cmd == "gui":
        from .gui import launch

        return launch()

    if args.cmd == "web":
        from .webgui import launch_web

        launch_web(host=args.host, port=args.port, open_browser=not args.no_browser)
        return 0

    if args.cmd == "restore":
        return _run_restore(args)

    if args.cmd == "redact":
        # 让 stdout 支持中文（Windows 控制台）
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass
        return _run_redact(args)

    if args.cmd == "audit":
        from .audit import main as _audit_main

        return _audit_main(argv[1:])

    if args.cmd == "pseudonym-check":
        # J-0177：只读自检，不进主脱敏链路（零产物字节影响）。
        from .pseudonym_guard import main as _pg_main

        return _pg_main(argv[1:])

    if args.cmd == "conflict-check":
        # J-0175：只读冲突检测，不进主脱敏链路。
        from .pseudonym_conflict import main as _pc_main

        return _pc_main(argv[1:])

    if args.cmd == "mosaic-risk":
        # J-0176：只读风险评估，不进主脱敏链路。
        from .mosaic_risk import main as _mr_main

        return _mr_main(argv[1:])

    if args.cmd == "identifiability-check":
        # J-0033：只读可识别性自检，不进主脱敏链路。
        from .identifiability import main as _ic_main

        return _ic_main(argv[1:])

    if args.cmd == "integrity":
        # r151：独立工具，与 audit 同构——把子命令之后的参数整体转发。
        # 不从 pipeline.run 调用，默认脱敏链路逐字节不变。
        from .integrity import main as _integrity_main

        return _integrity_main(argv[1:])

    if args.cmd == "presets":
        from .presets import main as _presets_main

        return _presets_main(argv[1:])

    if args.cmd == "watermark":
        # J-0017：隐形溯源水印，与 stats/ledger 同构的独立工具，不进 pipeline.run。
        from .watermark import main as _wm_main

        _a = ["watermark", args.action, "-i", args.input]
        if args.output:
            _a += ["-o", args.output]
        if args.recipient:
            _a += ["--recipient", args.recipient]
        if args.at:
            _a += ["--at", args.at]
        return _wm_main(_a[1:])

    if args.cmd == "retention":
        # J-0201：映射表保管期限与到期销毁，与 stats/ledger 同构，不进 pipeline.run。
        from .retention import main as _retention_main

        return _retention_main(argv[1:])

    if args.cmd == "stats":
        # r218：与 integrity / eval 同构——只读统计工具，不进 pipeline.run、
        # 不新增配置字段、不碰默认链路，产物逐字节不变。
        from .stats import main as _stats_main

        return _stats_main(argv[1:])

    if args.cmd == "ledger":
        # r222：台账校验/导出工具，与 stats 同构（只读，不进 pipeline.run）。
        from .ledger import main as _ledger_main

        return _ledger_main(argv[1:])

    if args.cmd == "evidence":
        # r226：合规审计证据导出包，与 stats/ledger 同构（只读聚合，不进 pipeline.run）。
        # r394：用 argparse 收集到的 rest 透传（单一真相源 = evidence.build_parser），
        # 不再依赖 argv[1:] 的原始切片；rest 为空时 evidence.main([]) 显示其子命令帮助。
        from .evidence import main as _evidence_main

        return _evidence_main(list(args.rest))

    parser.print_help()
    return 1


def _cli_callbacks():
    """CLI 统一进度/日志回调（r479：抽取自分片路径与主 redact 两处重复）。

    输出前缀 "  进度 " 与 "    [页 " 被 batch_runner._PROG_RE /
    PROGRESS_PREFIX 解析为看门狗心跳——必须逐字保持，不可改写。
    """
    def log(msg: str) -> None:
        print(msg, flush=True)

    def progress(done: int, total: int, name: str) -> None:
        print(f"  进度 {done}/{total} {name}", flush=True)

    def page_progress(done: int, total: int, note: str) -> None:
        print(f"    [页 {done}/{total}] {note}", flush=True)

    return log, progress, page_progress


def _should_shard(inputs: Sequence[str], threshold: int = 100,
                  size_mb: float = 1024.0) -> bool:
    """r178/r196/r197：单源委托给 batch_runner.should_shard（GUI 与 CLI 共用）。

    threshold / size_mb 来自 RedactConfig.batch_shard_threshold /
    batch_shard_size_mb（数量维度「或」尺寸维度，r197 起尺寸维度生效）。
    """
    from .batch_runner import should_shard

    return should_shard(inputs, threshold, size_mb)


def _run_redact(args) -> int:
    from . import pipeline  # r415：延迟导入，仅主命令承担加载成本

    # r173：子进程分片路径——配置由 --config-json 提供，直接进程内跑 pipeline.run。
    # 父编排器对每个分片启动的子进程走这里（不重解析其他 CLI 选项，避免冲突）。
    if getattr(args, "config_json", ""):
        from pathlib import Path as _P
        from .batch_runner import cfg_from_json

        cfg = cfg_from_json(_P(args.config_json))

        log, progress, page_progress = _cli_callbacks()

        report = pipeline.run(args.input, cfg, log=log, progress=progress,
                              page_progress_callback=page_progress,
                              mapping_path=cfg.reuse_mapping or None)
        print()
        print(report.render())
        # r178：写跨进程标量汇总（零原文：只整数/路径）。父编排器据此回收
        # replaced_total/ok_count/mapping_files。key 用 md5(inputs) 与编排器对齐。
        try:
            import json as _json
            from pathlib import Path as _P2
            from .batch_runner import report_path_for_inputs

            _rp = report_path_for_inputs(args.input, _P2(args.config_json))
            # r443：实际产物路径映射（源绝对路径 → 产物绝对路径）。r015 起
            # 文件名脱敏会改产物名（郝维兴询问笔录 → 杨武刚询问笔录_脱敏），
            # 父编排器按「源名+_脱敏」找不到产物就误判隔离——600+ 文件因此
            # 漏产。这里把真实落点回传，父侧按源路径精确取值，零猜测。
            # 只含路径、不含任何原文内容（符合跨进程报告零原文口径）。
            _outputs = {
                os.path.abspath(r.source): os.path.abspath(r.output)
                for r in report.results
                if getattr(r, "ok", False) and not getattr(r, "skipped", False)
                and getattr(r, "output", "")
            }
            _rp.write_text(_json.dumps({
                "replaced_total": report.replaced_total,
                "ok_count": report.ok_count,
                "mapping_files": report.mapping_files,
                "elapsed": getattr(report, "elapsed", 0.0) or 0.0,
                # r354：各输出根计数 → 父编排器聚合批次报告（零原文内容）。
                "root_stats": dict(getattr(report, "root_stats", {}) or {}),
                "outputs": _outputs,
            }, ensure_ascii=False), encoding="utf-8")
        except (OSError, ValueError) as exc:
            print(f"[BATCH-REPORT] 写出失败：{type(exc).__name__}", flush=True)
        if getattr(args, "json_report", ""):
            from . import __version__
            from .report_json import write_machine_report
            try:
                write_machine_report(args.json_report, report, __version__)
                print(f"机器可读报告：{args.json_report}")
            except (OSError, ValueError) as exc:
                print(f"机器可读报告写出失败：{type(exc).__name__}")
                return 1
        # r222：审计台账（默认关；失败仅提示，不阻断脱敏主流程）。
        if getattr(args, "audit_ledger", ""):
            from . import __version__
            from .ledger import write_ledger_after_run
            try:
                write_ledger_after_run(
                    args.audit_ledger, report, cfg, args.input, __version__)
                print(f"审计台账已追加：{args.audit_ledger}")
            except (OSError, ValueError) as exc:
                print(f"[LEDGER] 台账写入失败：{type(exc).__name__}")
        return 0 if report.ok_count > 0 or not report.results else 1

    cfg = RedactConfig()
    cfg.strategy = args.strategy
    cfg.detect_seals = args.detect_seals
    cfg.face_mode = args.face_mode
    cfg.write_mapping = args.write_mapping
    cfg.reuse_mapping = getattr(args, "reuse_mapping", "") or ""
    # r362：新增开关映射
    cfg.write_report = not args.no_report
    cfg.block_secret = getattr(args, "block_secret", False)
    cfg.date_unified_shift = getattr(args, "date_unified_shift", False)
    cfg.redact_filenames = args.redact_filenames
    cfg.max_workers = max(0, args.max_workers)
    cfg.batch_workers = max(0, args.batch_workers)  # r444：0=自动分档
    # r364：仅宽松识别可关（策略性变更）；其余三项纯 bug 修复已固化无开关
    cfg.loose_detection = not args.no_loose_detection
    cfg.enabled = _parse_entities(args.entities, args.all_entities)
    cfg.mask_char = (args.mask_char or "＊")[:1] or "＊"
    cfg.mask_keep_head = args.mask_keep_head
    cfg.mask_keep_tail = args.mask_keep_tail
    cfg.recursive = not args.no_recursive
    cfg.use_ocr = not args.no_ocr
    # r363：默认跳过三类；--process-* 显式纳入时取消跳过（--skip-* 保留兼容）
    cfg.skip_images = not args.process_images
    # r448：--process-pdf 同时打开 PDF 扫描页处理（但不连带纳入独立图片）
    cfg.skip_scan_pages = not args.process_pdf
    cfg.skip_pdf = not args.process_pdf
    cfg.skip_ofd = not args.process_ofd
    cfg.use_ner = args.ner
    cfg.use_com = args.use_com
    cfg.pdf_mode = args.pdf_mode
    cfg.pdf_dpi = args.pdf_dpi
    cfg.verify_output = not args.no_verify_output
    cfg.ocr_sidecar = args.ocr_sidecar                  # 只管扫描型 PDF
    cfg.ocr_sidecar_images = args.ocr_sidecar_images    # 只管独立图片（r125）
    cfg.material_routing = args.material_routing
    cfg.material_profile = getattr(args, "material_profile", "")
    cfg.formula_transform = args.formula_transform
    cfg.officer_names = [x.strip() for x in args.officers.split(",") if x.strip()]
    cfg.whitelist = [x.strip() for x in args.whitelist.split(",") if x.strip()]
    # r107：强制脱敏词库——文件优先，再并入逗号分隔的 --blacklist。
    # 文件不可读时 wordlist.load 返回空表（不在此抛异常，让脱敏继续）。
    bl = []
    if getattr(args, "blacklist_file", ""):
        from . import wordlist

        bl = wordlist.load(args.blacklist_file)
    if getattr(args, "blacklist", ""):
        bl = bl + [x.strip() for x in args.blacklist.split(",") if x.strip()]
    cfg.blacklist = bl
    cfg.password = args.password
    cfg.pseudonym_randomize = not getattr(args, "no_pseudonym_randomize", False)
    # r196/r197：大批量自动分片阈值（数量维度默认 100）+ 尺寸维度（默认 1024MB）。
    # --no-batch-shard 时不参与判定；均可经 config.json 覆盖。
    cfg.batch_shard_threshold = getattr(args, "batch_shard_threshold", 100)
    cfg.batch_shard_size_mb = getattr(args, "batch_shard_size_mb", 1024.0)
    # r164：场景化隐名预设（默认不传时完全不碰 cfg，产物逐字节不变）。
    from . import presets
    presets.apply_preset(cfg, getattr(args, "preset", ""))

    # 执法证号：无论怎么配，尾部一律不保留
    if cfg.mask_keep_tail is not None:
        from .config import MASK_KEEP

        MASK_KEEP["OFFICER_ID"] = (0, min(cfg.mask_keep_tail, 0))

    # r335：映射表落盘必须设密码（空则拒绝）。前置拦截，避免分片子进程各自失败。
    # r392：--reuse-mapping 同样落盘（载入后写回），同样须密码。
    _map_needs_pw = cfg.write_mapping or cfg.reuse_mapping
    if _map_needs_pw and not cfg.password:
        print("[错误] 映射表相关操作（--write-mapping / --reuse-mapping）"
              "但未提供密码。\n"
              "       映射表含原文与假名对应关系，无密码将明文落盘。\n"
              "       请用 --password 提供密码，或去掉映射表开关。", flush=True)
        return 2
    # r339：密码强度规则（≥8 位、字母+数字），前端拦截给清晰错误。
    if _map_needs_pw:
        from .mapping import validate_password
        _pw_err = validate_password(cfg.password)
        if _pw_err:
            print("[错误] 映射表密码不合格：%s。\n"
                  "       规则：至少 8 位，且同时包含字母和数字（不区分大小写）。"
                  % _pw_err, flush=True)
            return 2
    # r392：--reuse-mapping 的目标文件必须存在且可载入，前置拦截给清楚错误。
    if cfg.reuse_mapping:
        if not os.path.isfile(cfg.reuse_mapping):
            print("[错误] --reuse-mapping 指定的映射表不存在：%s"
                  % cfg.reuse_mapping, flush=True)
            return 2
        try:
            from .mapping import MappingStore
            MappingStore.load(cfg.reuse_mapping, cfg.password)
        except Exception as exc:
            print("[错误] 历史映射表载入失败（密码不对或文件损坏）：%s"
                  % str(exc)[:120], flush=True)
            return 2
    # r173/r196：大批量短生命周期子进程分片（直击 r171 根因）。
    # 小批量（<阈值）仍走下方原进程内 pipeline.run，字节级产物逐字节不变。
    auto_shard = (not getattr(args, "no_batch_shard", False)) and \
        _should_shard(args.input, cfg.batch_shard_threshold,
                     cfg.batch_shard_size_mb)
    if getattr(args, "batch_shard", False) or auto_shard:
        from pathlib import Path as _P
        from . import batch_runner

        summary = batch_runner.run_sharded(
            args.input, cfg, cfg_json_dir=_P.cwd(),
            recursive=not args.no_recursive,
            workers=max(0, int(getattr(cfg, "batch_workers", 1) or 0)),
        )
        done = summary.get("done", 0)
        hold = summary.get("hold", 0)
        skipped = summary.get("skipped", 0)
        print()
        print(f"大批量分片处理完成：完成(有产物) {done}  隔离 {hold}  "
              f"工具跳过 {skipped}")
        print("（隔离文件见各 _batch_logs_* 目录，可二次处理；"
              "断点续跑：重跑同一命令自动跳过已完成项）")
        # r450：扫描页未脱敏告警必须显式打印——分片子进程里的 notes 不回传，
        # 父侧只能经 root_stats 拿到整数计数，此处是命令行用户唯一的可见处。
        _su = 0
        for _st in (summary.get("root_stats") or {}).values():
            try:
                _su += int((_st or {}).get("scan_unredacted", 0) or 0)
            except (TypeError, ValueError):
                pass
        if _su:
            print(f"⚠ 警告：{_su} 页扫描页未脱敏（原页含未脱敏信息已保留，"
                  f"产物禁止外发，需人工处理）")
        if getattr(args, "audit_ledger", ""):
            print("[LEDGER] 分片批处理模式暂不写审计台账（该路径无完整报告对象；"
                  "台账面向单进程批处理，可用 --no-batch-shard 走进程内路径）")
        return 0 if done > 0 else 1

    log, progress, page_progress = _cli_callbacks()

    report = pipeline.run(args.input, cfg, log=log, progress=progress,
                          page_progress_callback=page_progress,
                          mapping_path=cfg.reuse_mapping or None)
    # r164：仅 public_doc 预设附带口径说明；默认 casefile 为空串，报告不变。
    report.compliance_note = presets.compliance_note(
        getattr(args, "preset", ""))
    print()
    print(report.render())
    # r163：纯附加输出（默认关），不进 pipeline.run、不改默认产物字节。
    if getattr(args, "json_report", ""):
        from . import __version__
        from .report_json import write_machine_report
        try:
            write_machine_report(args.json_report, report, __version__)
            print(f"机器可读报告：{args.json_report}")
        except (OSError, ValueError) as exc:
            print(f"机器可读报告写出失败：{type(exc).__name__}")
            return 1
    # r222：审计台账（默认关；失败仅提示，不阻断脱敏主流程）。
    if getattr(args, "audit_ledger", ""):
        from . import __version__
        from .ledger import write_ledger_after_run
        try:
            write_ledger_after_run(
                args.audit_ledger, report, cfg, args.input, __version__)
            print(f"审计台账已追加：{args.audit_ledger}")
        except (OSError, ValueError) as exc:
            print(f"[LEDGER] 台账写入失败：{type(exc).__name__}")
    return 0 if report.ok_count > 0 or not report.results else 1


def _run_restore(args) -> int:
    from . import pipeline  # r415：延迟导入，仅主命令承担加载成本

    cfg = RedactConfig(password=args.password)

    def log(msg: str) -> None:
        print(msg, flush=True)

    try:
        report = pipeline.run_restore(args.input, cfg, args.mapping, log=log)
    except Exception as exc:
        print(f"还原失败：{exc}", file=sys.stderr)
        return 1
    print()
    print(report.render())
    # r406：与 redact 命令退出码口径对齐——空输入=0（无事可做），
    # 有输入但 0 成功=1。旧实现恒返回 0：还原全失败/全 skipped 时
    # 编排脚本按退出码判定会把「一个都没还原」当成功，进而外发
    # 未还原的脱敏稿（内部核对用途的还原失败被静默吞掉）。
    return 0 if report.ok_count > 0 or not report.results else 1


if __name__ == "__main__":
    # 支持 `python -m redact.cli redact -i …` 直接运行（与 `python main.py …` 等效）。
    # 此前缺本守卫，-m 调用会静默 exit 0，用户误以为执行成功。
    sys.exit(main())
