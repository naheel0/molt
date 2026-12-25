// Molt memory hook for OpenClaw internal hooks (documented events:
// agent:bootstrap, command:new, command:reset).
// Reads local ~/.molt memory only; never modifies OpenClaw memory files.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const MOLT_HOME = process.env.MOLT_HOME || path.join(os.homedir(), ".molt");
const MAX_CHARS = parseInt(process.env.MOLT_RECALL_MAX_CHARS || "6000", 10) || 6000;

function slug(value) {
  return String(value || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 64);
}

function projectsWithHandoff() {
  try {
    return fs
      .readdirSync(path.join(MOLT_HOME, "archive"), { withFileTypes: true })
      .filter(
        (d) =>
          d.isDirectory() &&
          fs.existsSync(path.join(MOLT_HOME, "archive", d.name, "HANDOFF.md"))
      )
      .map((d) => d.name);
  } catch {
    return [];
  }
}

function projectFromContext(ctx) {
  const key = ctx && typeof ctx.sessionKey === "string" ? ctx.sessionKey : "";
  if (key.includes(":")) {
    const tail = key.split(":").filter(Boolean).pop();
    if (tail && !["main", "global", "unknown", "direct", "default"].includes(tail.toLowerCase())) {
      return slug(tail);
    }
  }
  const ws = ctx && typeof ctx.workspaceDir === "string" ? ctx.workspaceDir : "";
  if (ws) {
    const base = slug(path.basename(ws.replace(/[\\/]+$/, "")));
    if (base && !["home", "user", "workspace", "project", "projects", "app", "src"].includes(base)) {
      return base;
    }
  }
  // Default main sessions have no project in their key. If Molt has exactly one
  // project handoff, it is unambiguous which memory belongs to this session.
  const projects = projectsWithHandoff();
  if (projects.length === 1) return projects[0];
  return null;
}

function loadScars() {
  try {
    const ledger = JSON.parse(
      fs.readFileSync(path.join(MOLT_HOME, "scars", "ledger.json"), "utf8")
    );
    return Array.isArray(ledger && ledger.scars) ? ledger.scars : [];
  } catch {
    return [];
  }
}

function appliesToProject(scar, project) {
  const projectScope = project ? `project:${project}` : null;
  return scar.scope === "global" || (projectScope && scar.scope === projectScope);
}

function scarState(project) {
  const scars = loadScars().filter((s) => s && appliesToProject(s, project));
  const activeAll = scars.filter((s) => s.status === "active");
  const activeIds = new Set(activeAll.map((s) => s.id));
  const shadowed = new Map();
  for (const s of activeAll) {
    if (s.supersedes && s.supersedes !== s.id && activeIds.has(s.supersedes)) {
      shadowed.set(s.supersedes, s);
    }
  }
  const active = activeAll.filter((s) => !shadowed.has(s.id));
  const superseded = [];
  for (const s of scars) {
    if (s.status === "superseded" && s.superseded_by) {
      superseded.push({ scar: s, by: s.superseded_by, at: s.superseded_at, scopeOnly: false });
    }
  }
  for (const [oldId, by] of shadowed.entries()) {
    const old = scars.find((s) => s.id === oldId);
    if (old) {
      superseded.push({ scar: old, by: by.id, at: by.supersedes_at, scopeOnly: true });
    }
  }
  superseded.sort((a, b) => String(a.scar.id).localeCompare(String(b.scar.id)));
  return { active, superseded };
}

function supersededLine(item) {
  const s = item.scar;
  const when = item.at ? String(item.at).slice(0, 10) : "unknown date";
  if (item.scopeOnly) {
    return `- [${s.id}] ${s.rule} -> overridden here by ${item.by} on ${when} (still active outside this project)`;
  }
  return `- [${s.id}] ${s.rule} -> superseded by ${item.by} on ${when}`;
}

function buildRecall(project) {
  if (!project) return "";
  const handoffPath = path.join(MOLT_HOME, "archive", project, "HANDOFF.md");
  let handoff = "";
  try {
    if (fs.statSync(handoffPath).isFile()) {
      handoff = fs.readFileSync(handoffPath, "utf8").trim();
    }
  } catch {
    handoff = "";
  }
  const { active: scars, superseded } = scarState(project);
  if (!handoff && scars.length === 0 && superseded.length === 0) return "";
  const parts = [
    "# MOLT RECALL (auto-loaded by the molt-memory hook)",
    "",
    "Reference context from earlier sessions. Active scars are rules the user approved: follow them.",
    "",
  ];
  if (handoff) {
    parts.push(handoff, "");
  }
  parts.push("## Active Scars (approved rules - follow them)", "");
  if (scars.length) {
    for (const s of scars) {
      const source = s.source_session
        ? `${s.source_session}${s.source_event_id ? "#" + s.source_event_id : ""}`
        : "manual";
      parts.push(`- [${s.id}] ${s.rule} (scope: ${s.scope}; source: ${source})`);
    }
  } else {
    parts.push("- No active scars for this project.");
  }
  parts.push("");
  if (superseded.length) {
    parts.push("## Superseded Scars (history, do not follow)", "");
    for (const item of superseded) {
      parts.push(supersededLine(item));
    }
    parts.push("");
  }
  let text = parts.join("\n").trim() + "\n";
  if (text.length > MAX_CHARS) {
    text = text.slice(0, MAX_CHARS).replace(/\n[^\n]*$/, "") + "\n\n[Molt recall truncated]\n";
  }
  return { text, project, scarCount: scars.length, hasHandoff: Boolean(handoff) };
}

export default function handler(event) {
  const type = event && event.type;
  const action = event && event.action;
  if (type === "agent" && action === "bootstrap") {
    const ctx = event.context || {};
    const project = projectFromContext(ctx);
    const recall = buildRecall(project);
    if (!recall || !recall.text) return;
    const dir = path.join(MOLT_HOME, "recall");
    fs.mkdirSync(dir, { recursive: true });
    const file = path.join(dir, `${recall.project}.boot.md`);
    fs.writeFileSync(file, recall.text, "utf8");
    if (Array.isArray(ctx.bootstrapFiles)) {
      const exists = ctx.bootstrapFiles.some((f) => f && f.name === "MOLT_RECALL.md");
      if (!exists) {
        ctx.bootstrapFiles.push({
          name: "MOLT_RECALL.md",
          path: file,
          missing: false,
          content: recall.text,
        });
      }
    }
  } else if (type === "command" && (action === "new" || action === "reset")) {
    const ctx = event.context || {};
    const project = projectFromContext(ctx);
    const recall = buildRecall(project);
    if (recall && recall.text && Array.isArray(event.messages)) {
      event.messages.push(
        `Molt: loaded ${recall.hasHandoff ? "handoff" : "no handoff"} and ${recall.scarCount} active scar(s) for project ${recall.project}.`
      );
    }
  }
}
