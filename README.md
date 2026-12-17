# ultra-memory v5.0

> **Cross-Agent Local Cognitive Memory System** — 跨 Agent、零外部服务依赖的本地高信噪比记忆层。
> 在 Claude Code、Cursor、Codex、OpenClaw 等工具之间共享架构决策、踩坑教训与用户偏好。

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10+-green.svg)](https://www.python.org/)

---

## v5.0 核心升级

| 特性 | 说明 |
|------|------|
| **SQLite WAL + FTS5** | 零外部服务依赖，ACID 并发安全，支持中英文混合与中文长句自动切词检索 |
| **常驻纯 Python MCP Server** | 毫秒级响应，同时支持 `stdio` 和 `Streamable HTTP`，提供 Tools + MCP Resources |
| **零配置 Git 自动 Scope** | 自动按 Git remote / 目录绑定项目空间，告别手动 `memory_init` 和环境变量 |
| **高信噪比记忆模型** | 聚焦 `decision`（架构决策）、`lesson`（踩坑根因）、`preference`（偏好）、`fact`（事实） |
| **无感生命周期 Hooks** | `SessionStart` 自动注入项目简报，`PreCompact` / `Stop` 异步非阻塞提炼，`PostToolUse` 仅捕获错误 |
| **混合 RRF + Weibull 衰减** | 融合 FTS5 BM25 + 可选向量检索 + 访问频率感知时间衰减 + 重要性加权 |
| **去重、冲突与脱敏** | 自动强化重复记忆、冲突标记 `superseded_by`、自动脱敏 API Key / Token / 密码 |
| **可审计 Markdown 视图** | `export-md` / `import-md` 双向同步，自带零依赖本地 Web Dashboard (`ultra-memory ui`) |
| **代码漂移自动预警** | 写入时自动记录引用代码文件哈希，召回时若代码已修改/删除自动标记 `⚠️[STALE]` |
| **时序知识图谱** | 2-Hop 多跳推理 + `as_of` 时间点回溯查询，支持 LLM 自动抽取三元组 |
| **可选轻量 LLM 提炼** | 配置 Ollama 或 OpenAI 兼容接口即可后台异步提炼与异标题隐式冲突仲裁，未配置时自动降级到规则引擎 |

### 实测 Benchmark（500 条干扰项 / 5,500 条压测）

| 指标 | 实测结果 |
| :--- | :---: |
| **Recall@5** | **100.0%** |
| **MRR** | **0.875** |
| **时序冲突更新 & 2-Hop 图谱多跳** | **PASS** |
| **5,500 条三路混合检索延迟** | **平均 1.21 ms / 最大 2.04 ms** |
| **写入延迟 (P50 / P95)** | **0.13 ms / 0.23 ms** |

---

## 快速开始

### 1. 作为 MCP Server 接入（Claude Code / Cursor / OpenClaw）

```json
{
  "mcpServers": {
    "ultra-memory": {
      "command": "python3",
      "args": ["-m", "ultra_memory", "mcp"]
    }
  }
}
```

> 也支持 Streamable HTTP 模式供多 Agent / 远程容器共享：
> ```bash
> python3 -m ultra_memory mcp --http --port 3200
> ```

### 2. 启用无感生命周期 Hooks（Claude Code）

直接将本仓库的 `.claude/settings.json` 复制到你的项目 `.claude/` 目录即可，无需设置任何环境变量：
- `SessionStart`：自动注入当前 Git 项目的核心决策与偏好简报
- `PreCompact` / `Stop`：自动提炼本轮高价值记忆（配置 LLM 时后台异步执行，零阻塞）
- `PostToolUse`：仅在命令/工具报错时自动记录教训

### 3. 日常 CLI

```bash
# 记录一条架构决策（自动识别当前 Git 项目 scope）
python3 -m ultra_memory remember "统一使用 SQLite FTS5 作为本地检索引擎" --kind decision --tags sqlite,fts5

# 中英文混合 / 长句检索
python3 -m ultra_memory recall "之前怎么选的本地检索引擎"

# 查看当前项目精简上下文简报
python3 -m ultra_memory context

# 导出人类可读、可审计的 Markdown 快照
python3 -m ultra_memory export-md --output .ultra-memory.md

# 查看统计与所有 scope / 清理旧 peripheral 记忆
python3 -m ultra_memory stats
python3 -m ultra_memory gc --days 90

# 从旧版 v4 JSONL 一键迁移到 SQLite
python3 -m ultra_memory migrate
```

---

## MCP 接口一览

### Tools（7 个）
| 工具 | 功能 |
|------|------|
| `memory_remember` | 存储高信噪比记忆（自动 scope 推导、脱敏、去重、冲突标记） |
| `memory_recall` | 混合 RRF 检索（FTS5 + 可选向量 + Weibull 衰减 + 重要性） |
| `memory_consolidate` | 从大段对话摘要中提炼结构化决策、教训与偏好 |
| `memory_profile` | 读写用户/项目画像（自动追踪历史变更冲突） |
| `memory_context` | 获取当前项目的精简 Markdown 记忆简报 |
| `memory_forget` | 按 ID 删除过时或错误的记忆 |
| `memory_stats` | 查询统计信息与所有隔离 scope |

### Resources（2 个）
- `memory://context/current` — 当前项目核心记忆简报（`text/markdown`）
- `memory://profile/current` — 当前生效的用户与项目画像（`application/json`）

---

## 可选环境变量

| 变量 | 说明 |
|------|------|
| `ULTRA_MEMORY_HOME` | 数据目录（默认 `~/.ultra-memory`，数据库位于 `memory.db`） |
| `ULTRA_MEMORY_SCOPE` | 手动覆盖自动推导的 scope（如 `user:alice` / `project:myapp`） |
| `ULTRA_MEMORY_LLM_URL` | 可选：Ollama (`http://localhost:11434/v1`) 或 OpenAI 兼容 API 基地址 |
| `ULTRA_MEMORY_LLM_MODEL` | 可选：用于异步记忆提炼的轻量模型名 |
| `ULTRA_MEMORY_EMBED_URL` | 可选：Embedding API 基地址 |
| `ULTRA_MEMORY_EMBED_MODEL` | 可选：Embedding 模型名 |
| `ULTRA_MEMORY_API_KEY` | 可选：API Key（默认回退读取 `OPENAI_API_KEY`） |

---

## 许可

MIT License — Developed by **NanJingYa**
