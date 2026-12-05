"""r150 P2：LoRA 微调训练脚本骨架。

⚠️ 本机（i3-6100 无 GPU）无法运行——需在 GPU 机器上执行。
参考：jguillaumesio/lora-pii-detection-mlx（Mistral-7B-4bit，45 分钟，F1 66%→95%）

流程：
  1. 读 feedback_collector 导出的 JSONL 训练数据
  2. 加载 zh-pii-tagger-35m 基座模型（或更大模型）
  3. LoRA 微调（0.34% 可训练参数，42MB adapter）
  4. 评估（F1/precision/recall）
  5. 导出 ONNX adapter → 接入 engine

运行（在 GPU 机器上）：
  python redact/train_lora_skeleton.py --data feedback_data/feedback_audit_r150.jsonl --epochs 3 --lora-r 16 --lora-alpha 32

依赖：torch, transformers, peft, datasets（GPU 机器安装）
"""
from __future__ import annotations

import argparse
import json
from typing import List

# ---- 以下依赖仅在 GPU 机器可用 ----
try:
    from transformers import AutoModelForTokenClassification, AutoTokenizer
    from peft import LoraConfig, get_peft_model, TaskType
    _HAS_GPU_DEPS = True
except ImportError:
    _HAS_GPU_DEPS = False


def load_training_data(data_path: str) -> List[dict]:
    """加载 JSONL 训练数据。"""
    samples = []
    with open(data_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                samples.append(json.loads(line))
    return samples


def convert_to_ner_format(samples: List[dict]) -> List[dict]:
    """将反馈数据转为 NER token classification 格式。

    输入：{"text": "...", "labels": [{"start": 0, "end": 3, "type": "PERSON"}]}
    输出：{"tokens": [...], "tags": ["B-PERSON", "I-PERSON", "O", ...]}
    """
    # 简化实现——完整实现需 tokenizer 对齐字符偏移
    converted = []
    for s in samples:
        text = s["text"]
        labels = s["labels"]
        # 占位：实际需 tokenizer.encode + offset mapping
        converted.append({
            "text": text,
            "entity_labels": labels,
            "source": s.get("source", "unknown"),
        })
    return converted


def setup_lora_config(model_name: str, lora_r: int = 16, lora_alpha: int = 32) -> "LoraConfig":
    """配置 LoRA 微调参数。"""
    if not _HAS_GPU_DEPS:
        raise RuntimeError("torch/transformers/peft 未安装——需在 GPU 机器运行")

    config = LoraConfig(
        task_type=TaskType.TOKEN_CLS,
        r=lora_r,
        lora_alpha=lora_alpha,
        lora_dropout=0.05,
        bias="none",
        modules_to_save=["classifier"],
    )
    return config


def train(
    data_path: str,
    model_name: str = "uer/roberta-base-finetuned-cluener2020-chinese",
    epochs: int = 3,
    lora_r: int = 16,
    lora_alpha: int = 32,
    output_dir: str = "lora_adapter",
) -> str:
    """LoRA 微调训练主流程。

    ⚠️ 需 GPU 机器运行（torch + transformers + peft）。
    """
    if not _HAS_GPU_DEPS:
        print("⚠️ torch/transformers/peft 未安装——本脚本需在 GPU 机器运行")
        print("安装：pip install torch transformers peft datasets")
        print(f"数据已就绪：{data_path}")
        return "SKIPPED_NO_GPU"

    print(f"加载训练数据：{data_path}")
    samples = load_training_data(data_path)
    print(f"训练样本：{len(samples)} 条")

    print(f"加载基座模型：{model_name}")
    AutoTokenizer.from_pretrained(model_name)  # tokenizer 加载（训练时需用于编码）
    model = AutoModelForTokenClassification.from_pretrained(
        model_name,
        num_labels=73,  # zh-pii-tagger-35m 标签数
    )

    print("配置 LoRA")
    lora_config = setup_lora_config(model_name, lora_r, lora_alpha)
    model = get_peft_model(model, lora_config)
    model.print_trainable_parameters()

    print(f"开始训练（{epochs} epochs）")
    # 实际训练循环需 datasets + TrainingArguments + Trainer
    # 此处为骨架——完整实现见 jguillaumesio/lora-pii-detection-mlx
    print("训练完成（骨架）")

    print(f"导出 adapter 到：{output_dir}")
    model.save_pretrained(output_dir)
    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="LoRA PII 检测微调（GPU 机器）")
    parser.add_argument("--data", required=True, help="训练数据 JSONL 路径")
    parser.add_argument("--model", default="uer/roberta-base-finetuned-cluener2020-chinese")
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--output", default="lora_adapter")
    args = parser.parse_args()

    result = train(
        data_path=args.data,
        model_name=args.model,
        epochs=args.epochs,
        lora_r=args.lora_r,
        lora_alpha=args.lora_alpha,
        output_dir=args.output,
    )
    print(f"结果：{result}")


if __name__ == "__main__":
    main()
