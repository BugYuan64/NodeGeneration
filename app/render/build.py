"""手写风 18 页课堂笔记 PDF 组装器。

职责与设计原则：
- 完整保留学院印刷模板（等线字形页眉“第X讲”、原表格黑线与 A4 尺寸）。
- 表格内所有填写内容（专题名称、重点内容、学习心得、教学建议）统一使用手写体（Yozai）与深蓝黑/红中性笔墨色，
  搭配自然字号档位、手绘下划线、手绘圈号、波浪重点线与手写逻辑脉络，彻底消除“电子印刷/PPT 卡片”观感。
- 重点内容（150–450 字）与学习心得（50–150 字）分开统计字数，并通过严格高度测算确保绝不越界压线。
"""
from __future__ import annotations

import random
from pathlib import Path

import pymupdf

from .compose import compose, compose_takeaway
from .engine import (
    CONTENT_X0, CONTENT_X1, HIGHLIGHT, INK, INK_SOFT, LIGHT, RED, RED_SOFT,
    ROW_MAIN, ROW_TAKEAWAY, ROW_TEACHING, ROW_TOPIC, TEMPLATE_PATH, TITLE_RECT, arrow,
    circled_number, count_chars, draw_hand_text, draw_line_runs, font,
    hand_box, hand_bullet, hand_highlighter, hand_margin_bar, hand_star, hand_sub_arrow,
    parse_runs, register_page_fonts, sketch_line, sketch_underline, wrap,
)

# 手写正文左右自然书写留白（处于模板正文格 138.0 ~ 543.75 内部）
TEXT_X = 152.0
TEXT_R = 532.0

# 用户可选字迹大小档位缩放系数
FONT_SCALE_MAP = {
    "small": 0.93,
    "medium": 1.00,
    "large": 1.07,
}


def _base_hand_metrics(main_chars: int, font_size: str = "medium") -> tuple[float, float, float]:
    """根据实际重点内容字数与字迹大小档位，给出自然的初始 (正文字号, 行距系数, 节间距)。"""
    scale = FONT_SCALE_MAP.get(font_size, 1.00)
    if main_chars <= 200:
        size, lh, gap = 13.4, 1.72, 10.5
    elif main_chars <= 275:
        size, lh, gap = 12.8, 1.66, 9.0
    elif main_chars <= 340:
        size, lh, gap = 12.1, 1.60, 7.6
    elif main_chars <= 395:
        size, lh, gap = 11.5, 1.54, 6.4
    else:
        size, lh, gap = 10.8, 1.48, 5.6
    return size * scale, lh, gap


def plan_from_page(page: dict) -> dict:
    """把已审核的页面内容原样转为重点内容排版计划（仅统计重点内容字数）。"""
    sections = []
    total = count_chars(page.get("lead", ""))
    for si, sec in enumerate(page.get("sections", []), 1):
        items = [{"t": p["t"], "xs": ([p["x"]] if p.get("x") else [])} for p in sec["points"]]
        if items:
            sections.append({"no": si, "h": sec["h"], "items": items})
            total += count_chars(sec["h"])
            for it in items:
                total += count_chars(it["t"]) + sum(count_chars(x) for x in it["xs"])
    return {"lead": page.get("lead", ""), "sections": sections, "chars": total}


def _cell_box(row) -> pymupdf.Rect:
    return pymupdf.Rect(CONTENT_X0, row[0], CONTENT_X1, row[1])


def _layout_sections(sections, size: float, sub_size: float, lh: float, width: float):
    """测量所有小节的折行结果与总高度。"""
    head_size = size + 0.65
    head_lh = 1.38
    sub_lh = max(1.42, lh - 0.06)
    out = []
    for sec in sections:
        h_runs = parse_runs(sec["h"], base_style="b")
        h_lines = wrap(h_runs, width - 22.0, head_size, sub_size)
        items = []
        for it in sec["items"]:
            t_lines = wrap(parse_runs(it["t"], base_style="n"), width - 16.0, size, sub_size)
            xs = "".join(it["xs"])
            x_lines = wrap(parse_runs(xs, base_style="s"), width - 28.0, sub_size, sub_size) if xs else []
            items.append((t_lines, x_lines))

        head_h = max(len(h_lines), 1) * head_size * head_lh + 5.0
        body_h = 0.0
        for ti, (t_lines, x_lines) in enumerate(items):
            body_h += len(t_lines) * size * lh
            if x_lines:
                body_h += 1.4 + len(x_lines) * sub_size * sub_lh
            if ti != len(items) - 1:
                body_h += 2.6
        out.append({"sec": sec, "h_lines": h_lines, "items": items, "height": head_h + body_h})
    return out


