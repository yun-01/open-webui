"""Endpoints for Direct Scope sidebar launcher catalog, dedicated attachment upload, and run lookup."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import io
import logging
import uuid

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from open_webui.internal.db import get_async_session
from open_webui.models.chats import Chats
from open_webui.models.files import FileForm, FileModel, Files
from open_webui.storage.provider import Storage
from open_webui.utils.agent_delegation import build_delegation_headers
from open_webui.utils.agent_launcher import (
    MAX_AGENT_ATTACHMENT_BYTES,
    agent_service_url,
    get_visible_agent_entries,
    validate_agent_attachment_filename,
)
from open_webui.utils.auth import get_verified_user

log = logging.getLogger(__name__)
router = APIRouter()


@router.get('/catalog')
async def get_launcher_catalog(
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    items = await get_visible_agent_entries(user.id, db=db)
    return {'items': items}


@router.post('/attachments', response_model=FileModel)
async def upload_agent_attachment(
    file: UploadFile = File(...),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Upload a single Agent attachment strictly with process=false (no text extraction or embeddings)."""
    safe_name, suffix = validate_agent_attachment_filename(file.filename or '')
    buf = bytearray()
    while True:
        chunk = await file.read(65536)
        if not chunk:
            break
        if len(buf) + len(chunk) > MAX_AGENT_ATTACHMENT_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail='附件大小超过 5 MiB 上限，请缩小后重试',
            )
        buf.extend(chunk)

    if not buf:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='附件为空，请上传包含需求内容的非空文件',
        )

    raw_bytes = bytes(buf)
    file_id = str(uuid.uuid4())
    storage_name = f'{file_id}_{safe_name}'
    tags = {
        'OpenWebUI-User-Email': user.email,
        'OpenWebUI-User-Id': user.id,
        'OpenWebUI-User-Name': user.name,
        'OpenWebUI-File-Id': file_id,
    }
    try:
        _, file_path = await asyncio.to_thread(Storage.upload_file, io.BytesIO(raw_bytes), storage_name, tags)
    except OSError as exc:
        if exc.errno != errno.ENAMETOOLONG:
            log.exception('Failed to store agent attachment: %s', exc)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail='附件存储失败，请稍后重试',
            ) from None
        fallback_name = f'{file_id}{suffix}'
        _, file_path = await asyncio.to_thread(Storage.upload_file, io.BytesIO(raw_bytes), fallback_name, tags)

    file_hash = hashlib.sha256(raw_bytes).hexdigest()
    content_type = file.content_type if isinstance(file.content_type, str) else 'application/octet-stream'

    file_item = await Files.insert_new_file(
        user.id,
        FileForm(
            id=file_id,
            filename=safe_name,
            path=file_path,
            data={},
            meta={
                'name': safe_name,
                'content_type': content_type,
                'size': len(raw_bytes),
                'file_hash': file_hash,
                'agent_attachment': True,
                'data': {'agent_attachment': True},
            },
        ),
        db=db,
    )
    if file_item is None:
        await asyncio.to_thread(Storage.delete_file, file_path)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail='附件记录保存失败，请稍后重试',
        )
    return file_item


@router.get('/runs/by-message')
async def get_agent_run_by_message(
    chat_id: str = Query(..., min_length=1, max_length=200),
    message_id: str = Query(..., min_length=1, max_length=200),
    user=Depends(get_verified_user),
    db: AsyncSession = Depends(get_async_session),
):
    """Look up the existing Agent Service run mapped to a user's saved chat message."""
    chat = await Chats.get_chat_by_id_and_user_id(chat_id, user.id, db=db)
    if chat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='会话不存在或无权访问')

    base_url = agent_service_url()
    if not base_url:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail='Agent Service 未配置')
    try:
        headers = build_delegation_headers(user.id)
    except RuntimeError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail='Agent 委托密钥未配置') from None

    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
            result = await client.get(
                f'{base_url}/api/v1/bridge/runs',
                params={'chat_id': chat_id, 'message_id': message_id},
                headers=headers,
            )
    except httpx.HTTPError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail='Agent Service 暂时不可用') from None

    return Response(
        content=result.content,
        status_code=result.status_code,
        media_type='application/json',
        headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'},
    )
