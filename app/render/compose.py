"""内容编排：分别按目标字数编排重点内容（150–450 字）与学习心得（50–150 字）。

- 重点内容：每条要点按分句切分多个粒度，按节均衡分配字数预算，不切破 [[ ]] / {{ }} 标记
- 学习心得：按整句/分句独立裁剪或组合，使其贴近学习心得目标字数（与重点内容互不混算）
- seed 控制要点顺序与补充句的选择，使知识库模式下同一章也能呈现不同侧重
"""
from __future__ import annotations

import random

from .engine import count_chars

CLAUSE_SEPS = "，。；！？："
SENT_SEPS = "。！？；"


def _split_markup(text: str, seps: str) -> list[str]:
    """按分句切分，且不切在 [[ ]] / {{ }} 标记内部；片段保留标点。"""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    i = 0
    while i < len(text):
        if text.startswith("[[", i) or text.startswith("{{", i):
            depth += 1
            buf.append(text[i:i + 2])
            i += 2
            continue
        if text.startswith("]]", i) or text.startswith("}}", i):
            depth -= 1
            buf.append(text[i:i + 2])
            i += 2
            continue
        ch = text[i]
        buf.append(ch)
        if depth == 0 and ch in seps:
            parts.append("".join(buf))
            buf = []
        i += 1
    if buf:
        parts.append("".join(buf))
    return [p for p in parts if p.strip()]


def _strip_tail(text: str) -> str:
    out = text
    while out and out[-1] in "，、；：,;:":
        out = out[:-1]
    return out


def _balance(text: str) -> str:
    for op, cl in (("[[", "]]"), ("{{", "}}")):
        n = text.count(op) - text.count(cl)
        if n > 0:
            text += cl * n
    return text


def _variants(t: str) -> list[tuple[int, str]]:
    """返回 [(分句数, 文本)]，由长到短；每项都可独立阅读且句尾标点完整。"""
    clauses = _split_markup(t, CLAUSE_SEPS)
    out: list[tuple[int, str]] = [(len(clauses), t)]
    for k in range(len(clauses) - 1, 0, -1):
        part = _strip_tail(_balance("".join(clauses[:k])))
        if part and count_chars(part) >= 12:
            if part[-1] not in "。！？…":
                part += "。"
            out.append((k, part))
    seen, uniq = set(), []
    for k, txt in out:
        if txt not in seen:
            seen.add(txt)
            uniq.append((k, txt))
    uniq.sort(key=lambda p: count_chars(p[1]), reverse=True)
    return uniq


def section_plan(target: int, total: int) -> int:
    if target <= 170:
        n = 2
    elif target <= 300:
        n = 3
    elif target <= 405:
        n = 4
    else:
        n = 5
    return max(1, min(n, total))


def compose_takeaway(text: str, target: int, seed: int = 0, diversity: float = 0.85) -> str:
    """在知识库/回退模式下，将学习心得按整句或分句裁剪到目标字数，并随 seed 与随机化系数择窗避免千篇一律。"""
    text = (text or "").strip()
    if not text:
        return ""
    target = max(50, min(150, int(target)))
    cur_n = count_chars(text)
    if cur_n <= int(target * 1.10):
        return text

    rng = random.Random(seed)
    sents = _split_markup(text, SENT_SEPS)
    candidates: list[tuple[int, str]] = []
    # 1) 枚举多种连续整句窗口（前缀窗 + 差异化后缀/中段窗），让不同 seed 也能选出不同感悟切面
    for start in range(len(sents)):
        if start > 0 and diversity < 0.35:
            break
        acc = ""
        for end in range(start, len(sents)):
            acc += sents[end]
            cand = _balance(acc)
            if cand:
                candidates.append((0 if start == 0 else 1, cand))

    # 2) 若整句跨度较大，也纳入前缀按分句收尾的候选
    clauses = _split_markup(text, CLAUSE_SEPS)
    c_acc = ""
    for c in clauses:
        c_acc += c
        cleaned = _strip_tail(_balance(c_acc))
        if cleaned:
            if cleaned[-1] not in "。！？":
                cleaned += "。"
            candidates.append((2, cleaned))

    lo, hi = max(46, int(target * 0.82)), min(156, int(target * 1.12))
    seen: set[str] = set()
    in_range: list[tuple[int, str]] = []
    for prio, c in candidates:
        if c not in seen and lo <= count_chars(c) <= hi:
            seen.add(c)
            in_range.append((prio, c))
    if in_range:
        if seed and diversity >= 0.35 and len(in_range) > 1:
            # 优先从整句候选中按 seed 随机抽取，兼顾贴近目标字数
            sent_pool = [c for p, c in in_range if p <= 1]
            pool = sent_pool if len(sent_pool) > 1 else [c for _, c in in_range]
            pool.sort(key=lambda c: abs(count_chars(c) - target))
            return rng.choice(pool[: min(3, len(pool))])
        in_range.sort(key=lambda item: (item[0], abs(count_chars(item[1]) - target)))
        return in_range[0][1]

    all_texts = [c for _, c in candidates]
    all_texts.sort(key=lambda c: abs(count_chars(c) - target))
    return all_texts[0] if all_texts else text


