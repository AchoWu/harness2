#!/usr/bin/env bash
# 安装本项目和 harness2-setup 需要的工具。
# 用法：先激活项目的 conda 环境（Python 3.12 或 3.13），再运行：
#   conda activate harness2 && bash requirements.sh
set -euo pipefail
cd "$(dirname "$0")"

if [[ -z "${CONDA_PREFIX:-}" || "${CONDA_DEFAULT_ENV:-base}" == "base" ]]; then
  echo "请先激活项目的 conda 环境（不要用 base），例如：conda activate harness2" >&2
  exit 1
fi
if ! python -c 'import sys; sys.exit(not (3, 12) <= sys.version_info[:2] <= (3, 13))'; then
  echo "当前 Python 是 $(python --version 2>&1)，本项目需要 3.12 或 3.13" >&2
  exit 1
fi

# 以可编辑模式安装本项目及 render 依赖，并注册 harness2、harness2-hunyuan 等命令。
# 版本约束以 pyproject.toml 为准，这里不重复列出。
pip install -e '.[render]'

# harness2-setup 需要 git、uv、npm（Node.js 20 及以上）
pip install uv
conda install -y -c conda-forge "nodejs>=20"

missing=0
for cmd in git uv npm harness2 harness2-hunyuan; do
  if ! command -v "$cmd" >/dev/null; then
    echo "缺少命令：$cmd" >&2
    missing=1
  fi
done
if [[ "$missing" -ne 0 ]]; then
  echo "git 需要用系统包管理器安装，例如：yum install -y git" >&2
  exit 1
fi

echo "安装完成：$(python --version 2>&1)，Node.js $(node --version)，$(uv --version)"