def _draw_main(
    page: pymupdf.Page,
    chapter: dict,
    plan: dict,
    rng: random.Random,
    font_size: str = "medium",
) -> dict:
    """绘制「重点内容」格：手写总纲、手绘圈号小节、要点与弯箭头注解、手写关键词与逻辑脉络。"""
    box = _cell_box(ROW_MAIN)
    top = box.y0 + 12.0
    bottom = box.y1 - 10.0
    width = TEXT_R - TEXT_X

    has_flow = bool(chapter.get("flow", {}).get("steps"))
    keys = chapter.get("keys", [])

    size, lh, gap = _base_hand_metrics(plan["chars"], font_size=font_size)
    sub_size = max(10.0, size - 1.15)
    lead_size = size + 0.25
    lead_lh = max(1.48, lh - 0.06)

    def footer_reserve(sz: float) -> float:
        meta_sz = max(10.2, min(11.6, sz - 0.9))
        res = 0.0
        if keys or has_flow:
            res += 8.0  # 与正文的呼吸留白
        if keys:
            res += meta_sz * 1.55 + 4.5
        if has_flow:
            res += meta_sz * 1.95 + 6.0
        return res

    def measure(sz: float, sub_sz: float, lh_cur: float, gap_cur: float):
        l_sz = sz + 0.25
        l_lh = max(1.45, lh_cur - 0.06)
        laid_ = _layout_sections(plan["sections"], sz, sub_sz, lh_cur, width)
        ll_ = wrap(parse_runs(plan["lead"], base_style="b"), width - 18.0, l_sz, sub_sz) if plan["lead"] else []
        lead_h_ = (len(ll_) * l_sz * l_lh + 8.5) if ll_ else 0.0
        body_total_ = lead_h_ + sum(x["height"] for x in laid_) + gap_cur * max(0, len(laid_) - 1)
        return body_total_, laid_, ll_

    available = bottom - top - footer_reserve(size)
    total_h, laid, lead_lines = measure(size, sub_size, lh, gap)

    # 渐进式自适配：绝不让正文压到下框线或挤掉底部的关键词/脉络（兼容最高 450 字密度）
    guard = 0
    while total_h > available and guard < 32:
        guard += 1
        if size > 9.5:
            size = max(9.5, size - 0.22)
            sub_size = max(8.9, size - 0.95)
        if lh > 1.38:
            lh = max(1.38, lh - 0.025)
        if gap > 4.6:
            gap = max(4.6, gap - 0.35)
        available = bottom - top - footer_reserve(size)
        total_h, laid, lead_lines = measure(size, sub_size, lh, gap)
        if size <= 9.5 and lh <= 1.38 and gap <= 4.6:
            break

    lead_size = size + 0.25
    lead_lh = max(1.45, lh - 0.06)
    head_size = size + 0.65
    head_lh = 1.38
    sub_lh = max(1.42, lh - 0.06)

    y = top

    # 1) 核心总纲：左侧红笔星标 + 手绘双竖强调笔，配极淡荧光笔轻扫（无实色卡片框）
    if lead_lines:
        lead_top = y
        lead_block_h = len(lead_lines) * lead_size * lead_lh
        hand_star(page, TEXT_X + 2.5, y + lead_size * 0.56, r=4.4, color=RED, rng=rng)
        hand_margin_bar(page, TEXT_X + 10.5, lead_top + 1.5, lead_top + lead_block_h - 2.5,
                        color=RED, rng=rng, double=True)
        for i, line in enumerate(lead_lines):
            base_y = y + lead_size * 0.90 + i * lead_size * lead_lh
            # 仅首行轻扫一层极淡荧光笔，严格贴合文字宽度不探出句尾
            if i == 0:
                hl_end = min(TEXT_R - 6.0, TEXT_X + 17.0 + line.width * 0.965)
                hand_highlighter(page, TEXT_X + 17.0, hl_end,
                                 base_y - lead_size * 0.30, height=lead_size * 0.72,
                                 color=HIGHLIGHT, opacity=0.30, rng=rng)
            draw_line_runs(page, line, TEXT_X + 17.5, base_y, lead_size, sub_size,
                           rng=rng, wavy_red=True, jitter=0.95)
        y += lead_block_h + 8.5

    # 2) 各知识小节：手绘红笔圈号 + 加重手写标题 + 仅文字下方手绘下划线
    for si, sec in enumerate(laid):
        r_circle = max(6.2, min(7.4, head_size * 0.52))
        cx, cy = TEXT_X + r_circle + 0.6, y + head_size * 0.54
        circled_number(page, cx, cy, sec["sec"]["no"], r=r_circle, rng=rng)

        last_end_x = TEXT_X + 22.0
        for i, line in enumerate(sec["h_lines"]):
            base_y = y + head_size * 0.90 + i * head_size * head_lh
            last_end_x = draw_line_runs(page, line, TEXT_X + 21.5, base_y, head_size, sub_size,
                                        rng=rng, wavy_red=False, jitter=0.90)
        # 手绘红笔下划线只划在小节标题文字下方，不机械拉通到右框线
        ul_y = y + (len(sec["h_lines"]) - 1) * head_size * head_lh + head_size * 0.90 + 3.0
        ul_end = min(TEXT_R - 4.0, max(TEXT_X + 60.0, last_end_x))
        sketch_underline(page, TEXT_X + 21.0, ul_end, ul_y, color=RED_SOFT, width=0.92,
                         rng=rng, double=(si == 0))
        y += max(len(sec["h_lines"]), 1) * head_size * head_lh + 5.0

        # 要点与补充注解
        for ti, (t_lines, x_lines) in enumerate(sec["items"]):
            hand_bullet(page, TEXT_X + 9.2, y + size * 0.54, color=RED, rng=rng, hollow=(ti % 2 == 1))
            for i, line in enumerate(t_lines):
                base_y = y + size * 0.90 + i * size * lh
                draw_line_runs(page, line, TEXT_X + 16.0, base_y, size, sub_size,
                               rng=rng, wavy_red=True, jitter=1.0)
            y += len(t_lines) * size * lh

            if x_lines:
                y += 1.4
                hand_sub_arrow(page, TEXT_X + 19.0, y + sub_size * 0.64, color=INK_SOFT, rng=rng)
                for i, line in enumerate(x_lines):
                    base_y = y + sub_size * 0.90 + i * sub_size * sub_lh
                    draw_line_runs(page, line, TEXT_X + 28.0, base_y, sub_size, sub_size,
                                   rng=rng, wavy_red=False, jitter=0.95)
                y += len(x_lines) * sub_size * sub_lh

            if ti != len(sec["items"]) - 1:
                y += 2.6

        if si != len(laid) - 1:
            y += gap

    # 3) 底部手写梳理区（关键词 + 逻辑脉络），字号保持真实手写尺度（10.4–11.8pt），绝不越界
    meta_sz = max(10.3, min(11.6, size - 0.85))
    cursor = y + 7.5
    keys_h = meta_sz * 1.55
    flow_h = meta_sz * 1.95

    if (keys or has_flow) and cursor + (keys_h if keys else 0) + (flow_h if has_flow else 0) <= bottom + 1.0:
        # 轻轻划一条短手绘分隔线（仅占左侧约 45% 宽，像手写随手隔开底部总结）
        sketch_line(page, TEXT_X + 2.0, cursor - 3.5, TEXT_X + width * 0.44, cursor - 3.2,
                    color=(0.74, 0.72, 0.69), width=0.55, rng=rng, wobble=0.32, bow=0.25)

    if keys and cursor + keys_h <= bottom - (flow_h + 4.0 if has_flow else 0.0):
        kx = TEXT_X + 2.0
        base_ky = cursor + meta_sz * 0.92
        kx = draw_hand_text(page, "关键词：", kx, base_ky, meta_sz, color=RED, fname="hand_b",
                            bold=1, rng=rng, jitter=0.8) + 2.0
        for ki, k in enumerate(keys):
            est_w = font("hand").text_length(k, meta_sz) + 12.0
            if kx + est_w > TEXT_R:
                break
            if ki > 0:
                kx = draw_hand_text(page, "、", kx - 1.5, base_ky, meta_sz, color=INK_SOFT,
                                    fname="hand", rng=rng, jitter=0.6) + 1.0
            start_k = kx
            kx = draw_hand_text(page, k, kx, base_ky, meta_sz, color=INK,
                                fname="hand", rng=rng, jitter=0.85)
            # 每个关键词下轻画红笔短下划线
            sketch_underline(page, start_k + 0.5, kx - 0.5, base_ky + 2.2,
                             color=RED_SOFT, width=0.62, rng=rng, double=False)
            kx += 3.0
        cursor += keys_h + 4.5

    if has_flow and cursor + flow_h <= bottom + 1.5:
        flow_sz = max(10.4, min(11.6, size - 0.75))
        label = (chapter["flow"].get("label") or "脉络").rstrip("：:") + "："
        steps = chapter["flow"]["steps"]

        # 测算脉络步骤宽度，若总宽偏大自动微缩字号或箭头长度，绝不溢出表格右框
        arrow_w = 22.0
        lbl_w = font("hand_b").text_length(label, flow_sz) + 5.0
        step_pad = 7.0

        def flow_total_w(fs: float, aw: float) -> float:
            sw = sum(font("hand_b").text_length(s, fs) + step_pad * 2 for s in steps)
            return lbl_w + sw + aw * max(0, len(steps) - 1)

        while flow_total_w(flow_sz, arrow_w) > width - 6.0 and (flow_sz > 9.6 or arrow_w > 14.0):
            if arrow_w > 15.0:
                arrow_w -= 2.0
            else:
                flow_sz -= 0.3
            lbl_w = font("hand_b").text_length(label, flow_sz) + 4.0

        base_fy = cursor + flow_sz * 1.18
        cy_arrow = base_fy - flow_sz * 0.34
        fx = TEXT_X + 2.0
        fx = draw_hand_text(page, label, fx, base_fy, flow_sz, color=RED, fname="hand_b",
                            bold=1, rng=rng, jitter=0.8) + 5.0

        for si_step, step_txt in enumerate(steps):
            tw = font("hand_b").text_length(step_txt, flow_sz)
            bx0 = fx
            bx1 = fx + tw + step_pad * 2
            if bx1 > TEXT_R:
                break
            by0 = base_fy - flow_sz * 0.96
            by1 = base_fy + flow_sz * 0.32
            # 极淡底色 + 四边手绘松弛方框，呈现手写思维导图节点质感
            hand_highlighter(page, bx0 + 2.0, bx1 - 2.0, (by0 + by1) * 0.5,
                             height=by1 - by0 - 2.0, color=HIGHLIGHT, opacity=0.22, rng=rng)
            hand_box(page, pymupdf.Rect(bx0, by0, bx1, by1), color=INK_SOFT, width=0.68, rng=rng)
            draw_hand_text(page, step_txt, bx0 + step_pad, base_fy, flow_sz,
                           color=INK, fname="hand_b", rng=rng, jitter=0.80)
            fx = bx1
            if si_step < len(steps) - 1 and fx + arrow_w < TEXT_R:
                arrow(page, fx + 3.0, fx + arrow_w - 3.0, cy_arrow, color=RED, w=0.92, rng=rng)
                fx += arrow_w
        y = max(y, cursor + flow_h)

    return {
        "chars": int(plan["chars"]),
        "main_chars": int(plan["chars"]),
        "size": round(size, 2),
        "void": round(max(0.0, bottom - y), 1),
        "sections": len(laid),
    }


