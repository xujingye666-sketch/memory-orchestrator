// Exercise the installed bridge and protocol against real Python hooks in a disposable Vault.
// Only DSH's event bus, LLM message constructor and shell transport are supplied by this harness.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';
import vm from 'node:vm';

const [bridgePath, python, hookPath] = process.argv.slice(2);
const require = createRequire(path.resolve(bridgePath));
const bridge = new vm.SourceTextModule(fs.readFileSync(bridgePath, 'utf8'));
await bridge.link(async (specifier) => {
  const namespace = specifier === '@deepseek-ai/dsh-llm'
    ? { createUserMessage: (value) => ({ role: 'user', ...value }) }
    : await import(specifier.startsWith('node:') ? specifier : pathToFileURL(require.resolve(specifier)).href);
  const keys = Object.keys(namespace);
  return new vm.SyntheticModule(keys, function () {
    for (const key of keys) this.setExport(key, namespace[key]);
  });
});
await bridge.evaluate();
const root = path.dirname(process.env.AGENT_MEMORY_CONFIG);
const configPath = path.join(root, 'bridge-hooks.json');
fs.writeFileSync(configPath, JSON.stringify({ hooks: Object.fromEntries(
  ['SessionStart', 'UserPromptSubmit', 'Stop'].map((event) => [event, [{ hooks: [{ command: event }] }]])
)}));
const handlers = new Map();
const calls = [];
const sessions = new Map();
const ctx = {
  on: (name, handler) => handlers.set(name, handler), effect: () => {},
  logger: { warn: (message) => { throw new Error(message); } },
  workingDirectory: { ensure: async () => path.join(root, 'work/alpha'), get: () => path.join(root, 'work/alpha') },
  sessionQuery: { observeSession: async (id) => ({ events: sessions.get(id).events, [Symbol.dispose]() {} }) },
  shell: {
    resolve: (request) => request,
    execute: async (request) => {
      const event = { SessionStart: 'session-start', UserPromptSubmit: 'prompt-submit', Stop: 'stop' }[request.command];
      const result = spawnSync(python, ['-B', hookPath, event, '--actor', 'dsh'], {
        input: request.stdin, encoding: 'utf8', env: process.env, windowsHide: true,
      });
      assert.equal(result.status, 0, result.stderr);
      assert.equal(result.stderr, '');
      calls.push({ payload: JSON.parse(request.stdin), stdout: result.stdout });
      return { result: async () => ({ exitCode: result.status, stdout: { text: result.stdout }, stderr: { text: result.stderr } }) };
    },
  },
};
bridge.namespace.apply(ctx, { configPath });
function agent(id, depth, fork = {}) {
  if (!sessions.has(id)) sessions.set(id, { events: [], nodes: [] });
  const history = sessions.get(id);
  return { session: { id, header: { id, delegationDepth: depth, ...fork }, append: () => {},
    surface: { get nodes() { return history.nodes; }, deriveEventMessage: (event) => event.data },
  }, inject: () => {} };
}
const child = agent('64859cf2-0054-403b-9ff5-a2baf5a36267', 1);
await handlers.get('agent/created')({ agent: child, source: 'subagent' });
let parent = agent('session-0f0e0d0c-0b0a-4900-8000-000000000001', 0);
await handlers.get('agent/created')({ agent: parent, source: 'startup' });
assert.equal(calls.length, 0, 'creating an empty agent must not run SessionStart or count a session');
const message = (kind, text) => ({ source: { kind }, content: [{ type: 'text', text }] });
const briefs = (messages) => messages.filter((m) => m.source?.kind === 'hooks-claude-code' && m.content[0]?.text.startsWith('[工程记忆 · '));
async function prompt(messages, target = parent, kind = 'enter') {
  const result = await handlers.get('agent/pre-step')({ agent: target, messages, turn: 1 }, async () => ({ kind, messages }));
  if (result.kind === 'enter') {
    const history = sessions.get(target.session.id);
    for (const item of result.messages) {
      history.nodes.push(history.events.length);
      history.events.push({ type: 'user/message', data: item });
    }
  }
  return { ...calls.at(-1), result };
}
await prompt([message('user', '准备上线')], child);
assert.ok(calls.every((call) => call.stdout === ''), 'child hooks must all skip');
const startsBeforeNotice = calls.filter((call) => call.payload.hook_event_name === 'SessionStart').length;
await prompt([message('runtime-context', '宿主通知')]);
assert.equal(calls.filter((call) => call.payload.hook_event_name === 'SessionStart').length, startsBeforeNotice,
  'host notices must not start or count an empty session');
