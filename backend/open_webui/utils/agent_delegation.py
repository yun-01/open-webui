"""Shared server-side delegation JWT signing for Open WebUI Fork and Agent Service Pipes/Actions."""

from __future__ import annotations

import os
import time
import uuid

import jwt


def build_delegation_headers(user_id: str) -> dict[str, str]:
    """Issue short-lived HS256 delegation JWT + service key from process environment."""
    if not isinstance(user_id, str) or not user_id:
        raise RuntimeError('Missing verified user_id for Agent Service delegation')
    service_key = os.getenv('AI_PLATFORM_SERVICE_KEY', '')
    delegation_key = os.getenv('AI_PLATFORM_DELEGATION_KEY', '')
    if not service_key or len(delegation_key) < 32:
        raise RuntimeError('AI_PLATFORM_SERVICE_KEY or AI_PLATFORM_DELEGATION_KEY is not configured')
    now = int(time.time())
    token = jwt.encode(
        {
            'iss': 'open-webui',
            'aud': 'ai-platform',
            'sub': user_id,
            'iat': now,
            'exp': now + 45,
            'jti': uuid.uuid4().hex,
        },
        delegation_key,
        algorithm='HS256',
    )
    return {
        'Authorization': f'Bearer {token}',
        'X-Service-Key': service_key,
    }
