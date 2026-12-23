<script lang="ts">
	import { WEBUI_API_BASE_URL } from '$lib/constants';
	import { showSettings } from '$lib/stores';

	export let agentId = '';
	export let agentName = '测试用例生成';

	type Role = { id: string; name: string; kind: 'chat' | 'main' | 'subagent' | 'tool' };
	type Model = { name: string; connection_id: string; model: string; personal?: boolean };
	type Connection = { name: string };
	type Effective = {
		model_id?: string;
		source?: string;
		credential_source?: string;
		credential_status?: string;
		error?: string | null;
	};
	type Target = {
		name: string;
		roles: Role[];
		effective: Record<string, Effective>;
	};
	type SettingsPayload = {
		catalog: { models: Record<string, Model>; connections: Record<string, Connection> };
		targets: Record<string, Target>;
	};

	const sourceLabels: Record<string, string> = {
		personal: '个人设置',
		team: '团队默认',
		follow_main: '跟随我的主代理',
		personal_inherited: '继承个人角色',
		team_inherited: '继承团队角色',
		company: '公司连接',
		unset: '待配置'
	};
	const keyStates: Record<string, string> = {
		active: 'Key 已保存',
		missing: '待配置 Key',
		revoked: 'Key 已撤销',
		inactive: '已停用'
	};

	let open = false;
	let loading = false;
	let error = '';
	let payload: SettingsPayload | null = null;

	$: target = payload?.targets?.[agentId];
	$: mainRole = target?.roles?.find((role) => role.kind === 'main') ?? target?.roles?.[0];
	$: mainEffective = mainRole && target ? target.effective[mainRole.id] : undefined;

	function modelLabel(modelId: string | undefined): string {
		if (!modelId || !payload) return '尚无生效模型';
		const model = payload.catalog.models[modelId];
		if (!model) return modelId;
		if (model.personal) return `${model.name}（${model.model}）`;
		return model.model;
	}

	async function loadSettings() {
		loading = true;
		error = '';
		try {
			const res = await fetch(`${WEBUI_API_BASE_URL}/agent-settings/me/model-settings`, {
				headers: {
					Accept: 'application/json',
					Authorization: `Bearer ${localStorage.token}`
				}
			});
			const data = await res.json().catch(() => null);
			if (!res.ok) {
				throw new Error(data?.message ?? data?.detail ?? '无法读取当前生效模型');
			}
			payload = data as SettingsPayload;
		} catch (cause) {
			error = cause instanceof Error ? cause.message : '无法读取当前生效模型';
		} finally {
			loading = false;
		}
	}

	function togglePanel() {
		open = !open;
		if (open) {
			void loadSettings();
		}
	}

	function openAgentSettings() {
		open = false;
		showSettings.set({ tab: 'agent', state: agentId ? { targetId: agentId } : null });
	}
</script>

<div class="relative">
	<button
		type="button"
		id="agent-main-model-button"
		class="flex items-center gap-1.5 rounded-xl border border-gray-200 px-2.5 py-1 text-xs font-medium text-gray-700 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-200 dark:hover:bg-gray-800 transition"
		aria-expanded={open}
		on:click={togglePanel}
	>
		<span>主模型</span>
	</button>

	{#if open}
		<button
			type="button"
			aria-label="关闭主模型面板"
			class="fixed inset-0 z-40 cursor-default bg-transparent"
			on:click={() => (open = false)}
		></button>
		<div
			role="dialog"
			aria-label="主模型配置（只读）"
			class="absolute right-0 top-9 z-50 w-80 max-w-[90vw] rounded-2xl border border-gray-200 bg-white p-3.5 text-sm shadow-lg dark:border-gray-700 dark:bg-gray-900"
		>
			<div class="flex items-center justify-between gap-2 pb-2 border-b border-gray-100 dark:border-gray-800">
				<div class="font-semibold text-gray-900 dark:text-gray-100">
					{target?.name ?? agentName} · 生效模型
				</div>
				<span class="rounded bg-gray-100 px-1.5 py-0.5 text-[11px] text-gray-600 dark:bg-gray-800 dark:text-gray-300">
					只读
				</span>
			</div>

			<div class="mt-2.5 grid gap-2 max-h-72 overflow-y-auto">
				{#if loading}
					<p class="text-xs text-gray-500">正在读取当前生效模型…</p>
				{:else if error}
					<p class="text-xs text-red-600 dark:text-red-400">{error}</p>
				{:else if target}
					{#if mainRole && mainEffective}
						<div class="rounded-xl bg-gray-50 p-2.5 dark:bg-gray-800/70">
							<div class="text-xs text-gray-500 dark:text-gray-400">主模型（{mainRole.name}）</div>
							<div class="mt-0.5 font-medium break-all text-gray-900 dark:text-gray-100">
								{modelLabel(mainEffective.model_id)}
							</div>
							<div class="mt-0.5 text-xs text-gray-600 dark:text-gray-300">
								{sourceLabels[mainEffective.source ?? ''] ?? mainEffective.source ?? '未配置'}
								{#if mainEffective.credential_source}
									· {mainEffective.credential_source === 'personal' ? '个人 Key' : '公司 Key'}
								{/if}
								{#if mainEffective.credential_status}
									· {keyStates[mainEffective.credential_status] ?? mainEffective.credential_status}
								{/if}
							</div>
						</div>
					{/if}

					{#if target.roles.length > 1}
						<div class="grid gap-1.5 pt-1">
							{#each target.roles as role (role.id)}
								{@const eff = target.effective[role.id]}
								{#if role.id !== mainRole?.id}
									<div class="flex items-start justify-between gap-2 text-xs">
										<span class="shrink-0 text-gray-600 dark:text-gray-400">{role.name}</span>
										<div class="text-right min-w-0 break-all">
											<div class="text-gray-900 dark:text-gray-100">{modelLabel(eff?.model_id)}</div>
											<div class="text-[11px] text-gray-500">
												{sourceLabels[eff?.source ?? ''] ?? eff?.source ?? '未配置'}
											</div>
										</div>
									</div>
								{/if}
							{/each}
						</div>
					{/if}
				{:else}
					<p class="text-xs text-gray-500">当前 Agent 暂无可展示的模型角色配置。</p>
				{/if}
			</div>

			<div class="mt-3 pt-2.5 border-t border-gray-100 dark:border-gray-800 flex items-center justify-between gap-2">
				<span class="text-[11px] text-gray-500">仅影响新提交任务，已提交任务使用冻结模型。</span>
				<button
					type="button"
					class="shrink-0 rounded-lg bg-gray-900 px-2.5 py-1 text-xs font-medium text-white hover:bg-gray-800 dark:bg-white dark:text-gray-900 dark:hover:bg-gray-100"
					on:click={openAgentSettings}
				>
					Agent 设置
				</button>
			</div>
		</div>
	{/if}
</div>
