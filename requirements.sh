#!/usr/bin/env bash
# 一键准备运行环境：安装本项目和所需工具，安装基准，启动混元转发服务，最后检查是否就绪。
# 用法：先激活项目的 conda 环境（Python 3.12 或 3.13），再运行：
#   conda activate harness2 && bash requirements.sh            # 默认 JobBench
#   bash requirements.sh lab                                   # 其他基准
# 第一个参数之后的参数会同时传给 harness2-setup 和 harness2-check，例如 --substrate、--subset。
# 可以重复运行：已完成的步骤会跳过，转发服务会重启以加载最新的代码和 .env。
set -euo pipefail
cd "$(dirname "$0")"

BENCH="${1:-jb}"
shift || true
case "$BENCH" in
  jb | lab | wb) ;;
  *) echo "未知基准：$BENCH（可选 jb、lab、wb）" >&2; exit 1 ;;
esac

step() { printf '\n==== %s\n' "$*"; }

step "1/5 检查环境"
if [[ -z "${CONDA_PREFIX:-}" || "${CONDA_DEFAULT_ENV:-base}" == "base" ]]; then
  echo "请先激活项目的 conda 环境（不要用 base），例如：conda activate harness2" >&2
  exit 1
fi
if ! python -c 'import sys; sys.exit(not (3, 12) <= sys.version_info[:2] <= (3, 13))'; then
  echo "当前 Python 是 $(python --version 2>&1)，本项目需要 3.12 或 3.13" >&2
  exit 1
fi
if [[ ! -f .env ]]; then
  echo "缺少 .env：先运行 cp .env.example .env 并填写模型配置（混元见 docs/HUNYUAN.md）" >&2
  exit 1
fi
command -v git >/dev/null || { echo "缺少 git，请用系统包管理器安装，例如：yum install -y git" >&2; exit 1; }

step "2/5 安装本项目和 harness2-setup 需要的 uv、Node.js"
# 以可编辑模式安装本项目及 render 依赖，并注册 harness2、harness2-hunyuan 等命令。
# 版本约束以 pyproject.toml 为准，这里不重复列出。
pip install -e '.[render]'
pip install uv
if node -e 'process.exit(+process.versions.node.split(".")[0] < 20)' 2>/dev/null; then
  echo "已有 Node.js $(node --version)，跳过安装"
else
  conda install -y -c conda-forge "nodejs>=20"
fi

step "3/5 安装基准：harness2-setup $BENCH $*"
harness2-setup "$BENCH" "$@"

step "4/5 启动混元转发服务"
# 输出两项：是否配置了 hunyuan/ 模型（1/0），以及转发服务端口
read -r HY_ON HY_PORT <<<"$(python -c 'from harness2 import config as c; print(int(bool(c.hunyuan_models())), c.HUNYUAN_PORT)')"

# 端口状态：ours = 我们的转发服务，other = 被别的服务占用，down = 没有服务在监听
proxy_state() {
  python - "$HY_PORT" <<'EOF'
import json, sys, urllib.error, urllib.request
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/health", timeout=3) as r:
        print("ours" if json.load(r) == {"ok": True} else "other")
except (urllib.error.HTTPError, ValueError):
    print("other")
except OSError:
    print("down")
EOF
}

wait_for() {
  for _ in $(seq 30); do
    [[ "$(proxy_state)" == "$1" ]] && return 0
    sleep 0.5
  done
  return 1
}

if [[ "$HY_ON" != "1" ]]; then
  echo ".env 中的执行器和改进器都不是 hunyuan/ 模型，跳过"
else
  case "$(proxy_state)" in
    ours)
      echo "端口 $HY_PORT 上已有转发服务，重启以加载最新的代码和 .env"
      pkill -f 'harness2-hunyuan|harness2\.cli\.hunyuan' || true
      wait_for down || { echo "旧的转发服务没有退出，请手动结束后重试" >&2; exit 1; }
      ;;
    other)
      echo "端口 $HY_PORT 被其他服务占用。请在 .env 中换一个端口，两项要一致：" >&2
      echo "  HARNESS2_HUNYUAN_PORT=<端口>" >&2
      echo "  HARNESS2_JUDGE_BASE_URL=http://127.0.0.1:<端口>/v1" >&2
      exit 1
      ;;
  esac
  nohup harness2-hunyuan >hunyuan.log 2>&1 </dev/null &
  if wait_for ours; then
    echo "转发服务已在后台运行：http://127.0.0.1:$HY_PORT/v1，日志在 hunyuan.log"
  else
    echo "转发服务没有启动成功，hunyuan.log 的内容：" >&2
    cat hunyuan.log >&2
    exit 1
  fi
fi

step "5/5 检查是否就绪：harness2-check --bench $BENCH $*"
harness2-check --bench "$BENCH" "$@"

cat <<EOF

全部完成。先预览要跑的任务（不调用模型、不花钱），确认后去掉 --dry-run 正式运行：
  harness2 --bench $BENCH --k 1 --mode parallel --max-tasks 1 --dry-run $*
转发服务在后台运行，停止：pkill -f harness2-hunyuan
EOF
