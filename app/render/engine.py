"""手写风笔记 PDF 渲染引擎：手写字体加载、中文避头尾折行、自然笔迹起伏与手绘矢量线条。

职责与边界：
- 统一管理手写体（Yozai Regular/Medium，缺失时回落系统楷体）与模板打印体（DengXian，仅用于讲次页眉与页码）。
- 提供逐字微扰手写绘制（基线轻波、字号自然起伏、字距呼吸与微小倾斜），保持矢量清晰可检索且支持子集化。
- 提供手绘质感线条与标记（抖动下划线、红笔波浪线、手画序号圆圈、手绘箭头、五角星、注脚弯箭头、荧光笔轻扫）。
"""
from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

BASE_DIR = Path(__file__).resolve().parent
FONTS_DIR = BASE_DIR / "fonts"
TEMPLATE_PATH = BASE_DIR / "template.pdf"


def _pick_font(*candidates: str | Path) -> str:
    """按优先级返回第一个存在的字体文件路径。"""
    for item in candidates:
        p = Path(item)
        if p.exists():
            return str(p)
    return str(candidates[-1])


# 手写体（开源悠哉手写体 Regular / Medium，模拟 0.5mm 中性笔与加重笔压）
FONT_HAND = _pick_font(
    FONTS_DIR / "Yozai-Regular.ttf",
    "C:/Windows/Fonts/STKAITI.TTF",
    "C:/Windows/Fonts/simkai.ttf",
)
FONT_HAND_B = _pick_font(
    FONTS_DIR / "Yozai-Medium.ttf",
    FONTS_DIR / "Yozai-Regular.ttf",
    "C:/Windows/Fonts/STKAITI.TTF",
)
# 打印模板原生字体（仅用于“第X讲”页眉与页码，优先匹配原模板等线；Linux/容器下匹配开源中文黑体，缺失时回落内置手写体）
FONT_PRINT = _pick_font(
    FONTS_DIR / "PrintSans.ttf",
    "C:/Windows/Fonts/Deng.ttf",
    "C:/Windows/Fonts/simhei.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    FONTS_DIR / "Yozai-Medium.ttf",
    FONTS_DIR / "Yozai-Regular.ttf",
)

# 兼容旧符号引用
FONT_KAI = FONT_HAND
FONT_HEI = FONT_HAND_B

# ---------- 模板几何（单位 pt，A4 594.96 x 841.92） ----------
TABLE_X0, TABLE_X1 = 51.0, 544.5
COL_SPLIT = 137.25
ROW_TOPIC = (81.75, 120.75)
ROW_TIME = (121.5, 161.25)
ROW_MAIN = (161.25, 580.5)
ROW_TAKEAWAY = (580.5, 722.25)
ROW_TEACHING = (722.25, 778.5)
CONTENT_X0, CONTENT_X1 = 138.0, 543.75
TITLE_RECT = pymupdf.Rect(190, 42, 410, 79)

# ---------- 手写墨水色阶 ----------
# 深蓝黑中性笔墨水（与纯黑打印表格线形成真实的“印刷格+手写墨迹”分离感）
INK = (0.11, 0.14, 0.21)
# 轻压注解墨色（补充说明、小字注解）
INK_SOFT = (0.25, 0.28, 0.36)
# 0.5mm 红笔墨水（重点术语、手绘序号圈、波浪线）
RED = (0.76, 0.17, 0.16)
# 稍柔红笔色（手绘波浪线、细强调线）
RED_SOFT = (0.81, 0.26, 0.24)
# 浅暖黄荧光笔色（低透明度轻扫，不遮字迹）
HIGHLIGHT = (0.99, 0.93, 0.68)
# 兼容旧颜色名
GREY = INK_SOFT
LIGHT = (0.56, 0.56, 0.56)
HAIR = (0.76, 0.74, 0.72)
BG = (0.985, 0.978, 0.962)

# 笔画极简的常用虚词/数词：手写时自然略收 4% 左右字面
_COMPACT_CHARS = set("一二三上下人口大小不也又之于与和在是的了为中以")

_FONT_FILES = {
    "hand": FONT_HAND,
    "hand_b": FONT_HAND_B,
    "print": FONT_PRINT,
    # 兼容旧键名
    "kai": FONT_HAND,
    "hei": FONT_HAND_B,
}
_fonts: dict[str, pymupdf.Font] = {}


