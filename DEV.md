# LitDB 开发文档 — AI Agent 参考手册

> **目标读者**: 其他 AI Agent（无上下文依赖，可直接参考本文档进行后续开发）
> **最后更新**: 2026-07-03
> **项目路径**: `e:\zotero-20260618\LIGHTMANPAPERDATABASE\`

---

## 1. 项目概述

### 1.1 项目定位

LitDB 是一个**自建文献数据库系统**，用于替代 Zotero 原生软件。Zotero 在文献量超过百万条后会出现严重卡顿（启动慢、搜索卡死），因此将全部数据迁移到 SQLite 3 + FTS5 全文检索引擎，自建 FastAPI 后端 + 纯 HTML/CSS/JS 前端，实现亚秒级检索和毫秒级启动。

### 1.2 技术栈

| 层级 | 技术 | 说明 |
|------|------|------|
| 数据库 | SQLite 3 | 文件型数据库，单文件 `papers.db`（3.08 GB） |
| 全文检索 | FTS5 | SQLite 内置全文索引，覆盖 6 个字段 |
| 后端 | Python 3.8+ / FastAPI | 异步 Web 框架 |
| 前端 | 纯 HTML/CSS/JS | 无框架依赖，单文件 `index.html` |
| 运行时 | Uvicorn | ASGI 服务器 |
| 外部 API | Crossref / PubMed / Europe PMC | 用于论文元数据采集和摘要补全 |

### 1.3 性能指标

| 指标 | 数值 |
|------|------|
| 总论文数 | 1,731,927 |
| 收录期刊 | 89 种 |
| 年份范围 | 1869-2026 |
| 数据库文件 | 3.08 GB |
| 搜索响应 | < 100ms（典型查询） |
| 目录树加载 | < 1s（含缓存） |

---

## 2. 项目目录结构

```
LIGHTMANPAPERDATABASE/
├── papers.db                  # ★ SQLite 数据库（核心数据文件）
├── papers.db-wal              # SQLite WAL 日志文件（运行时自动生成）
├── papers.db-shm              # SQLite WAL 共享内存（运行时自动生成）
├── start_server.bat           # Windows 一键启动脚本
├── README.md                  # 用户使用说明
├── DEV.md                     # ★ 本文件（AI 开发参考文档）
├── litdb/                     # Python 包（后端代码）
│   ├── __init__.py            # ★ 核心数据库类 LitDB
│   ├── web.py                 # ★ FastAPI Web 后端
│   ├── cli.py                 # 命令行工具
│   ├── daily_update.py        # 每日增量更新脚本
│   ├── pyproject.toml         # Python 包配置
│   └── static/
│       └── index.html         # ★ 前端页面（三栏布局）
├── logs/                      # 日志目录
│   ├── update_log.json        # 每日更新运行日志
│   └── upgrade.log            # 数据库升级日志
└── locate/                    # 外部搜索引擎配置
    ├── engines.json           # 引擎定义（Google Scholar 等）
    └── Google Scholar.ico
```

---

## 3. 数据库 Schema（完整）

### 3.1 核心表：`papers`

```sql
CREATE TABLE papers (
    id                  INTEGER PRIMARY KEY,
    doi                 TEXT,
    title               TEXT NOT NULL,
    abstract            TEXT,            -- 可为空，表示无摘要
    publication_title   TEXT NOT NULL,   -- 期刊名
    journal_abbr        TEXT,            -- 期刊缩写
    issn                TEXT,
    volume              TEXT,            -- 卷号（字符串，因可能含字母）
    issue               TEXT,            -- 期号
    pages               TEXT,            -- 页码
    year                INTEGER NOT NULL,
    publisher           TEXT,
    url                 TEXT,            -- 原文链接
    access_date         TEXT,
    language            TEXT,
    library_catalog     TEXT,
    date_added          TEXT,
    date_modified       TEXT,
    authors_text        TEXT             -- 逗号分隔的作者全名，用于 FTS5 全文索引
);

