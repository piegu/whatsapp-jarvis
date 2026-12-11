// Self-learning system plugin (V1: nightly report only, NO realtime capture).
//
// All telemetry is ALREADY recorded by the runtime (trajectory_runtime_events,
// transcript_events, watcher, user_profile, health logs). This plugin therefore
// does NOT capture anything at runtime — it is the registry/holder for the
// unified self-learning system. The actual work runs once a night
// (02:30 UTC) via a systemd USER timer that launches
// scripts/nightly_report.py, and the report is emailed to
// instance.json.report_email.
//
// Design decisions:
//   - No message_sent / tool_call hooks: nothing to observe at runtime.
//   - NEVER sends to WhatsApp / never contacts the user.
//   - V1 action = email report only; V2 = auto-repair (future).
import { resolve } from "node:path";

const __dirname0 = resolve(new URL(".", import.meta.url).pathname);
const WORKSPACE = resolve(__dirname0, "..", "..");

export default {
  id: "self-learning",
  name: "Self-learning System",
  description:
    "Unified self-learning: nightly report from already-recorded sources, emailed to report_email. No realtime capture, no user contact.",
  register(api) {
    // No runtime work by design (see header). The nightly timer does the job.
    // This hook keeps the plugin registered so it stays visible in the system
    // and documents that the plugin is intentionally passive at runtime.
    api.on("message_received", async () => {
      return undefined;
    });
  },
};
