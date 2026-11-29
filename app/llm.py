"""调用 OpenAI 兼容大模型，实时生成每章笔记内容；失败时回退到内置知识库。"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
from typing import Awaitable, Callable

import httpx

from .config import PPT_DIR
from .content_store import load_chapters_by_id, kb_chapter

ANGLES = ["历史脉络", "现实问题", "概念辨析", "典型案例", "中外对比", "逻辑递进"]
STYLES = ["提纲挈领", "讲解式", "要点+注解", "问答式"]

SYSTEM = """你是高校《习近平新时代中国特色社会主义思想概论》课程的资深教师，负责为学生整理可直接抄写的课堂笔记。
严格依据给定的 PPT 文稿提炼，不得编造史实、数据、引文、会议名称；表述使用教材规范用语。

输出必须是单个 JSON 对象（不要 Markdown 代码块、不要解释），字段如下：
{
  "lead": "一句总纲，30-60字，点出本章主线",
  "sections": [
    {"h": "小节标题，不超过20字", "points": [
        {"t": "要点判断句，25-55字", "x": "补充说明或例证，15-45字，可为空字符串"}
    ]}
  ],
  "flow": {"label": "逻辑标签，2-5字", "steps": ["短词", "短词", "短词"]},
  "keys": ["关键词", "关键词", "关键词"],
  "takeaway": "学习心得，约 ⟦TAKEAWAY_TARGET⟧ 字，第一人称真实感悟",
  "teaching": "教学建议，20-40字"
}

