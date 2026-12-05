// DSH creates/restores agents before the user sends anything. Delay SessionStart until
// the first real input, and compare with the currently visible context, not permanent history.
// A new session's brief comes from UserPromptSubmit, ahead of that message's topics and pointers;
// SessionStart gives it again only to a session already opened (restart, compaction).
function briefText(message) {
  if (message?.source?.kind !== 'hooks-claude-code' || message.content?.length !== 1) return;
  const part = message.content[0];
  if (part.type === 'text' && part.text.startsWith('[工程记忆 · ')) return part.text;
}

// The brief that came with a first message is followed by that message's topics and pointers.
function briefPart(text) {
  return text.split(/\n\[(?:话题待办|记忆指针)\]/)[0];
}

function withBriefOnly(message) {
  return { ...message, content: [{ ...message.content[0], text: briefPart(message.content[0].text) }] };
}

// A user's fork starts with a copy of its origin, so it shares the origin's incognito (its log may not be written yet).
function forkOrigin(header) {
  return header.isSeeded && !header.delegationDepth && header.parentSession ? { root_session_id: header.parentSession } : {};
}

async function latestBriefText(ctx, agent, signal) {
  if (agent.session.surface.nodes.length === 0) return;
  const observation = await ctx.sessionQuery.observeSession(agent.session.id, { projectionMode: 'none', signal });
  try {
    for (const seq of [...agent.session.surface.nodes].reverse()) {
      const event = observation.events[seq];
      if (event?.type !== 'user/message') continue;
      const text = briefText(agent.session.surface.deriveEventMessage(event));
      if (text) return text;
    }
  } finally {
    observation[Symbol.dispose]();
  }
}

export function registerMemoryLifecycle(ctx, { runPoint, contextFrom, sessionStartPayload, promptPayload }) {
  const openings = new WeakMap();
  ctx.on('agent/created', ({ agent, source }) => {
    openings.set(agent, { source, started: false, context: undefined });
  });
  ctx.on('agent/pre-step', async ({ agent, messages, turn, signal }, next) => {
    if (messages.length === 0) return next();
    const users = messages.filter((message) => message.source?.kind === 'user');
    const opening = openings.get(agent);
    if (users.length && opening && !opening.started) {
      const merged = await runPoint('SessionStart', opening.source, sessionStartPayload(agent, opening.source), { agent, signal });
      opening.context = contextFrom(merged);
      opening.started = true;
    }
    // A step without user input (tool results, host notices) has nothing for the prompt hook.
    const merged = users.length ? await runPoint('UserPromptSubmit', '', {
      ...promptPayload(agent, users.flatMap((message) => message.content)),
      ...forkOrigin(agent.session.header),
    }, {
      agent, turn, signal,
    }) : undefined;
    if (merged?.decision === 'deny') return { kind: 'reject' };
    const ours = merged && contextFrom(merged);
    const downstream = await next();
    if (downstream.kind !== 'enter') {
      // The session is opened now, so a brief lost with this step would never come again.
      if (opening?.started && briefText(ours)) opening.context = withBriefOnly(ours);
      return downstream;
    }
    let delivered = downstream.messages;
    if (opening?.started) {
      const context = opening.context;
      const text = briefText(context);
      if (text) {
        // Old versions persisted SessionStart into the inbox on every restart. Those
        // messages may be claimed together now: replace only our briefs, retaining other hooks.
        delivered = delivered.filter((message) => !briefText(message));
        const previous = await latestBriefText(ctx, agent, signal);
        if (previous === undefined || briefPart(previous) !== text) {
          delivered = [context, ...delivered];
        }
      } else if (context) {
        delivered = [context, ...delivered];
      }
      openings.delete(agent);
    }
    if (ours) delivered = [...delivered, ours];
    return { ...downstream, messages: delivered };
  });
}
