import { writable, type Writable } from 'svelte/store';
import type { AgentCatalogEntry } from '$lib/apis/agentLauncher';

export type AgentBinding = {
	pipe_id: string;
	project_id?: string;
	agent_id?: string;
	name?: string;
};

export const AGENT_ATTACHMENT_MAX_BYTES = 5 * 1024 * 1024;
export const AGENT_ATTACHMENT_EXTENSIONS = ['.txt', '.md', '.markdown', '.json', '.docx'] as const;
export const AGENT_ATTACHMENT_ACCEPT = AGENT_ATTACHMENT_EXTENSIONS.join(',');
export const LEGACY_DIRECT_SCOPE_TOOL_ID = 'direct_scope_tool';

export const agentCatalog: Writable<AgentCatalogEntry[]> = writable([]);
export const agentCatalogLoaded: Writable<boolean> = writable(false);

type ModelLike = { id?: string; name?: string; agent_launcher?: boolean } | string | null | undefined;
type ChatLike = {
	agent_binding?: AgentBinding | null;
	meta?: { agent_binding?: AgentBinding | null } | null;
	chat?: { models?: unknown } | null;
	models?: unknown;
} | null | undefined;

export const isAgentLauncherModel = (
	model: ModelLike,
	catalog: AgentCatalogEntry[] = []
): boolean => {
	if (!model) return false;
	if (typeof model === 'object' && model.agent_launcher === true) return true;
	const id = typeof model === 'string' ? model : model.id;
	if (typeof id !== 'string' || !id) return false;
	return catalog.some((entry) => entry.pipe_id === id);
};

export const isDirectScopeLegacyPipeId = (id: unknown): boolean =>
	id === 'ai_platform.direct_scope';

export const getAgentBindingFromChat = (
	chat: ChatLike,
	catalog: AgentCatalogEntry[] = [],
	models: ModelLike[] = []
): AgentBinding | null => {
	if (!chat || typeof chat !== 'object') return null;

	const directBinding = chat.agent_binding ?? chat.meta?.agent_binding;
	if (
		directBinding &&
		typeof directBinding === 'object' &&
		typeof directBinding.pipe_id === 'string' &&
		directBinding.pipe_id &&
		!isDirectScopeLegacyPipeId(directBinding.pipe_id)
	) {
		return directBinding as AgentBinding;
	}

	const chatModels = chat.chat?.models ?? chat.models;
	if (Array.isArray(chatModels) && chatModels.length === 1 && typeof chatModels[0] === 'string') {
		const pipeId = chatModels[0];
		if (isDirectScopeLegacyPipeId(pipeId)) return null;
		const matchedEntry = catalog.find((entry) => entry.pipe_id === pipeId);
		if (matchedEntry) {
			return {
				pipe_id: matchedEntry.pipe_id,
				project_id: matchedEntry.project_id,
				agent_id: matchedEntry.agent_id,
				name: matchedEntry.name
			};
		}
		const matchedModel = models.find(
			(m): m is { id?: string; name?: string; agent_launcher?: boolean } =>
				typeof m === 'object' && m !== null && m.id === pipeId && m.agent_launcher === true
		);
		if (matchedModel) {
			return { pipe_id: pipeId, name: matchedModel.name };
		}
	}

	return null;
};

export const isAgentChatRecord = (
	chat: ChatLike,
	catalog: AgentCatalogEntry[] = [],
	models: ModelLike[] = []
): boolean => getAgentBindingFromChat(chat, catalog, models) !== null;

export const validateAgentAttachmentClient = (
	incoming: FileList | File[],
	existingCount: number
): { ok: true; file: File } | { ok: false; error: string } => {
	const files = Array.from(incoming || []);
	if (files.length === 0) {
		return { ok: false, error: '请选择需要上传的需求文件' };
	}
	if (files.length > 1 || existingCount >= 1) {
		return { ok: false, error: '每次任务最多只能附带一个需求文件，请先移除已有附件再更换' };
	}
	const file = files[0];
	const name = (file.name || '').trim();
	const dotIndex = name.lastIndexOf('.');
	const ext = dotIndex > 0 ? name.slice(dotIndex).toLowerCase() : '';
	if (!AGENT_ATTACHMENT_EXTENSIONS.includes(ext as (typeof AGENT_ATTACHMENT_EXTENSIONS)[number])) {
		return {
			ok: false,
			error: '附件格式不受支持，仅支持 .txt、.md、.markdown、.json 和 .docx'
		};
	}
	if (file.size <= 0) {
		return { ok: false, error: '附件为空文件，请上传包含需求内容的非空文件' };
	}
	if (file.size > AGENT_ATTACHMENT_MAX_BYTES) {
		return { ok: false, error: '附件大小超过 5 MiB 上限，请缩小后重试' };
	}
	return { ok: true, file };
};
