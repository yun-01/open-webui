"""Same-origin settings endpoints for the configured Agent Service."""

import asyncio
import os
import re
from weakref import WeakValueDictionary

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.exc import IntegrityError

from open_webui.env import FORWARD_USER_INFO_HEADER_JWT, FORWARD_USER_INFO_HEADER_JWT_SECRET
from open_webui.models.models import ModelForm, Models
from open_webui.utils.auth import get_verified_user
from open_webui.utils.headers import include_user_info_headers
from open_webui.utils.model_ids import is_personal_model

router = APIRouter()
SERVICE_URL = os.getenv('AITC_AGENT_SERVICE_URL', '').rstrip('/')
BROWSER_ORIGIN = os.getenv('AITC_AGENT_SETTINGS_ORIGIN', '').rstrip('/')
PROVIDER_KEY = os.getenv('AITC_AGENT_PROVIDER_KEY', '')
IDENTIFIER = r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}'
CHAT_MODEL_ID = 'aitc-chat'
FEISHU_CONNECTION = 'me/external-connections/feishu'
PERSONAL_SKILL = rf'me/agent-skills/{IDENTIFIER}'
ROUTES = {
    'GET': (
        r'agents|me/model-settings|me/model-connections|me/personal-models|admin/model-catalog|admin/model-connections|'
        rf'admin/agent-model-settings/{IDENTIFIER}|{FEISHU_CONNECTION}|{PERSONAL_SKILL}'
    ),
    'PUT': (
        rf'me/(?:model-settings|personal-models)/{IDENTIFIER}|(?:me|admin)/model-connections/{IDENTIFIER}|'
        rf'admin/model-catalog|me/model-connections/{IDENTIFIER}/definition|{FEISHU_CONNECTION}/client|{PERSONAL_SKILL}'
    ),
    'POST': (
        rf'admin/agent-model-settings/{IDENTIFIER}|(?:me|admin)/model-connections/{IDENTIFIER}/test|'
        rf'me/model-connections|me/personal-models(?:/{IDENTIFIER}/test)?|{FEISHU_CONNECTION}/(?:authorize|complete)'
    ),
    'DELETE': rf'(?:me|admin)/model-connections/{IDENTIFIER}|me/personal-models/{IDENTIFIER}|me/model-connections/{IDENTIFIER}/definition|{FEISHU_CONNECTION}(?:/client)?',
}


# Preserve the order of a user's upstream writes and their local projections.
_personal_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def personal_lock(owner_id: str) -> asyncio.Lock:
    lock = _personal_locks.get(owner_id)
    if lock is None:
        lock = asyncio.Lock()
        _personal_locks[owner_id] = lock
    return lock


def owns_personal_model(model_info, user) -> bool:
    return (
        model_info is not None and model_info.user_id == user.id
        and model_info.base_model_id == CHAT_MODEL_ID and model_info.is_active
    )


async def sync_personal_model(item: dict, owner_id: str) -> None:
    # Agent Service owns credentials. Only chat picker metadata lives in WebUI.
    model_id = item['id']
    if not is_personal_model(model_id):
        raise HTTPException(502, 'Invalid personal model identifier')
    current = await Models.get_model_by_id(model_id)
    if current is not None and current.user_id != owner_id:
        raise HTTPException(409, 'The personal model identifier is already registered')

    if item['status'] == 'revoked':
        if current is not None and current.is_active:
            form = ModelForm.model_validate({**current.model_dump(), 'is_active': False, 'access_grants': []})
            await Models.update_model_by_id(model_id, form)
        return

    base = await Models.get_model_by_id(CHAT_MODEL_ID)
    if base is None:
        return
    capabilities = set(item['capabilities'])
    base_meta = base.meta.model_dump()
    meta = {
        'capabilities': {**(base_meta.get('capabilities') or {}), 'vision': 'vision' in capabilities},
        'toolIds': base_meta.get('toolIds', []) if 'tools' in capabilities else [],
        'actionIds': base_meta.get('actionIds', []),
    }
    form = ModelForm(id=model_id, base_model_id=CHAT_MODEL_ID, name=item['name'],
                     meta=meta, params=base.params, access_grants=[], is_active=True)
    if current is None:
        try:
            await Models.insert_new_model(form, owner_id)
            return
        except IntegrityError:
            current = await Models.get_model_by_id(model_id)
            if current is None or current.user_id != owner_id:
                raise
    if (current.name != form.name or current.base_model_id != form.base_model_id
            or not current.is_active or current.meta != form.meta or current.params != form.params
            or current.access_grants):
        await Models.update_model_by_id(model_id, form)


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

    async def forward():
        try:
            async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
                return await client.request(
                    request.method, f'{SERVICE_URL}/api/v1/{path}', content=bytes(body), headers=headers
                )
        except httpx.HTTPError:
            raise HTTPException(503, 'Agent Service is unavailable') from None

    if path.startswith('me/personal-models') and not path.endswith('/test'):
        async with personal_lock(user.id):
            result = await forward()
            if result.is_success:
                payload = result.json()
                items = payload['items'] if request.method == 'GET' else [payload]
                for item in items:
                    await sync_personal_model(item, user.id)
                if request.method == 'GET':
                    active = {item['id'] for item in items}
                    for model in await Models.get_models(writable_by_user_id=user.id):
                        if (model.user_id == user.id and model.is_active and is_personal_model(model.id)
                                and model.id not in active):
                            await sync_personal_model({'id': model.id, 'status': 'revoked'}, user.id)
    else:
        result = await forward()

    return Response(
        content=result.content,
        status_code=result.status_code,
        media_type='application/json',
        headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'},
    )
