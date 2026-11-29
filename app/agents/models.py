"""页面任务与运行状态。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..content_store import kb_chapter

MAX_ROUNDS = 3          # 最多三轮（初稿 + 最多 2 次针对性返工/防重改写）


@dataclass
class PageTask:
    meta: dict
    target: int
    seed: int
    takeaway_target: int = 100
    owner: str = ""
    diversity: float = 0.85
    round: int = 0
    status: str = "queued"       # queued | editing | verifying | accepted | failed
    content: dict | None = None
    feedback: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    score: int = 0
    last_error: str = ""
    passed: bool = False
    blueprint_sig: str = ""
    used_sigs: list[str] = field(default_factory=list)
    diversity_reworks: int = 0
    max_main_sim: float = 0.0
    max_takeaway_sim: float = 0.0

    def fallback(self) -> dict:
        data = kb_chapter(self.meta["id"], self.seed)
        data["_is_kb"] = True
        return data

    def snapshot(self) -> str:
        try:
            return json.dumps(self.content or {}, ensure_ascii=False)
        except (TypeError, ValueError):
            return "{}"
