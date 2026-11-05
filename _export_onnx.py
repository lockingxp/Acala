"""把 CLUENER2020 的 PyTorch 权重导出为**单文件** ONNX，供打包内置。

上游仓库 uer/roberta-base-finetuned-cluener2020-chinese 只提供 PyTorch 权重，
没有现成 onnx 文件（这是历史上自动下载 404 的根源），因此在打包机上自行转换。

注意：torch>=2.6 默认的 dynamo exporter 会把权重拆成外部 .data 文件，
onnxruntime 在运行时未必能正确加载（实测 logits 全 0、预测全 O），
因此这里显式走 legacy TorchScript exporter，产出单文件 model.onnx。
"""

from __future__ import annotations

import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
# PyTorch 权重源目录。体积约 390MB，属于可重建的中间产物，仓库中不保留；
# 需要重新导出时用下面的命令重新下载即可。
SRC = os.path.join(ROOT, "_model_src", "cluener")
OUT = os.path.join(ROOT, "models", "cluener_onnx")

# 上游模型仓库（只提供 PyTorch 权重，没有现成 onnx 文件）
HF_REPO = "uer/roberta-base-finetuned-cluener2020-chinese"


def ensure_src() -> str:
    """确保 PyTorch 权重就位；缺失时提示如何重新获取。"""
    if os.path.isdir(SRC) and os.path.isfile(os.path.join(SRC, "pytorch_model.bin")):
        return SRC
    print(f"[提示] 未找到 PyTorch 权重：{SRC}")
    print("       （该目录约 390MB，已作为中间产物从工作区清理）")
    print("       重新导出请执行：")
    print(f"         python -c \"from huggingface_hub import snapshot_download; "
          f"snapshot_download('{HF_REPO}', local_dir=r'{SRC}')\"")
    raise SystemExit("缺少 PyTorch 权重，无法导出 ONNX。")


def main() -> int:
    import numpy as np
    import torch
    from transformers import AutoModelForTokenClassification, AutoTokenizer

    os.makedirs(OUT, exist_ok=True)
    src = ensure_src()
    print("加载 PyTorch 权重：", src)
    model = AutoModelForTokenClassification.from_pretrained(src)
    model.eval()

    dummy = torch.ones(1, 32, dtype=torch.long)
    onnx_path = os.path.join(OUT, "model.onnx")

    print("导出 ONNX（legacy TorchScript exporter，单文件）…")
    try:
        torch.onnx.export(
            model,
            (dummy, dummy, dummy),
            onnx_path,
            input_names=["input_ids", "attention_mask", "token_type_ids"],
            output_names=["logits"],
            dynamic_axes={
                "input_ids": {0: "batch", 1: "seq"},
                "attention_mask": {0: "batch", 1: "seq"},
                "token_type_ids": {0: "batch", 1: "seq"},
                "logits": {0: "batch", 1: "seq"},
            },
            opset_version=14,
            do_constant_folding=True,
            dynamo=False,          # 关键：不用 dynamo，避免外部 .data 拆分
        )
    except TypeError:
        # 旧版 torch 没有 dynamo 参数
        torch.onnx.export(
            model,
            (dummy, dummy, dummy),
            onnx_path,
            input_names=["input_ids", "attention_mask", "token_type_ids"],
            output_names=["logits"],
            dynamic_axes={
                "input_ids": {0: "batch", 1: "seq"},
                "attention_mask": {0: "batch", 1: "seq"},
                "token_type_ids": {0: "batch", 1: "seq"},
                "logits": {0: "batch", 1: "seq"},
            },
            opset_version=14,
            do_constant_folding=True,
        )

    # 清掉可能残留的外部权重文件
    stale = os.path.join(OUT, "model.onnx.data")
    if os.path.isfile(stale):
        os.remove(stale)

    for name in ("vocab.txt", "config.json", "tokenizer_config.json",
                 "special_tokens_map.json"):
        p = os.path.join(src, name)
        if os.path.isfile(p):
            shutil.copy2(p, os.path.join(OUT, name))

    # ---- 数值校验：ONNX 必须与 PyTorch 输出一致
    import onnxruntime as ort

    sess = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
    print("ONNX 输入：", [i.name for i in sess.get_inputs()])
    print("ONNX 输出：", [o.name for o in sess.get_outputs()])

    tok = AutoTokenizer.from_pretrained(src)
    import json

    cfg = json.load(open(os.path.join(src, "config.json"), encoding="utf-8"))
    id2label = {int(k): v for k, v in cfg["id2label"].items()}

    samples = [
        "原告张伟，住址北京市海淀区中关村大街1号。",
        "该公司为北京华信科技有限公司，法定代表人王强。",
    ]
    ok = True
    for text in samples:
        enc = tok(text, return_tensors="np")
        feed = {i.name: enc[i.name].astype(np.int64) for i in sess.get_inputs()}
        ort_logits = sess.run(None, feed)[0]
        with torch.no_grad():
            pt_logits = model(
                input_ids=torch.tensor(enc["input_ids"]),
                attention_mask=torch.tensor(enc["attention_mask"]),
                token_type_ids=torch.tensor(enc["token_type_ids"]),
            ).logits.numpy()
        diff = float(np.abs(ort_logits - pt_logits).max())
        print(f"\n样本：{text}")
        print(f"  ONNX vs PyTorch 最大偏差：{diff:.6f}")
        if diff > 1e-3:
            ok = False
        pred = ort_logits[0].argmax(-1)
        toks = tok.convert_ids_to_tokens(enc["input_ids"][0])
        ents = []
        i = 0
        while i < len(pred):
            lab = id2label[int(pred[i])]
            if lab.startswith("B-"):
                ent = lab[2:]
                j = i + 1
                while j < len(pred) and id2label[int(pred[j])] == f"I-{ent}":
                    j += 1
                word = "".join(
                    w[2:] if w.startswith("##") else w
                    for w in toks[i:j] if w not in ("[CLS]", "[SEP]")
                )
                ents.append((ent, word))
                i = j
            else:
                i += 1
        print("  ONNX 识别实体：", ents)

    print("\n输出目录：", OUT)
    for f in sorted(os.listdir(OUT)):
        print("   %-24s %8.1f KB" % (f, os.path.getsize(os.path.join(OUT, f)) / 1024))
    if not ok:
        print("\n❌ 数值校验未通过")
        return 1
    print("\n✅ 数值校验通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
