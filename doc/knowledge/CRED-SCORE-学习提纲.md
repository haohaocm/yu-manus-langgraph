# CRED-SCORE / 证据可信度 — 学习提纲（LEARN-CRED）

> **状态：** ✅ 口述对齐 + **C0 口径已写入** [`CRED-SCORE-本仓库落地.md`](CRED-SCORE-本仓库落地.md)（2026-12-07）  
> **计划：** [`../development/plans/2026-12-07-CRED-SCORE-证据可信度分层.md`](../development/plans/2026-12-07-CRED-SCORE-证据可信度分层.md)  
> **下一步：** 用户点名后做 **C1**（规则打分纯函数；确认前不编码）。

---

## 过关自检

- [x] A1～A4：CRED ≠ HITL ≠ VERIFY ≠ 晋升/suppress  
- [x] B5～B7：优先打检索外来证据；suppress 轮不打  
- [x] C8～C10：主时机工具返回后；次时机喂模型前；surface 过滤后再加权  
- [x] E13～E14：非目标（整轮/摘要/Explore；不用 LLM 百分制）；误分用保守默认 + 只降权不删除  

---

## 口述结论摘要（定稿口径）

1. **坏现象：** 检索/向量/不可信来源被全信 → 答错。  
2. **≠ HITL：** CRED=材料信不信；HITL=用户批不批风险操作。  
3. **≠ VERIFY：** CRED=证据权重；VERIFY=步骤验收对不对。  
4. **≠ suppress：** suppress=看不看得见；CRED=看得见的信多少。  
5. **打谁：** 外来检索为主；内部确定性 tool / Explore / 摘要 / 整轮暂不打。  
6. **例：** 权威源 high，用户帖类 low。  
7. **suppress 轮：** 不进表面 → 不打。  
8. **时机：** 主=工具返回后；次=喂模型前。  
9. **读者：** 模型 > 路由 > UI/日志。  
10. **vs surface：** 先过滤入场，再加权（不是第二套可见性名单）。  
11. **vs 现有 confidence：** 分开；clf/rewrite 的 confidence 是任务判断把握。  
12～13. **MVP 不做：** 整轮、摘要、Explore。  
14. **防误分：** 宁 medium；low 只标注不删。

---

## 参考

- [CRED-SCORE-本仓库落地.md](CRED-SCORE-本仓库落地.md)  
- [MEM-LAYERS-三类记忆.md](MEM-LAYERS-三类记忆.md)  
- [HITL-DYN-本仓库落地.md](HITL-DYN-本仓库落地.md)  
- [验证环-本仓库落地.md](验证环-本仓库落地.md)  