-- 索引
CREATE INDEX idx_papers_doi ON papers(doi);
CREATE INDEX idx_papers_year ON papers(year);
CREATE INDEX idx_papers_publication ON papers(publication_title);
```

**关键设计决策**:
- `volume` 和 `issue` 使用 TEXT 类型，因为某些期刊的卷/期号包含字母（如 "Suppl"）
- `authors_text` 是冗余字段，存储 `"Last1, First1; Last2, First2"` 格式的作者名，专门用于 FTS5 全文搜索
- 论文和作者的关系存储在多对多关联表 `paper_authors` 中

### 3.2 辅助表：`authors`

```sql
CREATE TABLE authors (
    id          INTEGER PRIMARY KEY,
    last_name   TEXT NOT NULL,
    first_name  TEXT
);
-- UNIQUE INDEX on (id, last_name)
```

### 3.3 关联表：`paper_authors`

```sql
CREATE TABLE paper_authors (
    paper_id    INTEGER NOT NULL,
    author_id   INTEGER NOT NULL,
    order_index INTEGER NOT NULL,    -- 作者顺序
    PRIMARY KEY (paper_id, author_id, order_index)
);
```

### 3.4 期刊目录树表：`collections`

```sql
CREATE TABLE collections (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,       -- 期刊名或年份
    parent_id   INTEGER              -- NULL = 顶级期刊, 非 NULL = 某期刊下的年份
);
-- INDEX: idx_collections_parent ON (parent_id)
```

**层级关系**: 顶级 collection（`parent_id IS NULL`）= 期刊 → 子级 collection（`parent_id = 期刊ID`）= 年份

### 3.5 关联表：`paper_collections`

```sql
CREATE TABLE paper_collections (
    paper_id        INTEGER NOT NULL,
    collection_id   INTEGER NOT NULL,
    PRIMARY KEY (paper_id, collection_id)
);
```

### 3.6 FTS5 全文索引表：`papers_fts`

```sql
CREATE VIRTUAL TABLE papers_fts USING fts5(
    title,              -- 文章标题
    abstract,           -- 摘要
    publication_title,  -- 期刊名
    authors_text,       -- 作者名（逗号分隔）
    doi,                -- DOI 号
    issn,               -- ISSN
    content='papers',
    content_rowid='id'
);
```

**FTS5 搜索能力**: 支持前缀匹配（`acous*`）、短语匹配（`"noise reduction"`）、布尔运算符（AND/OR/NOT）、多字段联合搜索。

### 3.7 WAL 模式说明

数据库使用 WAL（Write-Ahead Logging）模式，因此存在三个文件：
- `papers.db` — 主数据库文件
- `papers.db-wal` — 写入前日志
- `papers.db-shm` — 共享内存索引

**迁移/备份时**必须同时复制这三个文件，或在复制前执行 `PRAGMA wal_checkpoint(TRUNCATE)` 将 WAL 合并到主文件。

---

## 4. 后端代码详解

### 4.1 `litdb/__init__.py` — 核心类 `LitDB`

**职责**: 封装所有数据库操作，提供统一的查询接口。

**构造函数**: `LitDB(db_path)` 打开数据库连接，设置 `PRAGMA journal_mode=WAL` 和 `PRAGMA synchronous=NORMAL`。

**核心方法列表**:

| 方法 | 签名 | 说明 |
|------|------|------|
| `search()` | `search(q, limit=50, offset=0, sort='year', search_type='auto')` | 多字段搜索，返回 `(results[], total_count)` |
| `count()` | `count(q, search_type='auto')` | 返回搜索结果总数 |
| `get_paper()` | `get_paper(paper_id)` | 获取单篇论文详情（含作者） |
| `get_papers_in_collection()` | `get_papers_in_collection(collection_id, limit, offset, sort)` | 获取某期刊/年份下的论文列表 |
| `get_tree()` | `get_tree()` | 构建期刊目录树（含缓存） |
| `get_stats()` | `get_stats()` | 获取数据库统计信息 |
| `get_paper_by_doi()` | `get_paper_by_doi(doi)` | 按 DOI 查找论文 |
| `insert_paper()` | `insert_paper(data)` | 插入新论文（含作者和关联） |

**搜索类型（search_type）枚举**:

| 值 | 搜索字段 | 说明 |
|------|---------|------|
| `auto` | 自动检测 DOI 或搜索全部字段 | 默认模式 |
| `all` | title + abstract + publication_title + authors_text + doi + issn | 全字段搜索 |
| `title` | title | 仅标题 |
| `author` | authors_text | 仅作者 |
| `doi` | doi | 精确 DOI 匹配 |
| `journal` | publication_title | 仅期刊名 |
| `abstract` | abstract | 仅摘要 |

**排序选项**: `volume`（按卷/期倒序）、`year`（按年份倒序）、`title`（按标题字母序）。

**目录树缓存机制**: `get_tree()` 使用内存缓存 + 5 分钟 TTL，避免每次请求都执行复杂 SQL 查询。缓存 key 基于数据库文件修改时间，数据库变更时自动失效。

**关键实现细节**:
- FTS5 查询字符串需要特殊转义，使用 `_escape_fts5()` 方法处理 `"`、`(`、`)`、`*` 等特殊字符
- DOI 检测使用正则 `_DOI_PATTERN = re.compile(r'10\.\d{4,}/')` 自动识别
- 对 `volume` 排序使用 `CAST(p.volume AS INTEGER) DESC`，确保数值排序而非字符串排序

