# ATTEMPT-HIST：取消 attempt 不进表面历史（本仓库落地）

> 状态：**H0～H4 收口**（2026-12-06）  
> 计划：[`../development/plans/2026-12-05-ATTEMPT-HIST-取消轮表面历史.md`](../development/plans/2026-12-05-ATTEMPT-HIST-取消轮表面历史.md)  
> 依赖：RUN-ID、GRAPH-PHASES `persist_run`  
> 记忆分层总览：[`MEM-LAYERS-三类记忆.md`](MEM-LAYERS-三类记忆.md)（取消 = 不晋升会话 + suppress）

---

## 1. 要解决什么

用户中途 Stop 后，该轮已写入 checkpoint 的用户句 / 半截 AI·工具消息，续聊时仍可能进 **近窗投影**，污染工作历史。

**目标：**

| 层 | 取消后 |
|----|--------|
| **表面 / 工作近窗**（喂模型） | 默认 **不可见** |
| **总历史**（event log / 原始 `messages`） | **仍保留**，可用 `run_id` 对照 |

**不是：** 从取消点 resume；也不是物理删除 checkpoint。

---

## 2. 控制流

```text
执行中发现 cancel 旗标
  → status=cancelled
  → 尽量收束到同一落盘入口（图内 persist_run 或 manus _finish_cancelled_run）
       ├─ flush event log（总历史）
       ├─ mark_finished(cancelled)
       └─ append run_id → suppressed_run_ids
  → SSE cancelled + done

成功路径
  → … → summarize → persist_run → END
       └─ flush；不 suppress 本 run
```

- 取消路径 **跳过** summarize 长总结（轻量 answer 可保留）。  
- HITL waiting ≠ 本项取消。  
- **仅**用户主动 `cancelled`；`error` 本版不隐藏。

---

## 3. 表面过滤（H3）

```text
开跑 → HumanMessage.additional_kwargs.run_id；suppressed_run_ids=[]
取消收尾 → suppressed_run_ids += [run_id]
续聊投影 → filter_surface_messages → build_model_context
```

规则：从 **被抑 Human** 起隐藏，直到下一条 **可见 Human**（无 `run_id` 或不在名单）；中间 AI/Tool 一并去掉。

口诀：**结束节点写 cancelled 不够；必须 suppress + 投影过滤。**

---

## 4. 关键落点

| 路径 | 作用 |
|------|------|
| `app/runtime/ingress.py` | 用户消息打 `run_id`；fresh 名单 `[]`；续聊不覆盖名单 |
| `app/runtime/persist_run.py` | 双 outcome；cancelled 幂等 suppress |
| `app/manus.py` · `_finish_cancelled_run` | 取消兜底：同一落盘 + `update_state` |
| `app/graph/nodes.py` · `persist_run` / 路由 | 节点写 suppress；cancelled→persist_run |
| `app/context/surface.py` | `filter_surface_messages` |
| `app/context/project.py` | 投影前过滤 |

单测：`tests/test_attempt_hist_h*.py`
