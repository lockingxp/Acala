# -*- coding: utf-8 -*-
"""真实案卷漏脱审计：找出「引擎未覆盖但形态可疑」的文本片段。

审计口径（宁可多报、人工过目）：
  A. 上下文引导的人名——「当事人/证人/询问人/…」等引导词后 2~4 个汉字，
     若该区间没有被任何 span 覆盖，列为疑似漏脱；
  B. 15 位以上长数字串（证件/卡号类）未被覆盖；
  C. 地址形态（X省/X市/X区/X镇/X村/X路…X号）未被覆盖；
  D. 《书名号》紧邻的编号串（文书编号类）未被覆盖。
"""
import os
import re
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from tests.spans_diff import _collect_docx_blocks          # noqa: E402
from redact.config import RedactConfig                     # noqa: E402
from redact.engine import RedactionEngine                  # noqa: E402
from redact.mapping import MappingStore                    # noqa: E402
from redact.textnorm import FoldedText                     # noqa: E402
from redact.ner import get_ner                             # noqa: E402

DOCS = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("ACALA_BENCH_DOCS", "")
if not DOCS:
    print("用法: 传案卷目录参数或设 ACALA_BENCH_DOCS 环境变量")
    sys.exit(2)
    sys.exit(2)

cfg = RedactConfig()
cfg.use_ner = "dict"
eng = RedactionEngine(cfg, ner=get_ner("dict"))

# 引导词（人名上下文）
LEAD = (
    "当事人|被处罚人|被询问人|询问人|询问人|证人|嫌疑人|违法嫌疑人|"
    "法定代表人|负责人|委托代理人|代理人|受委托人|受托人|"
    "执法人员|承办人|办案人|送达人|代收人|告知人|申请人|举报人|投诉人|"
    "联系人|经营者|所有人|持有人|业主|户主|村民|组长|队长|校长|厂长"
)
RE_LEAD_NAME = re.compile(r"(?:%s)[:：\s]{0,2}([一-龥]{2,4})" % LEAD)
RE_LONG_DIGITS = re.compile(r"(?<![\dA-Za-z])[\dA-Za-z\-]{15,25}(?![\dA-Za-z])")
RE_ADDRISH = re.compile(r"[一-龥]{0,8}(?:省|市|区|县|镇|乡|村|路|街|巷|号院|号楼)[一-龥0-9]{0,12}")
RE_DOC_ADJ = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-]{4,20}(?=的?《)")

total_sus = 0
for fn in sorted(os.listdir(DOCS)):
    if not fn.lower().endswith((".docx", ".wps")):
        continue
    path = os.path.join(DOCS, fn)
    for part, joined in _collect_docx_blocks(path):
        folded = FoldedText(joined)
        spans = eng.find(folded, MappingStore())
        # 折叠坐标 -> 该区间是否被覆盖（对 raw 区间做覆盖判定）
        cov = []
        for s in spans:
            rs, re_ = folded.to_raw_span(s.f_start, s.f_end)
            cov.append((rs, re_))

        def covered(a, b):
            return any(cs <= a and b <= ce for cs, ce in cov)

        def overlap(a, b):
            return any(a < ce and cs < b for cs, ce in cov)

        sus = []
        for m in RE_LEAD_NAME.finditer(joined):
            ns, ne = m.start(1), m.end(1)
            name = m.group(1)
            if covered(ns, ne) or overlap(ns, ne):
                continue
            if name.endswith(("的", "在", "是", "了", "对", "向", "与", "及")):
                continue
            sus.append(("LEAD-NAME", m.group(0)))
        for m in RE_LONG_DIGITS.finditer(joined):
            if overlap(m.start(), m.end()):
                continue
            # 排除明显是日期/年份/金额的
            txt = m.group(0)
            if re.fullmatch(r"(?:19|20)\d{2}", txt[:4]) and len(txt) <= 8:
                continue
            sus.append(("LONG-NUM", txt))
        for m in RE_ADDRISH.finditer(joined):
            if overlap(m.start(), m.end()):
                continue
            sus.append(("ADDR?", m.group(0)))
        for m in RE_DOC_ADJ.finditer(joined):
            if overlap(m.start(), m.end()):
                continue
            sus.append(("DOC-ADJ?", m.group(0)))
        if sus:
            print(f"== {fn} | {part}")
            for kind, txt in sus:
                print(f"   [{kind}] {txt!r}")
                total_sus += 1
print()
print(f"疑似未覆盖片段合计：{total_sus}")