def font(name: str) -> pymupdf.Font:
    key = name if name in _FONT_FILES else "hand"
    if key not in _fonts:
        _fonts[key] = pymupdf.Font(fontfile=_FONT_FILES[key])
    return _fonts[key]


def font_file(name: str) -> str:
    return _FONT_FILES.get(name, FONT_HAND)


# ---------- 文本标记 ----------
# [[红笔强调]]   {{加重笔压强调}}
TOKEN_RE = re.compile(r"\[\[(.+?)\]\]|\{\{(.+?)\}\}")

STYLE_SPEC = {
    # style: (字体键, 墨色, 伪加重, 波浪下划线)
    "n": ("hand", INK, 0, False),
    "r": ("hand_b", RED, 1, True),
    "b": ("hand_b", INK, 1, False),
    "rb": ("hand_b", RED, 1, False),
    "s": ("hand", INK_SOFT, 0, False),
    "sr": ("hand_b", RED, 1, False),
}


def parse_runs(text: str, base_style: str = "n") -> list[tuple[str, str]]:
    """把含 [[...]] / {{...}} 的文本解析为样式 run 列表。"""
    red_style = "sr" if base_style == "s" else "r"
    bold_style = "b" if base_style == "n" else base_style
    runs: list[tuple[str, str]] = []
    pos = 0
    for m in TOKEN_RE.finditer(text):
        if m.start() > pos:
            runs.append((text[pos:m.start()], base_style))
        if m.group(1) is not None:
            runs.append((m.group(1), red_style))
        else:
            runs.append((m.group(2), bold_style))
        pos = m.end()
    if pos < len(text):
        runs.append((text[pos:], base_style))
    return [(t, s) for t, s in runs if t]


def plain(text: str) -> str:
    return TOKEN_RE.sub(lambda m: m.group(1) or m.group(2), text)


def count_chars(text: str) -> int:
    return len(re.sub(r"\s", "", plain(text)))


# ---------- 断行 ----------
NO_LINE_START = set("，。、；：？！）》」』】〕”’…%‰℃,.;:?!)]}·")
NO_LINE_END = set("（《「『【〔“‘([{")
_DROP_SPACE = " \t"  # 保留全角空格 \u3000 以支持中文段首缩进