### 4.2 `litdb/web.py` — FastAPI 后端

**职责**: 提供 RESTful API，挂载静态文件。

**启动方式**:
```bash
python -m uvicorn litdb.web:app --host 127.0.0.1 --port 8080
```

**⚠️ 必须绑定 127.0.0.1 而非 localhost**：Windows 上 `localhost` 会优先尝试 IPv6 解析，导致约 2000ms 的 DNS 延迟。绑定 `127.0.0.1` 直接使用 IPv4，避免此问题。

**API 端点完整列表**:

| 端点 | 方法 | 参数 | 返回 | 说明 |
|------|------|------|------|------|
| `GET /api/stats` | GET | — | `{total_papers, db_size_gb, ...}` | 数据库统计 |
| `GET /api/tree` | GET | — | `{tree: [{id, name, count, years: [...]}]}` | 期刊目录树 |
| `GET /api/search` | GET | `q, limit, offset, sort, search_type` | `{results: [...], total}` | 多字段搜索 |
| `GET /api/collection/{id}/papers` | GET | `limit, offset, sort` | `{results: [...], total}` | 期刊/年份论文列表 |
| `GET /api/paper/{id}` | GET | — | `{id, title, authors, abstract, ...}` | 论文详情 |
| `GET /api/update/logs` | GET | `limit` | `{logs: [...]}` | 更新日志 |
| `GET /api/update/status` | GET | — | `{is_running: bool}` | 更新状态 |
| `POST /api/update/trigger` | POST | — | `{status: "triggered"\|"skipped"}` | 手动触发更新 |
| `GET /` | GET | — | `index.html` | 前端页面 |

**tree API 性能优化**: 使用 `Response(content=pre_serialized_json, media_type="application/json")` 直接返回预序列化的 JSON 字符串，跳过 FastAPI 的 JSON 序列化开销。

**paper list API 默认排序**: 当 `sort` 未指定时，默认按 `CAST(p.volume AS INTEGER) DESC, CAST(p.issue AS INTEGER) DESC` 排序，确保左栏点击期刊后按卷期倒序显示。

### 4.3 `litdb/cli.py` — 命令行工具

**入口**: `litdb` 命令（通过 `pyproject.toml` 的 `[project.scripts]` 注册）。

**子命令**:
- `litdb stats` — 显示数据库统计
- `litdb search <query>` — 命令行搜索
- `litdb serve` — 启动 Web 服务器（等同于 `uvicorn` 命令）

### 4.4 `litdb/daily_update.py` — 每日增量更新

**职责**: 遍历所有期刊，通过 Crossref API 查询最新论文，自动去重导入，补全摘要。

**运行方式**:
```bash
python litdb/daily_update.py
```

**核心流程**:
1. `acquire_lock()` — 获取文件锁（`logs/update.lock`），防止并发运行；锁超时 2 小时自动释放
2. `get_all_journals(conn)` — 动态查询所有顶级 collection（`parent_id IS NULL`），获取每个期刊的 ISSN 和最大年份
3. 对每个期刊，查询其最大年份到当前年份之间的论文：
   - `fetch_crossref_page(issn, year, cursor)` — 分页获取 Crossref 数据
   - `parse_crossref_item(item)` — 解析 Crossref JSON 为论文字段
   - `import_paper(conn, paper_data, collection_id)` — 插入论文（DOI 去重）
4. `fill_abstracts_for_new_papers(conn, paper_ids)` — 为新导入的论文补全摘要
5. `append_run_log()` — 记录运行日志到 `logs/update_log.json`

**摘要补全策略**（多源 fallback）:
1. **PubMed** — 针对 Nature/Science/Cell/Lancet/BMJ/JAMA/NEJM 等顶刊
2. **Europe PMC** — 针对 ScienceDirect 等期刊
3. **Crossref** — 通过 DOI 单独查询

