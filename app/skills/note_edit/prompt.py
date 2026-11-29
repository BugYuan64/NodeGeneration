"""note-edit skill：单页笔记的生成与修改提示词。

输入：章节元信息 + PPT 文稿 + 重点内容目标字数（150–450）+ 学习心得目标字数（50–150）+（可选）审核反馈
输出：严格 JSON（lead / sections / flow / keys / takeaway / teaching）
说明：重点内容字数（lead + sections）与学习心得字数（takeaway）分开计算，互不混算。
"""
from __future__ import annotations

import re

SYSTEM = """你是高校《习近平新时代中国特色社会主义思想概论》课程的资深教师，负责为学生整理可直接手抄的一页课堂笔记。
严格依据给定的 PPT 文稿提炼，不得编造史实、数据、引文、会议名称；表述使用教材规范用语。

输出必须是单个 JSON 对象（不要代码块、不要解释），字段：
{
  "lead": "总纲一句话，24-48字，点出本章主线",
  "sections": [
    {"h": "小节标题，10-20字，判断式短标题，不要照抄PPT原题", "points": [
        {"t": "要点判断句，20-52字", "x": "补充说明或例证，12-38字，可为空"}
    ]}
  ],
  "flow": {"label": "逻辑标签，2-5字", "steps": ["短词", "短词", "短词"]},
  "keys": ["关键词", "关键词", "关键词"],
  "takeaway": "学习心得，约 ⟦TAKEAWAY_TARGET⟧ 字（第一人称，真情实感，结合课程亮点与青年思考）",
  "teaching": "教学建议，18-35字"
}

硬性要求（注意：重点内容与学习心得分开计字数！）：
1. 重点内容字数（仅计算 lead + sections 中的 h、t、x 可见字符，含标点，不含 takeaway/keys/flow）：约 ⟦TARGET⟧ 字（控制在 ⟦MAIN_LO⟧–⟦MAIN_HI⟧ 字之间）。⟦DENSITY_HINT⟧
2. 学习心得字数（仅计算 takeaway 可见字符，含标点，不计入重点内容）：约 ⟦TAKEAWAY_TARGET⟧ 字（严格控制在 ⟦TW_LO⟧–⟦TW_HI⟧ 字之间）。须用第一人称写成连贯感悟段落，着重书写课程亮点与真实思考，避免空话套话，不要简单重复重点内容原句。
3. 关键术语用 [[双中括号]] 包裹表示红笔强调：只标术语或核心短语（每处 ≤12 字），每条 point 最多 1 处，重点内容共 3-6 处，学习心得可标 0-1 处；禁止整句标红。
4. 不要出现“本页”“如上所述”“接下来”“首先我们”等讲义口气；不要罗列 PPT 原始标题。
5. flow.steps 为 2-4 个递进短词（每个 2-6 字），体现本章逻辑链；keys 为 3-5 个考点词（每个不超过 8 字）。
6. 标题、序号、重点三者齐备：每个 h 是判断式小标题，每个 t 必须观点明确、适合手写笔记记忆。
7. 个性化差异构思（以下设定仅用于驱动不同人的行文结构与措辞差异，严禁在笔记正文中出现任何视角名、结构名、场景标签或编号字样）：
   - 切入视角：⟦ANGLE⟧
   - 组织结构：⟦STRUCTURE⟧（建议划分为 ⟦SECTION_PREF⟧ 个小节）
   - 笔记笔法：⟦STYLE⟧
   - 选材侧重：⟦EMPHASIS⟧
   - 学习心得切入场景：⟦TAKEAWAY_LENS⟧（用真实自然的第一人称展开，不要写空泛套话）
   - 内部批次号：⟦NONCE⟧
⟦AVOID_BLOCK⟧"""

REVISE = """这是一次修改任务（第 ⟦ROUND⟧ 轮）。下面是上一版笔记 JSON 与审核意见。
请针对问题完成修改：保留通过且无雷同的部分，彻底修正不符合要求或被指出雷同之处，仍然输出完整的新 JSON（字段同上）。

上一版：
⟦PAGE⟧

审核意见：
⟦FEEDBACK⟧

注意：重点内容与学习心得分开计字数——重点内容保持约 ⟦TARGET⟧ 字（⟦MAIN_LO⟧–⟦MAIN_HI⟧ 字），学习心得保持约 ⟦TAKEAWAY_TARGET⟧ 字（⟦TW_LO⟧–⟦TW_HI⟧ 字），红字标记精当；若审核提示与其他同学笔记雷同，须彻底更换小节标题、总纲句式、例证角度与心得切入场景，严禁沿用重合原句。"""


def _density_hint(target: int) -> str:
    """根据重点内容目标字数给出结构密度建议。"""
    if target <= 200:
        return "建议 3 个小节，每节 1-2 条精炼要点（总计 4-5 条），补充句 x 尽量精短或留空，保证精练。"
    if target <= 310:
        return "建议 3-4 个小节，每节 1-2 条要点（总计 5-6 条），重点条目配简短例证或注解。"
    if target <= 390:
        return "建议 4 个小节，每节 2 条要点（总计 6-8 条），要点与补充例证充分展开，支撑 320-390 字容量。"
    return "建议 4 个小节，每节 2 条要点（总计 7-8 条），每条要点充分展开并配具体例证或原理注解，扎实支撑 400-450 字容量。"


