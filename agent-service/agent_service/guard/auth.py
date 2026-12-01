"""FastAPI 侧鉴权依赖：给 RAG 管理接口加 token 校验。

背景：改造前 /rag/upload、/rag/files、/rag/files/{name} 三个接口完全不校验身份，
任何人都能上传知识文档、删库里的向量——这是明显的安全缺口。
前端本来就在 Authorization 头里带 token（见 frontend/src/api/rag.ts），
所以加校验不会破坏现有调用，只是把「裸奔」的门关上。

校验方式：复用现有 identity_tool.get_current_user() 调 Java /auth/me，
不重复实现 JWT 解析，避免两份密钥配置漂移。

开关 GUARD_RAG_AUTH_REQUIRED=false 可临时关闭（仅本地排查用，默认 true / 必须鉴权）。
"""
from __future__ import annotations

import os
from typing import Any, Optional

from fastapi import Header, HTTPException

from ..tools.identity_tool import get_current_user
from ..tools.java_client import JavaServiceError


def _extract_token(authorization: Optional[str]) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="未携带登录凭证")
    token = authorization.split(None, 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="登录凭证为空")
    return token


def require_user(authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    """RAG 管理接口依赖：必须携带有效 token。返回用户上下文供后续使用。"""
    if os.getenv("GUARD_RAG_AUTH_REQUIRED", "true").strip().lower() in ("0", "false", "no", "off"):
        return {"user_id": None, "mode": "bypass"}
    token = _extract_token(authorization)
    try:
        return get_current_user(token)
    except JavaServiceError as exc:
        # Java 不可达 ≠ 未授权，用 502 区分；不把服务故障误报成登录问题
        raise HTTPException(status_code=502, detail="鉴权服务暂时不可用") from exc
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="登录凭证无效") from exc
    except Exception as exc:
        raise HTTPException(status_code=401, detail="登录凭证无效或已过期") from exc
