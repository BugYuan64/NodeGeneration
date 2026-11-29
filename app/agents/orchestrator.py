"""编排器：编辑队列 ↔ 审核队列 的双队列流水线。

流程：
  18 个页面任务 → edit_q → [编辑智能体 ×E] → verify_q → [审核智能体 ×V]
                                          ↑                      │
                                          └── 不通过时带反馈回流 ←──┘
全部通过（或达到最大轮次）后，按页序拼接交给排版引擎。
"""
from __future__ import annotations

import asyncio
import time

import httpx

from ..config import DIVERSITY_DEFAULT
from ..content_store import chapter_metas
from ..diversity import clamp_diversity
from .edit_agent import EditAgent
from .models import PageTask
from .verify_agent import VerifyAgent


class Counters:
    def __init__(self, total: int, report):
        self.total = total
        self.report = report
        self.editing = 0
        self.verifying = 0
        self.finished = 0
        self.passed = 0
        self.failed = 0
        self.rework = 0
        self.diversity_reworks = 0
        self.max_main_sim = 0.0
        self.max_takeaway_sim = 0.0
        self.results: dict[str, dict] = {}

    # 让智能体可以像字典一样读写计数器
    def __getitem__(self, key):
        return getattr(self, key)

    def __setitem__(self, key, value):
        setattr(self, key, value)

    def message(self) -> str:
        if self.finished >= self.total:
            return "全部页面已通过审核"
        if self.verifying:
            return f"审核中 · 已定稿 {self.finished}/{self.total} 页"
        if self.rework:
            return f"编辑返工中 · 已定稿 {self.finished}/{self.total} 页"
        return f"撰写中 · 已定稿 {self.finished}/{self.total} 页"

    def progress(self) -> int:
        base = self.finished / self.total if self.total else 0
        return int(4 + base * 78)


async def run_pipeline(
    metas: list[dict] | None,
    target: int,
    seed: int,
    cfg: dict,
    report,
    takeaway_target: int = 100,
    owner: str = "",
    diversity: float = DIVERSITY_DEFAULT,
    uniqueness_out: dict | None = None,
) -> tuple[list[dict], list[str]]:
    metas = metas or chapter_metas()
    total = len(metas)
    div = clamp_diversity(diversity)
    notes: list[str] = []
    counters = Counters(total, lambda msg: report(counters.progress() if counters.total else 5,
                                                  msg or counters.message()))
    lock = asyncio.Lock()
    stop = asyncio.Event()
    finished_evt = asyncio.Event()

    edit_q: asyncio.Queue = asyncio.Queue()
    verify_q: asyncio.Queue = asyncio.Queue()

    for meta in metas:
        edit_q.put_nowait(PageTask(
            meta=meta,
            target=target,
            takeaway_target=takeaway_target,
            owner=owner,
            diversity=div,
            seed=seed + meta["order"] * 131,
        ))

    concurrency = max(2, int(cfg.get("concurrency", 8)))
    n_edit = max(2, min(8, concurrency))
    n_verify = max(1, min(4, concurrency // 2))

    timeout = float(cfg.get("timeout", 75))
    limits = httpx.Limits(max_connections=concurrency * 2 + 4, max_keepalive_connections=8)
    started = time.monotonic()

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(connect=15.0, read=timeout, write=20.0, pool=20.0),
        limits=limits,
    ) as client:
        editors = [
            EditAgent(f"edit-{i}", edit_q, verify_q, client, cfg, target, seed, stop, counters, lock,
                      takeaway_target=takeaway_target, owner=owner, diversity=div)
            for i in range(n_edit)
        ]
        verifiers = [
            VerifyAgent(f"verify-{i}", verify_q, edit_q, client, cfg, target, stop, counters, lock,
                        takeaway_target=takeaway_target, owner=owner, diversity=div)
            for i in range(n_verify)
        ]

        async def monitor():
            while not stop.is_set():
                async with lock:
                    if counters.finished >= total:
                        stop.set()
                        finished_evt.set()
                        return
                await asyncio.sleep(0.12)

        await asyncio.gather(
            monitor(),
            *[e.run() for e in editors],
            *[v.run() for v in verifiers],
        )

    elapsed = time.monotonic() - started
    ordered = [counters.results[m["id"]] for m in metas if m["id"] in counters.results]
    report(85, f"审核完成 · {counters.passed}/{total} 页一次通过 · 用时 {elapsed:.0f}s")

    if uniqueness_out is not None:
        uniqueness_out.update({
            "diversity": div,
            "max_main_sim": round(counters.max_main_sim, 3),
            "max_takeaway_sim": round(counters.max_takeaway_sim, 3),
            "diversity_reworks": counters.diversity_reworks,
        })

    if counters.passed < total:
        notes.append(f"{total - counters.passed} 页经修改或补齐后收录")
    if counters.diversity_reworks > 0:
        notes.append(f"跨用户防重触发 {counters.diversity_reworks} 次换视角重写")
    if elapsed > 180:
        notes.append("本次生成较慢，建议检查网络")
    return ordered, notes
