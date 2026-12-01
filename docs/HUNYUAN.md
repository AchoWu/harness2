# 接入混元模型

本文记录如何让 Harness² 使用混元（Hunyuan）模型。混元网关只在一个固定地址上提供
OpenAI 兼容的 `chat.completions` 接口，并通过请求头鉴权。OpenCode 和 JobBench 评分程序
都按"baseURL + `/chat/completions`"拼接请求地址，所以中间加了一个本地转发服务
`harness2-hunyuan`。

## 支持范围

| 角色 | 是否支持 | 说明 |
|---|---|---|
| 执行器，OpenCode（`--substrate oc`） | ✅ | JobBench、LAB |
| 改进器（OpenCode 通道） | ✅ | 所有基准 |
| JobBench 评分 | ✅ | 通过 `HARNESS2_JUDGE_BASE_URL` 指向转发服务 |
| LAB 评分 | ❌ | 上游评分程序只支持 Claude、Gemini、GPT、Mistral；`harness2-check` 会提前报错 |
| WorkBuddy-Bench | ❌ | setup 强制要求 Vertex Gemini 的执行器和评分模型 |
| Codex 执行器（`--substrate cx`） | ❌ | Codex 需要 Responses API，网关不提供 |

## 配置

在 `.env` 中加入以下设置（shell 中已设置的变量优先）：

```bash
# 网关的完整地址和 llm-prx-key。key 只放在 .env 里，不要提交。
HARNESS2_HUNYUAN_URL=https://<混元网关>/api/gpt/chain/mrc
HARNESS2_HUNYUAN_KEY=<llm-prx-key>

# 执行器和改进器使用 hunyuan/<模型ID>
HARNESS2_SOLVER_MODEL=hunyuan/hy4-flash
HARNESS2_IMPROVER_MODEL=hunyuan/hy4-flash

# JobBench 评分也走转发服务；API key 填任意非空值即可，转发服务不会使用它
HARNESS2_JUDGE_MODEL=hy4-flash
HARNESS2_JUDGE_BASE_URL=http://127.0.0.1:8766/v1
HARNESS2_JUDGE_API_KEY=local
```

使用混元模型时不需要 `GOOGLE_CLOUD_PROJECT`，也不需要登录 gcloud。

可选设置：

| 变量 | 默认值 | 作用 |
|---|---|---|
| `HARNESS2_HUNYUAN_PORT` | `8766` | 转发服务监听的本地端口；改了之后 `HARNESS2_JUDGE_BASE_URL` 也要一起改 |
| `HARNESS2_HUNYUAN_CONTEXT` | `180000` | 告诉 OpenCode 的上下文上限，快到上限时 OpenCode 会自动压缩上下文 |
| `HARNESS2_HUNYUAN_OUTPUT` | `32000` | 单次请求的输出 token 上限 |

## 运行

填好 `.env` 后，一条命令完成安装、启动转发服务和就绪检查：

```bash
conda activate harness2 && bash requirements.sh     # 默认 JobBench；其他基准：bash requirements.sh lab
```

`requirements.sh` 依次执行：

1. 检查 conda 环境、Python 版本、`.env` 和 git；
2. 安装本项目（会注册 `harness2-hunyuan` 等命令）和 `harness2-setup` 需要的 uv、Node.js；
3. 运行 `harness2-setup <基准>`；
4. 在后台启动 `harness2-hunyuan`，日志写到 `hunyuan.log`；
5. 运行 `harness2-check --bench <基准>`。

脚本可以重复运行：已完成的安装步骤会跳过，转发服务会重启，以加载最新的代码和 `.env`。
端口被其他服务占用时，脚本会停下并提示怎么换端口。停止转发服务：`pkill -f harness2-hunyuan`。

检查通过后按正常流程运行：

```bash
harness2 --bench jb --k 1 --mode parallel --max-tasks 1 --only-domains <领域> --dry-run
harness2 --bench jb --k 1 --mode parallel --max-tasks 1 --only-domains <领域>
harness2-judge  --bench jb --k 1 --mode parallel
harness2-report --bench jb --k 1 --mode parallel
```

转发服务会为每个请求在 `hunyuan.log` 里写一行日志；连不上网关时会写明原因，并给调用方返回 502。

## 实现原理

- `harness2/cli/hunyuan.py`：只用标准库实现的转发服务，只监听 `127.0.0.1`。它把
  `POST /v1/chat/completions` 转发到 `HARNESS2_HUNYUAN_URL`，加上 `llm-prx-key` 和
  `llm-prx-model` 两个请求头（后者取自请求体里的 `model`），然后把响应原样返回，流式
  和非流式都支持。`GET /health` 用于健康检查。
- `harness2/config.py`：只要执行器或改进器模型以 `hunyuan/` 开头，就会把 OpenCode 的
  提供商配置写入 `OPENCODE_CONFIG_CONTENT` 环境变量，所有 OpenCode 子进程都会继承它。
  这份配置使用 OpenCode 内置的 `@ai-sdk/openai-compatible`，不需要联网下载。
  `HARNESS2_HUNYUAN_KEY` 已加入 `SCRUB_ENV`，智能体子进程拿不到它。
- `harness2/preflight.py`：检查转发服务是否在运行；LAB 评分模型不受支持时提前报错。
- `tests/test_hunyuan.py`：测试配置生成、请求头注入、流式透传、错误码透传和网关不可达。

## 测试记录（2026-12-01，hy4-flash）

| 测试项 | 结果 |
|---|---|
| 流式 `chat.completions` | ✅ |
| 函数调用（流式） | ✅ `finish_reason: tool_calls` |
| 长上下文 | ✅ 输入约 3.7 万、8.9 万、17.9 万 token 都成功了，并且都准确答出了长文末尾的最后一个词 |
| `max_tokens: 64000` | ✅ |
| JobBench 评分请求格式（非流式，`max_completion_tokens: 65536`，`reasoning_effort: low`） | ✅ |
| 网关直接拼接 `/chat/completions` | ❌ 404，所以需要转发服务 |
| 通过转发服务，用 OpenCode 同版本的 AI SDK（`ai@6.0.168`、`@ai-sdk/openai-compatible@2.0.41`）跑多步工具调用 | ✅ 推理内容、工具调用、工具结果、最终回答和 token 用量都正常 |

hy4-flash 会返回推理内容，所以配置中标记为 `reasoning: true`，OpenCode 的 `--variant`
会以 `reasoning_effort` 的形式传给模型。

## 注意事项

- **费用显示为 0**：OpenCode 不知道混元的价格，报告里的改进器花费会显示为 $0。
- **评分模型和执行器相同**：用同一个模型既做任务又评分，结果可能偏高，和论文结果对比时请注明。
- **网络限制**：执行器默认可以访问外网，可能查到公开的评分标准；正式评测前请按
  [EXPERIMENTS.md](EXPERIMENTS.md#web-access) 限制网络。
