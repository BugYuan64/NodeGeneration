---
name: note-edit
description: 编辑智能体技能。消费 edit 队列，把一章 PPT 文稿写成“一页课堂笔记”的结构化 JSON，重点内容与学习心得分开计字数，并按审核反馈定向返工。
version: 1.1
inputs:
  - 章节元信息（lecture / chapter / topic）
  - PPT 文稿纯文本（app/content/ppt/chXX.txt，≤6800 字）
  - 重点内容目标字数（150–450，默认 250）
  - 学习心得目标字数（50–150，默认 100，独立计数）
  - 审核反馈（返工时）：上一版 JSON + 问题清单
outputs:
  - 页面 JSON：lead / sections[] / flow / keys / takeaway / teaching
---

# note-edit · 编辑智能体

## 职责

把一章 PPT 改写成可直接手抄进模板「重点内容」与「学习心得」两栏的笔记。**两栏分开计算字数，互不混算**。

## 输出契约

```json
{
  "lead": "总纲一句，24-48 字",
  "sections": [
    {"h": "判断式小标题 10-20 字", "points": [
      {"t": "要点判断句 20-52 字", "x": "补充/例证 12-38 字，可空"}
    ]}
  ],
  "flow": {"label": "逻辑标签 2-5 字", "steps": ["短词", "短词", "短词"]},
  "keys": ["考点词 3-5 个"],
  "takeaway": "学习心得，按目标 50-150 字独立撰写，第一人称真实感悟",
  "teaching": "教学建议 18-35 字"
}
```

## 硬约束

| 项 | 约束 |
| --- | --- |
| 重点内容字数 | 仅统计 `lead` + `sections`（`h`/`t`/`x`），范围 150–450 字，由 `fit_page()` 确定性兜底 |
| 学习心得字数 | 仅统计 `takeaway`，范围 50–150 字，与重点内容分开计字，由 `fit_takeaway()` 独立兜底 |
| sections | 3–4 个，按教材逻辑排序；每节 1–2 条 points |
| 红字 | `[[术语]]`，每处 ≤12 字，重点内容 3–6 处，学习心得 0–1 处；禁止整句标红 |
| 风格 | 笔记体：短句、要点化；心得真情实感、不复述重点、不用空话套话；禁止「本页/接下来/同学们」 |
| 事实 | 只依据 PPT 文稿，不编造数据、引文、会议名称 |

## 关键实现

- `app/diversity.py`：根据内容随机化系数（`0.0–1.0`，默认 `0.85`）为单人单章生成六维互斥写作配方（视角/结构/笔法/侧重/心得场景/节数与字数微扰）、映射 `temperature / top_p / presence_penalty / frequency_penalty`，并从持久化历史库（`data/diversity_history.json`）抽取近期已用小标题与开头注入避重约束。
- `prompt.py:build_messages()`：注入分开计字数约束、六维差异化配方与避重提示块，按重点档位动态调整密度建议，并区分初稿与返工提示词。
- `prompt.py:normalize_page()`：清洗模型输出、修复中括号配对（`takeaway` 上限放宽至 240 字符以容纳 150 字+红笔标记）。
- `prompt.py:fit_page()` / `fit_takeaway()`：分别对重点内容与学习心得做确定性安全裁剪，互不干扰。
