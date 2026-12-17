<script lang="ts">
	import { onMount } from 'svelte';

	export let targetId: string;
	export let request: <T>(path: string, method?: string, data?: unknown) => Promise<T>;

	type Skill = { text: string; version: number };
	const maxLength = 12000;
	const button =
		'rounded-lg border border-gray-200 dark:border-gray-700 px-3 py-1.5 text-sm disabled:opacity-50';
	const primary =
		'rounded-lg bg-gray-900 text-white dark:bg-white dark:text-gray-900 px-3 py-1.5 text-sm disabled:opacity-50';

	let saved: Skill | null = null;
	let draft = '';
	let pending = false;
	let error = '';
	let notice = '';
	let length = 0;

	$: length = Array.from(draft).length;

	async function run(action: () => Promise<void>, success = '') {
		if (pending) return;
		pending = true;
		error = '';
		notice = '';
		try {
			await action();
			notice = success;
		} catch (cause) {
			error = cause instanceof Error ? cause.message : '操作失败，请重试';
		} finally {
			pending = false;
		}
	}

	async function load() {
		await run(async () => {
			const skill = await request<Skill>(`me/agent-skills/${targetId}`);
			saved = skill;
			draft = skill.text;
		});
	}

	async function save(clear = false) {
		const prior = saved;
		if (!prior) return;
		await run(
			async () => {
				const skill = await request<Skill>(`me/agent-skills/${targetId}`, 'PUT', {
					text: clear ? '' : draft,
					expected_version: prior.version
				});
				saved = skill;
				draft = skill.text;
			},
			clear ? '已清空个人 Skill' : '已保存个人 Skill'
		);
	}

	onMount(() => {
		void load();
	});
</script>

<section class="grid gap-2 rounded-xl border border-gray-100 p-3 dark:border-gray-800">
	<label class="grid gap-2 text-sm font-medium">
		个人 Skill
		<textarea
			class="min-h-24 w-full resize-y rounded-lg border border-gray-200 bg-transparent px-2.5 py-2 text-sm font-normal dark:border-gray-700"
			bind:value={draft}
			disabled={pending || !saved}
			placeholder="填写 Markdown 业务规则，例如优先覆盖异常流程和边界值。"
			aria-describedby="personal-skill-details"
		></textarea>
	</label>
	<p id="personal-skill-details" class="text-xs text-gray-600 dark:text-gray-400">
		作为内置业务规则的补充，只用于你的新任务。适用于主代理、需求解析、需求修订、测试点评审、用例生成和用例评审。
	</p>
	{#if error}
		<p role="alert" class="text-sm text-red-700 dark:text-red-300">{error}</p>
	{:else if notice}
		<p role="status" class="text-sm text-green-700 dark:text-green-300">{notice}</p>
	{:else if pending && !saved}
		<p role="status" class="text-sm text-gray-600 dark:text-gray-400">正在读取个人 Skill…</p>
	{/if}
	<div class="flex flex-wrap items-center gap-2">
		<button
			type="button"
			class={primary}
			disabled={pending || !saved || draft === saved.text || length > maxLength}
			on:click={() => save()}
		>
			保存个人 Skill
		</button>
		<button
			type="button"
			class={button}
			disabled={pending || !saved || (!saved.text && !draft)}
			on:click={() => save(true)}
		>
			清空
		</button>
		{#if error}
			<button type="button" class={button} disabled={pending} on:click={load}>读取已保存版本</button
			>
		{/if}
		<span
			class={length > maxLength
				? 'text-xs text-red-700 dark:text-red-300'
				: 'text-xs text-gray-500'}
		>
			{length} / {maxLength}
		</span>
	</div>
</section>
