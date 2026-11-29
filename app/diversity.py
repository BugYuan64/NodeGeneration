"""内容随机化系数与跨用户逐页防雷同引擎。

职责与边界：
- 将单一「内容随机化系数」（diversity ∈ [0.0, 1.0]，默认 0.85）映射为：
  1) 大模型采样多样性参数（temperature / top_p / presence_penalty / frequency_penalty）；
  2) 六维差异化写作配方（切入视角 × 组织结构 × 笔记笔法 × 选材侧重 × 心得场景 × 字数/节数微扰），
     结合用户身份（邀请码 ID）、任务种子与章节号生成高基数且跨用户/并发互斥的页面方案；
  3) 跨用户持久历史指纹库（data/diversity_history.json，按章保留近期已出稿摘要），
     在生成前注入「避重参考」，在审核阶段执行字符 n-gram Jaccard、小节标题重合度与最长公共片段硬闸，
     超阈值则自动退回编辑智能体换配方重写。
- 本模块只负责差异化与查重，不保存邀请码明文或用户隐私信息（仅对 owner 做短哈希）。
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .config import (
    DIVERSITY_DEFAULT,
    DIVERSITY_HISTORY_PATH,
    DIVERSITY_MAX,
    DIVERSITY_MIN,
    MAIN_MAX_CHARS,
    MAIN_MIN_CHARS,
    TAKEAWAY_MAX_CHARS,
    TAKEAWAY_MIN_CHARS,
)
from .render.engine import plain

# ---------- 六维正交写作变体空间（12 × 8 × 8 × 8 × 12 = 73,728 种基础组合，叠加节数与字数微扰） ----------
ANGLES: tuple[str, ...] = (
    "历史纵深与演进脉络",
    "现实痛点与时代之问",
    "核心概念辨析与范畴界定",
    "典型实践案例与具体成效",
    "中外制度与道路对比",
    "逻辑因果与内在机理",
    "制度优势与治理效能",
    "问题导向与改革破题",
    "理论渊源与守正创新",
    "人民立场与民生获得感",
    "战略全局与统筹协调",
    "风险挑战与底线思维",
)

STRUCTURES: tuple[str, ...] = (
    "总分递进：核心判断先行，各小节按逻辑层层展开",
    "三问拆解：隐含“为何—是什么—如何落实”的递进结构",
    "时空纵横：按历史演进、现实格局与未来指向组织小节",
    "辩证统领：抓住一对核心关系展开统筹与落脚",
    "概念牵引：每节聚焦一个关键范畴拆解内涵与外延",
    "课题—破题式：先提炼时代课题，再分条给出应对路径",
    "立论+注脚式：主干要点高度凝练，补充句配文稿事实或例证",
    "支柱并列式：并列呈现多维要点，底部逻辑链收束为整体",
)

STYLES: tuple[str, ...] = (
    "极简提纲式（主谓宾凝练短句，直截了当）",
    "动词领起式（标题与要点多用“把握/深化/筑牢/推进”等动宾结构）",
    "设问自答式（小节带问题意识，要点直接给出明确结论）",
    "论点配例证式（先立判断句，再用具体事实或举措落细）",
    "辨析对比式（善用“不是……而是……”“既……又……”划清重点）",
    "课堂速记笔法（短促有力、去修饰词、贴近高分复习笔记）",
    "要素拆解式（把核心观点拆成前提、关键与落脚点）",
    "因果推演式（用“源于/在于/旨在/归根结底”串起内在因果）",
)

EMPHASES: tuple[str, ...] = (
    "突出历史节点、重大判断与时代背景",
    "突出核心概念界定、原创性论断与术语辨析",
    "突出制度设计、体制机制与关键抓手",
    "突出文稿中的具体实践、举措成效或现实变化",
    "突出方法论原则、工作部署与实践要求",
    "突出价值立场、初心使命与群众获得感",
    "突出统筹协调、大局意识与系统观念",
    "突出易混考点与各板块之间的逻辑衔接",
)

TAKEAWAY_LENSES: tuple[str, ...] = (
    "结合自身专业学习与知识体系建构谈启发",
    "从校园日常或身边公共服务的细微变化切入感悟",
    "联系家乡发展变迁或基层生活见闻写切身体会",
    "以历史与当下的纵向对照写出内心触动",
    "透过国内外现实反差谈对道路与制度的认同",
    "从澄清自己原本模糊的认识误区切入写收获",
    "抓住文稿中最触动自己的一处具体论断展开思考",
    "立足未来职业规划与青年担当谈行动落脚点",
    "从经典阅读或课堂思辨触发的新认知写感悟",
    "聚焦普通人生活温度与时代大势的交汇谈体会",
    "从戒除浮躁、锤炼务实作风的自我检视切入",
    "结合当下社会现实议题与教材理论的呼应写体会",
)

# 课程与教材固定专名（计算最长重合片段时予以屏蔽，避免误伤规范术语）
_STANDARD_PHRASES: tuple[str, ...] = (
    "习近平新时代中国特色社会主义思想概论",
    "习近平新时代中国特色社会主义思想",
    "中国特色社会主义最本质的特征",
    "中国特色社会主义制度的最大优势",
    "全面建设社会主义现代化国家",
    "以中国式现代化全面推进中华民族伟大复兴",
    "中国共产党第二十次全国代表大会",
    "中华民族伟大复兴的战略全局",
    "两个确立的决定性意义",
    "两个结合",
    "四个意识四个自信两个维护",
    "全过程人民民主",
    "人类命运共同体",
)

_NON_WORD_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")
_HISTORY_LIMIT_PER_CHAPTER = 40
_LOCK = threading.RLock()
# 追踪并发进行中的页面配方，确保同一时刻多人点击生成也互不撞车
_IN_FLIGHT: dict[str, list[dict]] = {}


def clamp_diversity(value: float | None) -> float:
    """将随机化系数规范到 [0.0, 1.0]。"""
    if value is None:
        return DIVERSITY_DEFAULT
    try:
        v = float(value)
    except (TypeError, ValueError):
        return DIVERSITY_DEFAULT
    return round(max(DIVERSITY_MIN, min(DIVERSITY_MAX, v)), 2)


def sampling_params(diversity: float, round_no: int = 0, base_temp: float = 1.0) -> dict[str, float]:
    """根据随机化系数与返工轮次计算大模型采样参数。"""
    d = clamp_diversity(diversity)
    r = max(0, min(2, int(round_no)))
    # 基础温度跟随 diversity 在 0.78~1.12 间平滑调节，返工时轻微加温打破路径依赖
    temp = min(1.22, max(0.72, 0.78 + 0.34 * d + 0.05 * r))
    if d <= 0.05:
        temp = min(base_temp, 0.80)
    top_p = round(min(0.98, 0.90 + 0.08 * d), 3)
    presence_penalty = round(min(0.85, 0.55 * d + 0.12 * r), 2) if d > 0 else 0.0
    frequency_penalty = round(min(0.65, 0.38 * d + 0.08 * r), 2) if d > 0 else 0.0
    return {
        "temperature": round(temp, 2),
        "top_p": top_p,
        "presence_penalty": presence_penalty,
        "frequency_penalty": frequency_penalty,
    }


def _norm_text(text: str, extra_mask: tuple[str, ...] = ()) -> str:
    """去除标记与标点空白，仅保留可比对正文字符。"""
    s = plain(text or "")
    for phrase in _STANDARD_PHRASES + extra_mask:
        if phrase and len(phrase) >= 6:
            s = s.replace(phrase, "")
    return _NON_WORD_RE.sub("", s).lower()


def _shingles(norm: str, k: int = 4) -> set[str]:
    if not norm:
        return set()
    if len(norm) <= k:
        return {norm}
    return {norm[i:i + k] for i in range(len(norm) - k + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def _longest_common_substring(a: str, b: str) -> str:
    """求两段规整文本的最长公共连续子串（用于识别整句照搬）。"""
    if not a or not b:
        return ""
    if len(a) > len(b):
        a, b = b, a
    # 轻量 DP（中文笔记规整后 ≤450 字，耗时 <1ms）
    prev = [0] * (len(b) + 1)
    best_len = 0
    best_end = 0
    for ch in a:
        curr = [0] * (len(b) + 1)
        for j, ch2 in enumerate(b, 1):
            if ch == ch2:
                v = prev[j - 1] + 1
                curr[j] = v
                if v > best_len:
                    best_len = v
                    best_end = j
        prev = curr
    return b[best_end - best_len:best_end] if best_len else ""


def _owner_tag(owner: str) -> str:
    if not owner:
        return "anon"
    return hashlib.sha256(owner.encode("utf-8")).hexdigest()[:10]


def _page_main_text(page: dict) -> str:
    parts = [page.get("lead", "")]
    for sec in page.get("sections", []):
        parts.append(sec.get("h", ""))
        for pt in sec.get("points", []):
            parts.append(pt.get("t", ""))
            if pt.get("x"):
                parts.append(pt["x"])
    return " ".join(p for p in parts if p)


@dataclass(frozen=True)
class VariationBlueprint:
    """单页差异化写作配方。"""

    angle: str
    structure: str
    style: str
    emphasis: str
    takeaway_lens: str
    section_pref: int
    main_target_eff: int
    takeaway_target_eff: int
    nonce: str
    diversity: float

    @property
    def signature(self) -> str:
        return f"{self.angle}|{self.structure}|{self.style}|{self.takeaway_lens}"


@dataclass(frozen=True)
class SimilarityResult:
    """单页与历史出稿的相似度评估结果。"""

    main_sim: float
    takeaway_sim: float
    heading_overlap: float
    longest_span: str
    colliding_headings: tuple[str, ...]
    issues: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.issues


class DiversityHistory:
    """按章持久化存储近期出稿摘要，提供跨用户避重与查重闸门。"""

    def __init__(self, path: Path | None = None, limit_per_chapter: int = _HISTORY_LIMIT_PER_CHAPTER):
        self.path = path or DIVERSITY_HISTORY_PATH
        self.limit = limit_per_chapter
        self._cache: dict[str, list[dict]] | None = None

    def _load(self) -> dict[str, list[dict]]:
        if self._cache is not None:
            return self._cache
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("chapters"), dict):
                self._cache = raw["chapters"]
                return self._cache
        except (OSError, json.JSONDecodeError):
            pass
        self._cache = {}
        return self._cache

    def _save(self, chapters: dict[str, list[dict]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = {"version": 1, "updated": int(time.time()), "chapters": chapters}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def recent(self, chapter_id: str, limit: int = 12) -> list[dict]:
        with _LOCK:
            items = self._load().get(chapter_id, [])
            return list(items[-limit:]) if limit > 0 else list(items)

    def record(self, chapter_id: str, page: dict, owner: str = "", blueprint_sig: str = "") -> None:
        """将已定稿 AI 页面写入章节历史指纹库（原子落盘）。"""
        if not page or page.get("_is_kb"):
            return
        entry = {
            "ts": int(time.time()),
            "owner": _owner_tag(owner),
            "sig": blueprint_sig,
            "lead": plain(page.get("lead", ""))[:90],
            "headings": [plain(s.get("h", ""))[:32] for s in page.get("sections", []) if s.get("h")],
            "main_text": plain(_page_main_text(page))[:600],
            "takeaway": plain(page.get("takeaway", ""))[:260],
            "flow_label": plain((page.get("flow") or {}).get("label", ""))[:12],
        }
        with _LOCK:
            chapters = self._load()
            bucket = chapters.setdefault(chapter_id, [])
            bucket.append(entry)
            if len(bucket) > self.limit:
                del bucket[:-self.limit]
            self._save(chapters)

    def reset(self) -> None:
        """清空内存缓存（用于测试隔离）。"""
        with _LOCK:
            self._cache = {}


_DEFAULT_HISTORY = DiversityHistory()


def get_history() -> DiversityHistory:
    return _DEFAULT_HISTORY


def _choose_least_used(pool: tuple[str, ...], used_counts: dict[str, int], rng: random.Random) -> str:
    """在候选中优先抽取近期未用或使用次数最少的项，打破随机撞车。"""
    min_c = min(used_counts.get(item, 0) for item in pool)
    candidates = [item for item in pool if used_counts.get(item, 0) == min_c]
    return rng.choice(candidates)


def _section_pref(target: int, rng: random.Random, diversity: float) -> int:
    """结合目标字数与随机化系数给出允许波动的推荐小节数（3 或 4）。"""
    if target <= 185:
        choices = (2, 3) if diversity >= 0.5 else (3,)
    elif target <= 355:
        choices = (3, 4) if diversity >= 0.35 else (3,)
    else:
        choices = (4, 5) if diversity >= 0.75 else (4,)
    return rng.choice(choices)


def pick_blueprint(
    chapter_id: str,
    target: int,
    takeaway_target: int,
    seed: int,
    owner: str = "",
    round_no: int = 0,
    diversity: float = DIVERSITY_DEFAULT,
    exclude_sigs: set[str] | None = None,
    history: DiversityHistory | None = None,
) -> VariationBlueprint:
    """为单人单章生成防撞车的六维写作配方，并注册到并发在途表。"""
    d = clamp_diversity(diversity)
    hist = history or _DEFAULT_HISTORY
    # 混合用户标识、任务种子、章节 ID 与轮次，确保多人同参时熵源彼此独立
    digest = hashlib.sha256(f"{owner}|{seed}|{chapter_id}|{round_no}|{time.time_ns()}".encode("utf-8")).digest()
    rng = random.Random(int.from_bytes(digest[:8], "big"))

    recent_entries = hist.recent(chapter_id, limit=18)
    with _LOCK:
        in_flight = list(_IN_FLIGHT.get(chapter_id, []))

    used_angle: dict[str, int] = {}
    used_struct: dict[str, int] = {}
    used_style: dict[str, int] = {}
    used_lens: dict[str, int] = {}
    used_sigs: set[str] = set(exclude_sigs or ())

    # 近期历史 + 并发在途配方共同计入防撞权重（越近权重越高）
    for rec in recent_entries + in_flight:
        sig = rec.get("sig", "")
        if not sig:
            continue
        used_sigs.add(sig)
        parts = sig.split("|")
        if len(parts) == 4:
            used_angle[parts[0]] = used_angle.get(parts[0], 0) + 1
            used_struct[parts[1]] = used_struct.get(parts[1], 0) + 1
            used_style[parts[2]] = used_style.get(parts[2], 0) + 1
            used_lens[parts[3]] = used_lens.get(parts[3], 0) + 1

    # 尝试最多 8 次避开完全相同的四维签名
    angle = structure = style = emphasis = takeaway_lens = ""
    for _ in range(8):
        if d >= 0.25:
            angle = _choose_least_used(ANGLES, used_angle, rng)
            structure = _choose_least_used(STRUCTURES, used_struct, rng)
            style = _choose_least_used(STYLES, used_style, rng)
            takeaway_lens = _choose_least_used(TAKEAWAY_LENSES, used_lens, rng)
        else:
            angle = rng.choice(ANGLES)
            structure = rng.choice(STRUCTURES)
            style = rng.choice(STYLES)
            takeaway_lens = rng.choice(TAKEAWAY_LENSES)
        emphasis = rng.choice(EMPHASES)
        if f"{angle}|{structure}|{style}|{takeaway_lens}" not in used_sigs:
            break

    # 在用户目标字数的合法容差内施加轻微字数节奏扰动，使不同人的单页信息密度也自然区分
    main_span = int(round(10 * d))
    tw_span = int(round(6 * d))
    main_eff = max(MAIN_MIN_CHARS, min(MAIN_MAX_CHARS, target + (rng.randint(-main_span, main_span) if main_span else 0)))
    tw_eff = max(
        TAKEAWAY_MIN_CHARS,
        min(TAKEAWAY_MAX_CHARS, takeaway_target + (rng.randint(-tw_span, tw_span) if tw_span else 0)),
    )
    sec_pref = _section_pref(target, rng, d)
    nonce = f"{digest[8:12].hex()}-{round_no}-{rng.randrange(10**4):04d}"

    bp = VariationBlueprint(
        angle=angle,
        structure=structure,
        style=style,
        emphasis=emphasis,
        takeaway_lens=takeaway_lens,
        section_pref=sec_pref,
        main_target_eff=main_eff,
        takeaway_target_eff=tw_eff,
        nonce=nonce,
        diversity=d,
    )
    with _LOCK:
        bucket = _IN_FLIGHT.setdefault(chapter_id, [])
        bucket.append({"sig": bp.signature, "ts": time.time()})
        # 清理超过 10 分钟的陈旧在途占位
        cutoff = time.time() - 600
        _IN_FLIGHT[chapter_id] = [x for x in bucket if x["ts"] >= cutoff][-24:]
    return bp


def release_in_flight(chapter_id: str, sig: str) -> None:
    """页面定稿后释放并发在途占位。"""
    with _LOCK:
        bucket = _IN_FLIGHT.get(chapter_id)
        if not bucket:
            return
        for i, item in enumerate(bucket):
            if item.get("sig") == sig:
                bucket.pop(i)
                break


def build_avoid_block(
    chapter_id: str,
    diversity: float = DIVERSITY_DEFAULT,
    history: DiversityHistory | None = None,
) -> str:
    """从同章近期出稿抽取高频小标题与开头片段，生成紧凑的防雷同提示块。"""
    d = clamp_diversity(diversity)
    if d < 0.25:
        return ""
    hist = history or _DEFAULT_HISTORY
    max_records = 3 if d < 0.65 else (5 if d < 0.92 else 7)
    recs = hist.recent(chapter_id, limit=max_records)
    if not recs:
        return ""

    leads: list[str] = []
    headings: list[str] = []
    takeaways: list[str] = []
    seen_h: set[str] = set()

    for rec in reversed(recs):
        ld = (rec.get("lead") or "").strip()
        if ld and len(leads) < 4:
            leads.append(ld[:24])
        for h in rec.get("headings") or []:
            h_clean = h.strip()
            if h_clean and h_clean not in seen_h and len(headings) < 10:
                seen_h.add(h_clean)
                headings.append(h_clean[:20])
        tw = (rec.get("takeaway") or "").strip()
        if tw and len(takeaways) < 4:
            takeaways.append(tw[:24])

    lines = ["近期同讲已有同学用过的表达（禁止直接沿用相同小标题、总纲开头或心得套路，须换结构与措辞重写）："]
    if headings:
        lines.append("- 已用小标题：" + " / ".join(headings))
    if leads:
        lines.append("- 已用总纲开头：" + " / ".join(f"「{x}…」" for x in leads))
    if takeaways:
        lines.append("- 已用心得开头：" + " / ".join(f"「{x}…」" for x in takeaways))
    return "\n".join(lines)


def _thresholds(diversity: float) -> tuple[float, float, float, int, int]:
    """根据随机化系数返回 (重点相似度上限, 心得相似度上限, 标题重合比例上限, 重点最长公共字数上限, 心得最长公共字数上限)。"""
    d = clamp_diversity(diversity)
    if d >= 0.92:
        return 0.20, 0.16, 0.34, 22, 12
    if d >= 0.70:
        return 0.25, 0.20, 0.40, 26, 14
    if d >= 0.40:
        return 0.32, 0.26, 0.50, 32, 18
    return 0.42, 0.36, 0.65, 38, 22


def check_similarity(
    chapter_id: str,
    page: dict,
    topic: str = "",
    diversity: float = DIVERSITY_DEFAULT,
    history: DiversityHistory | None = None,
) -> SimilarityResult:
    """将当前页与同章历史出稿逐一比对，超阈值返回具体去重修改指令。"""
    d = clamp_diversity(diversity)
    if d <= 0.05 or not page or page.get("_is_kb"):
        return SimilarityResult(0.0, 0.0, 0.0, "", (), ())

    hist = history or _DEFAULT_HISTORY
    recs = hist.recent(chapter_id, limit=_HISTORY_LIMIT_PER_CHAPTER)
    if not recs:
        return SimilarityResult(0.0, 0.0, 0.0, "", (), ())

    extra_mask = (topic.strip(),) if topic and len(topic.strip()) >= 6 else ()
    cur_main = _norm_text(_page_main_text(page), extra_mask=extra_mask)
    cur_tw = _norm_text(page.get("takeaway", ""), extra_mask=extra_mask)
    cur_main_sh = _shingles(cur_main, 4)
    cur_tw_sh = _shingles(cur_tw, 3)
    cur_headings = [plain(s.get("h", "")).strip() for s in page.get("sections", []) if s.get("h")]
    cur_h_norms = [(_h, _shingles(_norm_text(_h, extra_mask=extra_mask), 2)) for _h in cur_headings]

    max_main_sim = 0.0
    max_tw_sim = 0.0
    max_h_overlap = 0.0
    worst_main_span = ""
    worst_tw_span = ""
    colliding_headings: set[str] = set()

    for rec in recs:
        r_main = _norm_text(rec.get("main_text", ""), extra_mask=extra_mask)
        r_tw = _norm_text(rec.get("takeaway", ""), extra_mask=extra_mask)
        m_sim = _jaccard(cur_main_sh, _shingles(r_main, 4))
        t_sim = _jaccard(cur_tw_sh, _shingles(r_tw, 3))
        if m_sim > max_main_sim:
            max_main_sim = m_sim
        if t_sim > max_tw_sim:
            max_tw_sim = t_sim

        span_m = _longest_common_substring(cur_main, r_main)
        if len(span_m) > len(worst_main_span):
            worst_main_span = span_m
        span_t = _longest_common_substring(cur_tw, r_tw)
        if len(span_t) > len(worst_tw_span):
            worst_tw_span = span_t

        r_h_norms = [_shingles(_norm_text(h, extra_mask=extra_mask), 2) for h in (rec.get("headings") or [])]
        if cur_h_norms and r_h_norms:
            hits = 0
            for raw_h, h_sh in cur_h_norms:
                if any(_jaccard(h_sh, rh_sh) >= 0.52 for rh_sh in r_h_norms):
                    hits += 1
                    colliding_headings.add(raw_h)
            ov = hits / len(cur_h_norms)
            if ov > max_h_overlap:
                max_h_overlap = ov

    main_lim, tw_lim, h_lim, main_span_lim, tw_span_lim = _thresholds(d)
    issues: list[str] = []
    if max_main_sim > main_lim:
        issues.append(
            f"重点内容与已有同学该讲笔记相似度偏高（{int(round(max_main_sim * 100))}% > {int(round(main_lim * 100))}%），"
            "请彻底更换小节划分方式、总纲句式与例证表述重写"
        )
    if max_tw_sim > tw_lim:
        issues.append(
            f"学习心得与已有笔记相似度偏高（{int(round(max_tw_sim * 100))}% > {int(round(tw_lim * 100))}%），"
            "请更换全新的个人切入场景与真实感悟写法，避免套话"
        )
    if max_h_overlap > h_lim and colliding_headings:
        sample = "、".join(sorted(colliding_headings)[:3])
        issues.append(f"小节标题与已有笔记雷同较多（如「{sample}」），请全部改写为新的判断式标题")
    if len(worst_tw_span) >= tw_span_lim:
        issues.append(f"学习心得存在与已有笔记过长的连续相同表述（「{worst_tw_span[:24]}」），请换视角重写心得")
    elif len(worst_main_span) >= main_span_lim or (len(worst_main_span) >= 18 and max_main_sim > 0.16):
        issues.append(f"重点内容存在与已有笔记过长的连续相同表述（「{worst_main_span[:24]}」），请换句式重新概括")

    worst_span = worst_tw_span if len(worst_tw_span) >= len(worst_main_span) else worst_main_span
    return SimilarityResult(
        main_sim=round(max_main_sim, 3),
        takeaway_sim=round(max_tw_sim, 3),
        heading_overlap=round(max_h_overlap, 3),
        longest_span=worst_span,
        colliding_headings=tuple(sorted(colliding_headings)[:4]),
        issues=tuple(issues),
    )