def _draw_takeaway(
    page: pymupdf.Page,
    text: str,
    main_size: float,
    rng: random.Random,
    font_size: str = "medium",
) -> int:
    """绘制「学习心得」格（50–150 字独立计字）：与重点内容同笔触自然字号、中文段首缩进、红笔划重点。"""
    text = (text or "").strip()
    if not text:
        return 0
    box = _cell_box(ROW_TAKEAWAY)
    top = box.y0 + 11.0
    bottom = box.y1 - 9.5
    avail_h = bottom - top

    # 保持与重点内容同一人手写的自然字号，不再突兀缩小到 9pt
    scale = FONT_SCALE_MAP.get(font_size, 1.00)
    tw_chars = count_chars(text)
    if tw_chars <= 75:
        size, lh = min(13.2 * scale, max(12.2 * scale, main_size)), 1.78
    elif tw_chars <= 115:
        size, lh = min(12.6 * scale, max(11.6 * scale, main_size - 0.2)), 1.72
    else:
        size, lh = min(12.0 * scale, max(11.0 * scale, main_size - 0.5)), 1.64

    # 左侧手绘红星自然嵌在段首两格缩进位内，次行起回归自然左缘
    body_x = TEXT_X + 4.0
    width = TEXT_R - body_x
    indented = "\u3000\u3000" + text.lstrip(" \t\u3000")
    runs = parse_runs(indented, base_style="n")

    lines = wrap(runs, width, size, size)
    # 溢出保护：确保 150 字+ 心得在任意字号档位下都稳妥留在格内
    guard = 0
    while len(lines) * size * lh > avail_h and guard < 22:
        guard += 1
        if size > 10.0:
            size = max(10.0, size - 0.25)
        if lh > 1.44:
            lh = max(1.44, lh - 0.03)
        lines = wrap(runs, width, size, size)
        if size <= 10.0 and lh <= 1.44:
            break

    # 若字数较少（如 50–70 字仅 2–3 行），略下移几 pt 保持视觉舒适（仍偏上留白供手写补充）
    y = top + (4.0 if len(lines) <= 3 else 0.5)
    hand_star(page, body_x + size * 0.85, y + size * 0.58, r=4.3, color=RED, rng=rng)

    for i, line in enumerate(lines):
        base_y = y + size * 0.92 + i * size * lh
        if base_y > bottom + 1.0:
            break
        draw_line_runs(page, line, body_x, base_y, size, size, rng=rng, wavy_red=True, jitter=1.0)

    return tw_chars


