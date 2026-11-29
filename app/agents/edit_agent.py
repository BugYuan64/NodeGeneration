"""编辑智能体（note-edit skill）。

职责：消费 edit 队列里的页面任务 → 调用大模型生成/修改单页笔记 → 投递到 verify 队列。
若任务带有审核反馈（feedback），则按反馈定点修改，而不是重写全篇。
"""
from __future__ import annotations

import asyncio
import json
import random

from ..config import DIVERSITY_DEFAULT, PPT_DIR
from ..diversity import build_avoid_block, pick_blueprint, release_in_flight, sampling_params
from ..llm import call_chat, extract_json
from ..skills.note_edit.prompt import build_messages, normalize_page

TIMEOUT = 110


def ppt_context(chapter_id: str) -> str:
    try:
        return (PPT_DIR / f"{chapter_id}.txt").read_text(encoding="utf-8")[:6800]
    except OSError:
        return ""


class EditAgent:
    def __init__(self, name: str, in_q, out_q, client, cfg: dict, target: int,
                 seed: int, stop: asyncio.Event, counters: dict, lock: asyncio.Lock,
                 takeaway_target: int = 100, owner: str = "", diversity: float = DIVERSITY_DEFAULT):
        self.name = name
        self.in_q = in_q
        self.out_q = out_q
        self.client = client
        self.cfg = cfg
        self.target = target
        self.takeaway_target = takeaway_target
        self.owner = owner
        self.diversity = diversity
        self.rng = random.Random(seed + hash(name) % 99991)
        self.stop = stop
        self.counters = counters
        self.lock = lock

    async def run(self) -> None:
        while True:
            if self.stop.is_set():
                return
            try:
                task = await asyncio.wait_for(self.in_q.get(), timeout=0.35)
            except asyncio.TimeoutError:
                continue
            try:
                await self.handle(task)
            except Exception as exc:  # noqa: BLE001
                task.error = f"{type(exc).__name__}: {exc}"
                task.status = "failed"
                if task.blueprint_sig:
                    release_in_flight(task.meta["id"], task.blueprint_sig)
                task.content = task.content or task.fallback()
                async with self.lock:
                    self.counters["failed"] += 1
                    self.counters["finished"] += 1
                    self.counters["results"][task.meta["id"]] = task.content
                    self.counters["report"](f"{task.meta['lecture']} 生成失败，已用内置稿")
            finally:
                self.in_q.task_done()

    async def handle(self, task) -> None:
        task.status = "editing"
        async with self.lock:
            self.counters["editing"] += 1
            self.counters["report"](None)

        meta = task.meta
        tw_target = getattr(task, "takeaway_target", self.takeaway_target)
        div = getattr(task, "diversity", self.diversity)
        owner = getattr(task, "owner", "") or self.owner

        # 若为返工轮次，先释放上一轮并发占位，再抽取未撞车的新六维写作配方
        if task.blueprint_sig:
            release_in_flight(meta["id"], task.blueprint_sig)
        bp = pick_blueprint(
            chapter_id=meta["id"],
            target=self.target,
            takeaway_target=tw_target,
            seed=task.seed,
            owner=owner,
            round_no=task.round,
            diversity=div,
            exclude_sigs=set(task.used_sigs),
        )
        task.blueprint_sig = bp.signature
        task.used_sigs.append(bp.signature)

        avoid_block = build_avoid_block(meta["id"], diversity=div)
        sp = sampling_params(div, round_no=task.round, base_temp=float(self.cfg.get("temperature", 1.0)))

        messages = build_messages(
            meta=meta,
            context=ppt_context(meta["id"]),
            target=self.target,
            takeaway_target=tw_target,
            round_no=task.round,
            feedback=task.feedback,
            angle=bp.angle,
            style=bp.style,
            structure=bp.structure,
            emphasis=bp.emphasis,
            takeaway_lens=bp.takeaway_lens,
            section_pref=bp.section_pref,
            avoid_block=avoid_block,
            main_target_eff=bp.main_target_eff,
            takeaway_target_eff=bp.takeaway_target_eff,
            nonce=bp.nonce,
        )
        try:
            raw = await asyncio.wait_for(
                call_chat(
                    self.client,
                    self.cfg,
                    messages,
                    max_tokens=2200,
                    temperature=sp["temperature"],
                    top_p=sp["top_p"],
                    presence_penalty=sp["presence_penalty"],
                    frequency_penalty=sp["frequency_penalty"],
                ),
                timeout=TIMEOUT,
            )
            data = extract_json(raw)
            page = normalize_page(data, meta, self.target, takeaway_target=tw_target)
            if page:
                task.content = page
                task.status = "edited"
        except Exception as exc:  # noqa: BLE001
            task.last_error = f"{type(exc).__name__}: {exc}"
            if task.content is None:
                task.content = task.fallback()

        async with self.lock:
            self.counters["editing"] = max(0, self.counters["editing"] - 1)
        await self.out_q.put(task)