def _bounds(target: int, takeaway_target: int) -> tuple[int, int, int, int]:
    """返回 (重点下限, 重点上限, 心得下限, 心得上限)，均落在规范区间内。"""
    main_lo = max(145, int(round(target * 0.88)))
    main_hi = min(462, int(round(target * 1.08)))
    tw_lo = max(48, int(round(takeaway_target * 0.86)))
    tw_hi = min(154, int(round(takeaway_target * 1.10)))
    return main_lo, main_hi, tw_lo, tw_hi


def build_messages(
    meta: dict,
    context: str,
    target: int,
    round_no: int,
    feedback: list[str],
    angle: str,
    style: str,
    nonce: str,
    takeaway_target: int = 100,
    structure: str = "总分递进：核心判断先行，各小节按逻辑层层展开",
    emphasis: str = "突出核心概念与教材规范论断",
    takeaway_lens: str = "结合课程亮点与个人真实思考写第一人称感悟",
    section_pref: int = 3,
    avoid_block: str = "",
    main_target_eff: int | None = None,
    takeaway_target_eff: int | None = None,
) -> list[dict]:
    main_lo, main_hi, tw_lo, tw_hi = _bounds(target, takeaway_target)
    eff_main = main_target_eff if main_target_eff is not None else target
    eff_tw = takeaway_target_eff if takeaway_target_eff is not None else takeaway_target
    avoid_section = f"\n8. {avoid_block}" if avoid_block else ""
    sys_prompt = (
        SYSTEM.replace("⟦TARGET⟧", str(eff_main))
        .replace("⟦MAIN_LO⟧", str(main_lo))
        .replace("⟦MAIN_HI⟧", str(main_hi))
        .replace("⟦TAKEAWAY_TARGET⟧", str(eff_tw))
        .replace("⟦TW_LO⟧", str(tw_lo))
        .replace("⟦TW_HI⟧", str(tw_hi))
        .replace("⟦DENSITY_HINT⟧", _density_hint(eff_main))
        .replace("⟦ANGLE⟧", angle)
        .replace("⟦STRUCTURE⟧", structure)
        .replace("⟦STYLE⟧", style)
        .replace("⟦EMPHASIS⟧", emphasis)
        .replace("⟦TAKEAWAY_LENS⟧", takeaway_lens)
        .replace("⟦SECTION_PREF⟧", str(section_pref))
        .replace("⟦NONCE⟧", nonce)
        .replace("⟦AVOID_BLOCK⟧", avoid_section)
    )
    if round_no > 0 and feedback:
        user_extra = (
            REVISE.replace("⟦ROUND⟧", str(round_no))
            .replace("⟦PAGE⟧", feedback[0] if feedback else "{}")
            .replace("⟦FEEDBACK⟧", "\n".join(feedback[1:]) or "（无）")
            .replace("⟦TARGET⟧", str(eff_main))
            .replace("⟦MAIN_LO⟧", str(main_lo))
            .replace("⟦MAIN_HI⟧", str(main_hi))
            .replace("⟦TAKEAWAY_TARGET⟧", str(eff_tw))
            .replace("⟦TW_LO⟧", str(tw_lo))
            .replace("⟦TW_HI⟧", str(tw_hi))
        )
        user = f"章节：{meta['chapter']}　{meta['topic']}\n\n{user_extra}\n\nPPT 文稿（供核对事实）：\n{context}"
    else:
        user = (
            f"章节：{meta['chapter']}　{meta['topic']}\n\n"
            f"PPT 文稿（已去图，仅文字，供提炼）：\n{context}\n\n"
            f"请生成该页笔记 JSON：重点内容约 {eff_main} 字，学习心得单独约 {eff_tw} 字（分开计字数）。"
        )
    return [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user}]


# ---------- 规范化 ----------
def _clean(s, limit: int) -> str:
    if not isinstance(s, str):
        return ""
    s = s.replace("\r", " ").replace("\n", " ").strip()
    s = re.sub(r"^[#>*\-\s]+", "", s)
    s = s.replace("**", "").replace("`", "")
    s = re.sub(r"\s{2,}", " ", s)
    return s[:limit]


def _fix_markup(s: str) -> str:
    s = re.sub(r"\[\[\s*\]\]", "", s)
    opens, closes = s.count("[["), s.count("]]")
    if opens > closes:
        s += "]]" * (opens - closes)
    elif closes > opens:
        s = s.replace("]]", "", closes - opens)
    return s


def _chars(page: dict) -> int:
    """仅统计重点内容可见字数（lead + sections），不含学习心得。"""
    from ...render.engine import count_chars
    n = count_chars(page.get("lead", ""))
    for sec in page.get("sections", []):
        n += count_chars(sec["h"])
        for pt in sec["points"]:
            n += count_chars(pt["t"]) + count_chars(pt.get("x", ""))
    return n