**关键设计**:
- 使用 `import_paper()` 的 DOI 去重机制，不会重复导入已有论文
- 锁文件机制防止多个更新任务并发运行
- 日志保留最近 100 条记录

**定时任务**: 已配置 Windows 计划任务（`Schedule` 工具），每天早上 8:00（北京时间）自动执行。前端右上角「🔄 更新」按钮可手动触发。

---

## 5. 前端代码详解

### 5.1 `litdb/static/index.html` — 前端页面

**技术栈**: 纯 HTML + CSS + Vanilla JavaScript（无 React/Vue 等框架依赖）。

**设计风格**: Netflix 暗色主题（深色背景 `#0a0a0a`，红色强调 `#e50914`）。

**CSS 变量体系**:
```css
:root {
  --bg: #0a0a0a;       /* 主背景 */
  --bg2: #141414;       /* 面板背景 */
  --bg3: #1f1f1f;       /* 交互元素背景 */
  --bg4: #2a2a2a;       /* 悬停背景 */
  --bg5: #333;          /* 边框/滚动条 */
  --ink: #e5e5e5;       /* 主文字 */
  --ink2: #b3b3b3;      /* 次要文字 */
  --muted: #808080;      /* 弱化文字 */
  --rule: #333;          /* 分割线 */
  --accent: #e50914;     /* 强调色 */
  --accent-glow: rgba(229,9,20,0.15);
  --panel-w: 280px;      /* 左栏宽度 */
  --detail-w: 380px;     /* 右栏宽度 */
}
```

**三栏布局**:
- **左栏（280px）**: 期刊目录树，展开后显示年份
- **中栏（flex: 1）**: 论文列表，支持分页和排序
- **右栏（380px，默认折叠）**: 论文详情，点击论文后展开

**JavaScript 核心函数**:

| 函数 | 说明 |
|------|------|
| `loadTree()` | 异步加载期刊目录树，渲染到左栏 |
| `toggleJournal(header)` | 展开/折叠期刊下的年份列表 |
| `selectCollection(cid, name, type, journalName)` | 选中期刊/年份，加载论文列表 |
| `loadPapers()` | 加载当前选中 collection 的论文列表 |
| `doSearch()` | 执行搜索，支持 7 种搜索类型 |
| `showDetail(paperId)` | 显示论文详情（右栏） |
| `openUpdateModal()` / `closeUpdateModal()` | 更新日志弹窗 |
| `triggerUpdate()` | 手动触发更新 |
| `escHtml(s)` / `escAttr(s)` | XSS 防护 |

**搜索类型选择器**: 下拉框包含 7 种模式（智能/全部字段/篇名/作者/DOI/期刊/摘要），通过 `search_type` 参数传递给 `/api/search`。

**默认排序**: 左栏点击期刊后，论文列表默认按卷/期倒序（`sort=volume`）。排序下拉框提供「按卷/期」「按年份」「按标题」三个选项。

---

## 6. 关键设计决策汇总

### 6.1 为什么用 SQLite 而非 PostgreSQL/MySQL？

- 零配置部署，无需安装数据库服务
- 单文件存储，备份迁移简单（复制 `papers.db` 即可）
- FTS5 全文索引对百万级数据足够快
- WAL 模式支持并发读写

### 6.2 为什么 127.0.0.1 而非 localhost？

Windows 上 `localhost` 解析为 `::1`（IPv6 回环地址），然后回退到 `127.0.0.1`，导致首次连接约 2000ms 延迟。直接用 `127.0.0.1` 跳过 IPv6 解析。

### 6.3 为什么 authors_text 冗余字段？

FTS5 索引需要纯文本，而 `paper_authors` 是多对多关联表。`authors_text` 将作者名拼接为 `"Last1, First1; Last2, First2"` 格式，直接存入 FTS5 索引，避免 JOIN 查询。

### 6.4 为什么按卷/期排序时用 CAST？

`volume` 和 `issue` 字段是 TEXT 类型，直接用字符串排序会导致 "10" 排在 "2" 前面。`CAST(p.volume AS INTEGER)` 确保数值排序。

### 6.5 为什么 volume/issue 是 TEXT 而非 INTEGER？

某些期刊的卷/期号包含字母（如 "14A"、"Suppl"），无法用整数表示。

### 6.6 目录树缓存策略