def _tokens(runs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for text, style in runs:
        for piece in re.findall(r"[A-Za-z0-9@#&%+\-./:_'’]+|.", text):
            out.append((piece, style))
    return out


@dataclass
class Line:
    runs: list[tuple[str, str]] = field(default_factory=list)
    width: float = 0.0

    @property
    def text(self) -> str:
        return "".join(t for t, _ in self.runs)


def wrap(runs: list[tuple[str, str]], width: float, size: float, small_size: float) -> list[Line]:
    """按可用宽度折行，带中文避头尾处理；预留少量手写字距弹性余量。"""
    def tw(tok: str, style: str) -> float:
        fs = small_size if style.startswith("s") else size
        # 手写微扰会让实际行宽略有浮动，测量时乘 1.015 防止触碰右框线
        return font(STYLE_SPEC[style][0]).text_length(tok, fs) * 1.015

    lines: list[Line] = []
    cur = Line()
    for tok, style in _tokens(runs):
        w = tw(tok, style)
        if cur.runs and cur.width + w > width + 0.2:
            if tok in NO_LINE_START:
                if len(cur.runs) > 1:
                    back = cur.runs.pop()
                    cur.width -= tw(back[0], back[1])
                    lines.append(cur)
                    cur = Line()
                    cur.runs.append(back)
                    cur.width = tw(back[0], back[1])
            else:
                carry: list[tuple[str, str]] = []
                if cur.runs and cur.runs[-1][0] in NO_LINE_END:
                    carry = [cur.runs.pop()]
                    cur.width = sum(tw(t, s) for t, s in cur.runs)
                lines.append(cur)
                cur = Line()
                for t, s in carry:
                    cur.runs.append((t, s))
                    cur.width += tw(t, s)
        if tok in _DROP_SPACE and not cur.runs:
            continue
        cur.runs.append((tok, style))
        cur.width += w
    if cur.runs:
        lines.append(cur)
    return lines


def register_page_fonts(page: pymupdf.Page) -> None:
    """单页只注册一次嵌入字体，避免逐字 insert_text 重复加载 15MB 字体文件。"""
    page.insert_font(fontname="hand", fontfile=FONT_HAND)
    page.insert_font(fontname="hand_b", fontfile=FONT_HAND_B)
    page.insert_font(fontname="print", fontfile=FONT_PRINT)


def draw_hand_text(
    page: pymupdf.Page,
    text: str,
    x: float,
    baseline: float,
    fontsize: float,
    color=INK,
    fname: str = "hand",
    bold: int = 0,
    rng: random.Random | None = None,
    jitter: float = 1.0,
) -> float:
    """绘制一段单样式手写文本，返回实际结束 x 坐标。

    通过平滑手腕弧线、微小字号呼吸与极轻微偏转模拟真实中性笔手写，同时保持高可读性。
    """
    r = rng or random.Random(hash((text, round(x, 1), round(baseline, 1))) & 0xFFFFFFFF)
    ft = font(fname)
    cx = x
    phase = r.uniform(0.0, math.tau)
    slope = r.uniform(-0.0022, 0.0018) * jitter
    sh = page.new_shape()

    for ch in text:
        if ch == "\u3000":
            cx += fontsize * 0.96
            continue
        if ch in " \t":
            cx += fontsize * 0.34
            continue

        # 简单虚词略小，正文自然轻微起伏（±3%），形成手写字号节奏
        base_mul = 0.955 if ch in _COMPACT_CHARS else 1.0
        char_fs = fontsize * (base_mul + r.uniform(-0.028, 0.028) * jitter)
        dx_from_start = cx - x
        wave_dy = (
            math.sin(dx_from_start / 58.0 + phase) * 0.42
            + dx_from_start * slope
            + r.uniform(-0.34, 0.34)
        ) * jitter
        angle = r.uniform(-1.15, 1.15) * jitter
        adv = ft.text_length(ch, char_fs)
        pt = pymupdf.Point(cx, baseline + wave_dy)
        # 以字框中心为枢轴做极小角度旋转，不造成明显错位
        pivot = pymupdf.Point(cx + adv * 0.5, baseline + wave_dy - char_fs * 0.35)
        morph = (pivot, pymupdf.Matrix(angle)) if abs(angle) > 0.2 else None

        sh.insert_text(pt, ch, fontname=fname, fontsize=char_fs,
                       color=color, morph=morph)
        if bold:
            # 模拟中性笔略重落笔，轻微错位 0.16pt
            pt2 = pymupdf.Point(cx + 0.16, baseline + wave_dy + 0.04)
            sh.insert_text(pt2, ch, fontname=fname, fontsize=char_fs,
                           color=color, morph=morph)

        cx += adv + r.uniform(-0.14, 0.24) * jitter
    sh.commit()
    return cx


def draw_line_runs(
    page: pymupdf.Page,
    line: Line,
    x: float,
    baseline: float,
    size: float,
    small_size: float,
    rng: random.Random | None = None,
    wavy_red: bool = True,
    jitter: float = 1.0,
) -> float:
    """逐 run 绘制手写行，对红笔强调片段自动加手绘波浪下划线；返回行末 x 坐标。"""
    r = rng or random.Random(hash((line.text, round(x, 1), round(baseline, 1))) & 0xFFFFFFFF)
    # 模拟自然手写左边界轻微参差与整行缓慢弧度
    line_x = x + r.uniform(-0.9, 1.1) * jitter
    cx = line_x
    phase = r.uniform(0.0, math.tau)
    slope = r.uniform(-0.0024, 0.0020) * jitter
    sh = page.new_shape()

    red_spans: list[tuple[float, float, float]] = []
    cur_red_start: float | None = None
    cur_red_end: float = line_x
    cur_red_y: float = baseline

    for tok, style in line.runs:
        fname, color, bold, want_wave = STYLE_SPEC[style]
        fs = small_size if style.startswith("s") else size
        if style in ("r", "rb"):
            fs *= 1.02  # 红笔圈画重点词时自然略大一丝
        ft = font(fname)

        is_ascii_word = len(tok) > 1 and tok.isascii()
        if want_wave and wavy_red:
            if cur_red_start is None:
                cur_red_start = cx
        else:
            if cur_red_start is not None:
                red_spans.append((cur_red_start, cur_red_end, cur_red_y))
                cur_red_start = None

        if is_ascii_word:
            dx_from_start = cx - line_x
            dy = (math.sin(dx_from_start / 58.0 + phase) * 0.40 + dx_from_start * slope + r.uniform(-0.28, 0.28)) * jitter
            char_fs = fs * (1.0 + r.uniform(-0.02, 0.02) * jitter)
            adv = ft.text_length(tok, char_fs)
            pt = pymupdf.Point(cx, baseline + dy)
            sh.insert_text(pt, tok, fontname=fname, fontsize=char_fs, color=color)
            if bold:
                sh.insert_text(pymupdf.Point(cx + 0.16, baseline + dy + 0.04), tok,
                               fontname=fname, fontsize=char_fs, color=color)
            cx += adv + r.uniform(-0.1, 0.2) * jitter
            if want_wave and wavy_red:
                cur_red_end = cx
                cur_red_y = baseline + dy
        else:
            for ch in tok:
                if ch == "\u3000":
                    cx += fs * 0.96
                    continue
                if ch in " \t":
                    cx += fs * 0.34
                    continue
                base_mul = 0.955 if ch in _COMPACT_CHARS else 1.0
                char_fs = fs * (base_mul + r.uniform(-0.028, 0.028) * jitter)
                dx_from_start = cx - line_x
                dy = (
                    math.sin(dx_from_start / 58.0 + phase) * 0.42
                    + dx_from_start * slope
                    + r.uniform(-0.34, 0.34)
                ) * jitter
                angle = r.uniform(-1.15, 1.15) * jitter
                adv = ft.text_length(ch, char_fs)
                pt = pymupdf.Point(cx, baseline + dy)
                pivot = pymupdf.Point(cx + adv * 0.5, baseline + dy - char_fs * 0.35)
                morph = (pivot, pymupdf.Matrix(angle)) if abs(angle) > 0.2 else None
                sh.insert_text(pt, ch, fontname=fname, fontsize=char_fs,
                               color=color, morph=morph)
                if bold:
                    sh.insert_text(pymupdf.Point(cx + 0.16, baseline + dy + 0.04), ch,
                                   fontname=fname, fontsize=char_fs,
                                   color=color, morph=morph)
                cx += adv + r.uniform(-0.14, 0.24) * jitter
                if want_wave and wavy_red:
                    cur_red_end = cx
                    cur_red_y = baseline + dy

    sh.commit()
    if cur_red_start is not None:
        red_spans.append((cur_red_start, cur_red_end, cur_red_y))

    for sx, ex, by in red_spans:
        if ex - sx >= size * 1.4:
            wavy_underline(page, sx + 0.8, ex - 0.8, by + 2.6, color=RED_SOFT, width=0.72, rng=r)

    return cx


# ---------- 手绘质感矢量线条与标记 ----------
def sketch_line(
    page: pymupdf.Page,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    color=RED,
    width: float = 0.9,
    rng: random.Random | None = None,
    wobble: float = 0.52,
    bow: float = 0.45,
) -> None:
    """绘制带轻微笔触弯曲与圆润起收笔的手绘线段。"""
    r = rng or random.Random(hash((round(x0), round(y0), round(x1), round(y1))) & 0xFFFFFFFF)
    dist = math.hypot(x1 - x0, y1 - y0)
    if dist < 1.0:
        return
    steps = max(3, int(dist / 16.0))
    nx, ny = -(y1 - y0) / dist, (x1 - x0) / dist
    mid_bow = r.uniform(-bow, bow)
    pts: list[pymupdf.Point] = []
    for i in range(steps + 1):
        t = i / steps
        arch = math.sin(t * math.pi) * mid_bow
        jit = (r.uniform(-wobble, wobble) * math.sin(t * math.pi)) if 0 < i < steps else r.uniform(-0.15, 0.15)
        px = x0 + (x1 - x0) * t + nx * (arch + jit)
        py = y0 + (y1 - y0) * t + ny * (arch + jit)
        pts.append(pymupdf.Point(px, py))

    sh = page.new_shape()
    sh.draw_polyline(pts)
    sh.finish(color=color, width=width, lineCap=1, lineJoin=1)
    sh.commit()


def sketch_underline(
    page: pymupdf.Page,
    x0: float,
    x1: float,
    y: float,
    color=RED_SOFT,
    width: float = 0.95,
    rng: random.Random | None = None,
    double: bool = False,
) -> None:
    """手绘文字下划线（仅划在文字下方并略微带收笔倾角，可选双下划线）。"""
    r = rng or random.Random(hash((round(x0), round(x1), round(y))) & 0xFFFFFFFF)
    tilt = r.uniform(-0.55, 0.45)
    sketch_line(page, x0 - 1.0, y, x1 + r.uniform(2.0, 5.0), y + tilt,
                color=color, width=width, rng=r, wobble=0.45, bow=0.45)
    if double:
        inset_l = r.uniform(1.5, 4.5)
        inset_r = r.uniform(4.0, 10.0)
        if x1 - inset_r > x0 + inset_l + 12:
            sketch_line(page, x0 + inset_l, y + 2.3, x1 - inset_r, y + 2.3 + tilt * 0.8,
                        color=color, width=width * 0.78, rng=r, wobble=0.38, bow=0.35)


def wavy_underline(
    page: pymupdf.Page,
    x0: float,
    x1: float,
    y: float,
    color=RED_SOFT,
    width: float = 0.72,
    rng: random.Random | None = None,
    amp: float = 1.15,
    period: float = 8.2,
) -> None:
    """手绘红笔波浪下划线（~~~~），振幅与节距略带自然手势变化。"""
    r = rng or random.Random(hash((round(x0), round(x1), round(y))) & 0xFFFFFFFF)
    span = x1 - x0
    if span < 5.0:
        return
    half = max(3.2, period * 0.5)
    sh = page.new_shape()
    cx = x0
    sign = 1.0 if r.random() > 0.5 else -1.0
    drift = 0.0
    first = True
    while cx < x1 - 1.2:
        step = min(half * r.uniform(0.90, 1.12), x1 - cx)
        nx = cx + step
        local_amp = amp * r.uniform(0.82, 1.18) * (step / half)
        next_drift = drift + r.uniform(-0.12, 0.12)
        p0 = pymupdf.Point(cx, y + drift)
        ctrl = pymupdf.Point((cx + nx) * 0.5, y + (drift + next_drift) * 0.5 + sign * local_amp * 1.45)
        p1 = pymupdf.Point(nx, y + next_drift)
        sh.draw_curve(p0, ctrl, p1)
        cx = nx
        drift = next_drift
        sign = -sign
    sh.finish(color=color, width=width, lineCap=1, lineJoin=1)
    sh.commit()


def hand_highlighter(
    page: pymupdf.Page,
    x0: float,
    x1: float,
    y_center: float,
    height: float = 8.5,
    color=HIGHLIGHT,
    opacity: float = 0.36,
    rng: random.Random | None = None,
) -> None:
    """模拟平头荧光笔轻扫（微斜起收笔、半透明不盖文字）。"""
    r = rng or random.Random(hash((round(x0), round(x1), round(y_center))) & 0xFFFFFFFF)
    hh = height * 0.5
    slant = r.uniform(1.8, 3.2)
    tilt = r.uniform(-0.4, 0.4)
    pts = [
        pymupdf.Point(x0 - 1.5, y_center - hh + r.uniform(-0.3, 0.3)),
        pymupdf.Point(x1 + 2.0 + slant, y_center - hh + tilt),
        pymupdf.Point(x1 + 1.5, y_center + hh + tilt),
        pymupdf.Point(x0 - 1.5 - slant * 0.6, y_center + hh + r.uniform(-0.3, 0.3)),
    ]
    sh = page.new_shape()
    sh.draw_polyline(pts)
    sh.finish(color=None, fill=color, fill_opacity=opacity, closePath=True)
    sh.commit()


def circled_number(
    page: pymupdf.Page,
    cx: float,
    cy: float,
    num: int,
    r: float = 6.9,
    rng: random.Random | None = None,
) -> None:
    """手绘红笔圈号（略不规则椭圆闭环 + 手写数字，取代机器实心圆点）。"""
    rnd = rng or random.Random(hash((num, round(cx), round(cy))) & 0xFFFFFFFF)
    rx = r * rnd.uniform(0.98, 1.08)
    ry = r * rnd.uniform(0.92, 1.02)
    start_ang = rnd.uniform(-2.35, -1.75)
    sweep = math.tau + rnd.uniform(0.22, 0.48)  # 手画圆圈常见轻微搭尾
    n_pts = 18
    pts: list[pymupdf.Point] = []
    for i in range(n_pts + 1):
        t = i / n_pts
        ang = start_ang + sweep * t
        rad_jit = 1.0 + rnd.uniform(-0.06, 0.06)
        end_lift = 0.07 * t if t > 0.85 else 0.0
        px = cx + math.cos(ang) * rx * (rad_jit + end_lift)
        py = cy + math.sin(ang) * ry * (rad_jit - end_lift * 0.5)
        pts.append(pymupdf.Point(px, py))

    sh = page.new_shape()
    sh.draw_polyline(pts)
    sh.finish(color=RED, width=0.98, lineCap=1, lineJoin=1)
    sh.commit()

    txt = str(num)
    fs = r * 1.48
    w = font("hand_b").text_length(txt, fs)
    pt = pymupdf.Point(cx - w / 2 + rnd.uniform(-0.3, 0.3), cy + fs * 0.34 + rnd.uniform(-0.25, 0.25))
    page.insert_text(pt, txt, fontname="hand_b", fontsize=fs, color=RED)


def hand_bullet(
    page: pymupdf.Page,
    cx: float,
    cy: float,
    color=RED,
    rng: random.Random | None = None,
    hollow: bool = False,
) -> None:
    """手绘小圆点/空心圈项目符号（取代机械矩形方块）。"""
    r = rng or random.Random(hash((round(cx), round(cy))) & 0xFFFFFFFF)
    rad = 2.05 if hollow else 1.75
    pts = []
    for i in range(11):
        ang = math.tau * i / 10.0
        rr = rad * r.uniform(0.88, 1.14)
        pts.append(pymupdf.Point(cx + math.cos(ang) * rr, cy + math.sin(ang) * rr))
    sh = page.new_shape()
    sh.draw_polyline(pts)
    if hollow:
        sh.finish(color=color, width=0.82, lineCap=1, lineJoin=1, closePath=True)
    else:
        sh.finish(color=color, fill=color, width=0.4, lineCap=1, lineJoin=1, closePath=True)
    sh.commit()


def hand_sub_arrow(
    page: pymupdf.Page,
    x: float,
    y: float,
    color=INK_SOFT,
    rng: random.Random | None = None,
) -> None:
    """手绘小弯折箭头（↳），引导补充例证/注解。"""
    r = rng or random.Random(hash((round(x), round(y))) & 0xFFFFFFFF)
    p0 = pymupdf.Point(x, y - 5.2)
    p1 = pymupdf.Point(x + r.uniform(-0.3, 0.3), y - 0.5)
    p2 = pymupdf.Point(x + 6.4, y + r.uniform(-0.3, 0.3))
    sh = page.new_shape()
    sh.draw_curve(p0, p1, p2)
    sh.draw_polyline([
        pymupdf.Point(p2.x - 2.6, p2.y - 2.0),
        p2,
        pymupdf.Point(p2.x - 2.4, p2.y + 2.1),
    ])
    sh.finish(color=color, width=0.78, lineCap=1, lineJoin=1)
    sh.commit()


def hand_star(
    page: pymupdf.Page,
    cx: float,
    cy: float,
    r: float = 4.6,
    color=RED,
    rng: random.Random | None = None,
) -> None:
    """一笔手绘五角星（课堂笔记常用重点/心得星标）。"""
    rnd = rng or random.Random(hash((round(cx), round(cy))) & 0xFFFFFFFF)
    order = [0, 2, 4, 1, 3, 0]
    verts = []
    rot = rnd.uniform(-0.14, 0.14)
    for k in range(5):
        ang = -math.pi / 2 + k * (math.tau / 5.0) + rot
        rr = r * rnd.uniform(0.92, 1.08)
        verts.append(pymupdf.Point(cx + math.cos(ang) * rr, cy + math.sin(ang) * rr))
    pts = [verts[i] for i in order]
    sh = page.new_shape()
    sh.draw_polyline(pts)
    sh.finish(color=color, width=0.88, lineCap=1, lineJoin=1)
    sh.commit()


def hand_margin_bar(
    page: pymupdf.Page,
    x: float,
    y0: float,
    y1: float,
    color=RED,
    rng: random.Random | None = None,
    double: bool = True,
) -> None:
    """手绘段落左缘强调竖笔（类似手写双竖线 ‖ 勾画重点段）。"""
    r = rng or random.Random(hash((round(x), round(y0), round(y1))) & 0xFFFFFFFF)
    sketch_line(page, x, y0, x + r.uniform(-0.4, 0.4), y1,
                color=color, width=1.15, rng=r, wobble=0.35, bow=0.35)
    if double:
        sketch_line(page, x + 2.7, y0 + 1.6, x + 2.7 + r.uniform(-0.35, 0.35), y1 - 1.2,
                    color=RED_SOFT, width=0.82, rng=r, wobble=0.30, bow=0.30)


def arrow(
    page: pymupdf.Page,
    x0: float,
    x1: float,
    y: float,
    color=RED,
    w: float = 0.95,
    rng: random.Random | None = None,
) -> None:
    """手绘水平箭头（微弯笔杆 + 略不对称手写 V 形箭头）。"""
    r = rng or random.Random(hash((round(x0), round(x1), round(y))) & 0xFFFFFFFF)
    y_end = y + r.uniform(-0.45, 0.45)
    sketch_line(page, x0, y + r.uniform(-0.3, 0.3), x1 - 0.8, y_end,
                color=color, width=w, rng=r, wobble=0.35, bow=0.45)
    sh = page.new_shape()
    sh.draw_polyline([
        pymupdf.Point(x1 - 4.4 + r.uniform(-0.4, 0.4), y_end - 2.6 + r.uniform(-0.3, 0.3)),
        pymupdf.Point(x1, y_end),
        pymupdf.Point(x1 - 4.2 + r.uniform(-0.4, 0.4), y_end + 2.7 + r.uniform(-0.3, 0.3)),
    ])
    sh.finish(color=color, width=w, lineCap=1, lineJoin=1)
    sh.commit()


def hand_box(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    color=INK_SOFT,
    width: float = 0.72,
    rng: random.Random | None = None,
) -> None:
    """四边独立手绘的松弛方框（带极轻微出头，用于逻辑链节点）。"""
    r = rng or random.Random(hash((round(rect.x0), round(rect.y0), round(rect.x1))) & 0xFFFFFFFF)
    ov = 1.0
    sketch_line(page, rect.x0 - ov, rect.y0, rect.x1 + ov, rect.y0 + r.uniform(-0.3, 0.3),
                color=color, width=width, rng=r, wobble=0.25, bow=0.25)
    sketch_line(page, rect.x1, rect.y0 - ov, rect.x1 + r.uniform(-0.3, 0.3), rect.y1 + ov,
                color=color, width=width, rng=r, wobble=0.22, bow=0.20)
    sketch_line(page, rect.x1 + ov, rect.y1, rect.x0 - ov, rect.y1 + r.uniform(-0.3, 0.3),
                color=color, width=width, rng=r, wobble=0.25, bow=0.25)
    sketch_line(page, rect.x0, rect.y1 + ov, rect.x0 + r.uniform(-0.3, 0.3), rect.y0 - ov,
                color=color, width=width, rng=r, wobble=0.22, bow=0.20)


def hairline(page: pymupdf.Page, x0: float, x1: float, y: float, color=HAIR, w: float = 0.55,
             rng: random.Random | None = None) -> None:
    """手绘浅细分隔线。"""
    sketch_line(page, x0, y, x1, y, color=color, width=w, rng=rng, wobble=0.35, bow=0.35)


def pill(page: pymupdf.Page, x: float, y: float, text: str, size: float = 10.6,
         rng: random.Random | None = None) -> float:
    """手写关键词条目（替代机械胶囊：手写文字 + 红笔轻下划线），返回占用宽度。"""
    r = rng or random.Random(hash((text, round(x), round(y))) & 0xFFFFFFFF)
    end_x = draw_hand_text(page, text, x + 1.0, y + size * 0.92, size, color=INK,
                           fname="hand", rng=r, jitter=0.85)
    sketch_underline(page, x + 0.5, end_x, y + size * 0.92 + 2.2, color=RED_SOFT, width=0.68, rng=r)
    return (end_x - x) + 2.0