def _draw_teaching(page: pymupdf.Page, chapter: dict, rng: random.Random, font_size: str = "medium") -> None:
    """绘制可选「教学建议」格：保持自然手写字号与笔迹起伏。"""
    text = (chapter.get("teaching") or "").strip()
    if not text:
        return
    box = _cell_box(ROW_TEACHING)
    scale = FONT_SCALE_MAP.get(font_size, 1.00)
    size, lh = 11.2 * scale, 1.56
    avail_h = (box.y1 - box.y0) - 14.0
    lbl_x = TEXT_X + 2.0
    body_x = TEXT_X + 35.0
    width = TEXT_R - body_x
    runs = parse_runs(text, base_style="n")
    lines = wrap(runs, width, size, size)
    while len(lines) * size * lh > avail_h and size > 9.8:
        size = max(9.8, size - 0.25)
        lh = max(1.40, lh - 0.03)
        lines = wrap(runs, width, size, size)

    y = box.y0 + 7.5
    draw_hand_text(page, "建议：", lbl_x, y + size * 0.92, size, color=RED, fname="hand_b",
                   bold=1, rng=rng, jitter=0.8)
    for i, line in enumerate(lines[:3]):
        base_y = y + size * 0.92 + i * size * lh
        if base_y > box.y1 - 4.0:
            break
        draw_line_runs(page, line, body_x, base_y, size, size, rng=rng, wavy_red=False, jitter=0.9)