def _safe_trim(text: str, budget: int, seps: str = "，、；。：！？", ensure_period: bool = False) -> str:
    """在标记之外按分句/整句截断，避免切断 [[ ]]；找不到合适断点则原样返回。"""
    from ...render.engine import count_chars
    depth = 0
    visible = 0
    best = None
    i = 0
    while i < len(text):
        if text.startswith("[[", i) or text.startswith("{{", i):
            depth += 1
            i += 2
            continue
        if text.startswith("]]", i) or text.startswith("}}", i):
            depth -= 1
            i += 2
            continue
        visible += 1
        if depth == 0 and text[i] in seps:
            if visible <= budget:
                best = i + 1
            else:
                break
        i += 1
    if not best:
        return text
    out = text[:best].rstrip("，、；：")
    if ensure_period and out and out[-1] not in "。！？":
        out += "。"
    if count_chars(out) < 12:
        return text
    return out


def fit_takeaway(text: str, takeaway_target: int) -> str:
    """独立裁剪学习心得，避免超出上限（仅超长时按整句/分句安全截断）。"""
    from ...render.engine import count_chars
    hi = min(158, int(round(takeaway_target * 1.12)))
    if not text or count_chars(text) <= hi:
        return text
    # 优先按完整句尾截断
    trimmed = _safe_trim(text, hi, seps="。！？；", ensure_period=True)
    if count_chars(trimmed) <= hi and count_chars(trimmed) >= max(42, int(takeaway_target * 0.72)):
        return trimmed
    # 退而求其次按分句截断并补句号
    trimmed = _safe_trim(text, hi, seps="，、；。：！？", ensure_period=True)
    return trimmed


def fit_page(page: dict, target: int, takeaway_target: int = 100) -> dict:
    """分别压齐重点内容与学习心得字数：两者互不干扰。"""
    from ...render.engine import count_chars
    hi = min(468, int(round(target * 1.07)))
    # 1) 重点内容：先去掉最长的补充说明
    guard = 0
    while _chars(page) > hi and guard < 40:
        guard += 1
        best = None
        for si, sec in enumerate(page["sections"]):
            for pi, pt in enumerate(sec["points"]):
                if pt.get("x") and count_chars(pt["x"]) >= 8:
                    if best is None or count_chars(pt["x"]) > count_chars(best[2]["x"]):
                        best = (si, pi, pt)
        if best:
            best[2]["x"] = ""
        else:
            break
    # 2) 去掉最后一条要点（每节至少保留 1 条）
    guard = 0
    while _chars(page) > hi and guard < 20:
        guard += 1
        dropped = False
        for sec in reversed(page["sections"]):
            if len(sec["points"]) > 1:
                sec["points"].pop()
                dropped = True
                break
        if not dropped:
            break
    # 3) 去掉末节（至少保留 2 节）
    while _chars(page) > hi and len(page["sections"]) > 2:
        page["sections"].pop()
    # 4) 仍超长：按分句安全截断（不破坏 [[ ]] 标记）
    if _chars(page) > hi:
        for sec in page["sections"]:
            for pt in sec["points"]:
                if _chars(page) <= hi:
                    break
                over = _chars(page) - hi
                budget = max(20, count_chars(pt["t"]) - over)
                pt["t"] = _safe_trim(pt["t"], budget)

    # 5) 独立处理学习心得字数上限
    if page.get("takeaway"):
        page["takeaway"] = fit_takeaway(page["takeaway"], takeaway_target)

    return page


def normalize_page(data: dict, meta: dict, target: int = 250, takeaway_target: int = 100) -> dict | None:
    sections = []
    for raw in (data.get("sections") or [])[:5]:
        if not isinstance(raw, dict):
            continue
        h = _clean(raw.get("h"), 28)
        points = []
        for p in (raw.get("points") or [])[:2]:
            if not isinstance(p, dict):
                continue
            t = _fix_markup(_clean(p.get("t"), 95))
            x = _fix_markup(_clean(p.get("x") or "", 75))
            if t and len(t) >= 10:
                points.append({"t": t, "x": x})
        if h and points:
            sections.append({"h": h, "points": points})
    if len(sections) < 2:
        return None
    flow_raw = data.get("flow") or {}
    steps = [_clean(s, 8) for s in (flow_raw.get("steps") or []) if _clean(s, 8)][:4]
    if len(steps) < 2:
        steps = [s["h"][:5] for s in sections[:3]]
    keys = [_clean(k, 10) for k in (data.get("keys") or []) if _clean(k, 10)][:5]
    if len(keys) < 2:
        keys = [s["h"][:5] for s in sections[:3]]
    page = {
        "id": meta["id"], "order": meta["order"],
        "lecture": meta["lecture"], "chapter": meta["chapter"], "topic": meta["topic"],
        "lead": _fix_markup(_clean(data.get("lead"), 85)),
        "sections": sections,
        "flow": {"label": _clean(flow_raw.get("label"), 8) or "逻辑主线", "steps": steps},
        "keys": keys,
        "takeaway": _fix_markup(_clean(data.get("takeaway"), 240)),
        "teaching": _clean(data.get("teaching"), 65),
    }
    return fit_page(page, target, takeaway_target=takeaway_target)
