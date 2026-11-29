"""加载 18 章内容知识库。"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

CONTENT_DIR = Path(__file__).resolve().parent / "content"


@lru_cache(maxsize=1)
def load_chapters() -> tuple[dict, ...]:
    items = []
    for fp in sorted(CONTENT_DIR.glob("ch*.json")):
        with fp.open(encoding="utf-8") as fh:
            items.append(json.load(fh))
    items.sort(key=lambda c: c.get("order", 0))
    return tuple(items)


@lru_cache(maxsize=1)
def load_chapters_by_id() -> dict[str, dict]:
    return {c["id"]: c for c in load_chapters()}


def kb_chapter(chapter_id: str, seed: int = 0) -> dict:
    """知识库章节副本（带随机种子，回退时也能产生不同侧重）。"""
    src = load_chapters_by_id()[chapter_id]
    data = json.loads(json.dumps(src, ensure_ascii=False))
    data["_kb_seed"] = seed
    return data


def chapter_metas() -> list[dict]:
    return [
        {"id": c["id"], "order": c["order"], "lecture": c["lecture"],
         "chapter": c.get("chapter", ""), "topic": c["topic"]}
        for c in load_chapters()
    ]
