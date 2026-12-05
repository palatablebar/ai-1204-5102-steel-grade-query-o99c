# 钢材牌号跨标准查询改写与冶炼规范词典生效 — 深度与模块登记

- **领域方向**: `AI/ML - 搜索与推荐`
- **项目规模**: `精简` (`compact`)
- **交付形态**: 纯后端（Python 3.11 标准库 CLI + HTTP JSON API + SQLite WAL）
- **核心业务对象**: 钢贸采购跨标准牌号查询词与国标/日标/美标/欧标冶炼词典 → 标准牌号等价改写表达式与低屈服禁代拦截单

## 功能模块

| 编号 | 模块名称 | 核心职责与状态衔接 | 核心源码文件 | 独立测试文件 |
| --- | --- | --- | --- | --- |
| M1 | `alloy_lexer` | 钢号、化学元素上限、厚度公差与冲击功混排词法切分及原文字符级 Offset 映射；牌号词表随当前生效词典动态构建 | `src/steel_grade_query/alloy_lexer/tokenizer.py`, `src/steel_grade_query/alloy_lexer/lexicon.py`, `src/steel_grade_query/alloy_lexer/contracts.py`, `src/steel_grade_query/alloy_lexer/service.py` | `tests/test_alloy_lexer.py` |
| M2 | `standard_crosswalk` | GB/JIS/ASTM/EN 跨标准等价类并查集合并、顺序无关代表元归一与加权跳数扩展 | `src/steel_grade_query/standard_crosswalk/equivalencer.py`, `src/steel_grade_query/standard_crosswalk/contracts.py`, `src/steel_grade_query/standard_crosswalk/service.py` | `tests/test_standard_crosswalk.py` |
| M3 | `smelt_dict_store` | SQLite WAL 冶炼规范词典快照存储、不可变只读映射与 `(edition_id, edition_hash)` 缓存失效 | `src/steel_grade_query/smelt_dict_store/catalog_repo.py`, `src/steel_grade_query/smelt_dict_store/contracts.py`, `src/steel_grade_query/smelt_dict_store/service.py` | `tests/test_smelt_dict_store.py` |
| M4 | `yield_floor_guard` | 屈服强度分厚度折减、冲击温度/冲击功、合金族隔离与化学上限硬性裁决及低屈服禁代拦截单 | `src/steel_grade_query/yield_floor_guard/floor_arbiter.py`, `src/steel_grade_query/yield_floor_guard/contracts.py`, `src/steel_grade_query/yield_floor_guard/service.py` | `tests/test_yield_floor_guard.py` |
| M5 | `beam_rewrite_engine` | 长度归一化条件束搜索牌号改写、对称边防环去重与数值稳定 logsumexp/softmax 打分 | `src/steel_grade_query/beam_rewrite_engine/beam_decoder.py`, `src/steel_grade_query/beam_rewrite_engine/contracts.py`, `src/steel_grade_query/beam_rewrite_engine/service.py` | `tests/test_beam_rewrite_engine.py` |
| M6 | `rollout_window_mgr` | 词典版本 SQLite WAL CAS 乐观锁切流、灰度分桶及空查询/零命中安全评估门禁 | `src/steel_grade_query/rollout_window_mgr/window_controller.py`, `src/steel_grade_query/rollout_window_mgr/contracts.py`, `src/steel_grade_query/rollout_window_mgr/service.py` | `tests/test_rollout_window_mgr.py` |
| M7 | `grade_replay_ledger` | 改写审计台账 WAL 持久化、原子快照 JSON 导出与跨版本确定性复核对比 | `src/steel_grade_query/grade_replay_ledger/audit_recorder.py`, `src/steel_grade_query/grade_replay_ledger/contracts.py`, `src/steel_grade_query/grade_replay_ledger/service.py` | `tests/test_grade_replay_ledger.py` |

## 陷阱登记

