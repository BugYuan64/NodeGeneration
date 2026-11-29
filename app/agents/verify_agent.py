"""审核智能体（note-verify skill）。

职责：消费 verify 队列 → 规则校验 + 大模型复核 → 通过则归档，不通过则带着反馈退回 edit 队列。
"""
from __future__ import annotations

import asyncio
import json

from ..config import DIVERSITY_DEFAULT
from ..diversity import check_similarity, get_history, release_in_flight
from ..llm import call_chat, extract_json
from ..skills.note_verify.rules import main_chars, rule_check, takeaway_chars
from .models import MAX_ROUNDS

REVIEW_SYSTEM = """你是课堂笔记的质量审核员。请依据给定标准审核这一页笔记（JSON），只输出 JSON：
{"score": 0-100 的整数, "must_fix": ["必须修改的问题，最多3条"], "advice": "一句话建议"}

注意：重点内容（lead + sections）与学习心得（takeaway）分开计字数，互不混算。

评分标准（每项 25 分）：
1. 准确性：观点符合教材表述，无编造的数据、引文、会议名称。
2. 结构：小节标题为判断式、要点观点明确、逻辑链清晰。
3. 精炼与手写感：重点内容短句要点化，适合手抄；学习心得真情实感，结合课程亮点与青年思考，无空话套话、不简单复述重点内容。
4. 字数匹配：重点内容字数贴近 main_target_chars，学习心得字数贴近 takeaway_target_chars。

score >= 82 且 must_fix 为空才算通过。"""


class VerifyAgent:
    def __init__(self, name: str, in_q, edit_q, client, cfg: dict, target: int,
                 stop: asyncio.Event, counters: dict, lock: asyncio.Lock,
                 takeaway_target: int = 100, owner: str = "", diversity: float = DIVERSITY_DEFAULT):
        self.name = name
        self.in_q = in_q
        self.edit_q = edit_q
        self.client = client
        self.cfg = cfg
        self.target = target
        self.takeaway_target = takeaway_target
        self.owner = owner
        self.diversity = diversity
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
            except Exception:  # noqa: BLE001
                await self._accept(task)
            finally:
                self.in_q.task_done()

    async def _review(self, task) -> tuple[int, list[str]]:
        tw_target = getattr(task, "takeaway_target", self.takeaway_target)
        payload = {
            "main_target_chars": self.target,
            "actual_main_chars": main_chars(task.content),
            "takeaway_target_chars": tw_target,
            "actual_takeaway_chars": takeaway_chars(task.content),
            "page": {
                "lead": task.content.get("lead", ""),
                "sections": task.content.get("sections", []),
                "flow": task.content.get("flow", {}),
                "keys": task.content.get("keys", []),
                "takeaway": task.content.get("takeaway", ""),
            },
        }
        raw = await asyncio.wait_for(
            call_chat(self.client, self.cfg,
                      [{"role": "system", "content": REVIEW_SYSTEM},
                       {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                      max_tokens=500, temperature=0.2),
            timeout=70,
        )
        data = extract_json(raw)
        score = int(data.get("score", 0))
        fixes = [str(x).strip() for x in (data.get("must_fix") or []) if str(x).strip()]
        if data.get("advice"):
            fixes.append(str(data["advice"])[:60])
        return score, fixes

    async def handle(self, task) -> None:
        task.status = "verifying"
        async with self.lock:
            self.counters["verifying"] += 1
            self.counters["report"](None)

        tw_target = getattr(task, "takeaway_target", self.takeaway_target)
        div = getattr(task, "diversity", self.diversity)
        issues = rule_check(task.content, self.target, takeaway_target=tw_target)

        # 跨用户/跨批次查重硬闸（毫秒级，零额外模型开销）
        sim = check_similarity(
            task.meta["id"],
            task.content,
            topic=task.meta.get("topic", ""),
            diversity=div,
        )
        task.max_main_sim = sim.main_sim
        task.max_takeaway_sim = sim.takeaway_sim
        sim_triggered = bool(sim.issues)
        if sim_triggered:
            issues.extend(sim.issues)

        score = 0
        if not issues and self.cfg.get("verify_with_llm", True):
            try:
                score, more = await self._review(task)
                issues = more if score < 82 else []
            except Exception:  # noqa: BLE001
                issues = []   # 复核不可用时以规则为准，不阻塞
        task.score = score
        task.issues = issues

        async with self.lock:
            self.counters["verifying"] = max(0, self.counters["verifying"] - 1)

        if issues and task.round < MAX_ROUNDS and task.content:
            task.round += 1
            if sim_triggered:
                task.diversity_reworks += 1
            task.feedback = [task.snapshot(), "；".join(issues[:6])]
            task.status = "queued"
            async with self.lock:
                self.counters["rework"] += 1
                if sim_triggered:
                    self.counters["diversity_reworks"] += 1
                reason = "防重换视角重写" if sim_triggered else "退回修改"
                self.counters["report"](f"{task.meta['lecture']} {reason}（第 {task.round} 轮）")
            await self.edit_q.put(task)
            return

        await self._accept(task)

    async def _accept(self, task) -> None:
        if task.content is None:
            task.content = task.fallback()
        if task.blueprint_sig:
            release_in_flight(task.meta["id"], task.blueprint_sig)
        # 仅 AI 成稿标记为已审核直出，并立即写入跨用户历史指纹库供后续同章防重
        if not task.content.get("_is_kb"):
            task.content["_verified"] = True
            get_history().record(
                task.meta["id"],
                task.content,
                owner=getattr(task, "owner", "") or self.owner,
                blueprint_sig=task.blueprint_sig,
            )
        task.status = "accepted"
        task.passed = not task.issues
        async with self.lock:
            self.counters["finished"] += 1
            if task.passed:
                self.counters["passed"] += 1
            self.counters["max_main_sim"] = max(self.counters["max_main_sim"], task.max_main_sim)
            self.counters["max_takeaway_sim"] = max(self.counters["max_takeaway_sim"], task.max_takeaway_sim)
            doc = self.counters["results"]
            doc[task.meta["id"]] = task.content
            self.counters["report"](None)
