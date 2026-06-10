# CLAUDE.md

This file provides guidance to Claude Code when working with this repository.

## 项目概述

这是一个 **Skill Workspace Template** — 一个通用的 Agent 运行平台。核心设计原则：把 skill 放入 `.claude/skills/`，Agent 就获得该能力。代码本身不包含任何业务逻辑。

## 架构

```
用户 → FastAPI / CLI / Streamlit
         │
         ▼
      main Agent（一个 Agent）
         │
         ├── Skill 工具  → 发现并调用 .claude/skills/ 中的技能
         ├── Read / Write / Bash / Edit / Glob / Grep
         ├── MCP 服务器   → 配置驱动（config/agents/main_agent.yaml 的 mcp_servers 段）
         ├── Subagent     → 配置驱动（config/agents/main_agent.yaml 的 subagents 段）
         └── SkillTracer  → Skill 执行追踪（Hook 驱动，自动归组工具调用）
```

## 核心设计

### 配置驱动（非硬编码）
- **MCP 服务器**：`main_agent.yaml` 中 `mcp_servers` 段声明，代码层 `_build_mcp_servers(config)` 动态构建
- **Subagent**：`main_agent.yaml` 中 `subagents` 段声明，代码层 `_build_subagents(config, sandbox_dir)` 动态加载。无配置则跳过
- **工具注册**：`src/tools/__init__.py` 的 `_tool_registry` 字典，注册工具函数
- 工具前缀解析：`_build_tool_to_server_map(config)` 从 MCP 配置自动推导，生成 `{tool_name: server_name}` 映射，用于 subagent 工具引用解析

### Skills Slot
- `.claude/skills/` 是空 slot，放任何 skill 即生效
- 主 Agent prompt 是通用的："聊天 + 自动发现并调用 skill"
- 不需要改 prompt 或代码来适配新 skill

### Subagent（可选）
- 示例：`config/agents/subagents/helper_agent.yaml` — 极简通用助手
- 如果不需要 subagent，删除 `main_agent.yaml` 中的 `subagents` 整块即可
- 如果需要：创建 `.yaml` 文件 + 把名字加到 `subagents.agents` 列表

### Skill 执行追踪（SkillTracer）
- **用途**：调试 skill 执行过程，定位哪一步出了问题（类似 LangSmith 的 trace 视图）
- **原理**：基于 Hook 系统（`PreToolUse`/`PostToolUse`/`Stop`），检测 `Skill` 工具调用作为边界，自动将后续工具调用归组到对应 skill 下
- **输出**：`skill_trace.json`（保存在 sandbox 或 `traces/` 目录），包含完整的树状执行轨迹
- **Streamlit 调试面板**：侧栏开启 "Show debug trace" 后，每次对话结束自动展示：
  - Session 级汇总（耗时、skill 数量、步骤数）
  - 每个 skill 的步骤时间线（✅ 成功 / ❌ 失败 + 耗时 + 输入输出摘要）
  - 失败的步骤红色高亮，展开可查看 error message
  - 不属于任何 skill 的独立工具调用单独列出
- **API 路径**：`AgentService(enable_skill_tracing=True)`（默认开启），trace 在流式响应结束时自动保存
- **对 skill 开发者透明**：不需要修改任何 SKILL.md 或 skill 代码

### Skill 执行评测（SkillTraceEvaluator + DeepEval）
- **两层断言体系**：
  - **硬断言**（无需 LLM）：执行完整性、步骤成功率、耗时阈值、章节检查、孤儿调用
  - **软断言**（需要 LLM，via DeepEval）：Faithfulness（忠实度）、Answer Relevancy（相关性）
- **测试用例**：放在 `.claude/skills/<skill-name>/tests/cases.json`，JSON 格式定义断言
- **CLI 入口**：`uv run python scripts/eval_trace.py <trace_path> [--test-cases <path>] [--json]`，自动扫描 skill 目录下的测试用例
- **Streamlit 集成**：Debug Trace 面板底部 "Evaluate Trace" 按钮，运行硬 + 软断言
- **模型配置**：软断言默认使用 DeepSeek（`DEEPEVAL_API_KEY`/`DEEPEVAL_BASE_URL`），也可配 `OPENAI_API_KEY`
- **断言注册**：`src/eval/skill_evaluator.py` 的 `@register_assertion` 和 `src/eval/llm_evaluator.py` 的 `_SOFT_ASSERTION_RUNNERS` dict，均可扩展

## 常用命令

```bash
# 安装依赖
uv sync

# 终端交互
uv run python scripts/cli_chat.py

# Web UI（含工具调用/思考过程展示）
uv run streamlit run scripts/streamlit.py

# FastAPI REST 服务
uv run uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

## 同事上手指南

1. 复制整个模板文件夹
2. 把 skill 放入 `.claude/skills/your-skill/`（需包含 `SKILL.md`）
3. 编辑 `.env` 填入 API key
4. `uv sync`
5. `uv run streamlit run scripts/streamlit.py`

**不需要改**：`main_agent.yaml`、任何 Python 代码
**只在需要时改**：skill 需要自定义工具 → `src/tools/` + `mcp_servers` 配置；需要子 Agent → `subagents/` 目录

## 关键文件

- `config/agents/main_agent.yaml` — 主 Agent 配置（prompt、allowed_tools、mcp_servers、subagents）
- `config/agents/subagents/helper_agent.yaml` — 示例 subagent
- `src/agents/agent_runner.py` — Agent 选项构建 + 对话执行（Streamlit/CLI 使用）
- `src/services/agent_service.py` — Agent 服务类（FastAPI 使用）
- `src/tools/__init__.py` — 工具注册表 + MCP 服务器构建器
- `.claude/skills/` — Skills slot
- `scripts/streamlit.py` — 调试 UI（展示工具调用、思考过程、工具结果、Skill 执行 Trace）
- `scripts/cli_chat.py` — 终端交互
- `src/agents/skill_tracer.py` — Skill 执行追踪器（Hook 驱动，归组工具调用到 Skill 上下文）
- `src/agents/tool_call_tracker.py` — 工具调用历史记录器
- `src/agents/message_logger.py` — 消息日志记录器（JSONL 格式）
- `src/eval/skill_evaluator.py` — Skill 硬断言评测器（断言注册 + 报告生成）
- `src/eval/llm_evaluator.py` — DeepEval 软断言集成（LLMTestCase 提取 + 指标运行）
- `scripts/eval_trace.py` — CLI 评测入口（支持 --test-cases 和自动扫描）

## 代码风格

- Python 3.12+ 类型提示
- 所有 Agent 操作使用 async/await
- MCP 服务器和 Subagent 均为配置驱动，代码无硬编码业务逻辑
