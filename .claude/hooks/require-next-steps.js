#!/usr/bin/env node
// Stop hook: a turn that changed files must end its report with the lettered
// next steps of the proactive-next-steps skill (a "**Next" line). Turns that
// only answered or asked something pass. Blocks at most once per stop: when
// Claude Code says the hook already fired (stop_hook_active), it lets go.
// Optional argument: the repo's item A (default "commit and push").
// Copied from game-agent-kit shared/.claude/hooks/; change it there and copy.
"use strict";
const fs = require("fs");

const EDIT_TOOLS = new Set(["Edit", "MultiEdit", "Write", "NotebookEdit"]);
const MARKER = "**Next";
const ITEM_ONE = process.argv[2] || "commit and push";

function readStdin() {
  try {
    return fs.readFileSync(0, "utf8");
  } catch {
    return "";
  }
}

function blocks(entry) {
  const content = entry && entry.message && entry.message.content;
  if (typeof content === "string") return [{ type: "text", text: content }];
  return Array.isArray(content) ? content : [];
}

// A user entry that is a typed message, not a tool result handed back.
function isTypedUserMessage(entry) {
  if (!entry || entry.type !== "user" || entry.isMeta) return false;
  return blocks(entry).some((b) => b.type === "text");
}

// The entries of the current turn: everything after the last typed message.
function currentTurn(transcriptPath) {
  let lines;
  try {
    lines = fs.readFileSync(transcriptPath, "utf8").split("\n");
  } catch {
    return null;
  }
  const turn = [];
  for (let i = lines.length - 1; i >= 0; i--) {
    if (!lines[i].trim()) continue;
    let entry;
    try {
      entry = JSON.parse(lines[i]);
    } catch {
      continue;
    }
    if (isTypedUserMessage(entry)) break;
    turn.unshift(entry);
  }
  return turn;
}

function check(input) {
  if (input.stop_hook_active) return null;
  const turn = input.transcript_path ? currentTurn(input.transcript_path) : null;
  if (!turn) return null;
  const assistant = turn.filter((e) => e.type === "assistant");
  const edited = assistant.some((e) =>
    blocks(e).some((b) => b.type === "tool_use" && EDIT_TOOLS.has(b.name))
  );
  if (!edited) return null;
  let last = typeof input.last_assistant_message === "string" ? input.last_assistant_message : "";
  if (!last) {
    const texts = assistant.map((e) => blocks(e).filter((b) => b.type === "text").map((b) => b.text).join("\n"));
    last = texts.filter((t) => t.trim()).pop() || "";
  }
  if (last.includes(MARKER)) return null;
  return (
    "This turn changed files, so the report must end with lettered next steps " +
    `(skill proactive-next-steps): "**Next (say the letter):**", item A ${ITEM_ONE}, ` +
    "then up to three ranked suggestions tied to this work. Add that section to the report."
  );
}

let input = {};
try {
  input = JSON.parse(readStdin() || "{}");
} catch {
  process.exit(0);
}

const reason = check(input);
if (reason) process.stdout.write(JSON.stringify({ decision: "block", reason }));
process.exit(0);
