# Skill Workspace Template

一个即插即用的 Agent 运行平台。把 skill 放入 `.claude/skills/`，Agent 就获得该能力。

## 快速开始

```bash
# 1. 安装依赖
uv sync

# 2. 配置 API key（编辑 .env）
#    - 默认使用 DeepSeek，已内置 token
#    - 也可切换到 Claude / GLM / LiteLLM

# 3. 放入你的 skill
cp -r path/to/your-skill .claude/skills/

# 4. 启动
uv run streamlit run scripts/streamlit.py
```

## 三种入口

| 入口 | 命令 | 适用场景 |
|------|------|---------|
| Web UI | `uv run streamlit run scripts/streamlit.py` | 日常调试，可视化工具调用和思考过程 |
| 终端 | `uv run python scripts/cli_chat.py` | 快速测试 |
| API | `uv run uvicorn main:app --port 8000` | 集成到其他服务 |

## 核心功能

### Skills 即插即用

`.claude/skills/` 目录是空的 skill slot。放入任何符合规范的 skill（包含 `SKILL.md`），Agent 自动获得该能力。不需要改 prompt、不需要改代码。

### Skill 执行追踪与调试

侧栏开启 "Show debug trace" 后，每次对话结束自动展示完整的执行轨迹：

- 按 skill 分组展示所有工具调用步骤
- 每步显示状态（成功/失败）、耗时、输入输出
- 失败步骤红色高亮，展开查看错误详情
- 类似 LangSmith 的 trace 视图

### Trace 评测

对执行轨迹做自动化断言，无需 LLM 参与：

```bash
uv run python scripts/eval_trace.py traces/skill_trace.json
```

输出包含：执行完整性、步骤成功率、耗时是否超阈值等硬指标。CI 中可通过退出码判断是否通过。

Web UI 中点击 "Evaluate Trace" 按钮可直接在面板内查看评测结果。

### 多 LLM 提供商

`.env` 中切换 `LLM_PROVIDER`：
- `deepseek`（默认）
- `claude`（本地代理）
- `glm`（智谱 AI）
- `litellm`（LiteLLM 代理）

### 可选：Subagent

在 `config/agents/main_agent.yaml` 的 `subagents` 段配置，Agent 可将子任务委派给 subagent 执行。不需要则删除整段。

## 项目结构

```
.
├── .claude/skills/          ← 放入 skill 即生效
├── config/agents/           ← Agent 配置
│   ├── main_agent.yaml      ← 主 Agent（prompt、工具、MCP、subagent）
│   └── subagents/           ← subagent 定义
├── src/
│   ├── agents/              ← Agent 核心 + 追踪/日志
│   ├── services/            ← FastAPI 服务层
│   ├── eval/                ← Trace 评测器
│   └── tools/               ← 自定义工具注册
├── scripts/
│   ├── streamlit.py         ← Web 调试 UI
│   ├── cli_chat.py          ← 终端交互
│   └── eval_trace.py        ← Trace 评测 CLI
└── api/                     ← FastAPI 路由
```

## 需要改代码的情况

- Skill 需要自定义工具 → `src/tools/` 注册新工具 + `main_agent.yaml` 的 `mcp_servers` 段
- 需要 subagent → 创建 `config/agents/subagents/<name>.yaml` + 注册到 `main_agent.yaml`
- 添加新断言 → `src/eval/skill_evaluator.py` 用 `@register_assertion` 注册

普通使用不需要改任何代码或配置。
