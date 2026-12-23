import { WEBUI_API_BASE_URL } from '$lib/constants';

export type AgentCatalogEntry = {
	pipe_id: string;
	entry_id: string;
	project_id: string;
	project_name: string;
	agent_id: string;
	name: string;
	display_title: string;
	capabilities: Record<string, boolean>;
	configuration_ready: boolean;
	model_ready: boolean;
};

export type AgentEffectiveModel = {
	role_id: string;
	role_name: string;
	model: string;
	source: string;
};

export type AgentRunSnapshot = {
	run_id: string;
	thread_id: string;
	project_id: string;
	status: string;
	state_version: number;
	allowed_operations: string[];
	effective_models?: AgentEffectiveModel[];
	[key: string]: unknown;
};

export const getAgentCatalog = async (token: string = ''): Promise<AgentCatalogEntry[]> => {
	const res = await fetch(`${WEBUI_API_BASE_URL}/agent-launcher/catalog`, {
		method: 'GET',
		headers: {
			Accept: 'application/json',
			...(token ? { authorization: `Bearer ${token}` } : {})
		}
	});
	if (!res.ok) {
		return [];
	}
	const data = await res.json().catch(() => null);
	return Array.isArray(data?.items) ? (data.items as AgentCatalogEntry[]) : [];
};

export const uploadAgentAttachment = async (
	token: string,
	file: File
): Promise<Record<string, unknown>> => {
	const form = new FormData();
	form.append('file', file);

	const res = await fetch(`${WEBUI_API_BASE_URL}/agent-launcher/attachments`, {
		method: 'POST',
		headers: {
			Accept: 'application/json',
			...(token ? { authorization: `Bearer ${token}` } : {})
		},
		body: form
	});
	const data = await res.json().catch(() => null);
	if (!res.ok) {
		throw new Error(
			typeof data?.detail === 'string'
				? data.detail
				: '附件上传失败，请检查文件格式和大小后重试'
		);
	}
	return data;
};

export const getAgentRunByMessage = async (
	token: string,
	chatId: string,
	messageId: string
): Promise<AgentRunSnapshot | null> => {
	const params = new URLSearchParams({ chat_id: chatId, message_id: messageId });
	const res = await fetch(`${WEBUI_API_BASE_URL}/agent-launcher/runs/by-message?${params}`, {
		method: 'GET',
		headers: {
			Accept: 'application/json',
			...(token ? { authorization: `Bearer ${token}` } : {})
		}
	});
	if (res.status === 404) {
		return null;
	}
	const data = await res.json().catch(() => null);
	if (!res.ok) {
		throw new Error(
			typeof data?.message === 'string'
				? data.message
				: typeof data?.detail === 'string'
					? data.detail
					: '暂时无法查询原任务状态，请稍后重试'
		);
	}
	return data as AgentRunSnapshot;
};
