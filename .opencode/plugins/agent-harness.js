import { execFileSync } from "node:child_process";

// NOTE: keep these module-private. OpenCode loads every exported function in
// this file as a plugin entrypoint, so any extra export breaks startup.
function sessionIdentity(sessionID) {
  const clean = String(sessionID ?? "unknown").replace(/[^A-Za-z0-9._-]/g, "").slice(0, 64);
  return clean || "unknown";
}

function sharedHook(root, name, payload, timeout) {
  return JSON.parse(execFileSync("bash", [`${root}/hooks/${name}`], {
    input: JSON.stringify(payload) + "\n",
    cwd: root,
    timeout,
    maxBuffer: 262144,
    encoding: "utf8",
    stdio: ["pipe", "pipe", "ignore"],
    env: { ...process.env, AGENT_HOOK_CLIENT: "opencode" },
  }));
}

export const AgentHarness = async ({ worktree, directory }) => {
  const root = worktree || directory;
  const contexts = new Map();
  return {
    "experimental.chat.system.transform": async (input, output) => {
      try {
        if (typeof input?.sessionID !== "string" || !Array.isArray(output?.system)) return;
        if (!contexts.has(input.sessionID)) {
          contexts.set(input.sessionID, "");
          const result = sharedHook(root, "session-start", {
            session_id: sessionIdentity(input.sessionID),
            hook_event_name: "SessionStart",
          }, 6000);
          const context = result?.hookSpecificOutput?.additionalContext;
          if (typeof context === "string") contexts.set(input.sessionID, context);
        }
        const context = contexts.get(input.sessionID);
        if (context && !output.system.includes(context)) output.system.push(context);
      } catch {
        // Optional context must not prevent a model request.
      }
    },
    event: async ({ event }) => {
      try {
        const sessionID = event?.properties?.sessionID ?? event?.properties?.info?.id;
        if (["session.deleted", "session.compacted", "session.idle"].includes(event?.type)) contexts.delete(sessionID);
      } catch {
        // A stale packet is harmless.
      }
    },
    dispose: async () => {
      contexts.clear();
    },
    "tool.execute.before": async (input, output) => {
      if (input?.tool !== "bash" || typeof output?.args?.command !== "string") return;
      let result;
      try {
        result = sharedHook(root, "pre-tool-use", {
          session_id: sessionIdentity(input.sessionID),
          hook_event_name: "PreToolUse",
          tool_name: "Bash",
          tool_input: { command: output.args.command },
        }, 5000);
      } catch {
        return;
      }
      const decision = result?.hookSpecificOutput;
      if (decision?.permissionDecision === "deny") throw new Error(decision.permissionDecisionReason);
    },
  };
};