def _draw_head(page: pymupdf.Page, chapter: dict, index: int, total: int,
               rng: random.Random, font_size: str = "medium") -> None:
    """重绘印刷模板页眉“第X讲”（与原模板等线字形一致）+ 手写「专题名称」+ 淡雅页码。"""
    page.add_redact_annot(TITLE_RECT)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
    register_page_fonts(page)

    # 1) 印刷页眉“第 X 讲”：使用与原模板一致的等线 18pt 纯黑，无缝融入原表格
    title = chapter["lecture"]
    fs_title = 18.0
    w_title = font("print").text_length(title, fs_title)
    cx = page.rect.width / 2
    page.insert_text((cx - w_title / 2, 68.5), title, fontname="print",
                     fontsize=fs_title, color=(0.0, 0.0, 0.0))

    # 2) 「专题名称」格：真实手写填格（深蓝黑笔 + 红笔章号，自适应不折行不越界）
    y0, y1 = ROW_TOPIC
    scale = FONT_SCALE_MAP.get(font_size, 1.00)
    topic_fs = 14.4 * scale
    ch_text = (chapter.get("chapter") or "").strip()
    topic_text = (chapter.get("topic") or "").strip()
    max_w = TEXT_R - TEXT_X - 4.0

    def topic_width(fs: float) -> float:
        w = font("hand_b").text_length(topic_text, fs) * 1.02
        if ch_text and ch_text != title:
            w += font("hand_b").text_length(ch_text + " ", fs * 0.92) * 1.02 + 5.0
        return w

    while topic_width(topic_fs) > max_w and topic_fs > 11.2:
        topic_fs -= 0.3

    base_y = y0 + (y1 - y0) * 0.64 + rng.uniform(-0.8, 0.6)
    x = TEXT_X + rng.uniform(0.0, 3.0)
    if ch_text and ch_text != title:
        x = draw_hand_text(page, ch_text, x, base_y, topic_fs * 0.92, color=RED,
                           fname="hand_b", bold=1, rng=rng, jitter=0.85) + 7.5
    draw_hand_text(page, topic_text, x, base_y, topic_fs, color=INK,
                   fname="hand_b", bold=0, rng=rng, jitter=0.90)

    # 3) 页尾淡雅印刷页码（不加越框电子色块）
    pn = f"{index} / {total}"
    pw = font("print").text_length(pn, 8.2)
    page.insert_text((page.rect.width / 2 - pw / 2, 806.0), pn, fontname="print",
                     fontsize=8.2, color=LIGHT)


