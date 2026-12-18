#!/usr/bin/env bash
# 走马楼 Zoumalou —— Linux 本机入口（源码 + 模型 + 依赖 + 启动脚本 四件套）
# 完全离线：依赖从随包 _deps/wheels 离线安装，运行时零联网。
# 用法：
#   ./run.sh                         启动图形界面
#   ./run.sh gui                     图形界面（同上）
#   ./run.sh redact -i /path/案卷     命令行脱敏
#   ./run.sh restore -i <稿> -m <映射表.map> -p <密码>
#   ./run.sh types                   列出实体类型
#   ./run.sh test                    快层测试（开发目录）
#   ./run.sh test-full               全量测试（开发目录）
set -euo pipefail
cd "$(dirname "$0")"

PY=.venv/bin/python

# ---- 环境准备：优先用现成 venv；否则离线重建 ----
if [ ! -x "$PY" ]; then
  echo "[环境] 未发现可用 .venv，准备离线安装依赖 ..."

  # 选 Python 解释器：产物 wheel 为 cp313，须 3.13；开发目录可放宽
  BASE=""
  for cand in python3.13 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
      BASE="$(command -v "$cand")"
      break
    fi
  done
  if [ -z "$BASE" ]; then
    echo "[错误] 未找到 Python 3 解释器。请先安装 Python 3.13。" >&2
    exit 1
  fi

  V=$("$BASE" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
  if [ "$V" != "3.13" ]; then
    echo "[错误] 依赖 wheel 面向 Python 3.13，当前为 $V（$BASE）。" >&2
    echo "        请安装 Python 3.13 后重试。" >&2
    exit 1
  fi

  WHEELS="_deps/wheels"
  if [ ! -d "$WHEELS" ]; then
    echo "[错误] 未找到随包依赖：$WHEELS" >&2
    echo "        交付包应包含 _deps/wheels/*.whl；开发目录请先运行 build_linux.py --fetch-deps。" >&2
    exit 1
  fi

  "$BASE" -m venv .venv
  echo "[环境] 从随包 wheel 离线安装（不联网）..."
  # Python 3.13 venv 默认无 setuptools；jieba 等 sdist 需先装构建工具
  if [ -f _deps/build-tools.txt ]; then
    "$PY" -m pip install --no-index --find-links="$WHEELS" \
          -r _deps/build-tools.txt
  fi
  "$PY" -m pip install --no-index --find-links="$WHEELS" \
        -r _deps/requirements.txt
  echo "[环境] 就绪。"
fi

# ---- 子命令分发 ----
case "${1:-gui}" in
  test|test-full)
    if [ ! -f tests/run.py ]; then
      echo "[错误] 交付包不含 tests/，测试子命令仅在开发目录可用。" >&2
      exit 1
    fi
    TIER=fast
    [ "$1" = "test-full" ] && TIER=full
    shift
    # 屏蔽 PySide6：复现「不装 GUI 依赖」的标准测试口径，避免真实桌面事件循环挂起
    PYTHONPATH="$PWD/tests/_nogui_shim${PYTHONPATH:+:$PYTHONPATH}" \
      "$PY" tests/run.py --tier="$TIER" "$@"
    ;;
  *)
    "$PY" main.py "$@"
    ;;
esac