def compose(chapter: dict, target: int, seed: int = 0, diversity: float = 0.85) -> dict:
    """编排重点内容：返回 {lead, sections:[{no,h,items:[{t,xs}]}], chars}。"""
    target = max(120, int(target))
    rng = random.Random(seed)
    secs = list(chapter["sections"])
    if not secs:
        return {"lead": "", "sections": [], "chars": 0}
    n = section_plan(target, len(secs))
    # 知识库/回退模式下也随 seed 与 diversity 变化小节抽样组合，避免多人回退完全一致
    if seed and diversity >= 0.35 and len(secs) > n:
        keep_first = [secs[0]]
        rest = list(secs[1:])
        rng.shuffle(rest)
        picked_rest = rest[: max(0, n - 1)]
        # 恢复教材原有相对先后顺序，仅改变侧重入选的小节组合
        rest_idx = {id(s): i for i, s in enumerate(secs)}
        chosen = sorted(keep_first + picked_rest, key=lambda s: rest_idx[id(s)])
    else:
        chosen = secs[:n]

    lead = chapter.get("lead", "") if target >= 150 else ""
    head_cost = sum(count_chars(s["h"]) for s in chosen)
    lead_cost = count_chars(lead) if lead else 0
    budget = target - head_cost - lead_cost
    if budget < 20 and len(chosen) > 1:
        chosen = chosen[:max(1, len(chosen) - 1)]
        n = len(chosen)
        head_cost = sum(count_chars(s["h"]) for s in chosen)
        budget = target - head_cost - lead_cost

    order = [list(range(len(s["points"]))) for s in chosen]
    swap_prob = min(0.75, 0.25 + 0.45 * max(0.0, min(1.0, diversity)))
    for row in order:
        if len(row) > 1 and rng.random() < swap_prob:
            rng.shuffle(row)

    picked: list[dict] = []
    used = 0
    cap = max(20, budget)          # 正文可用字数（不含标题与总纲）
    per = max(18.0, cap / n)

    # 1) 每节一条主要点
    for si, s in enumerate(chosen):
        pi = order[si][0]
        best = None
        for _, txt in _variants(s["points"][pi]["t"]):
            c = count_chars(txt)
            if used + c <= cap and c <= per * 1.35:
                best = (c, txt)
                break
        if best is None:
            for _, txt in _variants(s["points"][pi]["t"]):
                c = count_chars(txt)
                if used + c <= cap:
                    best = (c, txt)
                    break
        if best:
            picked.append({"si": si, "pi": pi, "t": best[1], "xs": []})
            used += best[0]

    def find(si, pi):
        return next((p for p in picked if p["si"] == si and p["pi"] == pi), None)

    # 2) 补充说明（按句）
    for k in range(2):
        for si, s in enumerate(chosen):
            item = find(si, order[si][0])
            if not item:
                continue
            x = s["points"][order[si][0]].get("x") or ""
            sents = _split_markup(x, SENT_SEPS) if x else []
            if k >= len(sents):
                continue
            c = count_chars(sents[k])
            if used + c <= cap and c <= per * 0.95:
                item["xs"].append(sents[k])
                used += c

    # 3) 第二条要点（有余量时）
    for si, s in enumerate(chosen):
        if len(order[si]) < 2:
            continue
        pi = order[si][1]
        for _, txt in _variants(s["points"][pi]["t"]):
            c = count_chars(txt)
            if c >= 18 and used + c <= cap and c <= per * 0.8:
                picked.append({"si": si, "pi": pi, "t": txt, "xs": [],
                               "src": s["points"][pi]["t"]})
                used += c
                break

    for it in picked:
        it.setdefault("src", chosen[it["si"]]["points"][it["pi"]]["t"])

    # 4) 余量补足：升级要点 → 追加补充句 → 新增要点，直到贴近配额
    guard = 0
    while cap - used >= 8 and guard < 60:
        guard += 1
        did = False
        sec_chars = {si: 0 for si in range(len(chosen))}
        for it in picked:
            sec_chars[it["si"]] += count_chars(it["t"]) + sum(count_chars(x) for x in it["xs"])

        for it in sorted(picked, key=lambda p: sec_chars[p["si"]]):
            cur_n = count_chars(it["t"])
            for _, txt in _variants(it["src"]):
                n_ = count_chars(txt)
                if n_ > cur_n and used + (n_ - cur_n) <= cap:
                    used += n_ - cur_n
                    it["t"] = txt
                    did = True
                    break
            if did:
                break
        if did:
            continue

        for si in sorted(range(len(chosen)), key=lambda i: sec_chars[i]):
            it = find(si, order[si][0])
            if not it:
                continue
            x = chosen[si]["points"][order[si][0]].get("x") or ""
            for sent in (_split_markup(x, SENT_SEPS) if x else []):
                c = count_chars(sent)
                if sent in it["xs"] or c < 8 or used + c > cap:
                    continue
                it["xs"].append(sent)
                used += c
                did = True
                break
            if did:
                break
        if did:
            continue

        for si in sorted(range(len(chosen)), key=lambda i: sec_chars[i]):
            s = chosen[si]
            for pi in range(len(s["points"])):
                if find(si, pi):
                    continue
                for _, txt in _variants(s["points"][pi]["t"]):
                    c = count_chars(txt)
                    if 18 <= c <= cap - used:
                        picked.append({"si": si, "pi": pi, "t": txt, "xs": [],
                                       "src": s["points"][pi]["t"]})
                        used += c
                        did = True
                        break
                if did:
                    break
            if did:
                break

    chars = count_chars(lead) if lead else 0
    out_sections = []
    for si, s in enumerate(chosen):
        items = [{"t": p["t"], "xs": p["xs"]}
                 for p in sorted([p for p in picked if p["si"] == si], key=lambda p: p["pi"])]
        if not items:
            continue
        out_sections.append({"no": len(out_sections) + 1, "h": s["h"], "items": items})
        chars += count_chars(s["h"])
        for it in items:
            chars += count_chars(it["t"]) + sum(count_chars(x) for x in it["xs"])
    return {"lead": lead, "sections": out_sections, "chars": chars}
