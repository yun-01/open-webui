"""Direct Scope sidebar launcher registry, atomic publishing, and binding helpers."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
import time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.events import EVENTS, publish_event
from open_webui.internal.db import get_async_db
from open_webui.models.config import Config
from open_webui.models.functions import Function
from open_webui.utils.agent_delegation import build_delegation_headers
from open_webui.utils.valves import encrypt_valves

log = logging.getLogger(__name__)

AGENT_REGISTRY_CONFIG_KEY = 'agent_launcher.registry'
AGENT_PIPE_FUNCTION_ID = 'ai_platform'
DIRECT_SCOPE_AGENT_ID = 'case-generation-direct-scope'
LEGACY_EXCLUDED_ENTRY_IDS = frozenset({'direct_scope', 'agent', 'manage'})
CATALOG_ID_PATTERN = re.compile(r'^[A-Za-z0-9_-]{1,128}$')
ALLOWED_ATTACHMENT_EXTENSIONS = frozenset({'.txt', '.md', '.markdown', '.json', '.docx'})
MAX_AGENT_ATTACHMENT_BYTES = 5 * 1024 * 1024
UNSAFE_FILENAME_RE = re.compile(r'[/\\\x00-\x1f\x7f]')


def agent_service_url() -> str:
    return os.getenv('AITC_AGENT_SERVICE_URL', '').rstrip('/')


def default_registry() -> dict[str, Any]:
    return {'version': 0, 'entries': {}}


def _normalize_registry(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return default_registry()
    entries = raw.get('entries')
    version = raw.get('version', 0)
    return {
        'version': version if isinstance(version, int) and version >= 0 else 0,
        'entries': copy.deepcopy(entries) if isinstance(entries, dict) else {},
    }


async def ensure_agent_registry_row() -> None:
    """Idempotently ensure the dedicated Config row exists so FOR UPDATE always locks a row."""
    async with get_async_db() as session:
        existing = await session.get(Config, AGENT_REGISTRY_CONFIG_KEY)
        if existing is not None:
            return
        session.add(
            Config(
                key=AGENT_REGISTRY_CONFIG_KEY,
                value=default_registry(),
                updated_at=int(time.time()),
            )
        )
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()


async def get_agent_registry(db: AsyncSession | None = None) -> dict[str, Any]:
    if db is not None:
        row = await db.get(Config, AGENT_REGISTRY_CONFIG_KEY)
        return _normalize_registry(row.value if row is not None else None)
    async with get_async_db() as session:
        row = await session.get(Config, AGENT_REGISTRY_CONFIG_KEY)
        return _normalize_registry(row.value if row is not None else None)


def parse_catalog_entries(raw_catalog: Any) -> list[dict[str, Any]]:
    if raw_catalog is None or raw_catalog == '':
        return []
    if isinstance(raw_catalog, str):
        try:
            parsed = json.loads(raw_catalog)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail='CATALOG 必须是合法的 JSON 数组',
            ) from exc
    elif isinstance(raw_catalog, list):
        parsed = raw_catalog
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='CATALOG 必须是数组',
        )
    if not isinstance(parsed, list):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='CATALOG 必须是数组',
        )
    seen: set[str] = set()
    clean: list[dict[str, Any]] = []
    for row in parsed:
        if not isinstance(row, dict):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail='CATALOG 条目格式无效',
            )
        entry_id = row.get('id')
        name = row.get('name')
        project_id = row.get('project_id')
        agent_id = row.get('agent_id')
        defaults = row.get('input_defaults', {})
        if (
            not isinstance(entry_id, str)
            or not CATALOG_ID_PATTERN.fullmatch(entry_id)
            or entry_id in seen
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(project_id, str)
            or not project_id.strip()
            or not isinstance(agent_id, str)
            or not agent_id.strip()
            or not isinstance(defaults, dict)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail='CATALOG 条目缺少有效 id、name、project_id 或 agent_id',
            )
        seen.add(entry_id)
        clean.append(
            {
                'id': entry_id,
                'name': name.strip(),
                'project_id': project_id.strip(),
                'agent_id': agent_id.strip(),
                'input_defaults': defaults,
            }
        )
    return clean


def compute_next_registry(
    current: dict[str, Any],
    function_id: str,
    catalog_entries: list[dict[str, Any]],
    now_ts: int,
) -> dict[str, Any]:
    """Validate immutable pipe bindings and return updated registry dict."""
    next_registry = _normalize_registry(current)
    entries = next_registry['entries']
    active_pipe_ids: set[str] = set()

    for row in catalog_entries:
        entry_id = row['id']
        # Legacy IDs such as direct_scope are explicitly excluded from v2 launcher registration.
        if entry_id in LEGACY_EXCLUDED_ENTRY_IDS:
            continue
        pipe_id = f'{function_id}.{entry_id}'
        active_pipe_ids.add(pipe_id)
        existing = entries.get(pipe_id)
        if existing is not None:
            if (
                existing.get('project_id') != row['project_id']
                or existing.get('agent_id') != row['agent_id']
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f'已发布的 Agent Pipe「{pipe_id}」禁止改绑项目或 Agent，请停用原条目或使用新 ID',
                )
            entries[pipe_id] = {
                **existing,
                'name': row['name'],
                'enabled': True,
                'updated_at': now_ts,
            }
        else:
            entries[pipe_id] = {
                'pipe_id': pipe_id,
                'function_id': function_id,
                'entry_id': entry_id,
                'project_id': row['project_id'],
                'agent_id': row['agent_id'],
                'name': row['name'],
                'enabled': True,
                'published_at': now_ts,
                'updated_at': now_ts,
            }

    for pipe_id, existing in list(entries.items()):
        if existing.get('function_id') == function_id and pipe_id not in active_pipe_ids:
            if existing.get('enabled', False):
                entries[pipe_id] = {**existing, 'enabled': False, 'updated_at': now_ts}

    next_registry['version'] = next_registry['version'] + 1
    return next_registry


async def _invalidate_model_caches(request: Request) -> None:
    try:
        if hasattr(request.app.state, 'MODELS'):
            request.app.state.MODELS = {}
        if hasattr(request.app.state, 'BASE_MODELS'):
            request.app.state.BASE_MODELS = None
        redis = getattr(request.app.state, 'redis', None)
        if redis is not None:
            from open_webui.utils.models import BASE_MODELS_CACHE_KEY

            await redis.delete(BASE_MODELS_CACHE_KEY)
    except Exception:
        log.debug('Skipping model cache invalidation error', exc_info=True)


async def publish_agent_valves_atomic(
    request: Request,
    function_id: str,
    valves_dict: dict[str, Any],
    user: Any,
    *,
    before_valves_write=None,
) -> dict[str, Any]:
    """Atomically lock Config registry row, validate bindings, and save Config + encrypted Valves.

    Uses a dedicated AsyncSession owned by this route so it never relies on
    DATABASE_ENABLE_SESSION_SHARING or Functions.update_function_valves_by_id().
    Any exception propagates and rolls back both Config and Function.valves before
    cache invalidation or event publication occurs.
    """
    catalog_entries = parse_catalog_entries(valves_dict.get('CATALOG'))
    await ensure_agent_registry_row()

    now_ts = int(time.time())
    async with get_async_db() as session:
        config_row = (
            await session.execute(
                select(Config)
                .where(Config.key == AGENT_REGISTRY_CONFIG_KEY)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if config_row is None:
            config_row = Config(
                key=AGENT_REGISTRY_CONFIG_KEY,
                value=default_registry(),
                updated_at=now_ts,
            )
            session.add(config_row)
            await session.flush()

        fn_row = (
            await session.execute(
                select(Function)
                .where(Function.id == function_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if fn_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f'Function {function_id} not found',
            )

        next_registry = compute_next_registry(config_row.value, function_id, catalog_entries, now_ts)
        config_row.value = next_registry
        config_row.updated_at = now_ts

        if before_valves_write is not None:
            before_valves_write(session, config_row, fn_row)

        fn_row.valves = encrypt_valves(valves_dict)
        fn_row.updated_at = now_ts
        await session.commit()

    await _invalidate_model_caches(request)
    await publish_event(
        request,
        EVENTS.FUNCTION_VALVES_UPDATED,
        actor=user,
        subject_id=function_id,
    )
    return valves_dict


async def fetch_user_agent_catalog(user_id: str) -> list[dict[str, Any]]:
    base_url = agent_service_url()
    if not base_url:
        return []
    try:
        headers = build_delegation_headers(user_id)
    except RuntimeError:
        return []
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
            response = await client.get(f'{base_url}/api/v1/agent-catalog', headers=headers)
    except httpx.HTTPError as exc:
        log.warning('Failed to fetch Agent Service catalog: %s', type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Agent Service 暂时不可用，请稍后重试',
        ) from None

    if response.status_code in {401, 403}:
        return []
    if not response.is_success:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='无法获取可用 Agent 目录，请稍后重试',
        )
    payload = response.json()
    items = payload.get('items') if isinstance(payload, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


async def get_visible_agent_entries(
    user_id: str,
    db: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    registry = await get_agent_registry(db=db)
    entries = registry.get('entries') or {}
    enabled_entries = [
        entry for entry in entries.values() if isinstance(entry, dict) and entry.get('enabled') is True
    ]
    if not enabled_entries:
        return []

    active_function_ids: set[str] = set()
    needed_fn_ids = {entry['function_id'] for entry in enabled_entries if entry.get('function_id')}
    if db is not None:
        rows = (
            await db.execute(
                select(Function.id).where(Function.id.in_(needed_fn_ids), Function.is_active.is_(True))
            )
        ).scalars().all()
        active_function_ids = set(rows)
    else:
        async with get_async_db() as session:
            rows = (
                await session.execute(
                    select(Function.id).where(Function.id.in_(needed_fn_ids), Function.is_active.is_(True))
                )
            ).scalars().all()
            active_function_ids = set(rows)

    enabled_entries = [
        entry for entry in enabled_entries if entry.get('function_id') in active_function_ids
    ]
    if not enabled_entries:
        return []

    catalog_items = await fetch_user_agent_catalog(user_id)
    by_pair = {
        (item.get('project_id'), item.get('agent_id')): item
        for item in catalog_items
        if item.get('project_id') and item.get('agent_id')
    }

    matched: list[tuple[dict[str, Any], dict[str, Any]]] = []
    agent_counts: dict[str, int] = {}
    for entry in enabled_entries:
        pair = (entry.get('project_id'), entry.get('agent_id'))
        catalog_item = by_pair.get(pair)
        if catalog_item is None:
            continue
        matched.append((entry, catalog_item))
        agent_id = entry['agent_id']
        agent_counts[agent_id] = agent_counts.get(agent_id, 0) + 1

    visible: list[dict[str, Any]] = []
    for entry, catalog_item in matched:
        agent_id = entry['agent_id']
        project_name = str(catalog_item.get('project_name') or entry['project_id'])
        base_name = str(entry.get('name') or catalog_item.get('display_name') or agent_id)
        display_title = (
            f'{base_name} · {project_name}'
            if agent_counts.get(agent_id, 0) > 1
            else base_name
        )
        visible.append(
            {
                'pipe_id': entry['pipe_id'],
                'entry_id': entry['entry_id'],
                'project_id': entry['project_id'],
                'project_name': project_name,
                'agent_id': agent_id,
                'name': base_name,
                'display_title': display_title,
                'capabilities': catalog_item.get('capabilities') or {},
                'configuration_ready': bool(catalog_item.get('configuration_ready', True)),
                'model_ready': bool(catalog_item.get('model_ready', True)),
            }
        )
    return visible


def is_registered_agent_pipe(model_id: object, registry: dict[str, Any]) -> bool:
    if not isinstance(model_id, str) or not model_id:
        return False
    entries = registry.get('entries') if isinstance(registry, dict) else None
    return isinstance(entries, dict) and model_id in entries


def is_enabled_agent_pipe(model_id: object, registry: dict[str, Any]) -> bool:
    if not is_registered_agent_pipe(model_id, registry):
        return False
    return bool(registry['entries'][model_id].get('enabled'))


def get_chat_agent_binding(chat_record: Any, registry: dict[str, Any]) -> dict[str, Any] | None:
    """Identify whether a chat is a v2 Agent chat (including retired/revoked ones).

    Legacy Pipe IDs like ai_platform.direct_scope are intentionally NOT recognized.
    """
    if chat_record is None:
        return None
    meta = getattr(chat_record, 'meta', None)
    if isinstance(meta, dict):
        binding = meta.get('agent_binding')
        if isinstance(binding, dict) and isinstance(binding.get('pipe_id'), str):
            pipe_id = binding['pipe_id']
            if not pipe_id.endswith('.direct_scope'):
                return binding

    chat_data = getattr(chat_record, 'chat', None)
    if isinstance(chat_data, dict):
        models = chat_data.get('models')
        if isinstance(models, list) and len(models) == 1 and is_registered_agent_pipe(models[0], registry):
            entry = registry['entries'][models[0]]
            return {
                'pipe_id': models[0],
                'project_id': entry.get('project_id', ''),
                'agent_id': entry.get('agent_id', ''),
                'name': entry.get('name', ''),
            }
    return None


def format_agent_chat_title(agent_name: str, now_dt: datetime | None = None) -> str:
    tz_name = os.getenv('AITC_AGENT_TITLE_TIMEZONE', 'Asia/Shanghai').strip() or 'Asia/Shanghai'
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=8))
    dt = (now_dt or datetime.now(tz)).astimezone(tz)
    clean_name = (agent_name or '测试用例生成').strip() or '测试用例生成'
    return f'{clean_name} · {dt.strftime("%Y-%m-%d %H:%M")}'


def validate_agent_attachment_filename(filename: str) -> tuple[str, str]:
    clean = os.path.basename((filename or '').strip())
    if not clean or len(clean) > 255 or UNSAFE_FILENAME_RE.search(clean) or '.' not in clean:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='附件文件名无效，仅支持 .txt、.md、.markdown、.json 和 .docx 文件',
        )
    suffix = '.' + clean.rpartition('.')[2].lower()
    if suffix not in ALLOWED_ATTACHMENT_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='附件格式不受支持，仅支持 .txt、.md、.markdown、.json 和 .docx',
        )
    return clean, suffix
