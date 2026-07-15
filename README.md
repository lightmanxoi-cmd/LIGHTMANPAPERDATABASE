# LIGHTMAN PAPER DATABASE

基于 SQLite + FTS5 全文索引构建的高性能文献数据库，替代 Zotero 应对百万级文献数据时的卡顿问题。

## 项目概述

- **技术栈**: Python + FastAPI + SQLite 3 + FTS5 全文索引 + HTML 前端
- **设计目标**: 百万级文献快速检索，支持多字段搜索，流畅浏览
- **解决痛点**: Zotero 原生软件在百万条数据时启动慢、搜索卡顿、无法同时处理巨量数据

## 数据库统计

| 指标 | 数值 |
|------|------|
| 总论文数 | **1,731,927** |
| 有摘要论文 | 769,704 (44.4%) |
| 缺摘要论文 | 962,223 (55.6%) |
| 收录期刊 | 89 种 |
| 年份范围 | 1869 - 2026 |
| 数据库文件大小 | 3.08 GB |

### 主要收录期刊（按论文数排序）

| 期刊名 | 论文数 |
|--------|--------|
| Nature | 442,826 |
| Science | 372,754 |
| The Journal of the Acoustical Society of America | 103,649 |
| Angewandte Chemie International Edition | 78,838 |
| Chemical Engineering Journal | 72,201 |
| Advanced Materials | 43,011 |
| Small | 31,749 |
| IEEE Sensors Journal | 31,619 |
| Journal of Sound and Vibration | 28,945 |
| Neurocomputing | 26,385 |

## 系统架构

```
LIGHTMANPAPERDATABASE/
├── papers.db              # SQLite 数据库主文件（核心数据）
├── papers.db-wal          # SQLite WAL 日志
├── papers.db-shm          # SQLite WAL 共享内存
├── start_server.bat       # Windows 快捷启动脚本
├── README.md             # 本说明文档
├── litdb/                 # Python 包
│   ├── __init__.py        # 核心数据库类
│   ├── cli.py             # 命令行接口
│   ├── web.py             # FastAPI Web 后端
│   ├── daily_update.py    # 每日增量更新脚本
│   ├── pyproject.toml     # 包配置
│   └── static/
│       └── index.html     # 前端页面（三栏布局）
├── logs/                  # 日志目录
│   ├── update_log.json    # 每日更新日志
│   └── upgrade.log        # 升级日志
└── locate/                # 定位引擎配置
    ├── engines.json       # 搜索引擎配置
    └── Google Scholar.ico
```

## 环境依赖

需要 Python 3.8+，安装依赖：

```bash
pip install fastapi uvicorn aiohttp
```

## 快速开始

### 方法 1：双击启动（Windows）

直接双击 `start_server.bat` 即可启动服务器。

服务器启动后打开浏览器访问：
```
http://127.0.0.1:8080
```

### 方法 2：命令行启动

```bash
cd LIGHTMANPAPERDATABASE
python -m uvicorn litdb.web:app --host 127.0.0.1 --port 8080
```

## 功能特性

### 1. 三栏布局界面

- **左栏**: 期刊目录树，展开后显示年份
- **中栏**: 论文列表，默认按卷号/期号倒序排列，可切换按年份/标题排序
- **右栏**: 论文详情显示，包含标题、作者、期刊、卷期页、年份、DOI、摘要、链接按钮

### 2. 多字段搜索（类似知网）

搜索类型下拉框支持 7 种搜索模式：

| 模式 | 说明 |
|------|------|
| 智能 | 自动检测 DOI，否则按所有字段搜索 |
| 全部字段 | 在 title + abstract + publication_title + authors_text + doi + issn 所有字段搜索 |
| 篇名 | 仅在文章标题中搜索 |
| 作者 | 搜索作者名 |
| DOI | 精确搜索 DOI |
| 期刊 | 搜索期刊名称 |
| 摘要 | 仅在摘要中搜索 |

### 3. 每日自动更新

内置 `daily_update.py` 脚本：

- 自动遍历所有期刊（含新增期刊）
- 通过 Crossref API 查询每个期刊最新论文
- 自动去重导入，补全摘要
- 记录更新日志，支持手动触发

**定时任务：** 已配置 Windows 计划任务每天早上 8:00 自动执行更新。

### 4. 手动触发更新

前端右上角有「🔄 更新」按钮，点击后可以：

- 查看历史更新日志
- 查看当前更新状态
- 手动触发一次更新

### 5. 全文索引

使用 SQLite FTS5 引擎构建全文索引，支持：

- 前缀匹配 `acous*`
- 词组匹配 `"noise reduction"`
- 多词 AND 搜索 `traffic noise`

### 6. 外部链接

论文详情页提供快捷跳转按钮：

- Google Scholar
- 原期刊网页
- 搜索引擎定位

## API 端点

| 端点 | 方法 | 说明 |
|------|------|------|
| `GET /api/stats` | - | 获取数据库统计信息 |
| `GET /api/tree` | - | 获取期刊目录树 JSON |
| `GET /api/search` | q, search_type, sort | 搜索论文 |
| `GET /api/collection/{id}/papers` | sort | 获取期刊/年份下论文列表 |
| `GET /api/paper/{id}` | - | 获取单篇论文详情 |
| `GET /api/update/logs` | - | 获取更新日志 |
| `GET /api/update/status` | - | 获取更新状态 |
| `POST /api/update/trigger` | - | 手动触发更新 |

## 数据库 schema

核心表结构：

```sql
papers(id, title, abstract, publication_title, authors_text, doi, issn,
       volume, issue, pages, year, url, language, journal_abbr)
collections(id, name, parent_id)
paper_collections(paper_id, collection_id)
papers_fts(...) -- FTS5 全文索引
```

## 摘要补全说明

本系统通过三个公开 API 尝试补全摘要：

1. **PubMed**: 针对 Nature/Science/Cell 等顶刊
2. **Europe PMC**: 针对大多数 ScienceDirect 期刊
3. **Crossref**: 通过 DOI 单独查询

命中率约 **2.7%**，大部分中文期刊和旧论文在公开 API 中找不到摘要。

## 项目背景

本项目源自原 Zotero 数据迁移，解决 Zotero 在文献量超过百万条后严重卡顿无法使用的问题。

相比 Zotero：

- 启动速度：毫秒级（FTS5 直接加载）
- 搜索速度：亚秒级响应
- 内存占用：远低于 Zotero 原生应用
- 支持并发搜索：多用户同时使用也流畅

## 停止服务

在启动服务器的终端按 `Ctrl+C` 即可停止。

## 作者

Lightman