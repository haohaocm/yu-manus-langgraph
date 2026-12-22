# IDX-RECONCILE：索引对账（2026-12-22）

## 工作目标

- 做完后：每次 `semantic_search` 检索前，自动比对工作区当前文件与上次建索引时记录的文件指纹（`mtime_ns` + `size`）。无论是 shell 删文件、IDE 手改代码、还是 `git checkout` 切分支，新增 / 修改 / 删除的文件都会自动走现有增量刷新（`refresh_hybrid_for_paths`）同步到索引，不再返回已删除路径，也不用手动传 `rebuild=true`。
- 关键 I/O：进程内缓存一份文件指纹表 `{rel_path: (mtime_ns, size)}`；新开关 `SEARCH_RECONCILE_ENABLED`（默认 `true`）。
- 本刀边界：不做后台实时文件监听（只在检索前按需对账）；不改切块算法与打分逻辑；不改 EMB-CACHE（对账触发增量刷新时，内容未变的块自动命中 EMB-CACHE 不重算）。

## 步骤

| 步 | 做什么 | 工作目标 | 如何测试 | 状态 |
|----|--------|----------|----------|------|
| T0 | **文件指纹快照与差异比对**：原来索引里只存文本块列表，没有记录每个文件的修改时间与大小，无法知道磁盘上哪些文件被外部改过。改为新增对账模块：按当前 `search_mode`（`workspace` 用 `iter_scoped_files`，`corpus` 用 `iter_corpus_files`）扫描工作区，对每个文件取 `stat()` 生成快照 `{rel_path: FileFingerprint(mtime_ns, size)}`（不读文件内容，极快）；比对旧快照与新快照，算出三类变化：① **新增**：新有旧无；② **修改**：两边都有但 `mtime_ns` 或 `size` 不同；③ **删除**：旧有新无；汇总返回需刷新的路径集合 `changed_paths` 与最新快照。涉及：新增 `app/search/reconcile.py`（`FileFingerprint`、`snapshot_workspace_files`、`diff_snapshots`） | 仅靠 `stat()` 快速找出所有绕过写工具的新增 / 修改 / 删除文件，不读文件内容 | 新增 `tests/test_idx_reconcile.py`：空变化返回空集；外部新建文件 → 检出新增；外部修改文件内容（变长或更新 mtime）→ 检出修改；外部删除文件 → 检出删除；被忽略目录（如 `.git`）下的改动不检出 | ✅ 2026-12-22 |
| T1 | **接入检索入口自动对账**：原来 `get_or_build_hybrid_index` 在缓存命中时只看进程脏集 `peek_dirty()`（仅由 `write_file`/`str_replace` 登记），外部改动完全看不见。改为：① 全量建索引后同时记录一份基线指纹快照 `_cached_snapshot`；② 缓存命中且 `SEARCH_RECONCILE_ENABLED=true` 时，先对账拿到外部变化路径 `reconcile_dirty`，与写工具登记的 `peek_dirty()` 合并；③ 合并结果非空 → 调用现有 `refresh_hybrid_for_paths` 一次刷新（同步更新内存索引、本地 JSON 与可选 PG 双写），刷新成功后更新 `_cached_snapshot`；④ 对账需 `SEARCH_INCREMENTAL` 与 `SEARCH_RECONCILE_ENABLED` 同时为 true（增量关闭时保持「改了要 rebuild」的旧约定），任一关闭即跳过对账、完全保持旧行为；⑤ `clear_search_index_cache()` 一并清空快照。涉及：`app/tools/search_tools.py`（`get_or_build_hybrid_index`、`clear_search_index_cache`）、`app/config.py`（`search_reconcile_enabled`）、`.env.example` | 外部删/改/增文件后，不传 `rebuild=true`，直接 `semantic_search` 即返回最新结果且已删路径不再出现 | `tests/test_idx_reconcile.py` 补测（用计数假 embedder，不连 bge）：建索引后外部删文件再检索 → 该路径不再命中且未重算其余文件；外部改文件再检索 → 搜到新内容、只重算该文件；外部新建文件再检索 → 能搜到新文件；无外部改动再检索 → 0 次 embedder 调用；`SEARCH_RECONCILE_ENABLED=false` 时忽略外部改动；全量离线单测不回退 | ✅ 2026-12-22 |

请确认后我再开始编码。
