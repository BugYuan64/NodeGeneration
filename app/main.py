"""课堂笔记生成服务：邀请码登录 + 大模型实时生成 + PDF 下载。"""
from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, jobs
from .config import (
    DEFAULT_FONT_SIZE, DIVERSITY_DEFAULT, DIVERSITY_MAX, DIVERSITY_MIN, DIVERSITY_PRESETS,
    FONT_SIZES, MAIN_DEFAULT_CHARS, MAIN_MAX_CHARS, MAIN_MIN_CHARS,
    STATIC_DIR, TAKEAWAY_DEFAULT_CHARS, TAKEAWAY_MAX_CHARS, TAKEAWAY_MIN_CHARS,
    TOKEN_TTL_MIN, llm_settings,
)
from .content_store import chapter_metas

app = FastAPI(title="课堂笔记生成器", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_LOGIN_HITS: dict[str, deque] = defaultdict(deque)


def _client_ip(request: Request) -> str:
    return (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            or (request.client.host if request.client else "unknown"))


def _rate_ok(ip: str) -> bool:
    now = time.time()
    q = _LOGIN_HITS[ip]
    while q and now - q[0] > 300:
        q.popleft()
    return len(q) < 12


def current_session(request: Request, authorization: str | None = Header(default=None),
                    t: str | None = None) -> dict:
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token and t:
        token = t
    if not token:
        raise HTTPException(status_code=401, detail={"reason": "no_token", "message": "请先登录"})
    try:
        session = auth.verify_token(token)
        session["_token"] = token
        return session
    except auth.AuthError as exc:
        raise HTTPException(status_code=401, detail={"reason": exc.reason, "message": exc.message})


class LoginIn(BaseModel):
    code: str = Field(min_length=4, max_length=64)


class GenerateIn(BaseModel):
    chars: int = Field(default=MAIN_DEFAULT_CHARS, ge=MAIN_MIN_CHARS, le=MAIN_MAX_CHARS)
    main_chars: int | None = Field(default=None, ge=MAIN_MIN_CHARS, le=MAIN_MAX_CHARS)
    takeaway_chars: int = Field(default=TAKEAWAY_DEFAULT_CHARS, ge=TAKEAWAY_MIN_CHARS, le=TAKEAWAY_MAX_CHARS)
    font_size: str = Field(default=DEFAULT_FONT_SIZE)
    fill_teaching: bool = False
    diversity: float = Field(default=DIVERSITY_DEFAULT, ge=DIVERSITY_MIN, le=DIVERSITY_MAX)


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
def healthz():
    """容器与反向代理健康检查接口，不依赖鉴权。"""
    return {"ok": True, "status": "healthy"}


@app.get("/api/meta")
def meta():
    cfg = llm_settings()
    return {
        "app": "课堂笔记生成器",
        "course": "习近平新时代中国特色社会主义思想概论",
        "limits": {
            "min": MAIN_MIN_CHARS,
            "max": MAIN_MAX_CHARS,
            "default": MAIN_DEFAULT_CHARS,
            "main": {"min": MAIN_MIN_CHARS, "max": MAIN_MAX_CHARS, "default": MAIN_DEFAULT_CHARS},
            "takeaway": {"min": TAKEAWAY_MIN_CHARS, "max": TAKEAWAY_MAX_CHARS, "default": TAKEAWAY_DEFAULT_CHARS},
        },
        "font_sizes": list(FONT_SIZES),
        "default_font_size": DEFAULT_FONT_SIZE,
        "diversity": {
            "min": DIVERSITY_MIN,
            "max": DIVERSITY_MAX,
            "default": DIVERSITY_DEFAULT,
            "presets": list(DIVERSITY_PRESETS),
        },
        "chapters": [{"lecture": c["lecture"], "topic": c["topic"]} for c in chapter_metas()],
        "mode": "ai" if cfg else "kb",
        "model": cfg["model"] if cfg else "内置知识库",
        "token_ttl_min": TOKEN_TTL_MIN,
    }


@app.post("/api/auth/login")
def login(payload: LoginIn, request: Request):
    ip = _client_ip(request)
    if not _rate_ok(ip):
        raise HTTPException(status_code=429, detail={"reason": "rate", "message": "尝试过于频繁，请 5 分钟后再试"})
    try:
        entry = auth.verify_code(payload.code)
    except auth.AuthError as exc:
        _LOGIN_HITS[ip].append(time.time())
        raise HTTPException(status_code=401, detail={"reason": exc.reason, "message": exc.message})
    _LOGIN_HITS[ip].clear()
    token = auth.issue_token(entry)
    return {
        "token": token["token"],
        "expires_at": token["expires_at"],
        "expires_in": token["expires_in"],
        "ttl_min": TOKEN_TTL_MIN,
        "label": entry.get("label", ""),
    }


@app.get("/api/auth/me")
def me(session: dict = Depends(current_session)):
    return {
        "label": session["_code"].get("label", ""),
        "expires_at": session["exp"],
        "remaining": max(0, int(session["exp"] - time.time())),
    }


@app.post("/api/notes/generate")
def generate(payload: GenerateIn, session: dict = Depends(current_session)):
    jobs.sweep()
    main_target = payload.main_chars if payload.main_chars is not None else payload.chars
    font_size = payload.font_size if payload.font_size in FONT_SIZES else DEFAULT_FONT_SIZE
    job = jobs.create_job(
        session["sub"],
        main_target,
        payload.fill_teaching,
        takeaway_target=payload.takeaway_chars,
        font_size=font_size,
        diversity=payload.diversity,
    )
    jobs.start_job(job)
    token = _token_from(session)
    return jobs.job_dict(job, token)


def _token_from(session: dict) -> str:
    """沿用当前令牌，供预览图与下载链接使用。"""
    return session.get("_token", "")


@app.get("/api/notes/jobs/{job_id}")
def job_status(job_id: str, session: dict = Depends(current_session)):
    job = jobs.get_job(job_id, session["sub"])
    if not job:
        raise HTTPException(status_code=404, detail={"reason": "not_found", "message": "任务不存在或已过期"})
    return jobs.job_dict(job, _token_from(session))


@app.get("/api/notes/jobs/{job_id}/page/{n}")
def job_page(job_id: str, n: int, size: str = "full", session: dict = Depends(current_session)):
    """返回单页预览图；size=thumb 返回列表缩略图，默认返回灯箱高清图。"""
    job = jobs.get_job(job_id, session["sub"])
    if not job or job.status != "done":
        raise HTTPException(status_code=404, detail={"reason": "not_ready", "message": "预览尚未生成"})
    variant = "thumb" if size == "thumb" else "full"
    fp = jobs.preview_file(job, n, variant=variant)
    if not fp.exists():
        raise HTTPException(status_code=404, detail={"reason": "no_page", "message": "无此页"})
    return FileResponse(fp, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/notes/jobs/{job_id}/file")
def job_file(job_id: str, session: dict = Depends(current_session)):
    job = jobs.get_job(job_id, session["sub"])
    if not job or job.status != "done" or not job.pdf.exists():
        raise HTTPException(status_code=404, detail={"reason": "not_ready", "message": "文件尚未生成"})
    name = f"课堂笔记_重点{job.target}字_心得{job.takeaway_target}字_{job.id}.pdf"
    return FileResponse(job.pdf, media_type="application/pdf",
                        filename=name, headers={"Cache-Control": "private, max-age=60"})


@app.exception_handler(HTTPException)
def http_error(request: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content={"error": detail})
