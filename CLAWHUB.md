# ClawHub 提交指南

> **ultra-memory v5.3.0** — Cross-Agent Local Cognitive Memory System for OpenClaw / Claude Code / Cursor / Codex

---

## 快速安装

```bash
npx clawhub@latest install ultra-memory
# 或全局安装 npm 包
npm install -g ultra-memory
```

安装完成后 OpenClaw 会自动识别 `SKILL.md`，无需额外配置。

---

## 平台元数据

| 字段 | 内容 |
|------|------|
| **名称** | ultra-memory |
| **版本** | 5.3.0 |
| **格式** | AgentSkill Bundle（`SKILL.md` + `ultra_memory/` + `scripts/mcp-server.js`） |
| **安装命令** | `npx clawhub@latest install ultra-memory` |
| **npm 包** | https://www.npmjs.com/package/ultra-memory |
| **源码** | https://github.com/nanjingya/ultra-memory |
| **开发者** | NanJingYa |
| **许可** | MIT |

---

## 简短描述（≤ 120 字符）

```
零依赖单文件 SQLite 跨 Agent 认知记忆层 · 1.2ms 三路混合检索 · 时序知识图谱 · 代码漂移预警 · 本地 Web UI
```

## 完整描述

```
ultra-memory v5.1.0 是面向 AI Coding Agent 的本地优先、零外部服务依赖认知记忆层，可在 Claude Code、Cursor、Codex、OpenClaw 之间共享架构决策、踩坑根因与用户偏好。

核心特性：
• 零外部服务依赖：纯 Python 标准库 + SQLite WAL + FTS5，5,500 条数据检索平均 1.2ms
• 三路混合 RRF 检索：FTS5 中英文长句/短词加权 + 本地 ONNX/哈希向量 + 2-Hop 时序知识图谱（支持 as_of 时间点回溯）
• 独创 Code-Drift 代码漂移预警：自动记录引用代码文件哈希，文件变更/删除时召回自动标记 STALE
• 零配置 Git 自动 Scope + 异步非阻塞 Hooks（SessionStart / PreCompact / Stop / PostToolUse）
• 安全与治理：自动脱敏各类 API Key/Token/私钥、级联清理图谱边、自带 XSS 防护的本地 Web UI 与无损双向 Markdown 同步
• 完整 MCP 协议支持：9 个 MCP Tools + 2 个 MCP Resources，支持 stdio 与 Streamable HTTP
```

---

## 技术规格

| 项目 | 值 |
|------|------|
| Python 版本 | ≥ 3.10 |
| Node.js 版本 | ≥ 18（仅 npm `ultra-memory` 入口需要） |
| 必选依赖 | **零外部依赖**（纯 Python 标准库 + 内置 SQLite FTS5） |
| 可选本地加速 | `fastembed`（ONNX 多语言向量）+ `sqlite-vec`（C 扩展向量距离） |
| 存储格式 | 单文件 SQLite WAL（`~/.ultra-memory/memory.db`） |
| MCP 接口 | 11 个 Tools + 2 个 Resources（stdio + Streamable HTTP） |

---

## 发布检查清单

- [x] `package.json` 与 `pyproject.toml` 版本同步为 `5.1.0`
- [x] `SKILL.md` 包含 YAML frontmatter 与全部 9 个 MCP 工具说明
- [x] `.npmignore` 与 `package.json#files` 已排除 `__pycache__` 和测试目录（包体积 44.2 kB）
- [x] `npm publish --registry=https://registry.npmjs.org/` 发布后 ClawHub 自动索引
