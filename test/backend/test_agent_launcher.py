"""End-to-end backend tests for Direct Scope sidebar launcher invariants.

Designed to run inside the built Open WebUI container with stdlib unittest
(works on both SQLite and PostgreSQL via DATABASE_URL).
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
import os
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers

from open_webui.internal.db import Base, async_engine, get_async_db
from open_webui.models.chats import ChatForm, ChatImportForm, ChatTitleIdResponse, Chats, ChatsImportForm
from open_webui.models.config import Config
from open_webui.models.files import Files
from open_webui.models.functions import Function
from open_webui.models.users import User
from open_webui.main import chat_completion as main_chat_completion
from open_webui.routers import agent_launcher as agent_launcher_router
from open_webui.routers import chats as chats_router
from open_webui.routers import configs as configs_router
from open_webui.utils import agent_delegation, agent_launcher, middleware
from open_webui.utils.valves import decrypt_valves


def _make_user(user_id: str = 'user-1', role: str = 'user') -> SimpleNamespace:
    return SimpleNamespace(
        id=user_id,
        name='Tester',
        email=f'{user_id}@example.com',
        role=role,
        info={},
        settings={},
    )


def _make_request(models: dict | None = None) -> SimpleNamespace:
    state = SimpleNamespace(
        MODELS=dict(models or {}),
        BASE_MODELS=['cached'],
        redis=None,
        config=SimpleNamespace(),
    )
    app = SimpleNamespace(state=state)
    return SimpleNamespace(app=app, state=SimpleNamespace(), headers={})


class AgentLauncherBackendTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        async with async_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        # Clean up rows from previous test methods for deterministic isolation.
        async with get_async_db() as session:
            from sqlalchemy import delete
            from open_webui.models.chats import Chat
            from open_webui.models.files import File as FileRow

            await session.execute(delete(Chat))
            await session.execute(delete(FileRow))
            await session.execute(delete(Function).where(Function.id == 'ai_platform'))
            await session.execute(delete(Config).where(Config.key == agent_launcher.AGENT_REGISTRY_CONFIG_KEY))
            await session.execute(delete(User).where(User.id.in_(['admin-1', 'user-1', 'user-att', 'user-chat', 'user-iso'])))
            now = int(time.time())
            for uid, role in (
                ('admin-1', 'admin'),
                ('user-1', 'user'),
                ('user-att', 'user'),
                ('user-chat', 'user'),
                ('user-iso', 'user'),
            ):
                session.add(
                    User(
                        id=uid,
                        name=uid,
                        email=f'{uid}@example.com',
                        role=role,
                        profile_image_url='',
                        last_active_at=now,
                        updated_at=now,
                        created_at=now,
                    )
                )
            await session.commit()

        await agent_launcher.ensure_agent_registry_row()

    async def _seed_pipe_function(self, *, is_active: bool = True, valves: dict | None = None) -> None:
        now = int(time.time())
        async with get_async_db() as session:
            fn = Function(
                id='ai_platform',
                user_id='admin-1',
                name='Agent Service',
                type='pipe',
                content='# stub pipe',
                meta={},
                valves=valves or {},
                is_active=is_active,
                is_global=False,
                updated_at=now,
                created_at=now,
            )
            session.add(fn)
            await session.commit()

    async def test_delegation_headers_and_key_group_isolation(self) -> None:
        env = {
            'AI_PLATFORM_SERVICE_KEY': 'svc-key-group-1',
            'AI_PLATFORM_DELEGATION_KEY': 'd' * 40,
            'FORWARD_USER_INFO_HEADER_JWT_SECRET': 'o' * 40,
            'AITC_AGENT_PROVIDER_KEY': 'provider-key-group-2',
        }
        with patch.dict(os.environ, env, clear=False):
            headers_a = agent_delegation.build_delegation_headers('u-alice')
            self.assertEqual(headers_a['X-Service-Key'], 'svc-key-group-1')
            token = headers_a['Authorization'].removeprefix('Bearer ')
            claims = jwt.decode(
                token,
                'd' * 40,
                algorithms=['HS256'],
                audience='ai-platform',
                issuer='open-webui',
            )
            self.assertEqual(claims['sub'], 'u-alice')
            self.assertEqual(claims['exp'] - claims['iat'], 45)
            self.assertTrue(claims['jti'])

        # Rotating group 2 (provider/auth) must not invalidate group 1 (delegation).
        with patch.dict(
            os.environ,
            {
                **env,
                'FORWARD_USER_INFO_HEADER_JWT_SECRET': 'x' * 40,
                'AITC_AGENT_PROVIDER_KEY': 'rotated-provider-key',
            },
            clear=False,
        ):
            headers_b = agent_delegation.build_delegation_headers('u-alice')
            self.assertEqual(headers_b['X-Service-Key'], 'svc-key-group-1')
            jwt.decode(
                headers_b['Authorization'].removeprefix('Bearer '),
                'd' * 40,
                algorithms=['HS256'],
                audience='ai-platform',
                issuer='open-webui',
            )

        # Short delegation key must fail closed.
        with patch.dict(
            os.environ,
            {'AI_PLATFORM_SERVICE_KEY': 'svc', 'AI_PLATFORM_DELEGATION_KEY': 'too-short'},
            clear=False,
        ):
            with self.assertRaises(RuntimeError):
                agent_delegation.build_delegation_headers('u-alice')

    async def test_registry_excludes_legacy_and_blocks_rebinding(self) -> None:
        now = 1700000000
        catalog = [
            {'id': 'case_gen', 'name': '测试用例生成', 'project_id': 'proj-1', 'agent_id': 'case-generation-direct-scope'},
            {'id': 'direct_scope', 'name': '旧直连', 'project_id': 'proj-1', 'agent_id': 'case-generation-direct-scope'},
            {'id': 'agent', 'name': '旧目录', 'project_id': 'proj-1', 'agent_id': 'case-generation-direct-scope'},
            {'id': 'manage', 'name': '旧管理', 'project_id': 'proj-1', 'agent_id': 'case-generation-direct-scope'},
        ]
        reg = agent_launcher.compute_next_registry(agent_launcher.default_registry(), 'ai_platform', catalog, now)
        self.assertEqual(list(reg['entries'].keys()), ['ai_platform.case_gen'])
        self.assertTrue(reg['entries']['ai_platform.case_gen']['enabled'])

        # Updating display name with same (project_id, agent_id) is allowed.
        reg2 = agent_launcher.compute_next_registry(
            reg,
            'ai_platform',
            [{'id': 'case_gen', 'name': '用例生成 V2', 'project_id': 'proj-1', 'agent_id': 'case-generation-direct-scope'}],
            now + 10,
        )
        self.assertEqual(reg2['entries']['ai_platform.case_gen']['name'], '用例生成 V2')
        self.assertEqual(reg2['entries']['ai_platform.case_gen']['published_at'], now)

        # Rebinding project_id or agent_id must raise 409.
        with self.assertRaises(HTTPException) as ctx:
            agent_launcher.compute_next_registry(
                reg2,
                'ai_platform',
                [{'id': 'case_gen', 'name': '用例生成 V2', 'project_id': 'proj-2', 'agent_id': 'case-generation-direct-scope'}],
                now + 20,
            )
        self.assertEqual(ctx.exception.status_code, 409)

        # Disabling retains entry so old chats remain recognized and rebinding stays blocked.
        reg3 = agent_launcher.compute_next_registry(reg2, 'ai_platform', [], now + 30)
        self.assertFalse(reg3['entries']['ai_platform.case_gen']['enabled'])
        with self.assertRaises(HTTPException) as ctx2:
            agent_launcher.compute_next_registry(
                reg3,
                'ai_platform',
                [{'id': 'case_gen', 'name': '复用旧ID', 'project_id': 'proj-2', 'agent_id': 'case-generation-direct-scope'}],
                now + 40,
            )
        self.assertEqual(ctx2.exception.status_code, 409)

        # Legacy direct_scope is never recognized as a v2 Agent chat.
        legacy_chat = SimpleNamespace(
            meta={'agent_binding': {'pipe_id': 'ai_platform.direct_scope', 'project_id': 'proj-1'}},
            chat={'models': ['ai_platform.direct_scope']},
        )
        self.assertIsNone(agent_launcher.get_chat_agent_binding(legacy_chat, reg3))

        # Retired v2 chat IS still recognized.
        retired_chat = SimpleNamespace(
            meta={'agent_binding': {'pipe_id': 'ai_platform.case_gen', 'project_id': 'proj-1', 'agent_id': 'case-generation-direct-scope'}},
            chat={'models': ['ai_platform.case_gen']},
        )
        binding = agent_launcher.get_chat_agent_binding(retired_chat, reg3)
        self.assertIsNotNone(binding)
        self.assertEqual(binding['pipe_id'], 'ai_platform.case_gen')

    async def test_atomic_publish_rollback_and_commit(self) -> None:
        await self._seed_pipe_function(valves={'URL': 'http://initial'})
        req = _make_request(models={'m1': {'id': 'm1'}})
        admin = _make_user('admin-1', role='admin')
        published_events: list[tuple] = []

        async def fake_publish_event(request, event_type, actor=None, subject_id=None, **kwargs):
            published_events.append((event_type, subject_id))

        valves_v1 = {
            'URL': 'http://ai-platform:8088/api/v1',
            'CATALOG': json.dumps(
                [{'id': 'case_gen', 'name': '测试用例生成', 'project_id': 'proj-1', 'agent_id': 'case-generation-direct-scope'}]
            ),
        }

        # 1. Fault injection before valves write: BOTH Config and Function.valves must roll back.
        def boom(_session, _cfg, _fn):
            raise RuntimeError('simulated valves write failure')

        with patch.object(agent_launcher, 'publish_event', side_effect=fake_publish_event):
            with self.assertRaises(RuntimeError):
                await agent_launcher.publish_agent_valves_atomic(
                    req, 'ai_platform', valves_v1, admin, before_valves_write=boom
                )

        reg_after_fail = await agent_launcher.get_agent_registry()
        self.assertEqual(reg_after_fail['version'], 0)
        self.assertEqual(reg_after_fail['entries'], {})
        self.assertEqual(req.app.state.MODELS, {'m1': {'id': 'm1'}})  # Cache untouched
        self.assertEqual(published_events, [])  # Event not published
        async with get_async_db() as session:
            fn = await session.get(Function, 'ai_platform')
            self.assertEqual(fn.valves, {'URL': 'http://initial'})

        # 2. Clean commit writes Config + encrypted Function.valves, then invalidates cache & emits event.
        with patch.object(agent_launcher, 'publish_event', side_effect=fake_publish_event):
            result = await agent_launcher.publish_agent_valves_atomic(req, 'ai_platform', valves_v1, admin)
        self.assertEqual(result['URL'], 'http://ai-platform:8088/api/v1')
        reg_after_ok = await agent_launcher.get_agent_registry()
        self.assertEqual(reg_after_ok['version'], 1)
        self.assertIn('ai_platform.case_gen', reg_after_ok['entries'])
        self.assertEqual(req.app.state.MODELS, {})  # Cache invalidated
        self.assertIsNone(req.app.state.BASE_MODELS)
        self.assertEqual(len(published_events), 1)
        async with get_async_db() as session:
            fn = await session.get(Function, 'ai_platform')
            decrypted = decrypt_valves(fn.valves)
            self.assertEqual(decrypted['URL'], 'http://ai-platform:8088/api/v1')

    async def test_concurrent_publish_row_lock_prevents_rebind(self) -> None:
        if async_engine.dialect.name != 'postgresql':
            self.skipTest('Row-level FOR UPDATE concurrency test runs against PostgreSQL')

        await self._seed_pipe_function()
        admin = _make_user('admin-1', role='admin')

        valves_a = {
            'URL': 'http://ai-platform:8088/api/v1',
            'CATALOG': json.dumps(
                [{'id': 'race_pipe', 'name': '竞态入口A', 'project_id': 'proj-a', 'agent_id': 'case-generation-direct-scope'}]
            ),
        }
        valves_b = {
            'URL': 'http://ai-platform:8088/api/v1',
            'CATALOG': json.dumps(
                [{'id': 'race_pipe', 'name': '竞态入口B', 'project_id': 'proj-b', 'agent_id': 'case-generation-direct-scope'}]
            ),
        }

        with patch.object(agent_launcher, 'publish_event', new=AsyncMock()):
            outcomes = await asyncio.gather(
                agent_launcher.publish_agent_valves_atomic(_make_request(), 'ai_platform', valves_a, admin),
                agent_launcher.publish_agent_valves_atomic(_make_request(), 'ai_platform', valves_b, admin),
                return_exceptions=True,
            )

        successes = [o for o in outcomes if isinstance(o, dict)]
        conflicts = [o for o in outcomes if isinstance(o, HTTPException) and o.status_code == 409]
        self.assertEqual(len(successes), 1, f'Expected 1 winner, got {outcomes}')
        self.assertEqual(len(conflicts), 1, f'Expected 1 409 conflict, got {outcomes}')

        winner_catalog = json.loads(successes[0]['CATALOG'])
        reg = await agent_launcher.get_agent_registry()
        self.assertEqual(reg['entries']['ai_platform.race_pipe']['project_id'], winner_catalog[0]['project_id'])

    async def test_visible_catalog_multi_project_disambiguation(self) -> None:
        await self._seed_pipe_function(is_active=True)
        admin = _make_user('admin-1', role='admin')
        valves = {
            'URL': 'http://ai-platform:8088/api/v1',
            'CATALOG': json.dumps([
                {'id': 'case_gen_a', 'name': '测试用例生成', 'project_id': 'proj-a', 'agent_id': 'case-generation-direct-scope'},
                {'id': 'case_gen_b', 'name': '测试用例生成', 'project_id': 'proj-b', 'agent_id': 'case-generation-direct-scope'},
            ]),
        }
        with patch.object(agent_launcher, 'publish_event', new=AsyncMock()):
            await agent_launcher.publish_agent_valves_atomic(_make_request(), 'ai_platform', valves, admin)

        # User authorized in BOTH projects -> display_title includes project_name.
        dual_catalog = [
            {
                'project_id': 'proj-a',
                'project_name': '支付中心',
                'agent_id': 'case-generation-direct-scope',
                'display_name': '测试用例生成',
                'capabilities': {'attachments': True},
                'configuration_ready': True,
                'model_ready': True,
            },
            {
                'project_id': 'proj-b',
                'project_name': '风控引擎',
                'agent_id': 'case-generation-direct-scope',
                'display_name': '测试用例生成',
                'capabilities': {'attachments': True},
                'configuration_ready': True,
                'model_ready': False,
            },
        ]
        with patch.object(agent_launcher, 'fetch_user_agent_catalog', new=AsyncMock(return_value=dual_catalog)):
            visible = await agent_launcher.get_visible_agent_entries('user-1')
        self.assertEqual(len(visible), 2)
        titles = {item['pipe_id']: item['display_title'] for item in visible}
        self.assertEqual(titles['ai_platform.case_gen_a'], '测试用例生成 · 支付中心')
        self.assertEqual(titles['ai_platform.case_gen_b'], '测试用例生成 · 风控引擎')

        # User authorized in ONLY 1 project -> display_title stays clean without redundant suffix.
        with patch.object(agent_launcher, 'fetch_user_agent_catalog', new=AsyncMock(return_value=dual_catalog[:1])):
            visible_single = await agent_launcher.get_visible_agent_entries('user-2')
        self.assertEqual(len(visible_single), 1)
        self.assertEqual(visible_single[0]['display_title'], '测试用例生成')

    async def test_configs_export_import_strip_registry_key(self) -> None:
        await self._seed_pipe_function()
        with patch.object(agent_launcher, 'publish_event', new=AsyncMock()):
            await agent_launcher.publish_agent_valves_atomic(
                _make_request(),
                'ai_platform',
                {
                    'CATALOG': json.dumps(
                        [{'id': 'case_gen', 'name': '测试用例生成', 'project_id': 'proj-1', 'agent_id': 'case-generation-direct-scope'}]
                    )
                },
                _make_user('admin-1', role='admin'),
            )

        exported = await configs_router.export_config(user=_make_user('admin-1', role='admin'))
        self.assertNotIn(agent_launcher.AGENT_REGISTRY_CONFIG_KEY, exported)

        # Attempt to overwrite agent_launcher.registry via import_config must be stripped.
        tampered = {
            agent_launcher.AGENT_REGISTRY_CONFIG_KEY: {'version': 999, 'entries': {}},
        }
        with patch.object(configs_router, 'publish_event', new=AsyncMock()):
            returned = await configs_router.import_config(
                request=_make_request(),
                form_data=configs_router.ImportConfigForm(config=tampered),
                user=_make_user('admin-1', role='admin'),
            )
            self.assertNotIn(agent_launcher.AGENT_REGISTRY_CONFIG_KEY, returned)

        # Verify persisted registry in DB was untouched.
        reg = await agent_launcher.get_agent_registry()
        self.assertEqual(reg['version'], 1)
        self.assertIn('ai_platform.case_gen', reg['entries'])

    async def test_dedicated_attachment_upload_enforces_rules_without_extraction(self) -> None:
        user = _make_user('user-att')

        def make_upload(filename: str, payload: bytes, content_type: str = 'text/markdown') -> UploadFile:
            return UploadFile(
                file=io.BytesIO(payload),
                filename=filename,
                headers=Headers({'content-type': content_type}),
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            def fake_storage_upload(file_obj, storage_name, _tags):
                dest = os.path.join(tmpdir, os.path.basename(storage_name))
                data = file_obj.read()
                with open(dest, 'wb') as f:
                    f.write(data)
                return data, dest

            async with get_async_db() as session:
                with patch.object(agent_launcher_router.Storage, 'upload_file', side_effect=fake_storage_upload):
                    # Valid .md file -> succeeds with data={} and agent_attachment=True
                    saved = await agent_launcher_router.upload_agent_attachment(
                        file=make_upload('prd.md', b'# Requirement\nLogin flow'),
                        user=user,
                        db=session,
                    )
                    self.assertEqual(saved.filename, 'prd.md')
                    self.assertEqual(saved.data, {})
                    self.assertTrue(saved.meta.get('agent_attachment'))
                    self.assertEqual(saved.meta.get('size'), len(b'# Requirement\nLogin flow'))

                    # Empty file -> 422
                    with self.assertRaises(HTTPException) as ctx_empty:
                        await agent_launcher_router.upload_agent_attachment(
                            file=make_upload('empty.md', b''),
                            user=user,
                            db=session,
                        )
                    self.assertEqual(ctx_empty.exception.status_code, 422)

                    # Oversized (> 5 MiB) -> 413
                    with self.assertRaises(HTTPException) as ctx_big:
                        await agent_launcher_router.upload_agent_attachment(
                            file=make_upload('huge.txt', b'x' * (5 * 1024 * 1024 + 1)),
                            user=user,
                            db=session,
                        )
                    self.assertEqual(ctx_big.exception.status_code, 413)

                    # Disallowed extension -> 422
                    with self.assertRaises(HTTPException) as ctx_ext:
                        await agent_launcher_router.upload_agent_attachment(
                            file=make_upload('spec.pdf', b'%PDF-1.4'),
                            user=user,
                            db=session,
                        )
                    self.assertEqual(ctx_ext.exception.status_code, 422)

    async def test_chat_binding_lock_and_lifecycle_restrictions(self) -> None:
        await self._seed_pipe_function(is_active=True)
        admin = _make_user('admin-1', role='admin')
        user = _make_user('user-chat', role='user')
        valves = {
            'CATALOG': json.dumps(
                [{'id': 'case_gen', 'name': '测试用例生成', 'project_id': 'proj-1', 'agent_id': 'case-generation-direct-scope'}]
            )
        }
        with patch.object(agent_launcher, 'publish_event', new=AsyncMock()):
            await agent_launcher.publish_agent_valves_atomic(_make_request(), 'ai_platform', valves, admin)

        visible_stub = [
            {
                'pipe_id': 'ai_platform.case_gen',
                'entry_id': 'case_gen',
                'project_id': 'proj-1',
                'project_name': '测试项目',
                'agent_id': 'case-generation-direct-scope',
                'name': '测试用例生成',
                'display_title': '测试用例生成',
                'capabilities': {'attachments': True},
                'configuration_ready': True,
                'model_ready': True,
            }
        ]

        req = _make_request()
        with patch.object(agent_launcher, 'get_visible_agent_entries', new=AsyncMock(return_value=visible_stub)), patch.object(
            chats_router, 'publish_event', new=AsyncMock()
        ), patch.object(chats_router, 'has_permission', new=AsyncMock(return_value=True)), patch.object(
            chats_router, 'require_chat_import_permission', new=AsyncMock()
        ):
            async with get_async_db() as session:
                # 1. Mixed models on POST /new rejected with 400
                with self.assertRaises(HTTPException) as ctx_mix:
                    await chats_router.create_new_chat(
                        request=req,
                        form_data=ChatForm(chat={'models': ['ai_platform.case_gen', 'gpt-4o'], 'history': {'messages': {}, 'currentId': None}}),
                        user=user,
                        db=session,
                    )
                self.assertEqual(ctx_mix.exception.status_code, 400)

                # 2. Valid Agent chat creation writes server-side title & agent_binding
                created = await chats_router.create_new_chat(
                    request=req,
                    form_data=ChatForm(
                        chat={'models': ['ai_platform.case_gen'], 'title': 'Client Spoof', 'history': {'messages': {}, 'currentId': None}},
                        folder_id='folder-ignored',
                    ),
                    user=user,
                    db=session,
                )
                self.assertTrue(created.title.startswith('测试用例生成 · '))
                self.assertIsNone(created.folder_id)
                self.assertEqual(created.meta['agent_binding']['pipe_id'], 'ai_platform.case_gen')

                # 3. Chat list enrichment includes agent_binding
                enriched = await chats_router.add_active_state_to_chat_list(
                    req,
                    [
                        ChatTitleIdResponse(
                            id=created.id,
                            title=created.title,
                            updated_at=created.updated_at,
                            created_at=created.created_at,
                        )
                    ],
                )
                self.assertEqual(enriched[0].agent_binding['pipe_id'], 'ai_platform.case_gen')

                # 4. Switching model on POST /{id} blocked with 409
                with self.assertRaises(HTTPException) as ctx_switch:
                    await chats_router.update_chat_by_id(
                        request=req,
                        id=created.id,
                        form_data=ChatForm(chat={'models': ['gpt-4o']}),
                        user=user,
                        db=session,
                    )
                self.assertEqual(ctx_switch.exception.status_code, 409)

                # 5. Seed a submitted user message, then verify editing its content is blocked with 409
                await Chats.update_chat_by_id(
                    created.id,
                    {
                        'models': ['ai_platform.case_gen'],
                        'history': {
                            'currentId': 'u-1',
                            'messages': {
                                'u-1': {'id': 'u-1', 'role': 'user', 'content': 'Original requirement', 'parentId': None, 'childrenIds': []}
                            },
                        },
                    },
                    db=session,
                )
                with self.assertRaises(HTTPException) as ctx_edit:
                    await chats_router.update_chat_by_id(
                        request=req,
                        id=created.id,
                        form_data=ChatForm(
                            chat={
                                'models': ['ai_platform.case_gen'],
                                'history': {
                                    'currentId': 'u-1',
                                    'messages': {
                                        'u-1': {'id': 'u-1', 'role': 'user', 'content': 'Tampered requirement', 'parentId': None, 'childrenIds': []}
                                    },
                                },
                            }
                        ),
                        user=user,
                        db=session,
                    )
                self.assertEqual(ctx_edit.exception.status_code, 409)

                # 6. Fork, clone, share, compact, and import are all blocked on Agent chats
                with self.assertRaises(HTTPException) as ctx_fork:
                    await chats_router.fork_chat_by_id(
                        request=req,
                        id=created.id,
                        form_data=chats_router.ForkForm(message_id='u-1'),
                        user=user,
                        db=session,
                    )
                self.assertEqual(ctx_fork.exception.status_code, 409)

                with self.assertRaises(HTTPException) as ctx_clone:
                    await chats_router.clone_chat_by_id(
                        request=req,
                        id=created.id,
                        form_data=chats_router.CloneForm(title='Copy'),
                        user=user,
                        db=session,
                    )
                self.assertEqual(ctx_clone.exception.status_code, 409)

                with self.assertRaises(HTTPException) as ctx_share:
                    await chats_router.share_chat_by_id(request=req, id=created.id, user=user, db=session)
                self.assertEqual(ctx_share.exception.status_code, 409)

                with self.assertRaises(HTTPException) as ctx_compact:
                    await chats_router.compact_chat_by_id(
                        request=req,
                        id=created.id,
                        form_data=chats_router.CompactChatForm(),
                        user=user,
                        db=session,
                    )
                self.assertEqual(ctx_compact.exception.status_code, 409)

                with self.assertRaises(HTTPException) as ctx_import:
                    await chats_router.import_chats(
                        request=req,
                        form_data=ChatsImportForm(
                            chats=[
                                ChatImportForm(
                                    chat={'models': ['ai_platform.case_gen'], 'title': 'Imported'},
                                    meta={},
                                )
                            ]
                        ),
                        user=user,
                        db=session,
                    )
                self.assertEqual(ctx_import.exception.status_code, 400)

                # 7. Converting a normal chat into an Agent chat is blocked with 409
                normal_chat = await chats_router.create_new_chat(
                    request=req,
                    form_data=ChatForm(chat={'models': ['gpt-4o'], 'title': 'Normal', 'history': {'messages': {}, 'currentId': None}}),
                    user=user,
                    db=session,
                )
                with self.assertRaises(HTTPException) as ctx_convert:
                    await chats_router.update_chat_by_id(
                        request=req,
                        id=normal_chat.id,
                        form_data=ChatForm(chat={'models': ['ai_platform.case_gen']}),
                        user=user,
                        db=session,
                    )
                self.assertEqual(ctx_convert.exception.status_code, 409)

    async def test_middleware_preprocessing_isolation_and_attachment_gate(self) -> None:
        user = _make_user('user-iso')
        req = _make_request()
        req.app.state.config = SimpleNamespace(
            ENABLE_DIRECT_CONNECTIONS=False,
            ENABLE_AUTOCOMPLETE_GENERATION=False,
        )

        # Create a valid agent attachment record
        with tempfile.TemporaryDirectory() as tmpdir:
            def fake_storage_upload(file_obj, storage_name, _tags):
                dest = os.path.join(tmpdir, os.path.basename(storage_name))
                data = file_obj.read()
                with open(dest, 'wb') as f:
                    f.write(data)
                return data, dest

            async with get_async_db() as session:
                with patch.object(agent_launcher_router.Storage, 'upload_file', side_effect=fake_storage_upload):
                    saved_file = await agent_launcher_router.upload_agent_attachment(
                        file=UploadFile(
                            file=io.BytesIO(b'# Spec\nDetails'),
                            filename='spec.md',
                            headers=Headers({'content-type': 'text/markdown'}),
                        ),
                        user=user,
                        db=session,
                    )

        # Verify process_chat_payload skips filters/RAG/tools/memory and loads pure DB messages
        form_data = {
            'model': 'ai_platform.case_gen',
            'tool_ids': ['some_tool'],
            'features': {'web_search': True, 'memory': True},
            'folder_id': 'some-folder',
        }
        metadata = {
            'agent_launcher': True,
            'chat_id': 'chat-iso-1',
            'user_message_id': 'u-msg-1',
            'user_message': {
                'id': 'u-msg-1',
                'role': 'user',
                'content': 'Generate cases',
                'files': [{'type': 'file', 'id': saved_file.id}],
            },
            'files': [{'type': 'file', 'id': saved_file.id}],
            'filter_ids': ['some_filter'],
        }

        with patch.object(
            middleware,
            'load_messages_from_db',
            new=AsyncMock(return_value=[{'role': 'user', 'content': 'Generate cases'}]),
        ), patch.object(middleware, 'process_filter_functions', new=AsyncMock()) as filter_mock:
            out_form, out_meta, events, early_stop = await middleware.process_chat_payload(
                req, form_data, user, metadata, {'id': 'ai_platform.case_gen'}
            )
            filter_mock.assert_not_awaited()
            self.assertFalse(early_stop)
            self.assertEqual(events, [])
            self.assertEqual(out_meta['tools'], {})
            self.assertFalse(out_meta['include_file_context'])
            self.assertEqual(out_form['messages'], [{'role': 'user', 'content': 'Generate cases'}])
            self.assertNotIn('tool_ids', out_form)
            self.assertNotIn('features', out_form)
            self.assertNotIn('folder_id', out_form)

        # Reject >1 attachments in Agent payload
        bad_meta = copy.deepcopy(metadata)
        bad_meta['user_message']['files'] = [
            {'type': 'file', 'id': saved_file.id},
            {'type': 'file', 'id': saved_file.id},
        ]
        with self.assertRaises(HTTPException) as ctx_multi:
            await middleware.process_chat_payload(
                req, {'model': 'ai_platform.case_gen'}, user, bad_meta, {'id': 'ai_platform.case_gen'}
            )
        self.assertEqual(ctx_multi.exception.status_code, 400)

        # Verify background_tasks_handler and outlet_filter_handler short-circuit immediately
        bg_ctx = {'metadata': {'agent_launcher': True}, 'tasks': {'title_generation': True}}
        await middleware.background_tasks_handler(bg_ctx)
        await middleware.outlet_filter_handler(
            {
                'metadata': {'agent_launcher': True},
                'request': req,
                'model': {'id': 'ai_platform.case_gen'},
                'user': user,
                'event_emitter': None,
                'event_caller': None,
            }
        )

    async def test_chat_completion_agent_gate_blocks_misrouting_and_branching(self) -> None:
        await self._seed_pipe_function(is_active=True)
        admin = _make_user('admin-1', role='admin')
        user = _make_user('user-chat', role='user')
        valves = {
            'CATALOG': json.dumps(
                [{'id': 'case_gen', 'name': '测试用例生成', 'project_id': 'proj-1', 'agent_id': 'case-generation-direct-scope'}]
            )
        }
        with patch.object(agent_launcher, 'publish_event', new=AsyncMock()):
            await agent_launcher.publish_agent_valves_atomic(_make_request(), 'ai_platform', valves, admin)

        visible_stub = [
            {
                'pipe_id': 'ai_platform.case_gen',
                'entry_id': 'case_gen',
                'project_id': 'proj-1',
                'project_name': '测试项目',
                'agent_id': 'case-generation-direct-scope',
                'name': '测试用例生成',
                'display_title': '测试用例生成',
                'capabilities': {'attachments': True},
                'configuration_ready': True,
                'model_ready': True,
            }
        ]
        req = _make_request(
            models={
                'ai_platform.case_gen': {'id': 'ai_platform.case_gen', 'name': '测试用例生成', 'agent_launcher': True},
                'gpt-4o': {'id': 'gpt-4o', 'name': 'GPT-4o'},
            }
        )
        with patch.object(agent_launcher, 'get_visible_agent_entries', new=AsyncMock(return_value=visible_stub)), patch.object(
            chats_router, 'publish_event', new=AsyncMock()
        ):
            async with get_async_db() as session:
                agent_chat = await chats_router.create_new_chat(
                    request=req,
                    form_data=ChatForm(chat={'models': ['ai_platform.case_gen'], 'history': {'messages': {}, 'currentId': None}}),
                    user=user,
                    db=session,
                )
                normal_chat = await chats_router.create_new_chat(
                    request=req,
                    form_data=ChatForm(chat={'models': ['gpt-4o'], 'history': {'messages': {}, 'currentId': None}}),
                    user=user,
                    db=session,
                )
                await Chats.update_chat_by_id(
                    agent_chat.id,
                    {
                        'models': ['ai_platform.case_gen'],
                        'history': {
                            'currentId': 'a-1',
                            'messages': {
                                'u-1': {'id': 'u-1', 'role': 'user', 'content': 'Req 1', 'parentId': None, 'childrenIds': ['a-1']},
                                'a-1': {'id': 'a-1', 'role': 'assistant', 'content': 'Pending', 'parentId': 'u-1', 'childrenIds': []},
                            },
                        },
                    },
                    db=session,
                )

            # 1. Missing chat_id -> 409
            with self.assertRaises(HTTPException) as ctx1:
                await main_chat_completion(
                    req,
                    {'model': 'ai_platform.case_gen', 'messages': [{'role': 'user', 'content': 'Hi'}]},
                    user=user,
                )
            self.assertEqual(ctx1.exception.status_code, 409)

            # 2. Normal chat calling Agent Pipe -> 409
            with self.assertRaises(HTTPException) as ctx2:
                await main_chat_completion(
                    req,
                    {'model': 'ai_platform.case_gen', 'chat_id': normal_chat.id},
                    user=user,
                )
            self.assertEqual(ctx2.exception.status_code, 409)

            # 3. Agent chat calling ordinary model -> 409
            with self.assertRaises(HTTPException) as ctx3:
                await main_chat_completion(
                    req,
                    {'model': 'gpt-4o', 'chat_id': agent_chat.id},
                    user=user,
                )
            self.assertEqual(ctx3.exception.status_code, 409)

            # 4. Regeneration prompt in Agent chat -> 409
            with self.assertRaises(HTTPException) as ctx4:
                await main_chat_completion(
                    req,
                    {'model': 'ai_platform.case_gen', 'chat_id': agent_chat.id, 'regeneration_prompt': 'try again'},
                    user=user,
                )
            self.assertEqual(ctx4.exception.status_code, 409)

            # 5. Non-retry assistant_message_id (continue/regenerate) -> 409
            with self.assertRaises(HTTPException) as ctx5:
                await main_chat_completion(
                    req,
                    {'model': 'ai_platform.case_gen', 'chat_id': agent_chat.id, 'assistant_message_id': 'a-1'},
                    user=user,
                )
            self.assertEqual(ctx5.exception.status_code, 409)

            # 6. Branching user message (sibling root) -> 409
            with self.assertRaises(HTTPException) as ctx6:
                await main_chat_completion(
                    req,
                    {
                        'model': 'ai_platform.case_gen',
                        'chat_id': agent_chat.id,
                        'user_message': {'id': 'u-branch', 'role': 'user', 'parentId': None, 'content': 'Edited'},
                    },
                    user=user,
                )
            self.assertEqual(ctx6.exception.status_code, 409)

            # 7. Revoked/unauthorized user -> 403
            with patch.object(agent_launcher, 'get_visible_agent_entries', new=AsyncMock(return_value=[])):
                with self.assertRaises(HTTPException) as ctx7:
                    await main_chat_completion(
                        req,
                        {'model': 'ai_platform.case_gen', 'chat_id': agent_chat.id},
                        user=user,
                    )
                self.assertEqual(ctx7.exception.status_code, 403)

    async def test_format_agent_chat_title_shanghai_timezone(self) -> None:
        utc_dt = datetime(2026, 12, 18, 3, 30, tzinfo=timezone.utc)
        with patch.dict(os.environ, {'AITC_AGENT_TITLE_TIMEZONE': 'Asia/Shanghai'}, clear=False):
            title = agent_launcher.format_agent_chat_title('测试用例生成', now_dt=utc_dt)
        self.assertEqual(title, '测试用例生成 · 2026-12-18 11:30')


if __name__ == '__main__':
    unittest.main()
