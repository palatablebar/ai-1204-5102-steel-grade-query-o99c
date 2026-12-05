> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 钢材牌号跨标准查询改写与冶炼规范词典生效 (`steel_grade_query`)

面向钢贸采购搜索的纯 Python 3.11 标准库后端服务：将混排中英文、全角字符、化学元素与厚度公差的跨标准采购查询，依据当前生效的国标（GB）/日标（JIS）/美标（ASTM）/欧标（EN）冶炼规范词典，改写为等价牌号逻辑表达式，并对低屈服强度、冲击韧性不足及跨合金族替代行为强制签发低屈服禁代拦截单。

## 核心特性

- **零第三方依赖**：仅依赖 Python 3.11 标准库（`sqlite3`、`http.server`、`argparse`、`math`、`hashlib`、`json`、`re`、`unittest`），无需 `pip` 或 `uv` 联网安装，原生兼容 Apple Silicon (`arm64`) 与 `amd64`。
- **词典驱动切词**：牌号词表由当前生效词典快照按 `(edition_id, edition_hash)` 动态构建，上游新增牌号（如 `Q460C`）无需改代码即被检索与等价改写识别；撤出牌号同步失效，旧改写结果一并重算。
- **七个物理隔离领域子包**：`alloy_lexer`、`standard_crosswalk`、`smelt_dict_store`、`yield_floor_guard`、`beam_rewrite_engine`、`rollout_window_mgr`、`grade_replay_ledger`，严格遵循无环依赖图（DAG）与公开门面通信。
- **SQLite WAL 跨模块状态传播**：词典版本通过 CAS 乐观锁在 SQLite WAL 中切流后，自动触发基于 `(edition_id, edition_hash)` 的缓存失效、等价类刷新、屈服强度下限更新与审计台账留痕。
- **安全与数值不变式**：字符级原文 Offset 对齐、并查集顺序无关代表元、硬安全门禁不可被相似度覆盖、束搜索防环与长度归一化、最大值平移数值稳定 `logsumexp`/`softmax`、空查询/零命中零分母保护。

## 目录结构

```text
configs/
  metallurgy_rules.json        # GB1591-2008 / GB1591-2018 / GB1591-2024-TIGHT 冶炼词典配置
docs/
  DEPTH.md                     # 功能模块清单与 8 项深度陷阱登记
  SPEC.md                      # 架构 DAG、数据契约与 API 规格
sample_data/
  procurement_queries_normal.json
  procurement_queries_degraded.json
  metallurgy_editions_seed.json
src/steel_grade_query/
  core/edition_sqlite.py       # SQLite WAL 存储、CAS 乐观锁与原子 JSON 落盘
  alloy_lexer/                 # M1: 混排词法切分、词典动态扩词与原文字符级 Offset 映射
  standard_crosswalk/          # M2: 跨标准等价类合并与顺序无关代表元归一
  smelt_dict_store/            # M3: 冶炼词典快照存储与版本哈希缓存失效
  yield_floor_guard/           # M4: 屈服强度/冲击功下限硬性裁决与低标拦截单
  beam_rewrite_engine/         # M5: 长度归一化束搜索改写与数值稳定打分
  rollout_window_mgr/          # M6: 版本切流乐观锁与空查询安全评估门禁
  grade_replay_ledger/         # M7: 审计台账持久化、原子导出与跨版本复核
  cli.py                       # 命令行入口 (demo / degraded / rewrite / switch-edition / replay-diff / export-ledger)
  server.py                    # 标准库 ThreadingHTTPServer JSON API 服务
tests/                         # 7 个模块独立测试 + 端到端集成测试
```

## 快速运行

### 1. 运行单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. 运行命令行演示与降级校验

```bash
# 正常钢贸查询改写、GB1591-2008 -> GB1591-2018 切流传播与跨版本复核
PYTHONPATH=src python3 -m steel_grade_query.cli demo

# 空查询、零宽字符、全角混排、负化学成分与低标替代拦截演练
PYTHONPATH=src python3 -m steel_grade_query.cli degraded

# 单条查询改写
PYTHONPATH=src python3 -m steel_grade_query.cli rewrite --query "桥梁用钢 Ｑ３５５Ｄ t=24mm -20℃冲击≥34J S≤0.025%"

# 跨版本确定性复核对比
PYTHONPATH=src python3 -m steel_grade_query.cli replay-diff --query "建筑钢结构 Q355B δ=14mm" --baseline GB1591-2008 --candidate GB1591-2018
```

### 3. 启动本地 HTTP API 服务

```bash
PYTHONPATH=src python3 -m steel_grade_query.server --host 127.0.0.1 --port 8000 --db /tmp/steel_grade_query.db
```

校验健康检查与查询改写接口：

```bash
curl -s http://127.0.0.1:8000/healthz
curl -s http://127.0.0.1:8000/routes
curl -s -X POST http://127.0.0.1:8000/api/v1/rewrite \
  -H "Content-Type: application/json" \
  -d '{"query":"低合金中厚板 Q355B δ=16±0.5mm C≤0.20%"}'
```

### 4. 容器部署 (Docker Compose)

服务在 `compose.yaml` 中将容器内 `8000` 端口映射至宿主机 `18302` 端口：

```bash
docker compose up --build -d
curl -s http://127.0.0.1:18302/healthz
```