`get_tree()` 在内存中缓存结果，TTL 5 分钟。数据库文件修改时间变化时缓存自动失效。使用 `Response(content=pre_serialized_json)` 跳过 FastAPI 序列化开销。

### 6.7 摘要补全命中率低的原因

三个公开 API（PubMed、Europe PMC、Crossref）对中文期刊和旧论文的摘要覆盖率很低。总体命中率约 2.7%。如需提高覆盖率，可考虑接入更多 API（如 Semantic Scholar、OpenAlex）或使用付费 API。

---

## 7. 环境依赖

### 7.1 Python 包

```bash
pip install fastapi uvicorn aiohttp requests
```

### 7.2 Python 版本

Python 3.8+（使用了 `asyncio`、`aiohttp`、FastAPI 等现代特性）

### 7.3 数据库文件

`papers.db` 必须与代码在同一目录（`web.py` 通过 `__file__` 定位数据库路径）。

---

## 8. 开发指南

### 8.1 启动开发服务器

```bash
cd LIGHTMANPAPERDATABASE
python -m uvicorn litdb.web:app --host 127.0.0.1 --port 8080 --reload
```

`--reload` 参数启用热重载，代码修改后自动重启。

### 8.2 添加新的 API 端点

在 `litdb/web.py` 中添加新的路由函数：

```python
@app.get("/api/my_new_endpoint")
async def my_new_endpoint(param: str = ""):
    db = LitDB(DB_PATH)
    result = db.some_method(param)
    return {"data": result}
```

### 8.3 添加新的搜索字段

1. 如果需要新的 FTS5 列：修改 `papers_fts` 表的定义，重建索引
2. 在 `__init__.py` 的 `_build_fts_query()` 方法中添加新字段
3. 在 `index.html` 的搜索类型选择器中添加选项

### 8.4 添加新的摘要来源

在 `daily_update.py` 中添加新的 `fetch_xxx_abstract()` 函数，然后在 `fill_abstracts_for_new_papers()` 中按优先级调用。

### 8.5 修改前端样式

所有 CSS 变量在 `:root` 中定义，修改变量即可全局换肤。前端是单文件，所有 HTML/CSS/JS 在 `index.html` 中。

### 8.6 数据库迁移注意事项

- 建议使用 `PRAGMA wal_checkpoint(TRUNCATE)` 将 WAL 合并到主文件后再复制
- 或者同时复制 `papers.db`、`papers.db-wal`、`papers.db-shm` 三个文件
- 迁移后需要重建 FTS5 索引：`INSERT INTO papers_fts(papers_fts) VALUES('rebuild')`

---

## 9. 已知问题与注意事项

### 9.1 SQLite 并发写入限制

SQLite 不支持高并发写入。多个写入操作会排队等待。`daily_update.py` 使用文件锁（`update.lock`）防止并发更新。

### 9.2 批量摘要补全的性能

`fill_abstracts_async.py`（已归档）使用 `asyncio + aiohttp` 实现 80 并发请求，速度约 12-14 篇/秒。提高并发数可能触发 API 限流（尤其是 Crossref 的 rate limit）。

### 9.3 中文期刊摘要缺失

中文期刊（如 锻压技术、力学进展 等）的摘要在 PubMed、Europe PMC、Crossref 三个 API 中均无法获取。这是已知的局限性，除非接入国内数据库 API（如知网、万方），否则无法解决。

### 9.4 前端硬编码的论文总数

首次加载时，`index.html` 中有一个硬编码的初始值 `906,290`（第 814 行），会在 `loadStats()` 完成后通过 API 动态更新。如果 API 加载失败，这个初始值会显示在页面上。

### 9.5 打包时排除的文件

Zotero 原始数据中的 `storage/`（附件目录，约 39GB）、`translators/`、`styles/` 等目录**不应包含**在 LIGHTMANPAPERDATABASE 中。当前打包已排除这些目录。

---

## 10. 外部 API 参考

### 10.1 Crossref API

- 文档: https://api.crossref.org/swagger-ui/index.html
- 论文查询: `GET https://api.crossref.org/works?filter=issn:{issn},from-pub-date:{year}-01-01,until-pub-date:{year}-12-31&rows=1000&cursor={cursor}`
- 单篇查询: `GET https://api.crossref.org/works/{doi}`
- Rate limit: 约 50 req/s（无官方限制，但建议礼貌使用）
- User-Agent: 必须设置 `LitDB/1.0 (mailto:lit@example.com)`

