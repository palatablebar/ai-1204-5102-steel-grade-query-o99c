# 技术规格与数据契约 (SPEC)

## 1. 系统边界与架构分层

本项目实现钢贸采购场景下的跨标准牌号查询改写与冶炼规范词典生效后端服务，运行环境限定为 **Python 3.11 纯标准库**（无第三方依赖、无前端构建、兼容 `linux/arm64` 与 `linux/amd64`）。

### 模块依赖有向无环图 (DAG)

所有跨模块调用均严格经由公开契约（`contracts.py`）、服务门面（`service.py`）或包入口（`__init__.py`），禁止跨子包直接导入内部算法引擎文件：

```text
core.edition_sqlite (SQLite WAL + CAS + 原子 JSON 落盘)
  ├── smelt_dict_store (M3)
  │     ├── standard_crosswalk (M2)
  │     ├── yield_floor_guard (M4) ──▶ alloy_lexer (M1)
  │     ├── beam_rewrite_engine (M5) ──▶ M1, M2, M3, M4
  │     └── rollout_window_mgr (M6)
  └── grade_replay_ledger (M7) ──▶ M3, M5, M6
```

## 2. 核心数据契约

### 2.1 词法输出 (`LexerResult`, M1)
- `tokens`: 有序非重叠 `AlloyToken` 元组，强制满足不变式 `raw_query[tok.start:tok.end] == tok.raw_text`。
- `grade_mentions`: 由当前生效词典（`GradeLexicon`）动态构建的牌号词表识别，新增牌号无需改代码即被切分；快照之外的历史/外挂词表可经 `build_grade_lexicon(..., extra_entries=...)` 以 `(展开模式, 规范牌号, 标准)` 三元组接入，解析到现行等价牌号。
- `thickness_specs`: `ParsedThickness`，以 `effective_thickness_mm()` 给出用于屈服折减的控制厚度（含正公差或范围上限）；牌号尾部紧贴的 `16mm`/`16±0.5mm`/`12mm*2000*6000` 按折叠流偏移归属，不切断厚度条件。
- `chemistry_limits`: `ParsedChemistry`，负值或超过 100% 的化学元素上限标记 `is_valid=False` 并记入 `warnings`。
- `impact_specs`: `ParsedImpact`，提取低温冲击温度（℃）与最小冲击功（J）。

### 2.2 词典快照 (`EditionSnapshot`, M3)
- `edition_id`: 冶炼标准版本标识（例如 `GB1591-2008`、`GB1591-2018`、`GB1591-2024-TIGHT`）。
- `edition_hash`: 对规范化 JSON 载荷计算的 SHA-256 摘要，作为缓存键 `(edition_id, edition_hash)` 的组成部分。
- `grades`: 只读 `MappingProxyType[str, GradeSpec]`，包含分厚度屈服强度折减曲线 `thickness_derating`、冲击温度/冲击功与化学元素上限。

### 2.3 低屈服禁代拦截单 (`DowngradeInterceptTicket`, M4)
- `rule_priority`: 严格词典序优先级 `P0_YIELD_FLOOR` > `P1_IMPACT_TOUGHNESS` > `P2_ALLOY_AND_CHEMISTRY` > `P3_SOFT_PREFERENCE`。
- `rule_code`: 包括 `YIELD_FLOOR_VIOLATION`、`EXCESSIVE_OVERGRADE_YIELD`、`IMPACT_TEMP_DOWNGRADE`、`IMPACT_ENERGY_FLOOR_VIOLATION`、`ALLOY_FAMILY_MISMATCH`、`CARBON_CEILING_EXCEEDED`、`SULFUR_CEILING_EXCEEDED`、`CEQ_WELDABILITY_EXCEEDED`。
- `soft_similarity_ignored`: 显式记录被硬门禁忽略的词面/共现相似度，用于防绕过审计。

### 2.4 束搜索改写结果 (`RewriteResult`, M5)
- `best_expression`: 跨标准逻辑改写表达式，例如 `(GB:Q355B OR EN:S355JR OR ASTM:A572Gr50 OR JIS:SM490B) AND (t<=16.5mm) AND (ReH>=345MPa) AND (C<=0.2%)`。
- `beam_candidates`: 经条件 `<EOS>` 概率与 Wu 长度归一化排序后的 Top-K 候选，任意路径内无重复牌号且全局状态集合去重。
- `intercepted_tickets`: 当前版本下被安全门禁拦截的全部低标/跨族替代候选。

### 2.5 版本切流与评估报告 (`RolloutStateView` / `RolloutEvalReport`, M6)
- `lock_version`: 每次 CAS 切换严格单调自增，并发陈旧写入触发 `OptimisticLockConflictError`（HTTP 409 / CLI 退出码 2）。
- `RolloutEvalReport`: 汇总 `precision_at_k`、`recall_at_k`、`mrr`、`ndcg_at_k`、`zero_hit_rate`、`intercept_rate`、`downgrade_leak_rate`；所有指标经 `safe_div` 保护，保证有限浮点输出（`allow_nan=False`）。

### 2.6 审计台账与原子快照 (`ReplayAuditEntry` / `LedgerExportReceipt`, M7)
- `replay_ledger` 表在 SQLite WAL 中持久化每条改写的版本哈希、锁版本、最终改写表达式及拦截单。
- `export_snapshot()` 通过同目录临时文件 + `fsync` + `os.replace` 原子写入 JSON，返回 `sha256_digest` 校验回执。

## 3. HTTP JSON API 端点

| 方法 | 路径 | 用途 | 状态码 |
| --- | --- | --- | --- |
| GET | `/healthz` | 服务健康检查、SQLite WAL 状态与当前生效版本 | 200 |
| GET | `/routes` | 路由清单 | 200 |
| GET | `/api/v1/editions` | 查询词典版本清单、生效状态与缓存失效统计 | 200 |
| GET | `/api/v1/crosswalk` | 查询全量等价类或 `?grade=<code>` 的规范代表元与候选 | 200 / 400 |
| GET | `/api/v1/ledger` | 查询已持久化审计台账（支持 `?edition=&limit=`） | 200 |
| POST | `/api/v1/lexer/analyze` | 词法切分并返回原文精确 Offset 高亮区间（词表取自当前生效词典，可用 `edition_id` 指定版本） | 200 / 400 |
| POST | `/api/v1/guard/check` | 单对牌号替代屈服下限与安全门禁裁决 | 200 / 400 |
| POST | `/api/v1/rewrite` | 端到端查询改写并写入 WAL 审计台账 | 200 / 400 |
| POST | `/api/v1/rollout/switch` | 基于 `expected_version` 的 CAS 词典版本切流 | 200 / 409 / 400 |
| POST | `/api/v1/rollout/evaluate` | 空查询/零命中安全的离线指标评估与门禁裁决 | 200 / 400 |
| POST | `/api/v1/replay/diff` | 同一采购查询在两个标准版本下的确定性差异复核 | 200 / 400 |
