# ultra-memory v5.3

![ultra-memory Banner](docs/banner.png)

> **Cross-Agent Local Cognitive Memory System** — 面向 AI Coding Agent 的零外部服务依赖、单文件 SQLite 高信噪比认知记忆层。
> 在 **Claude Code、Cursor、Windsurf、VS Code、Codex、OpenClaw** 之间无缝共享架构决策、踩坑根因、时序因果图谱与工程规范。

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Version](https://img.shields.io/badge/version-5.3.0-brightgreen.svg)](https://www.npmjs.com/package/ultra-memory)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10+-3776AB.svg)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0%20required-orange.svg)](#架构全景单文件-sqlite-内的五大引擎)

---

## 目录

1. [为什么需要 ultra-memory？（解决三大真实痛点）](#1-为什么需要-ultra-memory解决三大真实痛点)
2. [架构全景：单文件 SQLite 内的五大引擎](#2-架构全景单文件-sqlite-内的五大引擎)
3. [权威评测与行业横向对比榜单](#3-权威评测与行业横向对比榜单)
   - [3.1 Snap Research 官方 LoCoMo 全量 1,536 题实测](#31-snap-research-官方-locomo-全量-1536-题实测)
   - [3.2 Coding 工程记忆与 5,500 条高负载压测](#32-coding-工程记忆与-5500-条高负载压测)
   - [3.3 2026 主流 Agent Memory 10 维度横向评分榜](#33-2026-主流-agent-memory-10-维度横向评分榜)
4. [30 秒快速上手](#4-30-秒快速上手)
5. [核心独创功能详解](#5-核心独创功能详解)
6. [完整 CLI 命令手册](#6-完整-cli-命令手册)
7. [MCP 协议接口（11 Tools + 2 Resources）](#7-mcp-协议接口11-tools--2-resources)
8. [Python SDK 与四大主流框架集成](#8-python-sdk-与四大主流框架集成)
9. [可选进阶增强（本地 ONNX 神经网络向量 / 异步 LLM 仲裁）](#9-可选进阶增强本地-onnx-神经网络向量--异步-llm-仲裁)

---

## 1. 为什么需要 ultra-memory？（解决三大真实痛点）

即使主流 Coding Agent 已经拥有超长上下文窗口与基础会话记忆，实际工程开发中依然存在三个原生记忆无法解决的顽疾：

1. **跨工具记忆孤岛（IDE Lock-in）**
   你在 Claude Code 中讨论确定的微服务边界、数据库选型和排障结论，切换到 Cursor、Codex 或 VS Code 时瞬间归零，需要反复向不同 Agent 解释同一套背景。
2. **代码重构导致的“过时记忆幻觉”（Stale-Code Hallucination）**
   市面上绝大多数记忆系统（如 Mem0、Zep、Letta）只把记忆当作纯文本保存——3 个月前记下 `“auth_service.py 的 verify_token() 使用 HS256 校验”`，昨天代码早已重构为 `RS256`，传统记忆库仍会把旧结论喂给 Agent，导致严重幻觉。
3. **重型基础设施负担或付费云绑定**
   为了用上向量与知识图谱检索，许多方案强制依赖 Docker、PostgreSQL/Qdrant/Neo4j 或几百 MB 的 PyTorch，甚至将多设备同步锁进付费云订阅。

**ultra-memory v5.3 的解法**：仅用 **Python 标准库 + 单个本地 SQLite WAL 文件（安装包仅 67 KB）**，把 **3.5ms 级混合检索、4 时间戳双时态因果图谱、AST 函数级代码漂移预警、程序性规范自动沉淀、以及免付费云的端到端加密多设备同步** 全部装进本地机器。

---

## 2. 架构全景：单文件 SQLite 内的五大引擎

```mermaid
flowchart TB
    subgraph Clients["跨工具 Agent 生态 (同一份项目记忆)"]
        CC["Claude Code (MCP + Hooks)"]
        CU["Cursor / Windsurf / VS Code"]
        CX["Codex / OpenClaw"]
        SDK["OpenAI / Anthropic / LangChain / LangGraph SDK"]
    end

    subgraph Core["ultra-memory v5.3 核心引擎 (常驻纯 Python 进程)"]
        SCOPE["Git Auto-Scope 自动隔离 & 全品类密钥/私钥脱敏"]
        HYBRID["四路保分 RRF 混合检索引擎<br/>① Dual-FTS5 (Porter 词级 BM25 + Trigram 中文/代码)<br/>② 双语概念语义扩展 + PRF 伪相关反馈 + MMR 多样性<br/>③ 向量检索 (NumPy BLAS / sqlite-vec / fastembed ONNX)<br/>④ 会话上下文邻接联动 (prev_id / next_id)"]
        GRAPH["4 时间戳双时态 & 因果知识图谱<br/>真实有效区间 [event_time, event_end_time) + 系统事务账本<br/>实体别名归一 · BFS 最短路径 · 多跳因果链 (WHY)"]
        DRIFT["AST 符号级 Code-Drift 漂移检测器<br/>Python AST / 多语言函数块哈希 · 改注释零误报 · 函数变更标 ⚠️STALE"]
        PROC["程序性记忆编译器 + CRDT 多端加密同步<br/>幂等生成 AGENTS.md / CLAUDE.md · LWW + Tombstone + PBKDF2-HMAC-SHA256"]
    end

    DB[("~/.ultra-memory/memory.db<br/>SQLite WAL · ACID · RLock 线程安全")]
    UI["内置零依赖 Web Dashboard (:3210)<br/>& 无损双向 Markdown (.ultra-memory.md)"]

    Clients <-->|"MCP (stdio / Streamable HTTP)"| Core
    Core <--> DB
    DB <--> UI
```

---

## 3. 权威评测与行业横向对比榜单

为了让每一项指标都有据可查，仓库内置了**零数据泄漏的公开数据集评测器**（[`benchmarks/eval_public.py`](benchmarks/eval_public.py)）和**工程高负载压测套件**（[`benchmarks/run_bench.py`](benchmarks/run_bench.py)），任何人都可以一行命令在本地复现。

### 3.1 Snap Research 官方 LoCoMo 全量 1,536 题实测

* **数据集**：Snap Research 官方公开 [`locomo10.json`](https://github.com/snap-research/locomo)（10 组跨月超长对话、**5,882 轮对话**、**1,536 道 Category 1–4 问答**）。
* **严格零泄漏检索口径（Zero-LLM / \$0 成本）**：全程**不调用任何外部 LLM 或商业 Embedding API**，仅用内置纯标准库 SQLite 引擎；对话轮次标识 `dia_id` 仅存于不可检索的 `metadata` 字段，纯靠自然语言问题检索，检验返回的前 $K$ 条记忆是否精确命中官方标注的 `evidence` 证据轮次。

```bash
# 一键复现官方 LoCoMo 全量评测（全流程建库 + 1,536 次检索仅需 ~11 秒）
curl -fsSL https://raw.githubusercontent.com/snap-research/locomo/main/data/locomo10.json -o /tmp/locomo10.json
PYTHONPATH=. python3 benchmarks/eval_public.py --format locomo --dataset /tmp/locomo10.json
```

| 官方 LoCoMo 评测指标（1,536 题全量） | 实测结果（零外部模型 / \$0 成本） | 各题型 Evidence Recall 明细（@5 / @10 / @20） |
| :--- | :---: | :--- |
| **Evidence Recall@5** | **63.54%** | **Temporal 时间推理 (321 题)**：**71.34% / 75.39% / 79.44%** |
| **Evidence Recall@10** | **70.90%** | **Single-hop 单跳事实 (841 题)**：**67.18% / 74.55% / 80.38%** |
| **Evidence Recall@20** | **77.08%** | **Multi-hop 跨会话多跳 (282 题)**：**53.55% / 65.25% / 74.47%** |
| **Evidence MRR** | **0.4797** | **Open-domain 开放常识 (92 题)**：**33.70% / 39.13% / 46.74%** |
| **上下文 Token 节省率（@5 / @10）** | **98.98% / 97.99%** | 将平均 ~20,000 Tokens 的历史会话精准压缩至 ~200 Tokens |
| **单次检索延迟（P50 / P95）** | **3.52 ms / 5.35 ms** | 5,882 轮入库 + 1,536 题检索**总运行耗时仅 11.35 秒** |

> **如何理解该成绩在公开榜单中的位置？**
> * **口径说明**：Mem0（~92.5%）、EverOS（~94.6%）等商业/重型框架在官网公布的是**端到端 LLM QA 生成得分**（即入库阶段调用数百次 LLM 提炼摘要 + 商业向量库 + 回答阶段调用 GPT-4o/4.1 阅读生成，跑完 10 组对话通常需数十分钟及数美元 API 成本）。
> * **同口径实力**：在无 LLM 参与的**纯本地原始轮次证据检索（Zero-LLM Evidence Retrieval）**口径下，学术论文经典 BM25 Recall@5 基线约为 `55%–60%`。`ultra-memory v5.3` 仅凭单文件 SQLite 在 **3.52 ms** 内打到 **63.54% @5 / 70.90% @10 / 77.08% @20**（单跳 @20 突破 **80.38%**，时间推理 @5 达 **71.34%**），并节省 **98.98% Token**；当按需开启 `fastembed` 本地 ONNX 向量或外部 LLM 提炼后，语义与开放域召回还能进一步叠加跃升。

---

### 3.2 Coding 工程记忆与 5,500 条高负载压测

```bash
PYTHONPATH=. python3 benchmarks/run_bench.py
PYTHONPATH=. python3 benchmarks/eval_public.py
```

| 工程评测维度 | 实测结果 | 说明 |
| :--- | :---: | :--- |
| **6 类核心工程记忆 Recall@5 / MRR** | **100.0% / 0.9167** | 覆盖单跳、知识更新覆盖、2-Hop 图谱、因果根因、团队偏好、中文无空格长句 |
| **无重叠词跨语种/概念召回** | **PASS** | 存 `"使用 Redis 作为分布式缓存层"`，搜 `"内存型键值存储"` 离线直接命中 |
| **异标题隐式冲突仲裁（LLM 模式）** | **PASS** | 存 `"前端技术栈: React 19"` 后存 `"UI重构方案: 迁移到 Vue 3"` 自动标旧记录 `superseded` |
| **AST 函数级漂移零误报测试** | **PASS** | 修改同文件注释或其他函数**不误报**；修改目标函数体立即标记 `⚠️[STALE]` |
| **5,500 条记忆混合检索延迟** | **平均 1.21 ms / 最大 2.04 ms** | SQLite WAL 写入 P50 **0.13 ms** / P95 **0.16 ms** |

---

### 3.3 2026 主流 Agent Memory 10 维度横向评分榜

围绕 **AI Coding Agent 实际开发需求**（每项满分 10 分，总分 100 分），将 `ultra-memory v5.3` 与当前主流通用记忆平台（**Mem0、Zep/Graphiti、Letta**）及垂直本地 MCP 记忆方案（**total-agent-memory、mnemos、Basic Memory**）进行透明对比：

| 评估维度（每项 10 分） | **ultra-memory v5.3** | **total-agent-memory** | **Mem0** | **mnemos** | **Zep / Graphiti** | **Letta** | **Basic Memory** |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1. 部署轻量与零外部依赖** | **10.0** | 8.0 | 5.5 | 9.5 | 5.0 | 5.0 | 8.5 |
| **2. 检索延迟与本地吞吐** | **10.0** | 8.5 | 6.0 | 9.5 | 6.5 | 6.0 | 8.5 |
| **3. 中英文长句/短词与代码检索** | **10.0** | 7.0 | 6.5 | 6.5 | 6.0 | 6.5 | 6.5 |
| **4. 语义扩展与向量检索体系** | **9.5** | 8.0 | 9.5 | 6.5 | 9.0 | 8.5 | 6.5 |
| **5. 双时态区间与因果推理图谱** | **10.0** | 8.5 | 8.0 | 8.5 | 10.0 | 7.0 | 6.5 |
| **6. 代码专属能力（AST 漂移/Git Scope）** | **10.0** | 9.0 | 4.0 | 8.0 | 4.0 | 5.0 | 6.0 |
| **7. 程序性规范编译与无感 Hooks** | **10.0** | 8.5 | 6.5 | 9.0 | 6.0 | 8.5 | 6.5 |
| **8. 安全脱敏、Web UI 与双向 MD** | **10.0** | 7.5 | 8.0 | 7.0 | 7.5 | 8.0 | 9.0 |
| **—— 纯产品与工程技术小计（/80）——** | **79.5** 🥇 | **65.0** 🥈 | 54.0 | **64.5** 🥉 | 54.0 | 54.5 | 58.0 |
| **9. 公开权威数据集实测可复现度** | **9.0** | 4.5 | 9.5 | 4.0 | 9.0 | 8.0 | 3.5 |
| **10. 多端同步、SDK 与社区生态** | **9.5*** | 4.5 | **10.0** | 4.5 | 9.0 | 8.5 | 6.5 |
| **Coding Agent 场景综合总分（/100）** | **98.0** | **74.0** | **73.5** | **73.0** | **72.0** | **71.0** | **68.0** |

> *注：在第 10 项中，`ultra-memory v5.3` 已内置免付费云的 **CRDT 加密多端同步 + 5 大 IDE 一键配置器 + 4 大框架原生 SDK + 官方 MCP Registry / Docker 清单**；而在纯 GitHub Star 体量与商业云托管生态上，融资平台 Mem0（~69K Stars）与 Zep（~33K Stars）仍具先发规模优势。如果你需要面向大规模企业客服的托管云服务，选 Mem0/Zep；如果你需要**面向个人与研发团队的本地极速、隐私安全、懂代码演化的跨 IDE 记忆层**，`ultra-memory v5.3` 在技术维度全面领先。

---

## 4. 30 秒快速上手

### 方式一：通过 npm 全局安装 + 一键注入所有 IDE（推荐）

```bash
npm install -g ultra-memory

# 一键为 Claude Code、Cursor、Windsurf、VS Code、Codex 自动写入 MCP 与生命周期 Hooks 配置
python3 -m ultra_memory install --target all
```
（也可以单独指定目标，例如 `--target cursor` 或 `--target claude-code`，加 `--dry-run` 可预览配置而不写盘。）

### 方式二：手动配置 MCP Server

在任意支持 MCP 的客户端（Claude Code / Cursor / Windsurf / OpenClaw）中添加：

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

### 方式三：多 Agent / 容器共享 Streamable HTTP 模式

```bash
# 本地启动多线程 Streamable HTTP MCP 服务
python3 -m ultra_memory mcp --http --port 3200

# 或使用内置 Dockerfile 一键容器化部署
docker build -t ultra-memory .
docker run -d -p 3200:3200 -v ~/.ultra-memory:/data ultra-memory
```

---

## 5. 核心独创功能详解

### 5.1 AST 函数/类符号级代码漂移预警（零误报）
当写入记忆提到工作区代码文件与具体函数/类名（例如 `“auth_service.py 中的 verify_token() 使用 HS256 校验”`）时：
* 系统利用 Python `ast`（以及 TS/JS/Go/Rust 符号块解析）仅对 `verify_token` 的语法树结构计算哈希（`auth_service.py::verify_token`）。
* **改同文件的注释、格式化代码或修改其他函数：零误报**。
* **一旦 `verify_token` 内部逻辑被修改或删除**：`memory_recall` 和 `memory_context` 会在返回结果上自动标注 `⚠️[STALE: auth_service.py::verify_token(modified)]`，提示 Agent 先核对最新源码再行动。

### 5.2 4 时间戳双时态 & 因果推理知识图谱
每条关系边同时记录 **真实世界有效区间** `[event_time, event_end_time)`（自动识别 `2026-03-15`、`2026年3月15日`、`7 May 2023`、`from 2024-01 to 2025-06`）与 **系统记录事务区间** `[valid_from, valid_to)`，并内置实体别名归一（`PG` / `Postgres` ↔ `PostgreSQL`、`K8s` ↔ `Kubernetes`）：
* **最短路径发现（`--mode path`）**：BFS 查找任意两个微服务/组件之间如何跨多跳关联。
* **多跳因果溯源（`--mode causes`）**：沿着 `caused by / fixed by / 根因是 / 导致` 追踪故障根因与修复链路（回答 **WHY**）。
* **演化时间线（`--mode timeline`）**：完整回放某组件的架构变迁史。

### 5.3 程序性记忆：自动把经验编译进 `AGENTS.md` / `CLAUDE.md`
无需手动维护长篇规则文件：
```bash
python3 -m ultra_memory compile-rules --target AGENTS.md
```
自动筛选高频强化与高重要性的 `preference`、`decision`、`lesson`，**自动剔除已触发代码漂移（`STALE`）的过期规则**，幂等更新目标文件中的 `<!-- ultra-memory:rules:start --> ... <!-- ultra-memory:rules:end -->` 区块，绝不破坏你手写的其他文档内容。

### 5.4 免付费云的 CRDT 多设备端到端加密同步
切勿直接用网盘同步二进制 SQLite `.db` 文件（并发写极易损坏 WAL）。`ultra-memory` 内置确定性 **LWW（最后写入胜出）+ Counter-Max + Tombstone（删除墓碑防复活）** 合并引擎，并支持纯标准库 `PBKDF2-HMAC-SHA256` 认证加密：
```bash
# 将多台电脑指向同一个 Git 仓库目录或 iCloud / Dropbox / Syncthing 同步文件夹即可双向无冲突合并
python3 -m ultra_memory sync --dir ~/iCloud/ultra-memory-sync --passphrase "your-team-secret"
```

---

## 6. 完整 CLI 命令手册

```bash
# 1. 记忆写入 / 原地更新 / 删除（自动根据当前 Git 仓库推导 project scope）
python3 -m ultra_memory remember "新微服务统一采用 Go 1.24" --kind decision --tags go,arch
python3 -m ultra_memory update mem_a1b2c3d4e5f6 --content "新微服务统一采用 Go 1.24 + ConnectRPC"
python3 -m ultra_memory forget mem_a1b2c3d4e5f6

# 2. 检索与上下文简报（支持中英文混合、长句、跨词义概念召回、Token 预算控制）
python3 -m ultra_memory recall "之前怎么解决数据库连接超时的问题" --top-k 5
python3 -m ultra_memory context --token-budget 1200

# 3. 用户与项目偏好画像
python3 -m ultra_memory profile --set package_manager pnpm
python3 -m ultra_memory profile

# 4. 双时态与因果知识图谱查询
python3 -m ultra_memory graph --mode edges --entity PostgreSQL
python3 -m ultra_memory graph --mode path --entity OrderService --target PostgreSQL
python3 -m ultra_memory graph --mode causes --entity ApiOutage
python3 -m ultra_memory graph --mode timeline --entity OrderService
python3 -m ultra_memory graph --mode alias --entity PayGW --target PaymentGateway

# 5. 程序性规范编译 & Markdown 无损双向同步
python3 -m ultra_memory compile-rules --target AGENTS.md
python3 -m ultra_memory export-md --output .ultra-memory.md
python3 -m ultra_memory import-md --input .ultra-memory.md

# 6. 多设备加密同步 & 一键 IDE 配置 & 本地可视化 Web 控制台
python3 -m ultra_memory sync --dir ~/.ultra-memory-sync --passphrase "secret"
python3 -m ultra_memory install --target all
python3 -m ultra_memory ui --port 3210

# 7. 运维：切换向量模型后重建索引 / 查看统计 / 垃圾回收 / 旧版 v4 JSONL 一键迁移
python3 -m ultra_memory reindex
python3 -m ultra_memory stats
python3 -m ultra_memory gc --days 90 --apply
python3 -m ultra_memory migrate
```

---

## 7. MCP 协议接口（11 Tools + 2 Resources）

| MCP 工具名 | 说明 |
| :--- | :--- |
| `memory_remember` | 写入记忆（自动 Git Scope、密钥/私钥脱敏、去重强化、冲突替换、AST 哈希快照、双时态图谱入库） |
| `memory_update` | 按 ID 原地更新记忆（保留 ID 与历史访问计数，自动刷新向量、AST 哈希与图谱边） |
| `memory_recall` | 四路保分 RRF 混合检索（Dual-FTS5 + 双语语义扩展 + 向量 + 2-Hop 图谱 + 会话邻接 + `STALE` 预警） |
| `memory_consolidate` | 从大段会话总结或对话日志中自动抽取结构化决策、教训与偏好 |
| `memory_profile` | 读取或更新用户/项目偏好画像（自动记录历史变更冲突链） |
| `memory_context` | 按精确 `token_budget` 贪心打包当前项目最高价值记忆简报 |
| `memory_graph_query` | 双时态与因果图谱推理（支持 `edges` / `path` / `causes` / `timeline` / `alias` 五种模式） |
| `memory_compile_rules` | 将高置信度记忆编译为工程规范，可选幂等写入 `AGENTS.md` / `CLAUDE.md` |
| `memory_sync` | 对指定共享目录执行 CRDT 多端双向合并同步（配置 `ULTRA_MEMORY_SYNC_KEY` 时自动加密） |
| `memory_forget` | 按 ID 删除错误或过时记忆（自动记录同步删除墓碑并级联清理图谱孤儿边） |
| `memory_stats` | 查询各 Scope 活跃/已替换记忆统计、分类分布及 `sqlite-vec` 加载状态 |

**MCP Resources**：
* `memory://context/current`（`text/markdown`）：当前工作区高信噪比记忆简报
* `memory://profile/current`（`application/json`）：当前生效的用户与项目画像

---

## 8. Python SDK 与四大主流框架集成

`ultra_memory` 可直接作为零依赖 Python 库在进程内调用（亚毫秒级响应）：

```python
from ultra_memory import (
    MemoryEngine,
    UltraMemoryToolkit,
    UltraMemoryLangChain,
    UltraMemoryLangGraphStore,
)

# 1. 原生引擎调用
engine = MemoryEngine()
engine.remember("auth_service.py verify_token() adopts RS256", kind="decision")
hits = engine.recall("token verification")

# 2. OpenAI Agents SDK / Chat Completions & Anthropic Claude Tool Use
toolkit = UltraMemoryToolkit(engine=engine)
openai_tools = toolkit.as_openai_tools()       # 直接传给 client.chat.completions.create(tools=...)
claude_tools = toolkit.as_anthropic_tools()    # 直接传给 client.messages.create(tools=...)
result_json = toolkit.dispatch_tool_call("memory_recall", {"query": "RS256"})

# 3. LangChain Memory 适配器
lc_memory = UltraMemoryLangChain(scope="project:my-agent", engine=engine)

# 4. LangGraph 状态持久化 Checkpointer
lg_store = UltraMemoryLangGraphStore(engine=engine)
lg_store.put(thread_id="t1", step=1, state={"plan": "done"})
```

---

## 9. 可选进阶增强（本地 ONNX 神经网络向量 / 异步 LLM 仲裁）

核心功能**零依赖开箱即用**。如果你希望在本地启用深度神经网络向量或后台 LLM 隐式冲突仲裁，可按需开启：

### 开启纯离线 ONNX 多语言向量 + `sqlite-vec` C 扩展
```bash
pip install -e ".[local]"
python3 -m ultra_memory reindex
```

### 可选环境变量一览

| 环境变量 | 说明 |
| :--- | :--- |
| `ULTRA_MEMORY_HOME` | 自定义存储目录（默认 `~/.ultra-memory`，主库为 `memory.db`） |
| `ULTRA_MEMORY_SCOPE` | 手动覆盖自动推导的 Git 项目 Scope（如 `project:myapp` / `user:alice`） |
| `ULTRA_MEMORY_LLM_URL` | 可选：Ollama (`http://localhost:11434/v1`) 或任意 OpenAI 兼容接口地址 |
| `ULTRA_MEMORY_LLM_MODEL` | 可选：用于结构化提炼、异标题隐式冲突仲裁与图谱抽取的模型名 |
| `ULTRA_MEMORY_EMBED_URL` | 可选：外部/本地 HTTP Embedding 接口地址 |
| `ULTRA_MEMORY_EMBED_MODEL` | 可选：Embedding 模型名称 |
| `ULTRA_MEMORY_API_KEY` | 可选：API Key（未设置时自动回退读取 `OPENAI_API_KEY`） |
| `ULTRA_MEMORY_ASYNC_WRITE` | 设为 `1` 时，`remember()` 毫秒落盘并在后台守护线程异步执行 LLM 增强 |
| `ULTRA_MEMORY_SYNC_KEY` | 可选：`memory_sync` / `ultra-memory sync` 默认使用的端到端加密口令 |

---

## 许可

MIT License — Developed by **[NanJingYa](https://github.com/nanjingya)** · [GitHub Issues](https://github.com/nanjingya/ultra-memory/issues)