### 10.2 PubMed E-utilities

- 文档: https://www.ncbi.nlm.nih.gov/books/NBK25501/
- 搜索: `GET https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term={doi}[doi]&retmax=1&retmode=json`
- 获取摘要: `GET https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&id={pmid}&retmode=xml&rettype=abstract`
- Rate limit: 3 req/s（无 API key 时），10 req/s（有 API key 时）

### 10.3 Europe PMC

- 文档: https://europepmc.org/RestfulWebService
- 搜索: `GET https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=doi:{doi}&format=json&resultType=core&pageSize=1`
- Rate limit: 约 5 req/s

---

## 11. 日志文件格式

### 11.1 `logs/update_log.json`

```json
[
  {
    "timestamp": "2026-07-02T08:00:15+08:00",
    "status": "completed",
    "duration_seconds": 342.5,
    "journals_checked": 89,
    "journals_updated": 12,
    "total_new_papers": 45,
    "total_skipped": 3821,
    "abstracts_filled": 3,
    "errors": [],
    "log": ["[08:00:15] Starting daily update...", "..."]
  }
]
```

### 11.2 `logs/upgrade.log`

记录数据库升级操作（如 FTS5 索引重建）的时间线和结果。

---

## 12. 系统架构图

```
┌─────────────────────────────────────────────────────────┐
│                    浏览器 (Browser)                      │
│                  http://127.0.0.1:8080                  │
└──────────────────────┬──────────────────────────────────┘
                       │ HTTP
┌──────────────────────▼──────────────────────────────────┐
│              Uvicorn + FastAPI (web.py)                  │
│  ┌─────────────┐  ┌─────────────┐  ┌────────────────┐  │
│  │ /api/search │  │ /api/tree   │  │ /api/paper/{id}│  │
│  └──────┬──────┘  └──────┬──────┘  └───────┬────────┘  │
│         │                │                  │           │
│  ┌──────▼────────────────▼──────────────────▼────────┐  │
│  │              LitDB (__init__.py)                   │  │
│  │  search() | get_tree() | get_paper() | count()    │  │
│  └──────────────────────┬────────────────────────────┘  │
└─────────────────────────┼───────────────────────────────┘
                          │ SQL
┌─────────────────────────▼───────────────────────────────┐
│                  SQLite 3 (papers.db)                     │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐              │
│  │  papers  │  │  papers  │  │collect-  │  ...         │
│  │          │  │  _fts    │  │  ions    │              │
│  └──────────┘  └──────────┘  └──────────┘              │
│  WAL Mode  |  FTS5 Full-Text  |  3.08 GB               │
└─────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────┐
│              外部数据源 (External APIs)                   │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐              │
│  │ Crossref │  │  PubMed  │  │  Europe  │              │
│  │   API    │  │ E-utils  │  │   PMC    │              │
│  └──────────┘  └──────────┘  └──────────┘              │
│         ▲              ▲            ▲                   │
│         └──────────────┼────────────┘                   │
│                daily_update.py                          │
│           (定时任务 + 手动触发)                            │
└─────────────────────────────────────────────────────────┘
```

---

## 13. 快速参考 Checklist

| 任务 | 命令/文件 |
|------|----------|
| 启动服务器 | `python -m uvicorn litdb.web:app --host 127.0.0.1 --port 8080` |
| 或双击启动 | `start_server.bat` |
| 运行每日更新 | `python litdb/daily_update.py` |
| 查看数据库统计 | `python -c "from litdb import LitDB; db=LitDB('papers.db'); print(db.get_stats())"` |
| 检查摘要数量 | `python -c "import sqlite3; c=sqlite3.connect('papers.db').cursor(); print(c.execute(\"SELECT COUNT(*) FROM papers WHERE abstract IS NOT NULL AND abstract != ''\").fetchone()[0])"` |
| 重建 FTS5 索引 | `python -c "import sqlite3; sqlite3.connect('papers.db').execute(\"INSERT INTO papers_fts(papers_fts) VALUES('rebuild')\")"` |
| 合并 WAL 到主文件 | `python -c "import sqlite3; sqlite3.connect('papers.db').execute('PRAGMA wal_checkpoint(TRUNCATE)')"` |

---

*本文档面向 AI Agent 编写，包含从零到完整理解项目所需的所有信息。如需更新，请保持相同的详细程度和结构。*