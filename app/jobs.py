"""生成任务：调用大模型（或回退知识库）→ 组装 PDF → 渲染预览图。"""
from __future__ import annotations

import asyncio
import json
import os
import random
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from PIL import Image

from . import auth
from .config import (
    DEFAULT_FONT_SIZE,
    DIVERSITY_DEFAULT,
    JOB_TTL_SEC,
    JOBS_DIR,
    TAKEAWAY_DEFAULT_CHARS,
    llm_settings,
)
from .content_store import chapter_metas, kb_chapter
from .diversity import clamp_diversity
from .agents.orchestrator import run_pipeline
from .render.build import render

_LOCK = threading.RLock()
_JOBS: dict[str, "Job"] = {}

# 预览图渲染参数：列表展示使用轻量缩略图，灯箱放大按需加载高清图，避免首屏并发抢占 PDF 下载带宽
PREVIEW_FULL_DPI = 128
PREVIEW_FULL_QUALITY = 80
PREVIEW_THUMB_WIDTH = 320
PREVIEW_THUMB_QUALITY = 68


@dataclass
class Job:
    id: str
    owner: str
    target: int
    takeaway_target: int = TAKEAWAY_DEFAULT_CHARS
    font_size: str = DEFAULT_FONT_SIZE
    fill_teaching: bool = False
    diversity: float = DIVERSITY_DEFAULT
    status: str = "queued"          # queued | running | done | error
    progress: int = 0
    message: str = "排队中"
    mode: str = "kb"                # kb | ai
    created: float = field(default_factory=time.time)
    finished: float | None = None
    error: str = ""
    notes: list[str] = field(default_factory=list)
    stats: list[dict] = field(default_factory=list)
    uniqueness: dict = field(default_factory=dict)
    pages: int = 0

    @property
    def dir(self) -> Path:
        return JOBS_DIR / self.id

    @property
    def pdf(self) -> Path:
        return self.dir / "note.pdf"

    @property
    def previews(self) -> Path:
        return self.dir / "pages"


def _set(job: Job, **kw) -> None:
    with _LOCK:
        for k, v in kw.items():
            setattr(job, k, v)


def create_job(
    owner: str,
    target: int,
    fill_teaching: bool,
    takeaway_target: int = TAKEAWAY_DEFAULT_CHARS,
    font_size: str = DEFAULT_FONT_SIZE,
    diversity: float = DIVERSITY_DEFAULT,
) -> Job:
    job = Job(
        id=uuid.uuid4().hex[:12],
        owner=owner,
        target=target,
        takeaway_target=takeaway_target,
        font_size=font_size,
        fill_teaching=fill_teaching,
        diversity=clamp_diversity(diversity),
    )
    with _LOCK:
        _JOBS[job.id] = job
    job.dir.mkdir(parents=True, exist_ok=True)
    (job.dir / "pages").mkdir(exist_ok=True)
    return job


def get_job(job_id: str, owner: str) -> Job | None:
    with _LOCK:
        job = _JOBS.get(job_id)
    if job and job.owner == owner:
        return job
    return None


def preview_file(job: Job, page_num: int, variant: str = "full") -> Path:
    """解析单页预览图路径；请求缩略图时优先返回轻量图，旧任务缺失时回落原高清图。"""
    if variant == "thumb":
        thumb = job.previews / f"{page_num:02d}_thumb.jpg"
        if thumb.exists():
            return thumb
    return job.previews / f"{page_num:02d}.jpg"


def _preview_images(pdf: Path, out_dir: Path) -> None:
    """将 PDF 逐页渲染为灯箱高清图与网格列表缩略图，减少单次栅格化开销。"""
    doc = pymupdf.open(pdf)
    try:
        for i, page in enumerate(doc, 1):
            pix = page.get_pixmap(dpi=PREVIEW_FULL_DPI)
            img = pix.pil_image()
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.save(
                out_dir / f"{i:02d}.jpg",
                format="JPEG",
                quality=PREVIEW_FULL_QUALITY,
                optimize=True,
                progressive=True,
            )
            thumb_h = max(1, round(img.height * PREVIEW_THUMB_WIDTH / max(1, img.width)))
            thumb = img.resize((PREVIEW_THUMB_WIDTH, thumb_h), Image.Resampling.LANCZOS)
            thumb.save(
                out_dir / f"{i:02d}_thumb.jpg",
                format="JPEG",
                quality=PREVIEW_THUMB_QUALITY,
                optimize=True,
                progressive=True,
            )
    finally:
        doc.close()