硬性要求（重点内容与学习心得分开计字数）：
1. sections 3-4 个，按教材逻辑排序；每个 sections 1-2 条 points；总共不少于 4 条 points。
2. 重点内容（lead + sections 可见文字，不含学习心得）合计约 ⟦TARGET⟧ 字，允许上下浮动 8%。
3. 学习心得（takeaway，单独计字数）合计约 ⟦TAKEAWAY_TARGET⟧ 字，第一人称，真情实感。
4. 关键术语用 [[双中括号]] 包裹以示红笔强调，每条 point 1 处，重点内容 3-6 处；不要嵌套。
5. 不要出现“第一页”“本页”“如上所述”“接下来”等讲义口气；不要复述 PPT 标题原文，要提炼观点。
6. flow.steps 为 2-4 个递进短词（每个 2-6 字），体现本章逻辑链；keys 为 3-5 个考点词，每个不超过 8 字。
7. 本次生成必须与以往不同：请采用「⟦ANGLE⟧」的切入角度，采用「⟦STYLE⟧」的行文方式，句式与措辞自行变化（本次编号 ⟦NONCE⟧）。"""


def _ctx(chapter_id: str) -> str:
    fp = PPT_DIR / f"{chapter_id}.txt"
    try:
        return fp.read_text(encoding="utf-8")[:7000]
    except OSError:
        return ""


def _user_prompt(meta: dict, ctx: str, target: int) -> str:
    head = f"章节：{meta['chapter']}　{meta['topic']}\n"
    if ctx:
        head += f"\nPPT 文稿（已去图，仅文字，供提炼）：\n{ctx}\n"
    head += f"\n请生成该章笔记 JSON（重点内容约 ⟦TARGET⟧ 字）。"
    return head


FENCE = re.compile(r"```(?:json)?|```")


def extract_json(text: str) -> dict:
    t = FENCE.sub("", text).strip()
    start = t.find("{")
    if start < 0:
        raise ValueError("no json object")
    depth = 0
    for i in range(start, len(t)):
        if t[i] == "{":
            depth += 1
        elif t[i] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(t[start:i + 1])
    raise ValueError("unbalanced json")


def _clean(s, limit: int) -> str:
    if not isinstance(s, str):
        return ""
    s = s.replace("\r", " ").replace("\n", " ").strip()
    s = re.sub(r"^[#>*\-\s]+", "", s)
    s = s.replace("**", "").replace("`", "")
    s = re.sub(r"\s{2,}", " ", s)
    return s[:limit]


def _fix_markup(s: str) -> str:
    """保证 [[ ]] 成对，去掉空标记。"""
    s = re.sub(r"\[\[\s*\]\]", "", s)
    opens = s.count("[[")
    closes = s.count("]]")
    if opens > closes:
        s += "]]" * (opens - closes)
    elif closes > opens:
        s = s.replace("]]", "", closes - opens)
    return s


def normalize_chapter(data: dict, meta: dict) -> dict:
    sections = []
    for raw in (data.get("sections") or [])[:5]:
        if not isinstance(raw, dict):
            continue
        h = _clean(raw.get("h"), 24)
        points = []
        for p in (raw.get("points") or [])[:2]:
            if not isinstance(p, dict):
                continue
            t = _fix_markup(_clean(p.get("t"), 80))
            x = _fix_markup(_clean(p.get("x") or "", 70))
            if t and len(t) >= 8:
                points.append({"t": t, "x": x})
        if h and points:
            sections.append({"h": h, "points": points})
    if len(sections) < 2:
        raise ValueError("sections too few")
    lead = _fix_markup(_clean(data.get("lead"), 80))
    flow_raw = data.get("flow") or {}
    steps = [(_clean(s, 8)) for s in (flow_raw.get("steps") or []) if _clean(s, 8)]
    steps = steps[:4]
    if len(steps) < 2:
        steps = [s["h"][:6] for s in sections[:3]]
    keys = [_clean(k, 10) for k in (data.get("keys") or []) if _clean(k, 10)][:5]
    if len(keys) < 2:
        keys = [s["h"][:6] for s in sections[:3]]
    return {
        "id": meta["id"],
        "order": meta["order"],
        "lecture": meta["lecture"],
        "chapter": meta["chapter"],
        "topic": meta["topic"],
        "lead": lead or f"本章围绕{meta['topic']}展开。",
        "sections": sections,
        "flow": {"label": _clean(flow_raw.get("label"), 8) or "逻辑主线", "steps": steps},
        "keys": keys,
        "takeaway": _fix_markup(_clean(data.get("takeaway"), 240)),
        "teaching": _clean(data.get("teaching"), 65),
    }


async def call_chat(
    client: httpx.AsyncClient,
    cfg: dict,
    messages: list[dict],
    max_tokens: int = 2000,
    temperature: float | None = None,
    top_p: float | None = None,
    presence_penalty: float | None = None,
    frequency_penalty: float | None = None,
) -> str:
    body = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": cfg.get("temperature", 1.0) if temperature is None else temperature,
        "top_p": 0.95 if top_p is None else top_p,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    if presence_penalty:
        body["presence_penalty"] = presence_penalty
    if frequency_penalty:
        body["frequency_penalty"] = frequency_penalty
    if cfg.get("disable_thinking", True):
        body["thinking"] = {"type": "disabled"}
    url = f"{cfg['base_url']}/chat/completions"
    headers = {"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"}
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            r = await client.post(url, headers=headers, json=body)
            if r.status_code == 400 and "response_format" in r.text:
                body.pop("response_format", None)
                r = await client.post(url, headers=headers, json=body)
            if r.status_code == 400 and "thinking" in r.text:
                body.pop("thinking", None)
                r = await client.post(url, headers=headers, json=body)
            if r.status_code == 400 and ("presence_penalty" in r.text or "frequency_penalty" in r.text):
                body.pop("presence_penalty", None)
                body.pop("frequency_penalty", None)
                r = await client.post(url, headers=headers, json=body)
            if r.status_code == 429 or r.status_code >= 500:
                raise httpx.HTTPStatusError(f"{r.status_code}", request=r.request, response=r)
            r.raise_for_status()
            data = r.json()
            return data["choices"][0]["message"]["content"]
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            await asyncio.sleep(0.8)
    raise RuntimeError(f"LLM 调用失败: {last_err}")


async def generate_all(
    metas: list[dict],
    target: int,
    seed: int,
    cfg: dict,
    on_progress: Callable[[int, str], None] | None = None,
    takeaway_target: int = 100,
) -> tuple[list[dict], list[str]]:
    """并发生成 18 章；单章失败回退知识库。返回 (章节列表, 提示信息)"""
    kb = load_chapters_by_id()
    results: dict[str, dict] = {}
    errors: list[str] = []
    done = 0
    lock = asyncio.Lock()
    sem = asyncio.Semaphore(max(1, int(cfg.get("concurrency", 4))))
    rng = random.Random(seed)
    deadline = time.monotonic() + 300

    timeout = float(cfg.get("timeout", 90))
    limits = httpx.Limits(max_connections=max(4, int(cfg.get("concurrency", 10)) * 2),
                          max_keepalive_connections=8)
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(connect=15.0, read=timeout, write=20.0, pool=20.0),
        limits=limits,
    ) as client:
        async def one(meta: dict):
            nonlocal done
            async with sem:
                if time.monotonic() > deadline:
                    raise TimeoutError("generation deadline exceeded")
                angle = rng.choice(ANGLES)
                style = rng.choice(STYLES)
                nonce = f"{seed:x}-{rng.randrange(16**6):06x}"
                sys_prompt = (SYSTEM.replace("⟦TARGET⟧", str(target))
                              .replace("⟦TAKEAWAY_TARGET⟧", str(takeaway_target))
                              .replace("⟦ANGLE⟧", angle)
                              .replace("⟦STYLE⟧", style)
                              .replace("⟦NONCE⟧", nonce))
                try:
                    raw = await call_chat(client, cfg, [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": _user_prompt(meta, _ctx(meta["id"]), target)},
                    ])
                    data = normalize_chapter(extract_json(raw), meta)
                    results[meta["id"]] = data
                except Exception as exc:  # noqa: BLE001
                    results[meta["id"]] = kb_chapter(meta["id"])
                    errors.append(f"{meta['lecture']}：{type(exc).__name__}，已用内置稿")
                finally:
                    async with lock:
                        done += 1
                        if on_progress:
                            on_progress(int(done * 100 / len(metas)), f"已生成 {done}/{len(metas)} 章")

        await asyncio.gather(*(one(m) for m in metas), return_exceptions=True)

    ordered = [results[m["id"]] for m in metas if m["id"] in results]
    return ordered, errors
