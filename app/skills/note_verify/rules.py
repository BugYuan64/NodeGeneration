"""note-verify skill：单页笔记的验收规则。

先跑确定性规则（快、免费），全部通过后再交大模型复核（可选）。
重点内容（150–450 字）与学习心得（50–150 字）分开校验字数，返回问题列表；空列表代表通过。
"""
from __future__ import annotations

import re

from ...render.engine import count_chars, plain

FORBIDDEN = ["本页", "如上所述", "接下来", "首先我们", "幻灯片", "PPT第", "同学们", "大家好"]
PUNCT_ONLY = re.compile(r"^[\W_]+$", re.UNICODE)


def _visible(text: str) -> str:
    return plain(text)


def main_chars(page: dict) -> int:
    """重点内容可见字数（lead + sections，不含学习心得）。"""
    n = count_chars(page.get("lead", ""))
    for s in page.get("sections", []):
        n += count_chars(s["h"])
        for p in s["points"]:
            n += count_chars(p["t"]) + count_chars(p.get("x", ""))
    return n


# 兼容旧函数名
page_chars = main_chars


def takeaway_chars(page: dict) -> int:
    """学习心得可见字数（单独计算）。"""
    return count_chars(page.get("takeaway", ""))


def red_count(page: dict) -> int:
    text = " ".join([page.get("lead", "")] + [
        p["t"] + " " + p.get("x", "") for s in page.get("sections", []) for p in s["points"]
    ] + [page.get("takeaway", "")])
    return text.count("[[")


def rule_check(page: dict, target: int, takeaway_target: int = 100) -> list[str]:
    issues: list[str] = []
    if not page:
        return ["内容缺失"]

    sections = page.get("sections") or []
    if not (2 <= len(sections) <= 5):
        issues.append(f"小节数为 {len(sections)}，应为 3-4 个")

    # 1) 重点内容字数（单独计算，150-450 区间）
    m_total = main_chars(page)
    m_lo = max(138, int(target * 0.82))
    m_hi = min(472, int(target * 1.12))
    if m_total < m_lo:
        issues.append(f"重点内容仅 {m_total} 字，低于目标 {target} 字（允许 {m_lo}-{m_hi} 字），请补充要点或例证")
    if m_total > m_hi:
        issues.append(f"重点内容 {m_total} 字，超过目标 {target} 字（允许 {m_lo}-{m_hi} 字），请压缩重点内容表述")

    # 2) 学习心得字数（单独计算，50-150 区间）
    tw_total = takeaway_chars(page)
    tw_lo = max(45, int(takeaway_target * 0.80))
    tw_hi = min(160, int(takeaway_target * 1.16))
    if tw_total < tw_lo:
        issues.append(f"学习心得仅 {tw_total} 字，低于目标 {takeaway_target} 字（应为 {tw_lo}-{tw_hi} 字），请充实第一人称真实感悟")
    elif tw_total > tw_hi:
        issues.append(f"学习心得 {tw_total} 字，超过目标 {takeaway_target} 字（应为 {tw_lo}-{tw_hi} 字），请适当精炼学习心得")

    all_text = []
    for si, s in enumerate(sections, 1):
        h = s.get("h", "")
        if not (4 <= len(h) <= 30):
            issues.append(f"第 {si} 节标题长度不恰当（{len(h)} 字），应为 10-20 字的判断式小标题")
        points = s.get("points") or []
        if not (1 <= len(points) <= 2):
            issues.append(f"第 {si} 节有 {len(points)} 条要点，应为 1-2 条")
        for pi, p in enumerate(points, 1):
            t = p.get("t", "")
            if not (14 <= count_chars(t) <= 92):
                issues.append(f"第 {si} 节第 {pi} 条要点长度 {count_chars(t)} 字不合适，应为 20-52 字")
            if PUNCT_ONLY.match(_visible(t)):
                issues.append(f"第 {si} 节第 {pi} 条要点缺少有效内容")
            all_text.append(_visible(t))
            if p.get("x") and count_chars(p["x"]) > 65:
                issues.append(f"第 {si} 节第 {pi} 条补充说明过长，请压到 40 字内")

    if len(set(all_text)) < len(all_text):
        issues.append("存在重复的要点句子，请改写避免雷同")

    rc = red_count(page)
    min_red = 3 if target >= 180 else 2
    if rc < min_red:
        issues.append(f"红字强调仅 {rc} 处，至少需要 {min_red} 处")
    max_red = 10 if target >= 400 else 9
    if rc > max_red:
        issues.append(f"红字强调 {rc} 处过多，会削弱重点，请压到 4-8 处")

    red_chars = 0
    blob_src = " ".join([page.get("lead", "")] + [p["t"] + " " + p.get("x", "")
                                                  for sec in sections for p in sec["points"]])
    for seg in re.findall(r"\[\[(.+?)\]\]", blob_src):
        red_chars += len(seg)
    if red_chars / max(1, m_total) > 0.25:
        issues.append("红字占比过高（超过重点内容 1/4），整句标红会失去重点，请只标术语")

    flow = page.get("flow") or {}
    steps = flow.get("steps") or []
    if not (2 <= len(steps) <= 4):
        issues.append("逻辑链应是 2-4 个递进短词")
    if any(len(s) > 8 for s in steps):
        issues.append("逻辑链短词过长，单个不超过 6-8 字")

    keys = page.get("keys") or []
    if not (3 <= len(keys) <= 5):
        issues.append("关键词应为 3-5 个")
    if any(len(k) > 10 for k in keys):
        issues.append("关键词过长，单个不超过 8 字")

    # 总纲与要点不得大段重复（>=14 字的共同片段）
    lead_txt = _visible(page.get("lead", ""))
    lead_shingles = {lead_txt[i:i + 14] for i in range(max(0, len(lead_txt) - 13))}
    for si, sec in enumerate(sections, 1):
        for pi, pt in enumerate(sec["points"], 1):
            t_txt = _visible(pt["t"])
            if any(sh in t_txt for sh in lead_shingles):
                issues.append(f"第 {si} 节第 {pi} 条要点与总纲大段重复，请改写要点或总纲")
                break

    blob = _visible(" ".join([
        page.get("lead", ""), page.get("takeaway", ""),
        *[s["h"] for s in sections],
        *[p["t"] + p.get("x", "") for s in sections for p in s["points"]],
    ]))
    for bad in FORBIDDEN:
        if bad in blob:
            issues.append(f"出现讲义口气「{bad}」，请改为笔记体")

    return issues