def run_job(job: Job) -> None:
    seed = random.randrange(1, 2**31)
    _set(job, status="running", progress=3, message="正在准备内容…")
    try:
        metas = chapter_metas()
        cfg = llm_settings()
        if cfg:
            _set(job, mode="ai", message="编辑智能体开始撰写…")

            def on_progress(pct: int, msg: str) -> None:
                _set(job, progress=max(5, min(84, pct)), message=msg)

            uniq: dict = {}
            chapters, notes = asyncio.run(
                run_pipeline(
                    metas,
                    job.target,
                    seed,
                    cfg,
                    on_progress,
                    takeaway_target=job.takeaway_target,
                    owner=job.owner,
                    diversity=job.diversity,
                    uniqueness_out=uniq,
                )
            )
            _set(job, progress=86, message="排版中…", notes=notes, uniqueness=uniq)
        else:
            _set(job, mode="kb", progress=40, message="正在按内置知识库整理…")
            chapters = [kb_chapter(m["id"], seed) for m in metas]
            _set(job, progress=86, message="正在排版…", uniqueness={"diversity": job.diversity})

        info = render(
            chapters, job.target, job.pdf,
            takeaway_target=job.takeaway_target,
            font_size=job.font_size,
            fill_teaching=job.fill_teaching,
            title=f"课堂笔记（重点{job.target}字·心得{job.takeaway_target}字）",
            seed=seed,
            diversity=job.diversity,
        )
        _set(job, progress=94, message="正在生成预览…")
        _preview_images(job.pdf, job.previews)
        _set(job, status="done", progress=100, message="生成完成", pages=info["pages"],
             stats=info["stats"], finished=time.time())
    except Exception as exc:  # noqa: BLE001
        _set(job, status="error", error=f"{type(exc).__name__}: {exc}", message="生成失败",
             finished=time.time())


def start_job(job: Job) -> None:
    th = threading.Thread(target=run_job, args=(job,), daemon=True, name=f"job-{job.id}")
    th.start()


def sweep() -> None:
    """清理过期任务与孤儿目录。"""
    now = time.time()
    with _LOCK:
        dead = [jid for jid, j in _JOBS.items() if j.finished and now - j.finished > JOB_TTL_SEC]
        for jid in dead:
            _JOBS.pop(jid, None)
    if JOBS_DIR.exists():
        for d in JOBS_DIR.iterdir():
            if not d.is_dir():
                continue
            try:
                age = now - d.stat().st_mtime
            except OSError:
                continue
            with _LOCK:
                active = d.name in _JOBS
            if age > JOB_TTL_SEC and not active:
                shutil.rmtree(d, ignore_errors=True)


def job_dict(job: Job, token: str) -> dict:
    return {
        "id": job.id,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
        "mode": job.mode,
        "target": job.target,
        "main_target": job.target,
        "takeaway_target": job.takeaway_target,
        "font_size": job.font_size,
        "diversity": job.diversity,
        "uniqueness": job.uniqueness,
        "pages": job.pages,
        "notes": job.notes[:6],
        "error": job.error,
        "created": int(job.created),
        "page_url": f"/api/notes/jobs/{job.id}/page/{{n}}?t={token}",
        "thumb_url": f"/api/notes/jobs/{job.id}/page/{{n}}?size=thumb&t={token}",
        "file_url": f"/api/notes/jobs/{job.id}/file?t={token}",
        "chars": [s["chars"] for s in job.stats],
        "main_chars": [s.get("main_chars", s["chars"]) for s in job.stats],
        "takeaway_chars": [s.get("takeaway_chars", 0) for s in job.stats],
    }
