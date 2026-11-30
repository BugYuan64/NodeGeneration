"""邀请码与限时令牌（HMAC-SHA256，无第三方依赖）。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from pathlib import Path

from .config import CODES_PATH, SECRET_PATH, TOKEN_TTL_MIN, read_json

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_LOCK = threading.RLock()
# 基于文件元数据 (inode, mtime_ns, size) 的轻量读缓存：
# 既消除预览图并发请求时的重复读盘/JSON 解析，又能立刻感知 invite_cli 等外部进程更新或吊销。
_SECRET_CACHE: tuple[tuple[int, int, int] | None, bytes] | None = None
_CODES_CACHE: tuple[tuple[int, int, int] | None, dict] | None = None


def _stat_key(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


class AuthError(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


# ---------- 密钥 ----------
def _secret() -> bytes:
    global _SECRET_CACHE
    key_stat = _stat_key(SECRET_PATH)
    cached = _SECRET_CACHE
    if cached is not None and key_stat is not None and cached[0] == key_stat:
        return cached[1]
    with _LOCK:
        key_stat = _stat_key(SECRET_PATH)
        if _SECRET_CACHE is not None and key_stat is not None and _SECRET_CACHE[0] == key_stat:
            return _SECRET_CACHE[1]
        if SECRET_PATH.exists():
            raw = SECRET_PATH.read_text(encoding="ascii").strip()
            if raw:
                secret_bytes = base64.urlsafe_b64decode(raw)
                _SECRET_CACHE = (_stat_key(SECRET_PATH), secret_bytes)
                return secret_bytes
        key = secrets.token_bytes(32)
        SECRET_PATH.write_text(base64.urlsafe_b64encode(key).decode("ascii"), encoding="ascii")
        try:
            os.chmod(SECRET_PATH, 0o600)
        except OSError:
            pass
        _SECRET_CACHE = (_stat_key(SECRET_PATH), key)
        return key


# ---------- 邀请码 ----------
def canonical(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def code_hash(code: str) -> str:
    return hashlib.sha256(canonical(code).encode("utf-8")).hexdigest()


def format_code(raw: str) -> str:
    groups = [raw[i:i + 4] for i in range(0, len(raw), 4)]
    return "-".join(groups)


def new_code(len_raw: int = 16) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(len_raw))


def _load_codes() -> dict:
    data = read_json(CODES_PATH, None)
    if not isinstance(data, dict) or "codes" not in data:
        data = {"codes": []}
    return data


def _load_codes_cached() -> dict:
    """读取邀请码列表并在文件元数据未变化时复用内存缓存，避免高频鉴权重复读盘。"""
    global _CODES_CACHE
    key_stat = _stat_key(CODES_PATH)
    cached = _CODES_CACHE
    if cached is not None and cached[0] == key_stat:
        return cached[1]
    with _LOCK:
        key_stat = _stat_key(CODES_PATH)
        if _CODES_CACHE is not None and _CODES_CACHE[0] == key_stat:
            return _CODES_CACHE[1]
        data = _load_codes()
        _CODES_CACHE = (_stat_key(CODES_PATH), data)
        return data


def _save_codes(data: dict) -> None:
    global _CODES_CACHE
    tmp = CODES_PATH.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, CODES_PATH)
    _CODES_CACHE = None


def create_code(label: str = "", uses: int = 0, days: int | None = None) -> dict:
    """生成邀请码。uses=0 表示不限次数。返回明文（仅此一次可见）。"""
    raw = new_code()
    now = time.time()
    entry = {
        "id": code_hash(raw)[:12],
        "hash": code_hash(raw),
        "label": label or "未命名",
        "created": int(now),
        "expires": int(now + days * 86400) if days else None,
        "max_uses": max(0, int(uses)),
        "uses": 0,
        "last_used": None,
        "revoked": False,
    }
    with _LOCK:
        data = _load_codes()
        data["codes"].append(entry)
        _save_codes(data)
    return {"code": format_code(raw), "id": entry["id"], "label": entry["label"],
            "expires": entry["expires"], "max_uses": entry["max_uses"]}


def list_codes() -> list[dict]:
    with _LOCK:
        return [
            {k: v for k, v in c.items() if k != "hash"}
            for c in _load_codes()["codes"]
        ]


def revoke_code(identifier: str) -> bool:
    target = canonical(identifier)
    with _LOCK:
        data = _load_codes()
        hit = False
        for c in data["codes"]:
            if c["id"] == identifier or c["hash"] == code_hash(target):
                c["revoked"] = True
                hit = True
        if hit:
            _save_codes(data)
        return hit


def _find(h: str) -> dict | None:
    for c in _load_codes()["codes"]:
        if hmac.compare_digest(c["hash"], h):
            return c
    return None


def verify_code(code: str) -> dict:
    if not canonical(code):
        raise AuthError("invalid_code", "邀请码无效")
    h = code_hash(code)
    with _LOCK:
        entry = _find(h)
        if not entry:
            raise AuthError("invalid_code", "邀请码无效")
        if entry.get("revoked"):
            raise AuthError("revoked", "邀请码已被停用")
        now = int(time.time())
        if entry.get("expires") and now > entry["expires"]:
            raise AuthError("expired", "邀请码已过期")
        if entry.get("max_uses") and entry["uses"] >= entry["max_uses"]:
            raise AuthError("used_up", "邀请码使用次数已用完")
        entry["uses"] = int(entry.get("uses", 0)) + 1
        entry["last_used"] = now
        data = _load_codes()
        for c in data["codes"]:
            if c["id"] == entry["id"]:
                c.update({"uses": entry["uses"], "last_used": now})
        _save_codes(data)
        return entry


# ---------- 令牌 ----------
def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def _b64d(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _sign(payload: bytes) -> bytes:
    return hmac.new(_secret(), payload, hashlib.sha256).digest()


def issue_token(code_entry: dict) -> dict:
    now = int(time.time())
    exp = now + TOKEN_TTL_MIN * 60
    payload = {
        "v": 1,
        "sub": code_entry["id"],
        "lab": code_entry.get("label", ""),
        "iat": now,
        "exp": exp,
        "jti": uuid.uuid4().hex,
    }
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    token = f"{_b64e(body)}.{_b64e(_sign(body))}"
    return {"token": token, "expires_at": exp, "expires_in": exp - now}


def verify_token(token: str) -> dict:
    try:
        body_s, sig_s = token.split(".", 1)
        body = _b64d(body_s)
        sig = _b64d(sig_s)
    except (ValueError, TypeError):
        raise AuthError("bad_token", "登录状态无效，请重新登录")
    if not hmac.compare_digest(sig, _sign(body)):
        raise AuthError("bad_token", "登录状态无效，请重新登录")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise AuthError("bad_token", "登录状态无效，请重新登录")
    if int(payload.get("exp", 0)) < int(time.time()):
        raise AuthError("token_expired", "登录已超时，请重新输入邀请码")
    # 邀请码被停用后，其令牌立即失效（按文件 stat 缓存读盘，外部 CLI 吊销后立刻失效）
    codes = _load_codes_cached()["codes"]
    entry = next((c for c in codes if c["id"] == payload.get("sub")), None)
    if not entry or entry.get("revoked"):
        raise AuthError("revoked", "邀请码已停用，请联系管理员")
    payload["_code"] = dict(entry)
    return payload
