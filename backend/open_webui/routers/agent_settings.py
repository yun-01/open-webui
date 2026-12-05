"""Same-origin settings endpoints for the configured Agent Service."""

import os
import re

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from open_webui.env import FORWARD_USER_INFO_HEADER_JWT, FORWARD_USER_INFO_HEADER_JWT_SECRET
from open_webui.utils.auth import get_verified_user
from open_webui.utils.headers import include_user_info_headers

router = APIRouter()
SERVICE_URL = os.getenv('AITC_AGENT_SERVICE_URL', '').rstrip('/')
BROWSER_ORIGIN = os.getenv('AITC_AGENT_SETTINGS_ORIGIN', '').rstrip('/')
PROVIDER_KEY = os.getenv('AITC_AGENT_PROVIDER_KEY', '')
IDENTIFIER = r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}'
ROUTES = {
    'GET': (
        r'agents|me/model-settings|me/model-connections|admin/model-catalog|admin/model-connections|'
        rf'admin/agent-model-settings/{IDENTIFIER}'
    ),
    'PUT': rf'me/model-settings/{IDENTIFIER}|(?:me|admin)/model-connections/{IDENTIFIER}|admin/model-catalog',
    'POST': rf'admin/agent-model-settings/{IDENTIFIER}|(?:me|admin)/model-connections/{IDENTIFIER}/test',
    'DELETE': rf'(?:me|admin)/model-connections/{IDENTIFIER}',
}


@router.api_route('/{path:path}', methods=['GET', 'PUT', 'POST', 'DELETE'])
async def agent_settings(path: str, request: Request, user=Depends(get_verified_user)):
    if not re.fullmatch(ROUTES[request.method], path):
        raise HTTPException(404, 'Unknown Agent settings operation')
    if path.startswith('admin/') and user.role != 'admin':
        raise HTTPException(403, 'Administrator access required')
    if request.method != 'GET' and (not BROWSER_ORIGIN or request.headers.get('origin') != BROWSER_ORIGIN):
        raise HTTPException(403, 'Invalid settings request origin')
    if not SERVICE_URL or not PROVIDER_KEY or not FORWARD_USER_INFO_HEADER_JWT_SECRET:
        raise HTTPException(503, 'Agent Service is not configured')

    headers = include_user_info_headers({'Authorization': f'Bearer {PROVIDER_KEY}'}, user, request=request)
    if FORWARD_USER_INFO_HEADER_JWT not in headers:
        raise HTTPException(503, 'Could not sign Agent Service request')
    body = bytearray()
    if request.method in {'PUT', 'POST'}:
        async for chunk in request.stream():
            if len(body) + len(chunk) > 512_000:
                raise HTTPException(413, 'Agent settings payload is too large')
            body.extend(chunk)
        if body:
            headers['Content-Type'] = 'application/json'

    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
            result = await client.request(
                request.method, f'{SERVICE_URL}/api/v1/{path}', content=bytes(body), headers=headers
            )
    except httpx.HTTPError:
        raise HTTPException(503, 'Agent Service is unavailable') from None

    return Response(
        content=result.content,
        status_code=result.status_code,
        media_type='application/json',
        headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'},
    )
