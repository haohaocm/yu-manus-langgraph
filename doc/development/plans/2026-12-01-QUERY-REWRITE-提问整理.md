# 开发计划：QUERY-REWRITE（提问整理 / 任务澄清标记）

> 状态：✅ **Q0～Q3 完成**（2026-12-01）  
> 落地：[`../../knowledge/QUERY-REWRITE-本仓库落地.md`](../../knowledge/QUERY-REWRITE-本仓库落地.md)  
> 后续不做于本计划：**QR-CACHE**、**MSG-STITCH**

---

## 1. 背景与目标

入口整理用户说法 → 有效任务文本 → PLAN-CLF。不做 plan 拆解。

---

## 2. 步骤结果

| 步 | 状态 | 要点 |
|----|------|------|
| Q0 | ✅ | &lt;10 skip；默认开；rewrite→clf；样例 jsonl |
| Q1 | ✅ | `app/rewrite/` + 规则扩充 + normalize + 单测 |
| Q2 | ✅ | 图节点挂载；`effective_user_task`；SSE；conftest 单测默认关 |
| Q3 | ✅ | 知识文、归档、待办指针→FE-OPT |

---

## 3. 验收清单

- [x] Q0～Q3  
- [x] 未实现 QR-CACHE / MSG-STITCH / 多轮澄清 UI  

---

## 4. 配置

`QUERY_REWRITE_ENABLED`（产品默认 true；单测 conftest 默认 false）
