---
name: note-verify
description: 审核智能体技能。消费 verify 队列，分别校验重点内容（150–450 字）与学习心得（50–150 字）的字数与质量，不通过则回退给编辑智能体返工。
version: 1.1
inputs:
  - 页面 JSON（来自编辑智能体）
  - 重点内容目标字数（150–450）
  - 学习心得目标字数（50–150）
outputs:
  - issues[]（问题清单，空表示通过）
  - score（0-100，模型复核）
  - 通过 / 退回（退回时写入 edit 队列）
---

# note-verify · 审核智能体

## 两道闸门

1. **规则闸（免费、毫秒级）** `rules.py:rule_check()`
   - **重点内容字数**（`main_chars`）：仅统计 `lead + sections`，校验区间 `max(138, target*0.82)` ~ `min(472, target*1.12)`
   - **学习心得字数**（`takeaway_chars`）：仅统计 `takeaway`，校验区间 `max(45, takeaway_target*0.80)` ~ `min(160, takeaway_target*1.16)`
   - 结构：2–5 节、每节 1–2 条；长度：`h` 4–30 字、`t` 14–92 字、`x` ≤65 字
   - 红字：2–9 处（重点 ≥180 字时至少 3 处）、红字占比 ≤25%
   - 逻辑链 2–4 个短词；关键词 3–5 个
   - 去重：要点不雷同、要点与总纲无 ≥14 字重复片段；另接 `app/diversity.py:check_similarity()` 跨用户查重硬闸（按随机化系数校验重点 4-gram 相似度、心得 3-gram 相似度、小节标题重合率与最长公共连续片段，超限自动触发换配方重写）
   - 口吻：命中「本页/接下来/同学们/幻灯片…」即退回
2. **模型闸（可选，`verify_with_llm`）**
   - 传入 `main_target_chars` / `actual_main_chars` 与 `takeaway_target_chars` / `actual_takeaway_chars`
   - 四维打分：准确性 / 结构 / 精炼与手写感（含心得真实度）/ 字数匹配，各 25 分
   - 通过条件：`score ≥ 82` 且 `must_fix` 为空

## 回流机制

- 最多 `MAX_ROUNDS = 2` 轮；用尽后收录当前最佳版本并记 `passed=false`，不阻塞整体出稿。
- 模型闸不可用时自动降级为只跑规则闸。