| 编号 | 所属模块 | 陷阱场景与工程处置 | 处理位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| TRAP-19 | M4 (`yield_floor_guard`) | 高词面相似度不能覆盖屈服强度下限（含厚度折减）与冲击韧性硬门禁，严格按词典序 P0/P1/P2 短路拦截并签发低屈服禁代拦截单 | `src/steel_grade_query/yield_floor_guard/floor_arbiter.py:27` | `tests/test_yield_floor_guard.py::TestYieldFloorGuard::test_trap19_high_soft_similarity_cannot_override_yield_floor`, `tests/test_yield_floor_guard.py::TestYieldFloorGuard::test_trap19_thickness_derating_enforced_per_bracket` |
| TRAP-22 | M2 (`standard_crosswalk`) | 跨标准等价边任意乱序、反转或传递桥接合并均产出完全一致的等价类划分与确定性全序规范代表元 | `src/steel_grade_query/standard_crosswalk/equivalencer.py:62`, `src/steel_grade_query/standard_crosswalk/equivalencer.py:91` | `tests/test_standard_crosswalk.py::TestStandardCrosswalk::test_trap22_edge_permutation_invariance`, `tests/test_standard_crosswalk.py::TestStandardCrosswalk::test_trap22_transitive_bridge_merge_all_orders` |
| TRAP-26 | M6 (`rollout_window_mgr`) | 词典版本切流通过 SQLite WAL `BEGIN IMMEDIATE` + `WHERE lock_version = ?` CAS 乐观锁防并发覆盖，陈旧版本抛出冲突异常并保持已提交版本完整 | `src/steel_grade_query/core/edition_sqlite.py:371`, `src/steel_grade_query/rollout_window_mgr/service.py:38` | `tests/test_rollout_window_mgr.py::TestRolloutWindowMgr::test_trap26_cas_optimistic_lock_rejects_stale_version` |
| TRAP-31 | M5 (`beam_rewrite_engine`) | 束搜索采用条件 `<EOS>` 概率与 Wu 长度归一化消除单步短序列偏置，并对对称等价边执行已访问集合防环与全局状态去重 | `src/steel_grade_query/beam_rewrite_engine/beam_decoder.py:11`, `src/steel_grade_query/beam_rewrite_engine/beam_decoder.py:91` | `tests/test_beam_rewrite_engine.py::TestBeamRewriteEngine::test_trap31_cycle_prevention_and_state_deduplication`, `tests/test_beam_rewrite_engine.py::TestBeamRewriteEngine::test_trap31_length_normalization_avoids_trivial_single_term_bias` |
| TRAP-43 | M6 (`rollout_window_mgr`) | 空查询批次、零命中切片、空标注集合下 `safe_div` 严格零分母守卫，绝不抛出 `ZeroDivisionError` 或输出 `NaN`/`Infinity` | `src/steel_grade_query/rollout_window_mgr/window_controller.py:16`, `src/steel_grade_query/rollout_window_mgr/window_controller.py:39` | `tests/test_rollout_window_mgr.py::TestRolloutWindowMgr::test_trap43_empty_query_batch_produces_finite_zero_metrics`, `tests/test_rollout_window_mgr.py::TestRolloutWindowMgr::test_trap43_zero_hit_and_zero_relevant_slices_never_divide_by_zero` |
| TRAP-45 | M1 (`alloy_lexer`) | 全角字母数字、组合符号（`≤`/`±`/`℃`/`×`）与零宽字符混排下维护逐字符原文偏移表，保证所有 token 满足 `raw[start:end] == raw_text` | `src/steel_grade_query/alloy_lexer/tokenizer.py:120`, `src/steel_grade_query/alloy_lexer/tokenizer.py:190` | `tests/test_alloy_lexer.py::TestAlloyLexer::test_trap45_fullwidth_and_symbol_exact_char_offsets`, `tests/test_alloy_lexer.py::TestAlloyLexer::test_trap45_zero_width_characters_do_not_shift_offsets` |
| TRAP-49 | M5 (`beam_rewrite_engine`) | `stable_logsumexp` 与 `stable_softmax` 采用最大值平移防指数上溢/下溢，全 `-inf` 掩码安全返回全零分布且拒绝 `NaN` | `src/steel_grade_query/beam_rewrite_engine/beam_decoder.py:17`, `src/steel_grade_query/beam_rewrite_engine/beam_decoder.py:41` | `tests/test_beam_rewrite_engine.py::TestBeamRewriteEngine::test_trap49_extreme_logits_logsumexp_and_softmax_never_overflow`, `tests/test_beam_rewrite_engine.py::TestBeamRewriteEngine::test_trap49_all_neg_inf_masked_softmax_returns_safe_zeros` |
| TRAP-54 | M3 (`smelt_dict_store`) | 词典快照缓存严格按 `(edition_id, edition_hash)` 索引，版本切流或词典内容原地修订时按 SHA-256 哈希自动淘汰陈旧缓存 | `src/steel_grade_query/smelt_dict_store/catalog_repo.py:109`, `src/steel_grade_query/smelt_dict_store/catalog_repo.py:141` | `tests/test_smelt_dict_store.py::TestSmeltDictStore::test_trap54_cache_invalidates_when_active_edition_switches`, `tests/test_smelt_dict_store.py::TestSmeltDictStore::test_trap54_in_place_payload_revision_changes_hash_and_evicts_cache` |
| TRAP-58 | M1 (`alloy_lexer`) | 牌号识别改为按当前生效词典动态扩词，淘汰写死正则；上游词表新增 `Q460C` 即被检索与等价改写识别，撤出后同一机制自动停止识别，无需改代码 | `src/steel_grade_query/alloy_lexer/lexicon.py:74`, `src/steel_grade_query/alloy_lexer/tokenizer.py:225` | `tests/test_alloy_lexer.py::TestAlloyLexer::test_dictionary_driven_grade_recognized_without_hardcoded_regex`, `tests/test_alloy_lexer.py::TestAlloyLexer::test_withdrawn_code_no_longer_recognized_by_scoped_lexicon` |
| TRAP-59 | M1 (`alloy_lexer`) | 长短牌号（`Q460C` 与 `06Cr19Ni10`）在同一查询交错时，牌号尾部紧贴的厚度/公差/板面尺寸按折叠流偏移归属，厚度条件不得被切碎或错挂 | `src/steel_grade_query/alloy_lexer/tokenizer.py:295` | `tests/test_alloy_lexer.py::TestAlloyLexer::test_interleaved_long_and_short_grades_do_not_split_thickness`, `tests/test_alloy_lexer.py::TestAlloyLexer::test_thickness_fused_to_grades_without_whitespace` |
| TRAP-60 | M1 (`alloy_lexer`) | 全角或零宽字符夹在新牌号内部时，折叠只用于匹配、原文起止偏移逐字符回溯，`raw[start:end] == raw_text` 不变 | `src/steel_grade_query/alloy_lexer/tokenizer.py:126` | `tests/test_alloy_lexer.py::TestAlloyLexer::test_fullwidth_and_zero_width_inside_new_grade_keep_offsets` |
| TRAP-61 | M5 (`beam_rewrite_engine`) | 词法词表按 `(edition_id, edition_hash)` 独立缓存；上游词表原地修订或版本切流后旧结果缓存失效并重算，已撤出的牌号不再保留其改写表达式 | `src/steel_grade_query/beam_rewrite_engine/service.py:47` | `tests/test_end_to_end.py::TestEndToEndWorkflow::test_upstream_wordlist_revision_invalidates_and_recomputes`, `tests/test_end_to_end.py::TestEndToEndWorkflow::test_withdrawn_grade_drops_expression_on_recompute` |

## 跨模块状态与版本传播链

1. `rollout_window_mgr` (M6) 在 SQLite WAL 中以 CAS 乐观锁推进 `active_edition_id` 与 `lock_version`（如 `GB1591-2008` → `GB1591-2018`）。
2. `smelt_dict_store` (M3) 读取最新活跃指针与 SHA-256 `edition_hash`，自动淘汰旧版本缓存并加载不可变 `EditionSnapshot`。
3. `alloy_lexer` (M1) 依据快照的 `(edition_id, edition_hash)` 构建牌号词表；词表新增牌号立即进入检索，撤出牌号随快照消失。
4. `standard_crosswalk` (M2) 随 `edition_hash` 刷新等价类并查集与代表元映射。
5. `yield_floor_guard` (M4) 依据生效版本的分厚度屈服强度折减表与冲击功下限执行硬性裁决并生成 `DowngradeInterceptTicket`。
6. `beam_rewrite_engine` (M5) 在安全通过的候选集合上执行长度归一化束搜索，产出最终跨标准改写表达式。
7. `grade_replay_ledger` (M7) 将 `edition_id`、`edition_hash`、`lock_version`、改写表达式及拦截单持久化至 WAL 台账并支持原子快照导出与跨版本复核。