const rejected = await prompt([message('user', '检查准备上线')], parent, 'reject');
assert.match(rejected.stdout, /上线前跑冒烟/);
assert.equal(rejected.result.kind, 'reject');
assert.match(rejected.stdout, /本项目第 1 次会话/, 'the first message opens the session even if a later handler rejects its step');
const unrelated = [message('hooks-claude-code', '准备上线'), message('runtime-context', '部署'), message('user', '看看日志')];
const mixed = await prompt(unrelated);
assert.equal(briefs(mixed.result.messages).length, 1, 'the brief of a rejected step comes with the next one');
assert.match(briefs(mixed.result.messages)[0].content[0].text, /本项目第 1 次会话/);
assert.doesNotMatch(briefs(mixed.result.messages)[0].content[0].text, /上线前跑冒烟/, 'the topics of a rejected message stay with it');
for (const item of unrelated) assert.ok(mixed.result.messages.includes(item), 'other context must remain');
assert.equal(mixed.payload.prompt, '看看日志');
assert.equal(mixed.stdout, '');
const legacy = message('hooks-claude-code', '[工程记忆 · 旧现状] 准备上线');
assert.equal((await prompt([message('user', '继续上线')])).stdout, '', 'a topic comes once a session');
for (const kind of ['hooks-claude-code', 'agent-message', 'subagent-settled']) {
  const before = calls.length;
  await prompt([message(kind, '准备上线')]);
  assert.equal(calls.length, before, 'a step without user input must not run the prompt hook');
}
async function resume() {
  parent = agent(parent.session.id, 0);
  const before = calls.length;
  await handlers.get('agent/created')({ agent: parent, source: 'resume' });
  assert.equal(calls.length, before);
}
await resume();
await resume();
const same = await prompt([legacy, legacy, message('user', '继续检查')]);
assert.equal(briefs(same.result.messages).length, 0, 'identical restored brief must not accumulate');
fs.writeFileSync(path.join(root, 'vault/项目/alpha/现状.md'), '# 阿尔法：现状\n\n新状态已验证。\n');
await resume();
const changed = await prompt([message('user', '读取新进度')]);
assert.equal(briefs(changed.result.messages).length, 1);
assert.match(briefs(changed.result.messages)[0].content[0].text, /新状态已验证/);
// A compacted surface no longer exposes old briefs even though the durable events remain.
sessions.get(parent.session.id).nodes = [];
await resume();
const compacted = await prompt([message('user', '压缩后继续')]);
assert.equal(briefs(compacted.result.messages).length, 1);
const secret = agent('session-0f0e0d0c-0b0a-4900-8000-000000000003', 0);
await handlers.get('agent/created')({ agent: secret, source: 'startup' });
const word = await prompt([message('user', '无痕')], secret);
assert.equal(word.result.kind, 'reject', 'the incognito word never reaches the model');
const task = await prompt([message('user', '准备上线')], secret);
assert.equal(briefs(task.result.messages).length, 0);
assert.ok(task.result.messages.some((m) => m.content[0]?.text.startsWith('[无痕会话]')));
assert.doesNotMatch(task.stdout, /上线前跑冒烟/);
const fork = agent('session-0f0e0d0c-0b0a-4900-8000-000000000004', 0, { isSeeded: true, parentSession: secret.session.id });
await handlers.get('agent/created')({ agent: fork, source: 'fork' });
const forked = await prompt([message('user', '接着测')], fork);
assert.equal(briefs(forked.result.messages).length, 0, 'a fork of an incognito session is incognito');
assert.ok(forked.result.messages.some((m) => m.content[0]?.text.startsWith('[无痕会话]')));
console.log('bridge integration ok: real-input counting, child exclusion, resume deduplication, refresh, compaction and incognito');