def render(
    chapters: list[dict],
    target: int,
    out_path: str | Path,
    takeaway_target: int = 100,
    font_size: str = "medium",
    fill_teaching: bool = False,
    title: str = "课堂笔记",
    seed: int = 0,
    diversity: float = 0.85,
) -> dict:
    """将 18 章内容按手写风排版填入模板并保存 PDF，返回每页分开统计的重点/心得字数。"""
    tpl = pymupdf.open(TEMPLATE_PATH)
    doc = pymupdf.open()
    for _ in chapters:
        doc.insert_pdf(tpl, from_page=0, to_page=0)

    total = len(chapters)
    stats = []
    for i, ch in enumerate(chapters):
        page = doc[i]
        page_seed = (seed or 2026) + (i + 1) * 7919
        rng = random.Random(page_seed)
        _draw_head(page, ch, i + 1, total, rng=rng, font_size=font_size)

        if ch.get("_verified"):
            plan = plan_from_page(ch)
            takeaway_text = ch.get("takeaway", "")
        else:
            plan = compose(ch, target, page_seed, diversity=diversity)
            takeaway_text = compose_takeaway(ch.get("takeaway", ""), takeaway_target, page_seed, diversity=diversity)

        info = _draw_main(page, ch, plan, rng=rng, font_size=font_size)
        tw_chars = _draw_takeaway(page, takeaway_text, info["size"], rng=rng, font_size=font_size)
        if fill_teaching:
            _draw_teaching(page, ch, rng=rng, font_size=font_size)

        stats.append({
            "lecture": ch["lecture"],
            "chars": info["chars"],
            "main_chars": info["main_chars"],
            "takeaway_chars": tw_chars,
            "planned": target,
            "planned_takeaway": takeaway_target,
            "size": info["size"],
            "void": info["void"],
            "sections": info["sections"],
        })

    doc.set_metadata({
        "title": title,
        "author": "",
        "subject": "习近平新时代中国特色社会主义思想概论 · 课堂笔记",
        "creator": "课堂笔记生成器",
        "producer": "PyMuPDF",
    })
    toc = [[1, f"{ch['lecture']}　{ch['topic']}", i + 1] for i, ch in enumerate(chapters)]
    doc.set_toc(toc)
    doc.subset_fonts(verbose=False)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path), garbage=4, deflate=True, clean=True)
    doc.close()
    tpl.close()
    return {"pages": total, "stats": stats, "size": out_path.stat().st_size}
