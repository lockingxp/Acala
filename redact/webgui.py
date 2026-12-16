"""
网页界面（浏览器拖放）。

借鉴 ima.copilot 版的「浏览器拖放」交互形态，但用标准库 http.server 实现，
对最终用户**零额外依赖**（不需要 Flask / Gradio）。

两个标签页：
  · 脱敏：拖放 / 选择文件、文件夹，或填本机路径，结果打包成 zip 下载。
          r93 起默认不生成映射表（产物不可还原）；勾选「生成映射表」后，
          输出目录里的 脱敏映射表.map 会随 zip 一并打包；
  · 还原：上传脱敏稿 + 映射表(.map / .json) + 口令，还原原文并打包 zip 下载。

启动：
    python main.py web                 # 自动开浏览器
    python main.py web --port 9000 --no-browser
"""

from __future__ import annotations

import base64
import functools
import html
import io
import json
import logging
import os
import re
import tempfile
import threading
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse, parse_qs

from .config import (DEFAULT_ENABLED, ENTITY_LABELS, GUI_HIDDEN_TYPES, VALID_FACE_MODES, VALID_PDF_MODES, VALID_STRATEGIES,
                     RedactConfig)

# 任务结果：job_id -> (zip_bytes, report_text, out_dir_or_none)
# r410：容量淘汰——网页服务长期挂机时，旧任务 zip（单个可达百 MB）永久
# 驻留会持续吃内存。只保留最近 _JOBS_MAX 个，超限按登记顺序淘汰最旧。
_JOBS: Dict[str, Tuple[bytes, str, Optional[str]]] = {}
_JOBS_LOCK = threading.Lock()
_JOBS_MAX = 32


def _jobs_put(job_id: str, zip_bytes: bytes, report_text: str,
              out_dir: Optional[str]) -> None:
    """登记任务结果（线程安全；超 _JOBS_MAX 淘汰最旧）。"""
    with _JOBS_LOCK:
        _JOBS.pop(job_id, None)  # 重名（几乎不可能）也按最新计
        _JOBS[job_id] = (zip_bytes, report_text, out_dir)
        while len(_JOBS) > _JOBS_MAX:
            _JOBS.pop(next(iter(_JOBS)))


PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>不动脱敏 · 网页版</title>
<style>
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  body { font-family: -apple-system, "Microsoft YaHei", sans-serif; margin: 0;
         background: #f4f6fb; color: #1f2937; }
  .wrap { max-width: 880px; margin: 0 auto; padding: 28px 20px 60px; }
  h1 { font-size: 22px; margin: 0 0 4px; }
  .sub { color: #6b7280; font-size: 13px; margin-bottom: 16px; }
  .tabs { display: flex; gap: 6px; margin-bottom: 14px; }
  .tabs button { padding: 9px 22px; border: 1px solid #d1d5db; background: #fff;
          cursor: pointer; border-radius: 8px 8px 0 0; font: inherit; }
  .tabs button.on { background: #2563eb; color: #fff; border-color: #2563eb; }
  .card { background: #fff; border: 1px solid #e5e7eb; border-radius: 12px;
          padding: 18px; margin-bottom: 16px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }
  .drop { border: 2px dashed #9ca3af; border-radius: 12px; padding: 30px 16px;
          text-align: center; color: #6b7280; cursor: pointer; transition: .15s; }
  .drop.hot { border-color: #2563eb; background: #eff6ff; color: #1d4ed8; }
  .row { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; }
  label { font-size: 13px; color: #374151; }
  select, input[type=text], input[type=password] {
    font: inherit; padding: 7px 10px; border: 1px solid #d1d5db; border-radius: 8px;
    background: #fff; }
  input[type=text] { min-width: 320px; }
  .opts { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px,1fr));
          gap: 12px 18px; margin-top: 4px; }
  .types { display: flex; flex-wrap: wrap; gap: 4px 14px; margin-top: 4px; }
  .tchk { display: inline-flex; align-items: center; gap: 4px;
          font-size: 13px; color: #374151; cursor: pointer; }
  .tchk input { margin: 0; }
  button.primary { background: #2563eb; color: #fff; border: 0; border-radius: 8px;
          padding: 11px 22px; font-size: 15px; cursor: pointer; }
  button.primary:disabled { background: #9ca3af; cursor: not-allowed; }
  .sec-title { font-weight: 600; margin: 0 0 8px; font-size: 14px; }
  #status { margin-top: 12px; font-size: 14px; }
  pre.report { background: #0f172a; color: #e2e8f0; padding: 14px; border-radius: 10px;
          white-space: pre-wrap; word-break: break-word; max-height: 320px; overflow: auto;
          font-size: 12.5px; line-height: 1.5; }
  a.dl { display: inline-block; margin-top: 8px; background: #16a34a; color: #fff;
          padding: 9px 16px; border-radius: 8px; text-decoration: none; font-size: 14px; }
  .hint { font-size: 12px; color: #9ca3af; margin-top: 6px; }
  .ok { color: #16a34a; } .bad { color: #dc2626; }
  .bar { height: 8px; background: #e5e9ec; border-radius: 4px; overflow: hidden; margin: 12px 0; }
  .bar > i { display: block; height: 100%; width: 0; background: #2563eb; transition: .2s; }
  ul#files, ul#rfiles { list-style: none; padding: 0; margin: 10px 0 0; max-height: 180px; overflow: auto;
          font-size: 13px; }
  ul#files li, ul#rfiles li { padding: 5px 8px; border-bottom: 1px solid #f0f2f5; display: flex;
          justify-content: space-between; gap: 10px; }
  ul#files li a, ul#rfiles li a { color: #dc2626; cursor: pointer; text-decoration: none; }
  .stat { font-weight: 600; color: #16a34a; margin-bottom: 6px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>不动脱敏 · 网页版</h1>
  <div class="sub">本机离线运行，文件不上传任何外部服务器。两个标签页：脱敏 / 还原。</div>

  <div class="tabs">
    <button id="t1" class="on" onclick="tab(0)">脱敏</button>
    <button id="t2" onclick="tab(1)">还原</button>
    <button id="t3" onclick="tab(2)">复核</button>
  </div>

  <!-- ===================== 脱敏 ===================== -->
  <div id="p1">
    <div class="card">
      <div id="drop" class="drop">
        <div style="font-size:15px;">把文件或文件夹拖到这里，或 <b>点击选择</b></div>
        <div class="hint">支持 doc / wps / docx / pdf / xlsx / 图片（含扫描件 OCR）</div>
      </div>
      <input id="fileInput" type="file" multiple style="display:none">
      <input id="dirInput" type="file" webkitdirectory directory multiple style="display:none">
      <ul id="files"></ul>
      <div class="hint" id="pickRow" style="margin-top:8px;">
        <a href="#" id="pickFiles">选择文件</a> &nbsp;·&nbsp;
        <a href="#" id="pickDir">选择文件夹</a>
        &nbsp; <span id="selCount">0</span> 项已选
      </div>
    </div>

    <!-- ===================== 剪贴板脱敏（与文件拖放入口平级） ===================== -->
    <div class="card">
      <div class="sec-title">剪贴板脱敏（富格式保版式 · 不落盘 · 不可还原）</div>
      <div class="hint" style="margin-bottom:8px;">
        把剪贴板里的内容脱敏，结果展示并自动写回剪贴板。
        <b>保版式</b>：若剪贴板含从 Word/PDF 复制来的 HTML 富格式（表格、加粗等），将只脱敏文字、原样保留版式回写；仅含纯文本时按纯文本处理。
        <b>不生成映射表，脱敏稿不可还原</b>，请确认无误再粘贴敏感内容。
        无硬性字数上限（受内存限制）；启用「中文 NER」时超长文本会变慢，单次建议 ≤ 200 KB。
      </div>
      <textarea id="clipIn" rows="6" style="width:100%; font:inherit; padding:8px;
                border:1px solid #d1d5db; border-radius:8px;"
        placeholder="在此粘贴要脱敏的纯文本（或点「读取剪贴板」）"></textarea>
      <div class="row" style="margin-top:8px;">
        <button id="clipRead" type="button">读取剪贴板</button>
        <button id="clipRun" class="primary" type="button">剪贴板脱敏</button>
        <span id="clipStatus" style="font-size:13px;"></span>
      </div>
      <textarea id="clipOut" rows="6" readonly style="width:100%; font:inherit; padding:8px;
                border:1px solid #d1d5db; border-radius:8px; margin-top:8px; display:none;"></textarea>
      <div id="clipWarn" class="hint bad" style="margin-top:6px; display:none;"></div>
    </div>

    <!-- r336 / Z-0044：AI 回稿回填 -->
    <details class="card">
      <summary class="sec-title" style="cursor:pointer;">AI 回稿回填（把 AI 返回文本里的假名换回原文 · 本地不联网）</summary>
      <div class="hint" style="margin:8px 0;">
        必须用<b>产生这批假名的同一张映射表</b>（假名按批次随机，跨批次不通用）；
        全程本地内存处理，不写盘、不联网、不改动映射表；结果请人工复核。
      </div>
      <div class="row">
        <input id="aiMapPath" type="text" placeholder="映射表 .map 的本机路径">
        <input id="aiMapPwd" type="password" placeholder="映射表密码" style="width:160px;">
      </div>
      <textarea id="aiIn" rows="5" style="width:100%; font:inherit; padding:8px;
                border:1px solid #d1d5db; border-radius:8px; margin-top:8px;"
        placeholder="在此粘贴 AI 返回的含假名文本"></textarea>
      <div class="row" style="margin-top:8px;">
        <button id="aiRestoreRun" class="primary" type="button">回填为原文</button>
        <span id="aiRestoreStatus" style="font-size:13px;"></span>
      </div>
      <textarea id="aiOut" rows="5" readonly style="width:100%; font:inherit; padding:8px;
                border:1px solid #d1d5db; border-radius:8px; margin-top:8px;"></textarea>
    </details>

    <div class="card">
      <div class="sec-title">本机路径（直接处理，输出 _脱敏 落在源路径旁）</div>
      <div class="row">
        <input id="localPath" type="text" placeholder="例如 D:\案卷\张三案 或 D:\案卷\处罚决定书.docx">
        <button id="usePath" type="button">用这个路径</button>
      </div>
      <div class="hint">留空则使用上方拖入/选择的文件。</div>
    </div>

    <div class="card">
      <div class="sec-title">脱敏选项</div>
      <div class="opts">
        <div><label>策略</label><br>
          <select id="strategy">
            <option value="pseudonym">假名替换（默认）</option>
            <option value="mask">等长遮罩</option>
            <option value="per_type">按类型分别配置</option>
            <option value="surname">公示隐名（保留姓氏＋某，不可还原）</option>
            <option value="placeholder">类型占位符（人名1/地址1/机构1）</option>
          </select></div>
        <div><label>公示场景</label><br>
          <label style="font-weight:normal"><input id="detectSeals" type="checkbox"> 报告疑似印章区域（只提示）</label></div>
        <div><label>人脸处理（肖像）</label><br>
          <select id="faceMode">
            <option value="off">关闭（默认）</option>
            <option value="report">只报告疑似人脸区域（不改图）</option>
            <option value="mask">报告并像素级涂黑（不可逆，可能盖住正文）</option>
          </select></div>
        <div><label>还原凭据</label><br>
          <label style="font-weight:normal"><input id="writeMapping" type="checkbox"> 生成映射表与报告原文节选（可还原）</label></div>
        <div><label>附加工件</label><br>
          <label style="font-weight:normal"><input id="ocrSidecar" type="checkbox"> 扫描型 PDF 附带 OCR 文字版（<code>_脱敏_OCR.txt</code>，文本已脱敏、写前查残留）</label><br>
          <label style="font-weight:normal"><input id="ocrSidecarImages" type="checkbox"> 独立图片附带 OCR 文字版（证据材料图片一般无需开启，默认关）</label><br>
          <label style="font-weight:normal">材料模板（关闭 / 自动判定 / 手动指定）：
            <select id="materialProfile">__MATERIAL_PROFILE_OPTIONS__</select></label>
          <div class="hint" style="margin:2px 0 6px;">选「自动判定」或具体模板会自动启用材料路由；具体模板整批强制套用。模板只增不减，报告备注写明行业与人工复核项。</div>
          <label style="font-weight:normal"><input id="formulaTransform" type="checkbox"> 金额/日期公式变形（同案卷同公式保比例，默认关）</label></div>
        <div><label>中文 NER</label><br>
          <select id="ner">
            <option value="auto">自适应（按本机性能自动选，推荐）</option>
            <option value="dict">仅内置词典（零依赖，常驻最小）</option>
            <option value="jieba">词典+jieba 分词（MIT，纯本地，识别更稳）</option>
            <option value="off">关闭 NER（只跑规则层）</option>
          </select></div>
        <div><label>PDF 模式</label><br>
          <select id="pdf">
            <option value="clean">真清洗（删原文重绘，默认）</option>
            <option value="raster">整页光栅化涂黑</option>
            <option value="overlay">仅覆盖层遮罩</option>
          </select></div>
        <div><label>执法人员姓名（逗号分隔，强制脱敏）</label><br>
          <input id="officers" type="text" placeholder="如 张伟,李洋" style="min-width:200px;"></div>
        <div><label>强制脱敏词库（每行一个词，# 注释；优先于白名单）</label><br>
          <textarea id="blacklist" name="blacklist" rows="3" style="min-width:240px;"
            placeholder="每行一个词，不填即不启用；识别器漏掉的命中会被强制遮罩">__BLACKLIST_TEXT__</textarea></div>
        <div><label>豁免词库（白名单，每行一个词，# 注释；这些词不脱敏）</label><br>
          <textarea id="whitelist" name="whitelist" rows="3" style="min-width:240px;"
            placeholder="每行一个词，不填即不启用；如需保留的机关全称">__WHITELIST_TEXT__</textarea></div>
        <div><label>映射表密码（可留空）</label><br>
          <input id="password" type="password" style="min-width:160px;"></div>
        <div><label>扫描件 OCR</label><br>
          <select id="ocr"><option value="on">开启</option><option value="off">关闭</option></select></div>
        <div><label>实体类型（不勾选即不脱敏该类信息）</label><br>
          <div class="types">__TYPE_CHECKBOXES__</div></div>
        <details style="grid-column:1/-1;">
          <summary style="cursor:pointer;color:#5b6b7f;font-size:12px;">高级选项（脱敏质量与安全，默认与本版一致）</summary>
          <div class="hint" style="margin:4px 0 6px;">这些开关原本只能改 config.json。前三项直接关系漏脱与安全；未调整时产物逐字节不变。复核双阈值请在 config.json 调整。</div>
          <label style="font-weight:normal;display:block"><input id="overlapTrim" type="checkbox"> 跨类型重叠裁剪（修漏脱，r273）</label>
          <label style="font-weight:normal;display:block"><input id="mergeSameType" type="checkbox"> 同类型并集合并（修漏脱，r293）</label>
          <label style="font-weight:normal;display:block"><input id="stripActive" type="checkbox"> 剥离 SVG/HTML 脚本与外链（安全硬化，r176）</label>
          <label style="font-weight:normal;display:block"><input id="verifyOutput" type="checkbox" checked> 产物原文残留验证（默认开）</label>
          <label style="font-weight:normal;display:block"><input id="contextEnhance" type="checkbox" checked> 上下文置信度增强（默认开）</label>
          <label style="font-weight:normal;display:block"><input id="pdfRasterScan" type="checkbox" checked> 扫描页自动转图涂黑（默认开）</label>
          <label style="font-weight:normal;display:block"><input id="processScans" type="checkbox"> 处理扫描件（独立图片 + PDF 扫描页）——不勾选时独立图片不产出、PDF 扫描页原样保留（禁止外发）</label>
          <label style="font-weight:normal;display:block"><input id="pseudoRandom" type="checkbox" checked> 假名批次间随机化（默认开，r341；关闭=确定性假名，可跨批对照）</label>
        </details>
      </div>
    </div>

    <div class="card">
      <button id="run" class="primary">开始脱敏</button>
      <span id="status"></span>
      <div class="bar"><i id="bar"></i></div>
    </div>

    <div id="result"></div>

    <!-- r152：离线完整性清单入口。<details> 默认收起，不新增标签页、不改 tab()
         的 ['p1','p2','p3']，不挤占脱敏页控件（守 r140 双平台零滚动条口径）。
         独立 /api/integrity JSON 路由，不进 _build_cfg 与 merged opts 白名单，
         与脱敏默认链路完全解耦；显式点击才执行、零联网、零原文落盘。 -->
    <details class="card" id="integrityBox">
      <summary style="cursor:pointer; font-weight:600;">离线完整性清单（r151 独立工具）</summary>
      <div class="hint" style="margin-top:8px;">
        对脱敏输出根生成 SHA256 哈希链清单 / 复算校验产物是否被改动。清单与报告可独立复算、零原文；
        <b>不是</b>电子签章或可信时间戳，建议把批次聚合哈希抄录到与产物分开保管的介质作外部信任锚点。
      </div>
      <div class="row" style="margin-top:8px;">
        <input id="igPath" type="text" style="flex:1; min-width:220px;"
               placeholder="脱敏输出根目录（本机绝对路径，例如 D:\案卷\张三案_脱敏）">
      </div>
      <div class="row" style="margin-top:8px;">
        <button id="igCreate" type="button">生成完整性清单</button>
        <button id="igVerify" type="button">校验完整性清单</button>
      </div>
      <pre id="igResult" class="hint" style="margin-top:10px; white-space:pre-wrap; display:none;"></pre>
    </details>
  </div>

  <!-- ===================== 还原 ===================== -->
  <div id="p2" style="display:none">
    <div class="card">
      <div id="dropR" class="drop">
        <div style="font-size:15px;">把<b>脱敏后的文件/文件夹</b>拖到这里，或 <b>点击选择</b></div>
        <div class="hint">支持 docx / xlsx / pdf / txt 等本工具可还原的格式</div>
      </div>
      <input id="rFileInput" type="file" multiple style="display:none">
      <input id="rDirInput" type="file" webkitdirectory directory multiple style="display:none">
      <ul id="rfiles"></ul>
      <div class="hint" style="margin-top:8px;">
        <a href="#" id="rPickFiles">选择文件</a> &nbsp;·&nbsp;
        <a href="#" id="rPickDir">选择文件夹</a>
        &nbsp; <span id="rSelCount">0</span> 项已选
      </div>
    </div>

    <div class="card">
      <div class="sec-title">映射表与口令（还原必需）</div>
      <div class="row">
        <label>映射表(.map / .json)
          <input id="rMap" type="file" accept=".map,.json">
        </label>
        <label>口令 <input id="rPassword" type="password" style="min-width:160px;"></label>
      </div>
      <div class="hint">本工具默认不生成映射表；需先在「脱敏」页勾选「生成映射表与报告原文节选」并重新处理。
        映射表即结果 zip 内的 脱敏映射表.map；图片/扫描件为不可逆脱敏，无法还原。</div>
    </div>

    <div class="card">
      <button id="runR" class="primary">开始还原</button>
      <span id="statusR"></span>
      <div class="bar"><i id="barR"></i></div>
    </div>

    <div id="resultR"></div>
  </div>

  <!-- ===================== 复核（r102） ===================== -->
  <div id="p3" style="display:none">
    <div class="card">
      <div class="sec-title">复核台说明</div>
      <div class="hint">复核台依赖落盘映射表：仅当「脱敏」页勾选「生成映射表与报告原文节选」并跑出 .map 后，这里才能载入条目复核；默认不生成映射表时此处无数据可载（与「默认不可还原」口径一致）。复核稿从源文件重跑生成，仅被改动的条目使用新值，其余与正常脱敏一致；含敏感信息的复核记录/产物须本机保管、不得随脱敏稿外发。</div>
    </div>
    <div class="card">
      <div class="sec-title">1. 上传映射表并载入条目</div>
      <div class="row">
        <label>映射表(.map) <input id="rvMap" type="file" accept=".map"></label>
        <label>口令 <input id="rvPassword" type="password" style="min-width:160px;"></label>
        <label>源文件/目录(可选，上下文预览) <input id="rvLoadSource" type="file" multiple></label>
        <button id="rvLoad" type="button">载入条目</button>
      </div>
      <div class="hint" id="rvLoadHint">选「源文件/目录」后载入，会在每条命中下方显示其在原文中的上下文预览（仅本机内存计算，不写盘、不随映射表外发）。</div>
    </div>
    <div class="card">
      <div class="sec-title">2. 人工决策（保留 / 授权回填恢复原文 / 修改假名）</div>
      <div id="rvTable" class="hint">（请先载入条目）</div>
      <div class="row" style="margin-top:10px;">
        <button id="rvAllKeep" type="button">全部设为保留</button>
      </div>
      <div class="hint" style="margin-top:12px; border-left:3px solid #cbd5e1; padding-left:8px;">
        <b>AI 辅助复核（路线 C，本地模型，离线）</b>：勾选「启用 AI 辅助建议」后点击「生成 AI 建议」，仅做标记/推荐
        （审判人员姓名建议回填、案号建议保留、短名/编号混杂告警），<b>绝不自动套用</b>；是否采纳由你点击「采纳选中行建议」决定。
      </div>
      <div class="row" style="margin-top:8px;">
        <label><input id="rvAiEnabled" type="checkbox"> 启用 AI 辅助建议</label>
        <label><input id="rvAiSeg" type="checkbox"> 分词精检(jieba)</label>
        <button id="rvAiGen" type="button">生成 AI 建议</button>
        <button id="rvAiApply" type="button">采纳选中行建议</button>
      </div>
      <div class="hint" id="rvAiHint"></div>
    </div>
    <div class="card">
      <div class="sec-title">2a. 批量同代号与撤销（r131）</div>
      <div class="hint">勾选多行后填写统一代号即可批量应用；撤销 / 重做只在本页内存生效，不落盘。</div>
      <div class="row" style="margin-top:8px;">
        <input id="rvBatchAlias" type="text" placeholder="统一代号，如「某某甲」" style="min-width:220px;">
        <button id="rvBatchApply" type="button">批量设为同一代号</button>
        <button id="rvUndo" type="button" disabled>撤销</button>
        <button id="rvRedo" type="button" disabled>重做</button>
      </div>
      <div class="hint" id="rvBatchHint"></div>
    </div>
    <div class="card">
      <div class="sec-title">2b. 复核进度保存 / 恢复（r131，默认关）</div>
      <div class="hint">显式勾选后才可保存或恢复。进度文件<b>只记录决策</b>，不含任何原文或默认假名，并与当前映射表绑定；人工补录项含原文，不随进度保存，恢复后需重新录入。含敏感信息的复核记录 / 产物须本机保管、不得随脱敏稿外发。</div>
      <div class="row" style="margin-top:8px;">
        <label><input id="rvProgressEnabled" type="checkbox"> 允许保存 / 恢复复核进度</label>
        <button id="rvProgressSave" type="button" disabled>保存进度</button>
        <label>恢复文件 <input id="rvProgressFile" type="file" accept=".json,.review.json"></label>
        <button id="rvProgressRestore" type="button" disabled>恢复进度</button>
      </div>
      <div class="hint" id="rvProgressHint"></div>
    </div>
    <div class="card">
      <div class="sec-title">2c. 人工补录漏项（r104）</div>
      <div class="hint">识别器漏掉的实体可在此补录：填写类型与源文件中真实存在的文本，重跑时自动补缺；替换值留空=按类型自动生成假名。</div>
      <div class="row">
        <select id="rvMType" style="min-width:150px;"></select>
        <input id="rvMText" type="text" placeholder="源文件中真实存在的文本（如漏识别的人名 / 地址片段）" style="flex:1;">
        <input id="rvMPseudo" type="text" placeholder="替换值（留空=自动）" style="min-width:170px;">
        <button id="rvMAdd" type="button">添加</button>
      </div>
      <div id="rvMList" class="hint">（无补录）</div>
    </div>
    <div class="card">
      <div class="sec-title">3. 选择源文件与导出复核稿</div>
      <div class="row">
        <input id="rvSource" type="text" placeholder="原始待脱敏源（本机文件夹或文件路径），用于重跑生成复核稿">
        <button id="rvExport" class="primary" type="button">导出复核稿</button>
      </div>
      <div class="hint">源文件须与映射表对应的那次脱敏输入一致；复核重跑沿用默认设置，若与原脱敏设置不同，未改条目可能略有差异。</div>
      <span id="rvStatus"></span>
      <div class="bar"><i id="rvBar"></i></div>
    </div>
    <div id="rvResult"></div>
  </div>
</div>

<script>
const files = [];
const rfiles = [];
function tab(i){
  ['p1','p2','p3'].forEach((id,k)=>{
    document.getElementById(id).style.display = (k===i) ? '' : 'none';
    document.getElementById('t'+(k+1)).classList.toggle('on', k===i);
  });
  // r359：切页不再清空三个结果区（result/resultR/rvResult 本就分属
  // p1/p2/p3，隐藏它们会让切回页面时报告消失且高度突变）。结果区只在
  // 真正重跑/载入时被 showResult / 载入流程覆盖。
}

function bindDrop(ids, store){
  const dropEl = document.getElementById(ids.drop);
  const fileEl = document.getElementById(ids.file);
  const dirEl = document.getElementById(ids.dir);
  const listEl = document.getElementById(ids.list);
  const countEl = document.getElementById(ids.count);
  dropEl.addEventListener('click', () => fileEl.click());
  document.getElementById(ids.fileLink).addEventListener('click', e=>{e.preventDefault();fileEl.click();});
  document.getElementById(ids.dirLink).addEventListener('click', e=>{e.preventDefault();dirEl.click();});
  fileEl.addEventListener('change', e => addFiles(e.target.files));
  dirEl.addEventListener('change', e => addFiles(e.target.files));
  ['dragenter','dragover'].forEach(ev => dropEl.addEventListener(ev, e=>{e.preventDefault();dropEl.classList.add('hot');}));
  ['dragleave','drop'].forEach(ev => dropEl.addEventListener(ev, e=>{e.preventDefault();dropEl.classList.remove('hot');}));
  dropEl.addEventListener('drop', e=>{ if(e.dataTransfer.files) addFiles(e.dataTransfer.files); });
  function addFiles(listObj){
    for (const f of listObj) store.push(f);
    render();
  }
  function render(){
    listEl.innerHTML = '';
    if(!store.length){
      const li=document.createElement('li'); li.className='hint'; li.textContent='（未添加文件）'; listEl.appendChild(li);
    }
    store.forEach((f,i)=>{
      const li=document.createElement('li');
      const span=document.createElement('span');
      span.textContent = f.name + ' (' + (f.size/1024).toFixed(1) + 'KB)';
      const a=document.createElement('a'); a.textContent='✕';
      a.addEventListener('click', ()=>{ store.splice(i,1); render(); });
      li.appendChild(span); li.appendChild(a); listEl.appendChild(li);
    });
    countEl.textContent = store.length;
  }
  render();
}
bindDrop({drop:'drop',file:'fileInput',dir:'dirInput',list:'files',count:'selCount',fileLink:'pickFiles',dirLink:'pickDir'}, files);
bindDrop({drop:'dropR',file:'rFileInput',dir:'rDirInput',list:'rfiles',count:'rSelCount',fileLink:'rPickFiles',dirLink:'rPickDir'}, rfiles);

function opts(){
  return {
    strategy: document.getElementById('strategy').value,
    ner: document.getElementById('ner').value,
    pdf_mode: document.getElementById('pdf').value,
    detect_seals: document.getElementById('detectSeals').checked,
    face_mode: document.getElementById('faceMode').value,
    write_mapping: document.getElementById('writeMapping').checked,
    ocr_sidecar: document.getElementById('ocrSidecar').checked,
    ocr_sidecar_images: document.getElementById('ocrSidecarImages').checked,
    material_profile: document.getElementById('materialProfile').value,
    formula_transform: document.getElementById('formulaTransform').checked,
    overlap_trim: document.getElementById('overlapTrim').checked,
    merge_same_type: document.getElementById('mergeSameType').checked,
    strip_active_content: document.getElementById('stripActive').checked,
    verify_output: document.getElementById('verifyOutput').checked,
    context_enhance: document.getElementById('contextEnhance').checked,
    pdf_rasterize_scan: document.getElementById('pdfRasterScan').checked,
    process_scans: document.getElementById('processScans').checked,
    pseudonym_randomize: document.getElementById('pseudoRandom').checked,
    officers: document.getElementById('officers').value,
    blacklist: document.getElementById('blacklist').value,
    whitelist: document.getElementById('whitelist').value,
    password: document.getElementById('password').value,
    ocr: document.getElementById('ocr').value === 'on',
    types: Array.from(document.querySelectorAll('input[name=ptype]:checked'))
                 .map(x => x.value),
  };
}

const status = document.getElementById('status');
const result = document.getElementById('result');
const runBtn = document.getElementById('run');
const bar = document.getElementById('bar');

function showResult(target, statusEl, container, data){
  if (!data.ok){ statusEl.innerHTML = '<span class="bad">失败：'+htmlEscape(data.error||'未知错误')+'</span>'; return; }
  let h = '<div class="card"><div class="stat">'+htmlEscape(data.stats||'完成')+'</div>';
  if (data.out_dir) h += '<div class="hint">本机输出目录：'+htmlEscape(data.out_dir)+'</div>';
  h += '<a class="dl" href="'+data.download+'">下载结果 zip</a>';
  h += '<pre class="report">'+htmlEscape(data.report)+'</pre></div>';
  container.innerHTML = h;
}

runBtn.addEventListener('click', async () => {
  runBtn.disabled = true; status.textContent='处理中…'; bar.style.width='8%';
  const localPath = document.getElementById('localPath').value.trim();
  try {
    let data;
    if (localPath) {
      bar.style.width='40%';
      const r = await fetch('/api/path', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({path: localPath, ...opts()})});
      bar.style.width='85%';
      data = await r.json();
    } else if (files.length) {
      const fd = new FormData();
      for (const k in (await Promise.resolve(opts()))) fd.append(k, opts()[k]);
      for (const f of files) fd.append('files', f, f.name);
      const r = await fetch('/api/redact', {method:'POST', body: fd});
      bar.style.width='85%';
      data = await r.json();
    } else {
      status.innerHTML = '<span class="bad">请先拖入文件，或填写本机路径。</span>';
      runBtn.disabled=false; return;
    }
    bar.style.width='100%';
    if (!data.ok) status.innerHTML = '<span class="bad">失败：'+htmlEscape(data.error||'未知错误')+'</span>';
    else status.innerHTML = '<span class="ok">完成。</span>';
    showResult('p1', status, result, data);
  } catch(err) {
    bar.style.width='100%';
    status.innerHTML = '<span class="bad">请求出错：'+htmlEscape(String(err))+'</span>';
  }
  runBtn.disabled = false;
});

// ---------------- 剪贴板脱敏 ----------------
const clipIn = document.getElementById('clipIn');
const clipOut = document.getElementById('clipOut');
const clipStatus = document.getElementById('clipStatus');
const clipWarn = document.getElementById('clipWarn');
const clipRun = document.getElementById('clipRun');
const clipRead = document.getElementById('clipRead');

clipRead.addEventListener('click', async () => {
  try {
    if (window.isSecureContext && navigator.clipboard.read) {
      const items = await navigator.clipboard.read();
      const item = items[0];
      if (item && item.types.includes('text/html')) {
        const blob = await item.getType('text/html');
        window._clipHtml = await blob.text();
        clipIn.value = window._clipHtml.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
        clipStatus.innerHTML = '<span class="ok">已读取 HTML 富文本（脱敏后按原版式回写）。</span>';
        return;
      }
    }
    const t = await navigator.clipboard.readText();
    window._clipHtml = "";
    clipIn.value = t || '';
    clipStatus.innerHTML = '<span class="ok">已读取纯文本剪贴板。</span>';
  } catch (e) {
    clipStatus.innerHTML = '<span class="bad">读取剪贴板失败：' + htmlEscape(String(e)) +
      '（需 https 或 localhost 授权）</span>';
  }
});

clipRun.addEventListener('click', async () => {
  const text = clipIn.value;
  if (!text.trim()) { clipStatus.innerHTML = '<span class="bad">请先粘贴或读取要脱敏的文本。</span>'; return; }
  clipRun.disabled = true; clipStatus.textContent = '脱敏中…'; clipWarn.style.display = 'none';
  try {
    const r = await fetch('/api/clipboard', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({text: text, html: window._clipHtml || "", ...opts()})});
    const data = await r.json();
    if (!data.ok) { clipStatus.innerHTML = '<span class="bad">失败：' + htmlEscape(data.error||'未知错误') + '</span>'; clipRun.disabled=false; return; }
    clipOut.value = data.text; clipOut.style.display = 'block';
    clipStatus.innerHTML = '<span class="ok">已替换 ' + (data.count||0) + ' 处；结果已生成。</span>';
    clipWarn.style.display = 'block';
    clipWarn.textContent = '警告：本次未生成映射表，脱敏稿不可还原。';
    // 写回剪贴板（需安全上下文：https 或 localhost）
    try {
      if (window.isSecureContext) {
        if (data.html) {
          await navigator.clipboard.write([new ClipboardItem({
            'text/html': new Blob([data.html], {type:'text/html'}),
            'text/plain': new Blob([data.text], {type:'text/plain'})
          })]);
        } else {
          await navigator.clipboard.writeText(data.text);
        }
      } else {
        clipWarn.textContent = '警告：当前为非安全上下文（http 非 localhost），浏览器禁止自动复制，请手动复制上方结果。';
      }
    } catch (e) {
      clipWarn.textContent = '结果已生成，但自动复制失败（' + String(e) + '），请手动复制上方结果。';
    }
  } catch (err) {
    clipStatus.innerHTML = '<span class="bad">请求出错：' + htmlEscape(String(err)) + '</span>';
  }
  clipRun.disabled = false;
});

// ---------------- AI 回稿回填（r336 / Z-0044） ----------------
const aiRestoreRun = document.getElementById('aiRestoreRun');
aiRestoreRun.addEventListener('click', async () => {
  const mapPath = document.getElementById('aiMapPath').value.trim();
  const pwd = document.getElementById('aiMapPwd').value;
  const text = document.getElementById('aiIn').value;
  const status = document.getElementById('aiRestoreStatus');
  if (!mapPath) { status.innerHTML = '<span class="bad">请填写映射表路径。</span>'; return; }
  if (!text.trim()) { status.innerHTML = '<span class="bad">请粘贴 AI 回稿文本。</span>'; return; }
  aiRestoreRun.disabled = true; status.textContent = '回填中…';
  try {
    const r = await fetch('/api/ai-restore', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({map_path: mapPath, password: pwd, text: text})});
    const data = await r.json();
    if (!data.ok) { status.innerHTML = '<span class="bad">失败：' + htmlEscape(data.error||'未知错误') + '</span>'; return; }
    document.getElementById('aiOut').value = data.text;
    status.innerHTML = '<span class="ok">已回填 ' + (data.count||0) + ' 处；本地内存处理，未写盘未联网，请人工复核。</span>';
  } catch (err) {
    status.innerHTML = '<span class="bad">请求出错：' + htmlEscape(String(err)) + '</span>';
  }
  aiRestoreRun.disabled = false;
});

// ---------------- 还原 ----------------
const statusR = document.getElementById('statusR');
const resultR = document.getElementById('resultR');
const runR = document.getElementById('runR');
const barR = document.getElementById('barR');

runR.addEventListener('click', async () => {
  const mapFile = document.getElementById('rMap').files[0];
  const pw = document.getElementById('rPassword').value;
  if (!rfiles.length){ statusR.innerHTML='<span class="bad">请先拖入脱敏文件。</span>'; return; }
  if (!mapFile){ statusR.innerHTML='<span class="bad">请上传映射表(.json)。</span>'; return; }
  runR.disabled = true; statusR.textContent='还原中…'; barR.style.width='8%';
  try {
    const fd = new FormData();
    fd.append('password', pw);
    fd.append('mapping', mapFile, mapFile.name);
    for (const f of rfiles) fd.append('files', f, f.name);
    const r = await fetch('/api/restore', {method:'POST', body: fd});
    barR.style.width='85%';
    const data = await r.json();
    barR.style.width='100%';
    if (!data.ok) statusR.innerHTML = '<span class="bad">失败：'+htmlEscape(data.error||'未知错误')+'</span>';
    else statusR.innerHTML = '<span class="ok">完成。</span>';
    showResult('p2', statusR, resultR, data);
  } catch(err) {
    barR.style.width='100%';
    statusR.innerHTML = '<span class="bad">请求出错：'+htmlEscape(String(err))+'</span>';
  }
  runR.disabled = false;
});

function htmlEscape(s){ return String(s).replace(/[&<>"']/g, c => (
  {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }

// ---------------- 复核台（r102）+ 人工补录（r104） ----------------
let rvPairs = [];
let rvManuals = [];
// r131：撤销栈（纯内存，最多 64 步），批量同代号，复核进度显式开关。
let rvHist = [], rvCursor = -1, rvGuard = false;
function rvDecisions(){
  return rvPairs.map((p,i)=>({
    i: i,
    decision: (document.querySelector('#rvTable select[data-i="'+i+'"]')||{}).value || 'keep',
    custom: (document.querySelector('#rvTable input[data-ci="'+i+'"]')||{}).value || ''
  }));
}
function rvApplyDecisions(decs, keepCustom){
  rvGuard = true;
  decs.forEach(d=>{
    const sel = document.querySelector('#rvTable select[data-i="'+d.i+'"]');
    const inp = document.querySelector('#rvTable input[data-ci="'+d.i+'"]');
    if (sel) sel.value = d.decision;
    if (inp && !keepCustom) inp.value = d.custom || '';
  });
  rvGuard = false;
}
function rvPush(){
  if (rvGuard) return;
  const snap = JSON.stringify(rvDecisions());
  if (rvCursor >= 0 && rvHist[rvCursor] === snap) return;
  rvHist = rvHist.slice(0, rvCursor + 1);
  rvHist.push(snap);
  if (rvHist.length > 64) rvHist.shift();
  rvCursor = rvHist.length - 1;
  rvSyncUndo();
}
function rvSyncUndo(){
  const u = document.getElementById('rvUndo'), r = document.getElementById('rvRedo');
  if (u) u.disabled = !(rvCursor > 0);
  if (r) r.disabled = !(rvCursor < rvHist.length - 1);
}
function rvUndo(){
  if (rvCursor <= 0) return;
  rvCursor--; rvApplyDecisions(JSON.parse(rvHist[rvCursor])); rvSyncUndo();
}
function rvRedo(){
  if (rvCursor >= rvHist.length - 1) return;
  rvCursor++; rvApplyDecisions(JSON.parse(rvHist[rvCursor])); rvSyncUndo();
}
function rvInitManualTypes(){
  const sel = document.getElementById('rvMType');
  if (sel && !sel.options.length){
    __RV_TYPES__.forEach(t=>{ const o=document.createElement('option');
      o.value=t[0]; o.textContent=t[1]; sel.appendChild(o); });
  }
}
function rvLoad(){
  const mapFile = document.getElementById('rvMap').files[0];
  const pw = document.getElementById('rvPassword').value;
  const hint = document.getElementById('rvLoadHint');
  const srcFiles = document.getElementById('rvLoadSource').files;
  if(!mapFile){ hint.innerHTML='<span class="bad">请上传映射表 .map</span>'; return; }
  hint.textContent='载入中…';
  const fd = new FormData();
  fd.append('mapping', mapFile, mapFile.name);
  fd.append('password', pw);
  if (srcFiles && srcFiles.length){
    for (let k=0; k<srcFiles.length; k++){ fd.append('source', srcFiles[k], srcFiles[k].name); }
  }
  fetch('/api/review_map', {method:'POST', body: fd})
    .then(r=>r.json()).then(d=>{
      if(!d.ok){ hint.innerHTML='<span class="bad">失败：'+htmlEscape(d.error||'')+'</span>'; return; }
      rvPairs = d.pairs;
      let ok = '已载入 '+d.pairs.length+' 条';
      if (srcFiles && srcFiles.length){
        const ctxN = d.pairs.filter(p=>p.context).length;
        ok += '（上下文预览 '+ctxN+' 条）';
      }
      hint.innerHTML='<span class="ok">'+ok+'</span>';
      rvHist = []; rvCursor = -1;  // r359：撤销链只在新载入时重置
      rvRenderTable();
    }).catch(e=>{ hint.innerHTML='<span class="bad">请求出错：'+htmlEscape(String(e))+'</span>'; });
}
function rvRenderTable(){
  const t = document.getElementById('rvTable');
  if(!rvPairs.length){ t.textContent='（无条目）'; return; }
  // r359：整块 innerHTML 重建前留存用户状态——① <details> 开合（data-ty
  // 为稳定键）② 已填的决策/自定义值。否则每次重绘（如生成 AI 建议）都会
  // 折叠分组、清空已填值，表现为「有些话出现了又消失」。撤销链不在此动。
  const openState = {};
  t.querySelectorAll('details[data-ty]').forEach(d=>{
    openState[d.getAttribute('data-ty')] = d.open;
  });
  const saved = {};
  t.querySelectorAll('#rvTable select[data-i]').forEach(sel=>{
    saved['s'+sel.getAttribute('data-i')] = sel.value;
  });
  t.querySelectorAll('#rvTable input[data-ci]').forEach(inp=>{
    saved['c'+inp.getAttribute('data-ci')] = inp.value;
  });
  // 按类型分组（沿用 ENTITY_LABELS 顺序），组头显示类型标签 + 计数。
  const groups = {};
  rvPairs.forEach((p,i)=>{ (groups[p.type] = groups[p.type] || []).push(i); });
  const typeOrder = (__RV_TYPES__ || []).map(t=>t[0]);
  const ordered = Object.keys(groups).sort((a,b)=>{
    const ia = typeOrder.indexOf(a), ib = typeOrder.indexOf(b);
    return ((ia<0?999:ia)-(ib<0?999:ib)) || a.localeCompare(b);
  });
  let h = '';
  ordered.forEach(ty=>{
    const label = rvPairs[groups[ty][0]].type_label || ty;
    const idxs = groups[ty];
    h += '<details class="card" data-ty="'+htmlEscape(ty)+'" open style="margin-bottom:10px;">'
       + '<summary style="cursor:pointer;font-weight:600;">'+htmlEscape(label)
       + ' <span style="color:#9ca3af;font-weight:400;">('+idxs.length+')</span></summary>';
    h += '<table style="width:100%; border-collapse:collapse; font-size:13px; margin-top:8px;">'
       + '<tr style="text-align:left;color:#6b7280;">'
       + '<th>选</th><th>类型</th><th>原文</th><th>默认假名</th><th>决策</th><th>自定义值</th><th>AI 建议</th></tr>';
    idxs.forEach(i=>{
      const p = rvPairs[i];
      h += '<tr>'
         + '<td><input type="checkbox" data-ri="'+i+'" style="min-width:auto;"></td>'
         + '<td>'+htmlEscape(p.type_label)+'</td>'
         + '<td>'+htmlEscape(p.original)+'</td>'
         + '<td>'+htmlEscape(p.pseudonym)+'</td>'
         + '<td><select data-i="'+i+'">'
         +   '<option value="keep">保留</option>'
         +   '<option value="restore">授权回填（恢复原文）</option>'
         +   '<option value="custom">修改假名</option>'
         + '</select></td>'
         + '<td><input data-ci="'+i+'" type="text" style="min-width:160px;" placeholder="选修改假名后填写"></td>'
         + '<td style="vertical-align:top; max-width:300px; white-space:pre-wrap; color:#475569; font-size:12px;">'
         +   (p.ai ? htmlEscape(p.ai).replace(/\n/g,'<br>') : '<span style="color:#cbd5e1;">—</span>')
         + '</td>'
         + '</tr>';
      if (p.context){
        h += '<tr><td></td><td colspan="6" style="padding:2px 6px 12px;">'
           + '<div class="hint" style="margin:0;color:#64748b;">上下文预览： …'+htmlEscape(p.context)+'… </div></td></tr>';
      }
    });
    h += '</table></details>';
  });
  t.innerHTML = h;
  // r359：重建后回填开合态与已填值。
  t.querySelectorAll('details[data-ty]').forEach(d=>{
    const k = d.getAttribute('data-ty');
    if (k in openState) d.open = openState[k];
  });
  t.querySelectorAll('#rvTable select[data-i]').forEach(sel=>{
    const k = 's'+sel.getAttribute('data-i');
    if (k in saved) sel.value = saved[k];
  });
  t.querySelectorAll('#rvTable input[data-ci]').forEach(inp=>{
    const k = 'c'+inp.getAttribute('data-ci');
    if (k in saved) inp.value = saved[k];
  });
  t.querySelectorAll('#rvTable select, #rvTable input[data-ci]').forEach(el=>{
    el.addEventListener('change', rvPush);
  });
  rvPush();
}
function rvAllKeep(){
  document.querySelectorAll('#rvTable select').forEach(s=>s.value='keep');
  rvPush();
}
function rvBatchApply(){
  const hint = document.getElementById('rvBatchHint');
  const alias = (document.getElementById('rvBatchAlias').value||'').trim();
  const rows = Array.from(document.querySelectorAll('#rvTable input[data-ri]:checked'))
                    .map(el=>parseInt(el.getAttribute('data-ri'),10));
  if (!alias || !rows.length){ hint.innerHTML='<span class="bad">请勾选条目并填写统一代号</span>'; return; }
  const decs = rvDecisions();
  rows.forEach(i=>{ if (decs[i]) { decs[i].decision='custom'; decs[i].custom=alias; } });
  rvApplyDecisions(decs);
  rvPush();
  hint.innerHTML='<span class="ok">已把 '+rows.length+' 条设为同一代号「'+htmlEscape(alias)+'」</span>';
}
function rvAiGen(){
  const mapFile = document.getElementById('rvMap').files[0];
  const hint = document.getElementById('rvAiHint');
  if(!mapFile){ hint.innerHTML='<span class="bad">请先选择映射表 .map</span>'; return; }
  if(!document.getElementById('rvAiEnabled').checked){
    hint.innerHTML='<span class="bad">请先勾选「启用 AI 辅助建议」</span>'; return;
  }
  hint.textContent='生成 AI 建议中…';
  const fd = new FormData();
  fd.append('mapping', mapFile, mapFile.name);
  fd.append('password', document.getElementById('rvPassword').value);
  fd.append('ai_gen', 'true');
  fd.append('ai_seg', document.getElementById('rvAiSeg').checked ? 'true' : 'false');
  fetch('/api/review_map', {method:'POST', body: fd})
    .then(r=>r.json()).then(d=>{
      if(!d.ok){ hint.innerHTML='<span class="bad">失败：'+htmlEscape(d.error||'')+'</span>'; return; }
      let n=0;
      d.pairs.forEach(p=>{
        const t = rvPairs[p.i];
        if(t){ t.ai = p.ai; t.ai_recommend = p.ai_recommend; if(p.ai) n++; }
      });
      rvRenderTable();
      hint.innerHTML='<span class="ok">已生成 '+n+' 条 AI 建议（仅供参照，不自动套用）</span>';
    }).catch(e=>{ hint.innerHTML='<span class="bad">请求出错：'+htmlEscape(String(e))+'</span>'; });
}
function rvAiApply(){
  const hint = document.getElementById('rvAiHint');
  const rows = Array.from(document.querySelectorAll('#rvTable input[data-ri]:checked'))
                    .map(el=>parseInt(el.getAttribute('data-ri'),10));
  if(!rows.length){ hint.innerHTML='<span class="bad">请勾选要采纳建议的条目</span>'; return; }
  let applied=0;
  rows.forEach(i=>{
    const p = rvPairs[i];
    if(p && p.ai_recommend){
      const sel = document.querySelector('#rvTable select[data-i="'+i+'"]');
      if(sel){ sel.value = p.ai_recommend; applied++; }
    }
  });
  if(applied){ rvPush(); hint.innerHTML='<span class="ok">已采纳 '+applied+' 条建议到决策列（可撤销）</span>'; }
  else { hint.innerHTML='<span class="bad">勾选行均无可采纳的明确建议（如仅告警类）</span>'; }
}
function rvProgressToggle(){
  const on = document.getElementById('rvProgressEnabled').checked;
  document.getElementById('rvProgressSave').disabled = !on;
  document.getElementById('rvProgressRestore').disabled = !on;
  document.getElementById('rvProgressFile').disabled = !on;
}
function rvProgressForm(extra){
  const mapFile = document.getElementById('rvMap').files[0];
  const fd = new FormData();
  if (mapFile) fd.append('mapping', mapFile, mapFile.name);
  fd.append('password', document.getElementById('rvPassword').value);
  fd.append('enabled', document.getElementById('rvProgressEnabled').checked ? 'true' : 'false');
  if (extra) extra(fd);
  return fd;
}
function rvProgressSave(){
  const hint = document.getElementById('rvProgressHint');
  if (!rvPairs.length){ hint.innerHTML='<span class="bad">请先载入条目</span>'; return; }
  const fd = rvProgressForm(fd0=>{
    fd0.append('decisions', JSON.stringify(rvDecisions()));
    fd0.append('manual_count', String(rvManuals.length));
  });
  hint.textContent='生成进度文件中…';
  fetch('/api/review_progress_save', {method:'POST', body:fd})
    .then(r=>r.json()).then(d=>{
      if(!d.ok){ hint.innerHTML='<span class="bad">失败：'+htmlEscape(d.error||'')+'</span>'; return; }
      const blob = new Blob([d.content], {type:'application/json;charset=utf-8'});
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob); a.download = d.filename || '复核进度.review.json';
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      setTimeout(()=>URL.revokeObjectURL(a.href), 2000);
      hint.innerHTML='<span class="ok">已下载进度文件（仅决策，不含原文）</span>';
    }).catch(e=>{ hint.innerHTML='<span class="bad">请求出错：'+htmlEscape(String(e))+'</span>'; });
}
function rvProgressRestore(){
  const hint = document.getElementById('rvProgressHint');
  const f = document.getElementById('rvProgressFile').files[0];
  if (!f){ hint.innerHTML='<span class="bad">请选择进度文件</span>'; return; }
  if (!rvPairs.length){ hint.innerHTML='<span class="bad">请先载入条目</span>'; return; }
  const fd = rvProgressForm(fd0=>{ fd0.append('progress', f, f.name); });
  hint.textContent='恢复进度中…';
  fetch('/api/review_progress_restore', {method:'POST', body:fd})
    .then(r=>r.json()).then(d=>{
      if(!d.ok){ hint.innerHTML='<span class="bad">失败：'+htmlEscape(d.error||'')+'</span>'; return; }
      rvApplyDecisions(d.decisions); rvPush();
      hint.innerHTML='<span class="ok">已恢复 '+d.decisions.length+' 条决策'
                   + (d.unmatched ? '（'+d.unmatched+' 条未匹配保持默认）' : '')
                   + '；补录项需重新录入。</span>';
    }).catch(e=>{ hint.innerHTML='<span class="bad">请求出错：'+htmlEscape(String(e))+'</span>'; });
}
function rvRenderManuals(){
  const el = document.getElementById('rvMList');
  if(!rvManuals.length){ el.textContent='（无补录）'; return; }
  let h = '<table style="width:100%; border-collapse:collapse; font-size:13px;">'
       + '<tr style="text-align:left;color:#6b7280;"><th>类型</th><th>原文</th><th>替换值</th><th></th></tr>';
  rvManuals.forEach((m,i)=>{
    h += '<tr>'
       + '<td>'+htmlEscape(m.label)+'</td>'
       + '<td>'+htmlEscape(m.original)+'</td>'
       + '<td>'+htmlEscape(m.pseudonym||'自动')+'</td>'
       + '<td><button type="button" data-mi="'+i+'" style="padding:2px 8px;">删除</button></td>'
       + '</tr>';
  });
  h += '</table>';
  el.innerHTML = h;
  el.querySelectorAll('button[data-mi]').forEach(b=>b.addEventListener('click',()=>{
    rvManuals.splice(parseInt(b.getAttribute('data-mi'),10),1);
    rvRenderManuals();
  }));
}
document.getElementById('rvMAdd').addEventListener('click', ()=>{
  rvInitManualTypes();
  const sel = document.getElementById('rvMType');
  const t = sel.value, label = sel.options[sel.selectedIndex].textContent;
  const text = document.getElementById('rvMText').value.trim();
  const pseudo = document.getElementById('rvMPseudo').value.trim();
  if(!t || !text){ document.getElementById('rvMList').innerHTML='<span class="bad">类型与原文不能为空</span>'; return; }
  if(rvManuals.some(m=>m.type===t && m.original.replace(/\s/g,'')===text.replace(/\s/g,''))){
    document.getElementById('rvMList').innerHTML='<span class="bad">该补录条目已存在</span>'; return;
  }
  rvManuals.push({type:t, label:label, original:text, pseudonym:pseudo});
  rvRenderManuals();
  document.getElementById('rvMText').value=''; document.getElementById('rvMPseudo').value='';
});
document.getElementById('rvLoad').addEventListener('click', rvLoad);
document.getElementById('rvAllKeep').addEventListener('click', rvAllKeep);
document.getElementById('rvBatchApply').addEventListener('click', rvBatchApply);
document.getElementById('rvUndo').addEventListener('click', rvUndo);
document.getElementById('rvRedo').addEventListener('click', rvRedo);
document.getElementById('rvProgressEnabled').addEventListener('change', rvProgressToggle);
document.getElementById('rvProgressSave').addEventListener('click', rvProgressSave);
document.getElementById('rvProgressRestore').addEventListener('click', rvProgressRestore);
document.getElementById('rvAiGen').addEventListener('click', rvAiGen);
document.getElementById('rvAiApply').addEventListener('click', rvAiApply);
rvProgressToggle();
document.getElementById('rvExport').addEventListener('click', ()=>{
  const mapFile = document.getElementById('rvMap').files[0];
  const pw = document.getElementById('rvPassword').value;
  const source = document.getElementById('rvSource').value.trim();
  const st = document.getElementById('rvStatus');
  const bar = document.getElementById('rvBar');
  if(!mapFile){ st.innerHTML='<span class="bad">请上传映射表 .map</span>'; return; }
  if(!source){ st.innerHTML='<span class="bad">请填写源文件路径</span>'; return; }
  if(!rvPairs.length){ st.innerHTML='<span class="bad">请先载入条目</span>'; return; }
  const decisions = rvPairs.map((p,i)=>({
    i: i,
    decision: (document.querySelector('#rvTable select[data-i="'+i+'"]')||{}).value || 'keep',
    custom: (document.querySelector('#rvTable input[data-ci="'+i+'"]')||{}).value || ''
  }));
  const fd = new FormData();
  fd.append('mapping', mapFile, mapFile.name);
  fd.append('password', pw);
  fd.append('source', source);
  fd.append('decisions', JSON.stringify(decisions));
  fd.append('manuals', JSON.stringify(rvManuals.map(m=>({type:m.type, original:m.original, pseudonym:m.pseudonym}))));
  const btn = document.getElementById('rvExport');
  btn.disabled = true; st.textContent='导出中…'; bar.style.width='8%';
  fetch('/api/review_export', {method:'POST', body: fd})
    .then(r=>r.json()).then(d=>{
      bar.style.width='100%';
      if(!d.ok){ st.innerHTML='<span class="bad">失败：'+htmlEscape(d.error||'')+'</span>'; btn.disabled=false; return; }
      st.innerHTML='<span class="ok">完成。</span>';
      showResult('p3', st, document.getElementById('rvResult'), d);
    }).catch(e=>{ bar.style.width='100%'; st.innerHTML='<span class="bad">请求出错：'+htmlEscape(String(e))+'</span>'; btn.disabled=false; })
    .finally(()=>{ btn.disabled=false; });
});

// r152：离线完整性清单入口。独立 /api/integrity JSON 路由，不进脱敏配置链；
// <details> 默认收起，显式点击才执行、零联网、零原文落盘。
async function igCall(action){
  const out = document.getElementById('igResult');
  const p = document.getElementById('igPath').value.trim();
  if(!p){ out.style.display=''; out.textContent='请填写脱敏输出根目录（本机绝对路径）'; return; }
  out.style.display=''; out.textContent='处理中…';
  try{
    const r = await fetch('/api/integrity', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({action: action, path: p})});
    const d = await r.json();
    out.textContent = d.text || ('（无输出）' + (d.error ? '错误：'+d.error : ''));
  }catch(e){ out.textContent='请求出错：'+String(e); }
}
document.getElementById('igCreate').addEventListener('click', ()=>igCall('create'));
document.getElementById('igVerify').addEventListener('click', ()=>igCall('verify'));
</script>
</body>
</html>"""


# 实体类型复选框：默认启用项勾选，可选项（日期/金额/账号/权属证书/坐标）不勾。
# 注入 PAGE 占位符——与桌面 GUI 的类型开关区保持一致（r61）。
# r107：CUSTOM（强制脱敏词）不进类型复选框——它由词库驱动而非识别器，
# 勾选/取消都不影响词库命中，放在这里会误导用户（与 GUI 类型框同口径）。
_TYPE_CHECKBOXES = "".join(
    '<label class="tchk"><input type="checkbox" name="ptype" value="%s" %s>'
    '<span title="%s">%s</span></label>' % (
        key, "checked" if key in DEFAULT_ENABLED else "", key, label,
    )
    for key, label in ENTITY_LABELS.items() if key not in GUI_HIDDEN_TYPES
)
PAGE = PAGE.replace("__TYPE_CHECKBOXES__", _TYPE_CHECKBOXES)

# r107：词库 textarea 预填当前词库文件内容（纯本地读取，离线）。
# 文件默认不存在 → textarea 留空（=不启用），与 GUI 对话框同口径。
from . import wordlist as _wordlist_mod

try:
    _BL_FILE = _wordlist_mod.default_path()
    _BL_TEXT = ""
    if os.path.isfile(_BL_FILE):
        with open(_BL_FILE, "r", encoding="utf-8", errors="replace") as _fh:
            _BL_TEXT = _fh.read()
except OSError:
    _BL_TEXT = ""
PAGE = PAGE.replace("__BLACKLIST_TEXT__", html.escape(_BL_TEXT))

# r109：豁免词库（白名单）textarea 同口径预填
try:
    _WL_FILE = _wordlist_mod.default_path(_wordlist_mod.WHITELIST_FILENAME)
    _WL_TEXT = ""
    if os.path.isfile(_WL_FILE):
        with open(_WL_FILE, "r", encoding="utf-8", errors="replace") as _fh:
            _WL_TEXT = _fh.read()
except OSError:
    _WL_TEXT = ""
PAGE = PAGE.replace("__WHITELIST_TEXT__", html.escape(_WL_TEXT))

# r104：复核页补录区类型下拉数据（实体类型 -> 中文标签）
_RV_TYPES_JSON = json.dumps(list(ENTITY_LABELS.items()), ensure_ascii=False)
PAGE = PAGE.replace("__RV_TYPES__", _RV_TYPES_JSON)


def _material_profile_options() -> str:
    """r140：网页端材料模板下拉选项（纯本地数据，不联网）。

    与 GUI 的三态下拉同口径：关闭 / 自动判定 / 27 类跨行业模板，
    按行业用 optgroup 分组，每项 title 给出人工复核项与规范依据。
    """
    from . import material as _m

    parts = [
        '<option value="">关闭材料路由（默认）</option>',
        '<option value="__AUTO__">自动判定（按文件名）</option>',
    ]
    for sector in _m.sectors():
        parts.append('<optgroup label="%s">' % html.escape(sector, quote=True))
        for p in _m.list_profiles():
            if p.sector != sector:
                continue
            tip = "行业：%s｜建议人工复核：%s｜依据：%s" % (
                sector, "、".join(p.focus[:3]), p.basis)
            parts.append(
                '<option value="%s" title="%s">%s</option>' % (
                    html.escape(p.key, quote=True),
                    html.escape(tip, quote=True),
                    html.escape(p.label)))
        parts.append("</optgroup>")
    return "".join(parts)


PAGE = PAGE.replace("__MATERIAL_PROFILE_OPTIONS__", _material_profile_options())


# ---------------------------------------------------------------- 工具函数

def _as_bool(value) -> bool:
    """表单值统一转布尔（r93）。

    FormData.append 会把 false 变成字符串 "false"，直接 bool("false") 得到 True
    ——网页上传路径下 detect_seals / 关闭 OCR 等开关此前会「勾不勾都生效」。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "off", "no")
    return bool(value)


def _integrity_action(opts: dict) -> dict:
    """r152：离线完整性清单的网页端纯函数入口（可单测，无需起服务）。

    与脱敏配置链完全解耦：不读 _build_cfg、不进 merged opts 白名单、不调用
    pipeline.run。仅接受 ``action`` = create / verify 与本机 ``path``，
    输出纯文本结论（零原文、零联网）。返回 ``{"ok", "text", "error"}``。
    """
    from . import integrity

    action = str(opts.get("action", "") or "")
    path = str(opts.get("path", "") or "").strip()
    if action not in ("create", "verify"):
        return {"ok": False, "text": "", "error": "action 仅支持 create / verify"}
    if not path:
        return {"ok": False, "text": "", "error": "路径为空"}

    lines: List[str] = []
    if action == "create":
        try:
            target, manifest = integrity.create_manifest(path)
        except (OSError, ValueError, TypeError) as exc:
            return {"ok": False, "text": "",
                    "error": f"生成失败：{type(exc).__name__}: {exc}"}
        s = manifest["summary"]  # type: ignore[index]
        lines.append("[integrity] 完整性清单已生成")
        lines.append(f"  路径：{target}")
        lines.append(f"  纳入文件数：{s['file_count']}")      # type: ignore[index]
        lines.append(f"  总字节数：{s['total_bytes']}")       # type: ignore[index]
        lines.append(f"  批次聚合哈希：{s['batch_digest']}")    # type: ignore[index]
        lines.append("  建议：把批次聚合哈希抄录到与产物分开保管的介质作外部信任锚点。")
        lines.append("  边界：" + integrity.DISCLAIMER)
        return {"ok": True, "text": "\n".join(lines), "error": ""}

    try:
        report = integrity.verify_manifest(path)
    except FileNotFoundError:
        return {"ok": False, "text": "", "error": "清单文件不存在，请先生成"}
    except (OSError, ValueError, KeyError, TypeError,
            json.JSONDecodeError) as exc:
        return {"ok": False, "text": "",
                "error": f"校验失败：{type(exc).__name__}: {exc}"}
    return {"ok": report.passed, "text": report.render(), "error": ""}


def _clipboard_action(opts: dict) -> dict:
    """剪贴板脱敏（网页端）：零落盘、不生成映射表（不可还原）、保版式。
    若传入 ``html`` 富格式则只脱敏文本节点并原样保留版式回写；否则纯文本。
    复用与文件脱敏一致的 ``_build_cfg``，返回 ``{"ok", "text", "html", "count", "error"}``。
    """
    cfg = _build_cfg(opts)
    from .formats.txt_handler import redact_text_in_memory
    from .formats.rich_text import redact_rich_html
    from .mapping import MappingStore
    from . import ner as _ner
    from .engine import RedactionEngine
    html_src = opts.get("html") or ""
    if not isinstance(html_src, str):
        # r438：/api/clipboard 的 JSON opts 可传任意类型，非字符串会在
        # 下方 .strip() 处 AttributeError 穿透 except 列表裸崩。
        html_src = ""
    try:
        mapping = MappingStore(cfg.password, cfg.session_salt)
        ner_inst = _ner.get_ner(cfg.use_ner)
        engine = RedactionEngine(cfg, ner=ner_inst, formula_seed="")
        if html_src.strip():
            out_html, out_text, count = redact_rich_html(html_src, engine, mapping)
            return {"ok": True, "text": out_text, "html": out_html, "count": count, "error": ""}
        text = opts.get("text")
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "text": "", "html": "", "count": 0, "error": "请输入要脱敏的文本"}
        result, count = redact_text_in_memory(text, engine, mapping)
        return {"ok": True, "text": result, "html": "", "count": count, "error": ""}
    except (RuntimeError, ValueError, MemoryError) as exc:
        return {"ok": False, "text": "", "html": "", "count": 0,
                "error": f"脱敏失败：{type(exc).__name__}: {exc}"}


def _ai_restore_action(opts: dict) -> dict:
    """AI 回稿回填（r336 / Z-0044，网页端）：含假名文本 → 原文。

    纯本地内存：不写盘、不联网、不改映射表。map_path 为本地映射表路径
    （本工具本就是本地单机，restore 接口同样按本地路径读）。返回
    {"ok","text","count","error"}。r334 后假名批次间随机，必须用对的映射表。
    """
    from .mapping import MappingStore, restore_ai_text

    text = opts.get("text")
    map_path = str(opts.get("map_path") or "")
    password = str(opts.get("password") or "")
    if not isinstance(text, str) or not text.strip():
        return {"ok": False, "text": "", "count": 0, "error": "请输入 AI 回稿文本"}
    if not map_path or not os.path.isfile(map_path):
        return {"ok": False, "text": "", "count": 0, "error": "映射表文件不存在"}
    try:
        store = MappingStore.load(map_path, password)
        result, count = restore_ai_text(text, store)
        return {"ok": True, "text": result, "count": count, "error": ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "text": "", "count": 0,
                "error": "回填失败：%s: %s" % (type(exc).__name__, exc)}


def _build_cfg(opts: dict) -> RedactConfig:
    cfg = RedactConfig()
    strategy = opts.get("strategy", "pseudonym")
    cfg.strategy = strategy if strategy in VALID_STRATEGIES else "pseudonym"
    cfg.detect_seals = _as_bool(opts.get("detect_seals", False))
    face_mode = opts.get("face_mode", "off")
    cfg.face_mode = face_mode if face_mode in VALID_FACE_MODES else "off"
    cfg.write_mapping = _as_bool(opts.get("write_mapping", False))
    # r119/r125：扫描型 PDF 与独立图片各自独立开关，互不联动、默认关
    cfg.ocr_sidecar = _as_bool(opts.get("ocr_sidecar", False))
    cfg.ocr_sidecar_images = _as_bool(opts.get("ocr_sidecar_images", False))
    # r140：GUI / 网页端统一用「材料模板」三态下拉。
    # 关闭(空串)->沿用显式 material_routing；自动(__AUTO__)->开启路由但不指定
    # 模板；具体 key->开启路由并强制套用。非法 key 回退自动判定，绝不把未
    # 校验的字符串传进 pipeline（CLI 侧 argparse choices 另有强校验）。
    from . import material as _material

    _mp = str(opts.get("material_profile", "") or "")
    if _mp == "__AUTO__":
        cfg.material_routing = True
        cfg.material_profile = ""
    elif _mp:
        cfg.material_routing = True
        cfg.material_profile = _mp if _mp in _material.PROFILES else ""
    else:
        cfg.material_routing = _as_bool(opts.get("material_routing", False))
        cfg.material_profile = ""
    # r136：金额/日期公式变形（默认关，用户显式勾选才生效）
    cfg.formula_transform = _as_bool(opts.get("formula_transform", False))
    # r328 / Z-0043：高级选项（脱敏质量与安全）。默认值严格取 RedactConfig，
    # 前端缺字段（老客户端/直接调 API）时回退到默认值，产物逐字节不变。
    _dc = RedactConfig()
    cfg.overlap_trim = _as_bool(opts.get("overlap_trim", _dc.overlap_trim))
    cfg.merge_same_type = _as_bool(opts.get("merge_same_type", _dc.merge_same_type))
    cfg.strip_active_content = _as_bool(opts.get("strip_active_content", _dc.strip_active_content))
    cfg.verify_output = _as_bool(opts.get("verify_output", _dc.verify_output))
    cfg.context_enhance = _as_bool(opts.get("context_enhance", _dc.context_enhance))
    cfg.pdf_rasterize_scan = _as_bool(opts.get("pdf_rasterize_scan", _dc.pdf_rasterize_scan))
    # r450：网页端补「处理扫描件」开关——此前 Web 路径的 skip_images 恒为默认
    # True，独立图片与 PDF 扫描页都无法处理且前端无入口。语义与桌面 GUI
    # 一致：同时映射独立图片与 PDF 扫描页两个字段。
    _scans = _as_bool(opts.get("process_scans", False))
    cfg.skip_images = not _scans
    cfg.skip_scan_pages = not _scans
    cfg.pseudonym_randomize = _as_bool(opts.get("pseudonym_randomize", True))
    cfg.use_ner = opts.get("ner", "auto")
    # r436：pdf_mode 只收枚举值。/api/path 的 JSON opts 可传任意类型，
    # 非字符串会穿透到 pdf_handler/output_audit 的 .lower() 裸崩。
    _pm = opts.get("pdf_mode", "clean")
    cfg.pdf_mode = _pm if _pm in VALID_PDF_MODES else "clean"
    cfg.use_ocr = _as_bool(opts.get("ocr", True))
    cfg.recursive = _as_bool(opts.get("recursive", True))
    offs = opts.get("officers", "")
    if isinstance(offs, str):
        offs = [x.strip() for x in offs.split(",") if x.strip()]
    elif isinstance(offs, (list, tuple)):
        # r436：JSON 传数组时逐元素转 str；数字/字典等杂型元素
        # 会在 rules.py 的 build_loose_pattern 处崩，先清洗。
        offs = [str(x).strip() for x in offs if str(x).strip()]
    else:
        # r436：数字等杂型原样透传会在 rules.py 迭代处 TypeError。
        offs = []
    cfg.officer_names = offs
    # r107：强制脱敏词库——表单文本按换行/逗号拆词后清洗（去注释/过短/去重）。
    # r109：豁免词库（白名单）同口径。
    from . import wordlist

    def _wl_words(raw):
        if isinstance(raw, str):
            return [x.strip() for x in re.split(r"[,\n]", raw) if x.strip()]
        if isinstance(raw, (list, tuple)):
            return [str(x).strip() for x in raw if str(x).strip()]
        return []

    bl = opts.get("blacklist", "")
    cfg.blacklist = wordlist.prepare(_wl_words(bl))
    wl = opts.get("whitelist", "")
    cfg.whitelist = wordlist.prepare(_wl_words(wl))
    # r436：密码必须为字符串——非 str 会在 mapping._derive_key 的
    # .encode() 处 AttributeError 裸崩。
    cfg.password = str(opts.get("password", "") or "")
    # 实体类型：前端勾选集合即 cfg.enabled；未提供时保持默认启用集
    types = opts.get("types")
    if isinstance(types, list) and types:
        cfg.enabled = [t for t in types if t in ENTITY_LABELS]
    return cfg


def _zip_dir(dir_path: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, fnames in os.walk(dir_path):
            for fn in fnames:
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, dir_path)
                zf.write(full, rel)
    return buf.getvalue()


def _zip_by_suffix(dir_path: str, suffix: str) -> bytes:
    """打包文件名中包含 suffix 的文件（用于还原产物 <名>_还原<ext>）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, fnames in os.walk(dir_path):
            for fn in fnames:
                base = os.path.splitext(fn)[0]
                if suffix in base:
                    full = os.path.join(root, fn)
                    zf.write(full, os.path.relpath(full, dir_path))
    return buf.getvalue()


def _parse_multipart(raw: bytes, boundary: bytes) -> List[Tuple[Optional[str], Optional[str], bytes]]:
    """极简 multipart/form-data 解析，返回 (name, filename, content)。"""
    parts: List[Tuple[Optional[str], Optional[str], bytes]] = []
    delim = b"--" + boundary
    for seg in raw.split(delim):
        if seg in (b"", b"--", b"\r\n--"):
            continue
        if seg.startswith(b"\r\n"):
            seg = seg[2:]
        if b"\r\n\r\n" not in seg:
            continue
        head, _, body = seg.partition(b"\r\n\r\n")
        if body.endswith(b"\r\n"):
            body = body[:-2]
        name = filename = None
        for line in head.split(b"\r\n"):
            low = line.lower()
            if b"content-disposition" in low:
                try:
                    cd = line.decode("utf-8", "ignore")
                except Exception:
                    cd = line.decode("latin-1", "ignore")
                m = re.search(r'name="([^"]*)"', cd)
                if m:
                    name = m.group(1)
                m = re.search(r'filename="([^"]*)"', cd)
                if m:
                    filename = m.group(1)
        parts.append((name, filename, body))
    return parts


def _relative_path_from_part(name: Optional[str], filename: str, body: bytes) -> str:
    """webkitdirectory 上传时，filename 字段可能含相对路径；否则取基名。
    并做路径穿越防护（去掉前导 / 、把 .. 替换为 _）。

    r416：盘符/UNC 逃逸防护。原实现只挡前导 `/` 与 `..`——filename 形如
    "C:/Users/x/evil.exe" 时 rel 保留盘符，os.path.join(in_dir, rel) 在
    Windows 遇带盘符参数直接返回绝对路径 → 任意路径写。修法：剥掉盘符
    前缀（"C:"）与 UNC 前缀，保留其余相对层级（webkitdirectory 的目录
    结构功能不受影响）；落盘位置恒在 in_dir 内。
    """
    if filename and ("/" in filename or "\\" in filename):
        rel = filename.replace("\\", "/")
        # 剥盘符（"C:"）与 UNC（"//server/share"）前缀，其余层级保留
        if len(rel) >= 2 and rel[1] == ":":
            rel = rel[2:]
        rel = rel.lstrip("/")
    else:
        rel = os.path.basename(filename or (name or "file"))
        rel = rel.lstrip("/")
    rel = rel.replace("..", "_").replace(":", "_")
    return rel or "file"


def _stats_of(report) -> str:
    return f"共 {len(report.results)} 个文件，替换 {report.replaced_total} 处"


# ---------------------------------------------------------------- 处理核心

def _process_local(path: str, opts: dict) -> dict:
    """直接处理本机路径（文件或文件夹）。输出落在源路径旁的 _脱敏 目录。"""
    from . import pipeline

    cfg = _build_cfg(opts)
    is_dir = os.path.isdir(path)

    report = pipeline.run([path], cfg)

    # 必须在 run 之后才能拿到真实输出文件
    pairs = pipeline.plan([path], cfg.recursive)
    out_files = [dst for _s, dst, _r in pairs if dst and os.path.isfile(dst)]
    out_root = pairs[0][2] if pairs else path

    job_id = base64.urlsafe_b64encode(os.urandom(9)).decode("ascii").rstrip("=")
    if is_dir and os.path.isdir(out_root):
        zip_bytes = _zip_dir(out_root)
        display_dir = out_root
    elif out_files:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in out_files:
                zf.write(f, os.path.basename(f))
        zip_bytes = buf.getvalue()
        display_dir = os.path.dirname(out_files[0])
    else:
        zip_bytes = b""
        display_dir = None

    _jobs_put(job_id, zip_bytes, report.render(), display_dir)
    return {"ok": True, "job_id": job_id, "out_dir": display_dir,
            "stats": _stats_of(report),
            "report": report.render(),
            "download": f"/api/download?job={job_id}"}


# ---------------------------------------------------------------------------
# r261：临时目录生命周期管理（Z-0019）
#
# 背景：webgui 的五个接口（上传脱敏、映射还原、复核台载入、复核台执行、复核
# 进度载入）都把**未脱敏原件**与**含 original 明文的 .map 映射表**写进
# tempfile.mkdtemp 建出的系统临时目录，此前从不清除，导致明文在系统临时目录
# 永久残留且无界累积——脱敏工具自身成为泄漏面，并与「默认不落映射表」的隐私
# 立场直接冲突。
#
# 方案：临时目录统一由 _tmp_cleanup 装饰器创建，并在函数退出时（含异常路径）
# 统一删除。装饰器通过 tmp_dir 关键字参数注入目录路径，被装饰函数不再自行
# mkdtemp，函数体缩进与业务行为保持不变。
# ---------------------------------------------------------------------------


def _cleanup_tmp_dir(tmp: str) -> None:
    """删除临时目录及其内容。清理失败只记日志，绝不中断主流程。"""
    if not tmp:
        return
    # r350：删除前对小文件单遍零字节覆写（反恢复纵深防御），不中断主流程。
    from .secure_cleanup import secure_rmtree
    if not secure_rmtree(tmp):
        logging.getLogger(__name__).warning("临时目录清理未完成：%s", tmp)


def _tmp_cleanup(prefix: str):
    """装饰器：函数退出时清理其使用的临时目录。

    被装饰函数须通过 ``tmp_dir`` 关键字参数接收目录路径。目录在函数进入时
    创建、函数退出时（正常返回或抛异常）删除，确保系统临时目录不残留明文。
    """

    def deco(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            tmp = tempfile.mkdtemp(prefix=prefix)
            try:
                return func(*args, tmp_dir=tmp, **kwargs)
            finally:
                _cleanup_tmp_dir(tmp)

        return wrapper

    return deco


@_tmp_cleanup("redact_web_")
def _process_upload(parts: List[Tuple[Optional[str], Optional[str], bytes]], opts: dict,
                    *, tmp_dir: Optional[str] = None) -> dict:
    """处理通过网页上传的文件（写入临时目录后跑管线，再打包结果）。"""
    from . import pipeline

    tmp = tmp_dir or ""  # 由 _tmp_cleanup 装饰器创建并负责清理
    in_dir = os.path.join(tmp, "in")
    os.makedirs(in_dir, exist_ok=True)
    form: Dict[str, str] = {}
    saved: List[str] = []
    for name, filename, body in parts:
        if filename:
            relpath = _relative_path_from_part(name, filename, body)
            dest = os.path.join(in_dir, relpath)
            os.makedirs(os.path.dirname(dest) or in_dir, exist_ok=True)
            with open(dest, "wb") as fh:
                fh.write(body)
            saved.append(dest)
        elif name:
            try:
                form[name] = body.decode("utf-8", "ignore")
            except Exception:
                form[name] = ""

    merged = dict(opts)
    for k in ("strategy", "ner", "pdf_mode", "officers", "blacklist", "whitelist",
              "password", "ocr",
              "detect_seals", "write_mapping", "face_mode", "ocr_sidecar",
              "ocr_sidecar_images", "material_routing", "material_profile",
              "formula_transform", "process_scans"):
        if k in form and form[k] != "":
            merged[k] = form[k]
    merged["recursive"] = True

    cfg = _build_cfg(merged)
    report = pipeline.run([in_dir], cfg)
    out_dir = os.path.join(tmp, "in_脱敏")
    job_id = base64.urlsafe_b64encode(os.urandom(9)).decode("ascii").rstrip("=")
    zip_bytes = _zip_dir(out_dir) if os.path.isdir(out_dir) else b""
    _jobs_put(job_id, zip_bytes, report.render(), None)
    return {"ok": True, "job_id": job_id, "out_dir": None,
            "stats": _stats_of(report),
            "report": report.render(),
            "download": f"/api/download?job={job_id}"}


@_tmp_cleanup("redact_web_restore_")
def _process_restore(parts: List[Tuple[Optional[str], Optional[str], bytes]], opts: dict,
                     *, tmp_dir: Optional[str] = None) -> dict:
    """按映射表还原上传的脱敏稿。返回可下载的还原结果 zip。"""
    from . import pipeline

    tmp = tmp_dir or ""  # 由 _tmp_cleanup 装饰器创建并负责清理
    in_dir = os.path.join(tmp, "in")
    os.makedirs(in_dir, exist_ok=True)
    map_path = os.path.join(tmp, "redact_map.json")
    form: Dict[str, str] = {}
    saved: List[str] = []

    for name, filename, body in parts:
        if filename and (name == "mapping" or filename.lower().endswith(".json")):
            with open(map_path, "wb") as fh:
                fh.write(body)
        elif filename:
            relpath = _relative_path_from_part(name, filename, body)
            dest = os.path.join(in_dir, relpath)
            os.makedirs(os.path.dirname(dest) or in_dir, exist_ok=True)
            with open(dest, "wb") as fh:
                fh.write(body)
            saved.append(dest)
        elif name:
            try:
                form[name] = body.decode("utf-8", "ignore")
            except Exception:
                form[name] = ""

    if not os.path.isfile(map_path) or not saved:
        return {"ok": False, "error": "请上传脱敏文件与映射表(.json)"}

    cfg = _build_cfg({})
    cfg.password = form.get("password", "") or opts.get("password", "")
    report = pipeline.run_restore([in_dir], cfg, map_path)
    job_id = base64.urlsafe_b64encode(os.urandom(9)).decode("ascii").rstrip("=")
    zip_bytes = _zip_by_suffix(in_dir, "_还原")  # run_restore 产物后缀
    _jobs_put(job_id, zip_bytes, report.render(), None)
    return {"ok": True, "job_id": job_id, "out_dir": None,
            "stats": f"共 {len(report.results)} 个文件，还原 {report.replaced_total} 处",
            "report": report.render(),
            "download": f"/api/download?job={job_id}"}


@_tmp_cleanup("redact_web_reviewmap_")
def _review_load_pairs(parts: List[Tuple[Optional[str], Optional[str], bytes]],
                       *, tmp_dir: Optional[str] = None) -> dict:
    """复核台：载入 .map，返回可复核条目列表（r102）。

    路线 C（AI 辅助复核）：当表单含 ``ai_gen=true`` 时，对每条目离线生成
    AI 建议（纯本地规则 + 可选 jieba），**绝不自动套用决策**。每个 pair
    始终带 ``ai``(渲染文本) 与 ``ai_recommend``(决策值或 None) 字段，未生成
    时为 None，前端按列展示。
    """
    from . import review as review_mod

    tmp = tmp_dir or ""  # 由 _tmp_cleanup 装饰器创建并负责清理
    map_path = os.path.join(tmp, "m.map")
    password = ""
    ai_gen = False
    ai_seg = False
    source_paths = []
    for name, filename, body in parts:
        if filename and (name == "mapping" or filename.lower().endswith(".map")):
            with open(map_path, "wb") as fh:
                fh.write(body)
        elif name == "password":
            try:
                password = body.decode("utf-8", "ignore")
            except Exception:
                password = ""
        elif name == "ai_gen":
            ai_gen = (body or b"").decode("utf-8", "ignore").strip().lower() in ("1", "true", "yes")
        elif name == "ai_seg":
            ai_seg = (body or b"").decode("utf-8", "ignore").strip().lower() in ("1", "true", "yes")
        elif name == "source":
            # 复核台上下文预览：临时落盘源文件，载入后扫描提取命中上下文（fail-soft）。
            try:
                ext = os.path.splitext(filename or "src")[1] or ".bin"
                sp = os.path.join(tmp, "rvsrc_%d%s" % (len(source_paths), ext))
                with open(sp, "wb") as fh:
                    fh.write(body)
                source_paths.append(sp)
            except Exception:
                pass
    if not os.path.isfile(map_path):
        return {"ok": False, "error": "请上传映射表 .map"}
    try:
        pairs = review_mod.load_review_pairs(map_path, password)
    except Exception as exc:
        return {"ok": False, "error": f"映射表载入失败：{exc}"}
    # 上下文预览（可选）：仅在用户提供源文件时提取，fail-soft，不写盘、不随映射表外发。
    contexts: dict = {}
    if source_paths:
        from . import audit as _audit
        _ctx_cache: dict = {}
        def _ctx_for(needle_norm: str) -> str:
            for sp in source_paths:
                if sp not in _ctx_cache:
                    try:
                        _ctx_cache[sp] = _audit.norm_text(_audit.extract_text(sp))
                    except Exception:
                        _ctx_cache[sp] = None
                t = _ctx_cache[sp]
                if t:
                    j = t.find(needle_norm)
                    if j >= 0:
                        # r359：只返回命中原文之外的左右两段。原先把命中点
                        # ±span 整段返回，必然把原文本身再显示一遍，与「原文」
                        # 列叠成同一段文字连续出现两次。
                        span = _audit._CONTEXT_SPAN
                        left = t[max(0, j - span):j].strip()
                        right = t[j + len(needle_norm):
                                  min(len(t), j + len(needle_norm) + span)].strip()
                        if left and right:
                            return left + " …… " + right
                        return left or right
            return ""
        for i, p in enumerate(pairs):
            try:
                contexts[i] = _ctx_for(_audit.norm_text(p.original))
            except Exception:
                contexts[i] = ""
    # 路线 C：生成 AI 建议（默认关，需显式 ai_gen 触发；离线、fail-soft）。
    ai_map: dict = {}
    if ai_gen:
        try:
            from . import review_ai
            ai_map = review_ai.suggest_all(pairs, use_segment=ai_seg)
        except Exception:
            ai_map = {}  # fail-soft：建议失败不影响复核主链路
    out = []
    for i, p in enumerate(pairs):
        s = ai_map.get(i)
        out.append({
            "i": i, "type": p.type,
            "type_label": ENTITY_LABELS.get(p.type, p.type),
            "original": p.original, "pseudonym": p.pseudonym,
            "context": contexts.get(i, ""),
            "ai": (s.render() if s else None),
            "ai_recommend": (s.recommended if s else None),
        })
    return {"ok": True, "pairs": out}


@_tmp_cleanup("redact_web_review_")
def _process_review(parts: List[Tuple[Optional[str], Optional[str], bytes]], opts: dict,
                    *, tmp_dir: Optional[str] = None) -> dict:
    """复核台：载入 .map + 源路径 + 决策，从源重跑导出复核稿 zip（r102）。

    复用 apply_review：把决策改写为映射值后从源重跑，仅被改动的条目使用新值。
    """
    from . import review as review_mod
    from .review import ReviewDecision

    tmp = tmp_dir or ""  # 由 _tmp_cleanup 装饰器创建并负责清理
    map_path = os.path.join(tmp, "review_map.map")
    source = ""
    decisions_raw = "[]"
    manuals_raw = "[]"
    password = opts.get("password") or ""
    for name, filename, body in parts:
        if filename and (name == "mapping" or filename.lower().endswith(".map")):
            with open(map_path, "wb") as fh:
                fh.write(body)
        elif name == "password":
            try:
                password = body.decode("utf-8", "ignore")
            except Exception:
                password = ""
        elif name == "source":
            try:
                source = body.decode("utf-8", "ignore").strip()
            except Exception:
                source = ""
        elif name == "decisions":
            try:
                decisions_raw = body.decode("utf-8", "ignore") or "[]"
            except Exception:
                decisions_raw = "[]"
        elif name == "manuals":
            # r104：人工补录漏项（类型 + 原文，可选自定义替换值）
            try:
                manuals_raw = body.decode("utf-8", "ignore") or "[]"
            except Exception:
                manuals_raw = "[]"
    if not os.path.isfile(map_path):
        return {"ok": False, "error": "请上传映射表 .map"}
    # r359：password 已在上面 1602 行从 opts 初始化、并在 parts 循环里按
    # name=="password" 覆盖；此处不得再重置为 opts（会吞掉前端传入的密码，
    # 导致加密映射表载入永远失败）。
    try:
        all_pairs = review_mod.load_review_pairs(map_path, password)
    except Exception as exc:
        return {"ok": False, "error": f"映射表载入失败：{exc}"}
    try:
        decs = json.loads(decisions_raw) or []
    except Exception as exc:
        return {"ok": False, "error": f"决策数据解析失败：{exc}"}
    if not source or not (os.path.isfile(source) or os.path.isdir(source)):
        return {"ok": False, "error": "请填写有效的源文件路径"}
    decisions: List[review_mod.ReviewPair] = []
    for d in decs:
        # r437：/api/review_map 的 decisions 字段是浏览器表单原文，元素
        # 可能不是对象（手改请求）；i 也可能不是数字——照
        # _review_progress_save 同款守卫，杂型条目跳过而非裸崩。
        if not isinstance(d, dict):
            continue
        try:
            idx = int(d.get("i", -1))
        except (TypeError, ValueError):
            continue
        if idx < 0 or idx >= len(all_pairs):
            continue
        base = all_pairs[idx]
        decision = d.get("decision", ReviewDecision.KEEP)
        if decision not in (ReviewDecision.KEEP, ReviewDecision.RESTORE,
                            ReviewDecision.CUSTOM):
            continue
        custom = str(d.get("custom") or "").strip()
        if decision == ReviewDecision.CUSTOM and not custom:
            return {"ok": False, "error": "「修改假名」的条目必须填写自定义值"}
        decisions.append(review_mod.ReviewPair(
            type=base.type, original=base.original, pseudonym=base.pseudonym,
            decision=decision,
            custom_pseudonym=custom if decision == ReviewDecision.CUSTOM else ""))
    # r104：人工补录漏项
    try:
        mans = json.loads(manuals_raw) or []
    except Exception as exc:
        return {"ok": False, "error": f"补录数据解析失败：{exc}"}
    manuals: List[review_mod.ManualEntry] = []
    for m in mans:
        # r437：杂型补录条目跳过（同 decisions 口径）。
        if not isinstance(m, dict):
            continue
        entry = review_mod.ManualEntry(
            type=str(m.get("type", "")),
            original=str(m.get("original", "")),
            pseudonym=str(m.get("pseudonym", "") or ""))
        if not entry.is_valid():
            return {"ok": False, "error": "补录条目的实体类型与原文不能为空"}
        manuals.append(entry)
    cfg = _build_cfg({})
    cfg.write_mapping = True
    cfg.password = password
    if os.path.isdir(source):
        out_root = source + "_复核"
    else:
        out_root = os.path.join(os.path.dirname(source),
                                os.path.splitext(os.path.basename(source))[0] + "_脱敏_复核")
    try:
        report = review_mod.apply_review(
            map_path, source, decisions, cfg, out_root_override=out_root,
            manual_entries=manuals)
    except Exception as exc:
        import traceback as _tb
        return {"ok": False, "error": f"{exc}\n{_tb.format_exc()}"}
    job_id = base64.urlsafe_b64encode(os.urandom(9)).decode("ascii").rstrip("=")
    zip_bytes = _zip_dir(out_root) if os.path.isdir(out_root) else b""
    _jobs_put(job_id, zip_bytes, report.render(), out_root)
    return {"ok": True, "job_id": job_id, "out_dir": out_root,
            "stats": _stats_of(report),
            "report": report.render(),
            "download": f"/api/download?job={job_id}"}


@_tmp_cleanup("redact_web_reviewprog_")
def _review_progress_parts(parts: List[Tuple[Optional[str], Optional[str], bytes]],
                           *, tmp_dir: Optional[str] = None):
    """r131：从 multipart 提取映射表字节、口令、决策、进度文件与显式开关。"""
    from . import review as review_mod

    map_bytes = b""
    progress_bytes = b""
    password = ""
    decisions_raw = "[]"
    manual_count = 0
    enabled = False
    for name, filename, body in parts:
        if filename and (name == "mapping" or filename.lower().endswith(".map")):
            map_bytes = body
        elif filename and name == "progress":
            progress_bytes = body
        elif name == "password":
            password = body.decode("utf-8", "ignore")
        elif name == "decisions":
            decisions_raw = body.decode("utf-8", "ignore") or "[]"
        elif name == "manual_count":
            try:
                manual_count = int(body.decode("utf-8", "ignore") or "0")
            except ValueError:
                manual_count = 0
        elif name == "enabled":
            enabled = body.decode("utf-8", "ignore").strip().lower() in ("1", "true", "yes")
    if not map_bytes:
        return None, {"ok": False, "error": "请上传映射表 .map"}
    tmp = tmp_dir or ""  # 由 _tmp_cleanup 装饰器创建并负责清理
    map_path = os.path.join(tmp, "m.map")
    with open(map_path, "wb") as fh:
        fh.write(map_bytes)
    try:
        pairs = review_mod.load_review_pairs(map_path, password)
    except Exception as exc:  # noqa: BLE001 - 映射表损坏/口令错误，统一返回可读提示
        return None, {"ok": False, "error": f"映射表载入失败：{exc}"}
    return (map_bytes, progress_bytes, pairs, decisions_raw, manual_count, enabled), None


def _base_review_pair(p):
    """把载入的 ReviewPair 转成 KEEP 基底（不改入参）。"""
    from . import review as review_mod
    return review_mod.ReviewPair(type=p.type, original=p.original,
                                pseudonym=p.pseudonym)


def _review_progress_save(parts: List[Tuple[Optional[str], Optional[str], bytes]]) -> dict:
    """r131：生成零原文的复核进度文件字节，由浏览器下载（服务端不落盘）。"""
    from . import review as review_mod
    from . import review_enhance
    from .review import ReviewDecision

    got, err = _review_progress_parts(parts)
    if err:
        return err
    map_bytes, _pb, pairs, decisions_raw, manual_count, enabled = got
    if not enabled:
        return {"ok": False, "error": "请先勾选「允许保存 / 恢复复核进度」"}
    try:
        decs = json.loads(decisions_raw) or []
    except (ValueError, TypeError) as exc:
        return {"ok": False, "error": f"决策数据解析失败：{exc}"}
    assembled = [_base_review_pair(p) for p in pairs]
    for d in decs:
        if not isinstance(d, dict):
            continue
        try:
            idx = int(d.get("i", -1))
        except (TypeError, ValueError):
            continue
        if not (0 <= idx < len(assembled)):
            continue
        base = assembled[idx]
        decision = d.get("decision", ReviewDecision.KEEP)
        custom = str(d.get("custom") or "").strip()
        if decision not in (ReviewDecision.KEEP, ReviewDecision.RESTORE,
                            ReviewDecision.CUSTOM):
            continue
        assembled[idx] = review_mod.ReviewPair(
            type=base.type, original=base.original, pseudonym=base.pseudonym,
            decision=decision,
            custom_pseudonym=(custom if decision == ReviewDecision.CUSTOM else ""))
    try:
        data = review_enhance.build_progress_bytes(
            map_bytes, assembled, manual_count, enabled=True)
    except review_enhance.ReviewProgressError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "filename": "复核进度.review.json",
            "content": data.decode("utf-8"),
            "notice": "文件仅含决策，不含原文；请本机保管、不得随脱敏稿外发。"}


def _review_progress_restore(parts: List[Tuple[Optional[str], Optional[str], bytes]]) -> dict:
    """r131：解析进度文件，返回可套回表格的决策列表。"""
    from . import review_enhance

    got, err = _review_progress_parts(parts)
    if err:
        return err
    map_bytes, progress_bytes, pairs, _decs, _mc, enabled = got
    if not enabled:
        return {"ok": False, "error": "请先勾选「允许保存 / 恢复复核进度」"}
    if not progress_bytes:
        return {"ok": False, "error": "请选择要恢复的复核进度文件"}
    base = [_base_review_pair(p) for p in pairs]
    try:
        out, unmatched = review_enhance.parse_progress_bytes(
            progress_bytes, map_bytes, base, enabled=True)
    except review_enhance.ReviewProgressError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True,
            "decisions": [
                {"i": i, "decision": p.decision, "custom": p.custom_pseudonym}
                for i, p in enumerate(out)],
            "unmatched": unmatched,
            "manual_notice": "人工补录项含原文，未随进度保存，需重新录入。"}


# ---------------------------------------------------------------- HTTP 处理

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静默
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # r416：移除 ACAO:*。本机单用户服务无跨域需求；保留 * 时任意网页
        # 可读响应（配合 /api/path 的 write_mapping 可 CSRF 抽取本机原文）。
        # 同源页面不受影响；预检请求由 do_OPTIONS 统一 403。
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, code: int, message: str) -> None:
        """r359：错误 JSON 统一中文编码——前端 htmlEscape(data.error) 直接显示它。"""
        self._send(code, json.dumps(
            {"ok": False, "error": message}, ensure_ascii=False).encode("utf-8"))

    def do_OPTIONS(self):
        # r936：兑现 _send 注释承诺——CORS 预检统一 403（本机单用户服务
        # 无跨域需求；此前 do_OPTIONS 缺失，BaseHTTPRequestHandler 默认
        # 501 也能挡预检，但与注释不符，补齐实现）。
        self._send_error(403, "本服务仅限本机同源访问。")

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            return
        if parsed.path == "/api/download":
            qs = parse_qs(parsed.query)
            job = (qs.get("job") or [""])[0]
            with _JOBS_LOCK:
                entry = _JOBS.get(job)
            if not entry:
                self._send_error(404, "任务不存在或已过期")
                return
            zip_bytes, _rep, _od = entry
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition",
                             f'attachment; filename="redacted_{job}.zip"')
            self.send_header("Content-Length", str(len(zip_bytes)))
            self.end_headers()
            self.wfile.write(zip_bytes)
            return
        self._send_error(404, "未找到")

    def do_POST(self):
        parsed = urlparse(self.path)
        # r417：Content-Length 解析放进 try 并设上限。原实现 int(...) 在
        # try 之外——畸形/缺失头抛 ValueError 直接炸掉连接线程；且无上限，
        # 超大上传会把整个进程读爆内存。上限 1GB（离线政务文书场景足够）。
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except (TypeError, ValueError):
            self._send_error(400, "Content-Length 头无效")
            return
        if length < 0 or length > 1024 * 1024 * 1024:
            self._send_error(413, "请求体过大（上限 1GB）")
            return
        try:
            raw = self.rfile.read(length) if length else b""
            if parsed.path == "/api/redact":
                ctype = self.headers.get("Content-Type", "")
                m = re.search(r"boundary=([^;]+)", ctype)
                if not m:
                    self._send_error(400, "缺少 multipart 边界，请重传文件")
                    return
                parts = _parse_multipart(raw, m.group(1).strip().encode("utf-8"))
                data = _process_upload(parts, {})
            elif parsed.path == "/api/restore":
                ctype = self.headers.get("Content-Type", "")
                m = re.search(r"boundary=([^;]+)", ctype)
                if not m:
                    self._send_error(400, "缺少 multipart 边界，请重传文件")
                    return
                parts = _parse_multipart(raw, m.group(1).strip().encode("utf-8"))
                data = _process_restore(parts, {})
            elif parsed.path == "/api/path":
                opts = json.loads(raw.decode("utf-8", "ignore") or "{}")
                path = opts.get("path", "")
                if not path or not os.path.exists(path):
                    self._send(400, json.dumps({"ok": False, "error": "路径不存在"}).encode("utf-8"))
                    return
                data = _process_local(path, opts)
            elif parsed.path == "/api/integrity":
                # r152：独立 JSON 路由，不进脱敏配置链、不调 pipeline.run。
                opts = json.loads(raw.decode("utf-8", "ignore") or "{}")
                data = _integrity_action(opts)
            elif parsed.path == "/api/clipboard":
                # 剪贴板纯文本脱敏：独立 JSON 路由，复用 _build_cfg，不调 pipeline.run；
                # 零落盘、不生成映射表（不可还原）、保版式。返回 {"ok","text","count","error"}。
                opts = json.loads(raw.decode("utf-8", "ignore") or "{}")
                data = _clipboard_action(opts)
            elif parsed.path == "/api/ai-restore":
                # r336 / Z-0044：AI 回稿回填，纯本地内存、不写盘不联网。
                opts = json.loads(raw.decode("utf-8", "ignore") or "{}")
                data = _ai_restore_action(opts)
            elif parsed.path == "/api/review_map":
                ctype = self.headers.get("Content-Type", "")
                m = re.search(r"boundary=([^;]+)", ctype)
                if not m:
                    self._send_error(400, "缺少 multipart 边界，请重传文件")
                    return
                parts = _parse_multipart(raw, m.group(1).strip().encode("utf-8"))
                data = _review_load_pairs(parts)
            elif parsed.path == "/api/review_export":
                ctype = self.headers.get("Content-Type", "")
                m = re.search(r"boundary=([^;]+)", ctype)
                if not m:
                    self._send_error(400, "缺少 multipart 边界，请重传文件")
                    return
                parts = _parse_multipart(raw, m.group(1).strip().encode("utf-8"))
                data = _process_review(parts, {})
            elif parsed.path in ("/api/review_progress_save",
                                 "/api/review_progress_restore"):
                ctype = self.headers.get("Content-Type", "")
                m = re.search(r"boundary=([^;]+)", ctype)
                if not m:
                    self._send_error(400, "缺少 multipart 边界，请重传文件")
                    return
                parts = _parse_multipart(raw, m.group(1).strip().encode("utf-8"))
                fn = (_review_progress_save if parsed.path.endswith("_save")
                      else _review_progress_restore)
                data = fn(parts)
            else:
                self._send_error(404, "未找到")
                return
        except Exception as exc:  # noqa: BLE001
            import traceback
            data = {"ok": False, "error": f"{exc}\n{traceback.format_exc()}"}
        self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"))


def launch_web(host: str = "127.0.0.1", port: int = 8723, open_browser: bool = True) -> None:
    """启动网页服务（阻塞）。Ctrl+C 退出。"""
    server = ThreadingHTTPServer((host, port), _Handler)
    url = f"http://{host}:{port}/"
    print(f"网页脱敏服务已启动：{url}")
    print("在浏览器中打开上面的地址即可拖放文件脱敏 / 还原。按 Ctrl+C 停止。")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    launch_web()
