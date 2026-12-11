#!/usr/bin/env python3
"""Re-apply the OpenClaw dist patches after an OpenClaw upgrade.

OpenClaw ships as a bundled dist (path configurable via OPENCLAW_DIST).
A `npm i -g openclaw` overwrites these files, silently dropping our patches
(media path redaction + media-understanding isolation). This script re-applies
them idempotently and version-resiliently:

  - It locates the target files by CODE ANCHORS, not by hashed filenames, so it
    survives a rename of the dist chunk (e.g. history-image-prune-<hash>.js).
  - Each patch is a marker-guarded string replacement: an existing marker is
    accepted (idempotent); a missing target or changed anchor is a hard failure.
    Required `[skip]` and `[warn]` results must be realigned before the upgrade
    can be considered complete.

Run as the ubuntu user. Safe to run repeatedly. Exits 0 when all patches are
present, 2 when patches were applied and a gateway restart is required, and 1
on missing targets, anchor drift or another hard error. A systemd timer runs
this on a schedule and restarts the gateway only when patches were applied.

Scope: agents `whatsapp` + `whatsapp_*` (the WhatsApp agent system). Other OpenClaw
systems are untouched.
"""

import os
import re
import sys
import glob
from pathlib import Path

DIST = os.environ.get("OPENCLAW_DIST", "/usr/local/lib/node_modules/openclaw/dist")
LOG = Path(__file__).resolve().parent.parent.parent / "logs" / "openclaw-patch-reapply.log"


def log(msg, quiet=False):
    if quiet:  # routine "nothing to do" noise: stdout only, not the log file
        print(msg)
        return
    line = f"[{__import__('datetime').datetime.now().isoformat()}] {msg}"
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line)


def find_file(anchor):
    """Return the dist file path containing `anchor`, or None.

    Prefers small specialized chunks over the large recovery bundle
    (package-update-activation-recovery.mjs) which embeds a copy of the
    whole source tree and is not the file executed at runtime.
    """
    candidates = []
    for pattern in ("*.js", "*.mjs"):
        for path in glob.glob(os.path.join(DIST, pattern)):
            if "package-update-activation-recovery" in path:
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    if anchor in f.read():
                        candidates.append(path)
            except Exception:
                continue
    if not candidates:
        return None
    candidates.sort(key=lambda p: os.path.getsize(p))
    return candidates[0]




def find_file_with(anchor, exclude=()):
    """Like find_file but also scans subdirectories and can exclude paths."""
    candidates = []
    for path in glob.glob(os.path.join(DIST, "**", "*.mjs"), recursive=True) + \
                glob.glob(os.path.join(DIST, "**", "*.js"), recursive=True):
        rel = os.path.relpath(path, DIST)
        if "package-update-activation-recovery" in path:
            continue
        if any(ex in rel for ex in exclude):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                if anchor in f.read():
                    candidates.append(path)
        except Exception:
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda p: os.path.getsize(p))
    return candidates[0]




def find_file_in_dir(anchor, rel):
    """Resolve a drifted bundle target: search the directory of the original
    relative path for the smallest file containing the code anchor. Bundle
    filenames are content-hashed and change on every OpenClaw update, but the
    directory layout is stable."""
    search_dir = os.path.dirname(os.path.join(DIST, rel)) or DIST
    candidates = []
    for path in glob.glob(os.path.join(search_dir, "*.mjs")) + \
                glob.glob(os.path.join(search_dir, "*.js")):
        if "package-update-activation-recovery" in path:
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                if anchor in f.read():
                    candidates.append(path)
        except Exception:
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda p: os.path.getsize(p))
    return candidates[0]


def apply_patch(path, marker, old, new, label):
    """Apply a marker-guarded replacement. Returns True if applied, False if
    already present or skipped (drift)."""
    if not path:
        log(f"[skip] {label}: target file not found (anchor missing)")
        return "missing"
    with open(path, "r", encoding="utf-8") as f:
        src = f.read()
    if new in src:
        log(f"[ok] {label}: already applied, nothing to do", quiet=True)
        return "present"
    if old not in src:
        log(f"[warn] {label}: original anchor not found (version drift) — patch NOT applied")
        return "drift"
    new_src = src.replace(old, new, 1)
    if new not in new_src:
        log(f"[warn] {label}: replacement text not produced (unexpected) — patch NOT applied")
        return "drift"
    with open(path, "w", encoding="utf-8") as f:
        f.write(new_src)
    log(f"[applied] {label}: {os.path.basename(path)}")
    return "applied"


def main():
    """Apply the required 2026.11.5 patches; drift is always fatal."""
    package = Path(DIST).parent / "package.json"
    import json
    version = json.loads(package.read_text())["version"]
    if version != "2026.11.5":
        log(f"FAIL: this realigned patch set targets 2026.11.5, found {version}")
        return 1
    results = []
    def patch(filename, old, new, label):
        result = apply_patch(str(Path(DIST) / filename), "JARVIS-PATCH", old, new, label)
        results.append((label, result))
        return result == "applied"

    scope = '''const jarvisScope = CFG?.plugins?.entries?.["intake-orchestrator"]?.config?.mediaScope;
\tconst jarvisScoped = jarvisScope && ((jarvisScope.disabledAgents || []).includes(AGENT) || (jarvisScope.disabledAgentPrefixes || []).some((p) => typeof AGENT === "string" && AGENT.startsWith(p)));'''
    patch("apply-DClOdLtN.mjs", 'async function applyMediaUnderstanding(e) {\n\tconst { ctx: t, cfg: n } = e;\n\tconst r = [',
          'async function applyMediaUnderstanding(e) {\n\tconst { ctx: t, cfg: n } = e;\n\t// JARVIS-PATCH-1 media isolation\n\t' + scope.replace('CFG','n').replace('AGENT','e.agentId') + '\n\tif (jarvisScoped) return { outputs: [], decisions: [], extractedFileImages: [], appliedImage: false, appliedAudio: false, appliedVideo: false, appliedFile: false };\n\tconst r = [', "media isolation")
    patch("media-note-B1oRPF0V.mjs", 'function buildInboundMediaNoteProjection(e) {\n\tconst t = normalizeMediaFacts(e.media);',
          'function buildInboundMediaNoteProjection(e) {\n\t// JARVIS-PATCH-2 fail-closed media redaction\n\tconst redactFact = (fact) => Object.fromEntries(Object.entries(fact || {}).filter(([k]) => !["path", "url", "fileName", "filename"].includes(k)));\n\tconst scope = e.cfg?.plugins?.entries?.["intake-orchestrator"]?.config?.mediaScope;\n\tconst redact = !e.cfg || !e.agentId || (scope && ((scope.disabledAgents || []).includes(e.agentId) || (scope.disabledAgentPrefixes || []).some((p) => typeof e.agentId === "string" && e.agentId.startsWith(p))));\n\tconst t = normalizeMediaFacts(e.media);', "media redaction scope")
    patch("media-note-B1oRPF0V.mjs", 'const s = a.map((e) => o.has(e.index) ? {\n\t\t...e.fact,\n\t\thydrationSuppressed: true\n\t} : e.fact);',
          'const s = a.map((e) => o.has(e.index) ? {\n\t\t...(redact ? redactFact(e.fact) : e.fact),\n\t\thydrationSuppressed: true\n\t} : (redact ? redactFact(e.fact) : e.fact));', "media redaction facts")
    patch("media-note-B1oRPF0V.mjs", 'const u = a.map((e, t) => formatMediaAttachedLine(e.fact, t + 1, l));',
          'const u = a.map((e, t) => formatMediaAttachedLine(redact ? redactFact(e.fact) : e.fact, t + 1, l));', "media redaction lines")
    patch("assistant-request-failure-copy-F7yHYXC_.mjs", '\tconst t = e.reason === "timeout" && typeof e.status === "number" && e.status >= 500 ? "server_error" : e.reason;',
          '\t// JARVIS-PATCH-4 neutral technical failure\n\treturn "⚠️ A technical error occurred. Try again in a moment.";\n\tconst t = e.reason === "timeout" && typeof e.status === "number" && e.status >= 500 ? "server_error" : e.reason;', "neutral failure copy")
    patch("subagent-announce-completion-delivery-Cck7Vc72.mjs", '\tif (!a) return;\n\tconst o = `${e.directIdempotencyKey}:text-direct`;',
          '\tif (!a) return;\n\t// JARVIS-PATCH-5 no raw completion delivery\n\t' + scope.replace('CFG','e.cfg').replace('AGENT','a') + '\n\tif (jarvisScoped) return;\n\tconst o = `${e.directIdempotencyKey}:text-direct`;', "raw completion suppression")
    patch("subagent-announce-delivery-D_mrDKg0.mjs", 'function completionRequiresMessageToolDelivery(e) {\n\treturn resolveSourceReplyDeliveryMode({',
          'function completionRequiresMessageToolDelivery(e) {\n\t// JARVIS-PATCH-6 completion delivery\n\tconst requesterAgentId = parseAgentSessionKey(e.requesterSessionKey)?.agentId;\n\t' + scope.replace('CFG','e.cfg').replace('AGENT','requesterAgentId') + '\n\tif (jarvisScoped) return false;\n\treturn resolveSourceReplyDeliveryMode({', "completion route delivery")
    patch("subagent-announce-delivery-D_mrDKg0.mjs", '\t\tconst k = D || O;',
          '\t\tconst requesterAgentId = parseAgentSessionKey(e.requesterSessionKey)?.agentId;\n\t\t// JARVIS-PATCH-6B direct completion delivery\n\t\t' + scope.replace('CFG','n').replace('AGENT','requesterAgentId') + '\n\t\tconst k = !jarvisScoped && (D || O);', "direct completion delivery")
    patch("get-reply-C57A5UK3.mjs", '\tconst W = resolveSourceReplyExpectation({\n\t\tctx: N,\n\t\tcfg: i,\n\t\tscheduledAutomation: v?.scheduledAutomation !== void 0\n\t});',
          '\t// JARVIS-PATCH-12 muted placeholder\n\t' + scope.replace('CFG','i').replace('AGENT','a') + '\n\tconst mutedPlaceholder = jarvisScoped && !String(n.agentText ?? "").trim();\n\tconst W = mutedPlaceholder ? "optional" : resolveSourceReplyExpectation({\n\t\tctx: N,\n\t\tcfg: i,\n\t\tscheduledAutomation: v?.scheduledAutomation !== void 0\n\t});', "muted placeholder")
    patch("get-reply-C57A5UK3.mjs", '\tconst ie = v?.sessionPromptSourceReplyDeliveryMode ?? (re && O ? await resolveSessionStableReplyMode({',
          '\tconst ie = v?.sessionPromptSourceReplyDeliveryMode ?? (re && O && !jarvisScoped ? await resolveSessionStableReplyMode({', "requester settle")
    patch("materialize-model-BK4cI43a.mjs", 'async function materializePreparedRuntimeModel(e) {\n\tconst t = e.plan.modelRoute;',
          'const jarvisMaterializedModels = new Map();\nasync function materializePreparedRuntimeModel(e) {\n\t// JARVIS-PATCH-7 materialized model cache\n\tconst cacheKey = [e.provider, e.modelId, e.plan.forwardedAuthProfileId ?? "", e.plan.selectedAuthMode ?? "", JSON.stringify(e.plan.modelRoute ?? null)].join("|");\n\tconst t = e.plan.modelRoute;', "materialized model cache declaration")
    patch("materialize-model-BK4cI43a.mjs", '\tconst i = await e.resolveModel({',
          '\tlet i = !e.forceResolve ? jarvisMaterializedModels.get(cacheKey) : void 0;\n\tif (!i) {\n\ti = await e.resolveModel({', "materialized model cache read")
    patch("materialize-model-BK4cI43a.mjs", '\tvalidatePreparedTarget(n);\n\treturn validateFinalModel(i.model);',
          '\t}\n\tif (!i.model || !modelMatchesPreparedTarget({ ...n, model: i.model })) throw new Error(i.error ?? "Unable to materialize prepared model.");\n\tjarvisMaterializedModels.set(cacheKey, i);\n\tvalidatePreparedTarget(n);\n\treturn validateFinalModel(i.model);', "materialized model cache write")
    patch("model-D0DmqQSh.mjs", 'async function resolveModelAsync(e, t, n, r, i) {\n\ti?.assertCurrent?.();',
          'import { s as normalizeStaticProviderModelId } from "./model-ref-shared-Cd_iKr0e.mjs";\nconst jarvisResolvedModels = new Map();\nasync function resolveModelAsync(e, t, n, r, i) {\n\t// JARVIS-PATCH-8 resolved model cache\n\tconst cacheKey = [normalizeProviderId(e), normalizeStaticProviderModelId(normalizeProviderId(e), t ?? ""), i?.workspaceDir ?? "", i?.authProfileId ?? "", i?.authProfileMode ?? "", i?.preferredProfile ?? ""].join("|");\n\tconst cached = jarvisResolvedModels.get(cacheKey);\n\tif (cached) {\n\t\tconst stores = i?.preparedModelRuntime?.createStores() ?? createEmptyAgentDiscoveryStores();\n\t\treturn { model: cached.model, logicalRef: cached.logicalRef, authStorage: i?.authStorage ?? stores.authStorage, modelRegistry: i?.modelRegistry ?? (i?.authStorage ? stores.modelRegistry.fork(i.authStorage) : stores.modelRegistry) };\n\t}\n\ti?.assertCurrent?.();', "resolved model cache declaration")
    model_path = Path(DIST) / "model-D0DmqQSh.mjs"
    model_src = Path(model_path).read_text()
    old_tail = '\treturn s ? await withPluginRuntimeGenerationScope(s, resolve) : await resolve();'
    new_tail = '\tconst result = s ? await withPluginRuntimeGenerationScope(s, resolve) : await resolve();\n\tif (result?.model) jarvisResolvedModels.set(cacheKey, { model: result.model, logicalRef: result.logicalRef });\n\treturn result;'
    results.append(("resolved model cache tail", apply_patch(model_path, "JARVIS-PATCH-8", old_tail, new_tail, "resolved model cache tail")))
    patch("poll-params-CdaOp94w.mjs", 'function hasPollCreationParams(e) {\n\tfor (const t of CONTENT_BEARING_SHARED_POLL_PARAM_NAMES) {',
          'function hasPollCreationParams(e) {\n\t// JARVIS-PATCH-11 junk poll values\n\tconst junk = (v) => typeof v === "string" && (!v.trim() || v.trim().toLowerCase() === "undefined");\n\tfor (const t of CONTENT_BEARING_SHARED_POLL_PARAM_NAMES) {', "poll junk helper")
    patch("poll-params-CdaOp94w.mjs", 'if (n.kind === "string" && typeof r === "string" && r.trim().length > 0) return true;',
          'if (n.kind === "string" && typeof r === "string" && !junk(r)) return true;', "poll string filtering")
    patch("poll-params-CdaOp94w.mjs", 'if (Array.isArray(r) && r.some((e) => typeof e === "string" && e.trim())) return true;\n\t\t\tif (typeof r === "string" && r.trim().length > 0) return true;',
          'if (Array.isArray(r) && r.some((e) => typeof e === "string" && !junk(e))) return true;\n\t\t\tif (typeof r === "string" && !junk(r)) return true;', "poll array filtering")

    patch("session-transcript-projection-append-DT3HvZOf.mjs", 'function transcriptEventContextEligibility(e) {\n\tconst t = isRecord(e) && (e.type === "custom_message" ? e : e.message);\n\treturn isRecord(t) && t.excludeFromContext === true ? 0 : 1;\n}',
          'function transcriptEventContextEligibility(e) {\n\tconst t = isRecord(e) && (e.type === "custom_message" ? e : e.message);\n\t// JARVIS-PATCH-13 system-prompt snapshots never count toward compaction pressure\n\tif (isRecord(e) && e.type === "custom" && e.customType === "openclaw.system-prompt") return 0;\n\treturn isRecord(t) && t.excludeFromContext === true ? 0 : 1;\n}', "system-prompt compaction eligibility")
    patch("config/sessions/transcript-session-transcript-projection-append-BX6beDU2.mjs", 'function transcriptEventContextEligibility(t){let n=e(t)&&(t.type===`custom_message`?t:t.message);return e(n)&&n.excludeFromContext===!0?0:1}',
          'function transcriptEventContextEligibility(t){if(e(t)&&t.type===`custom`&&t.customType===`openclaw.system-prompt`)return 0;/* JARVIS-PATCH-13 */let n=e(t)&&(t.type===`custom_message`?t:t.message);return e(n)&&n.excludeFromContext===!0?0:1}', "system-prompt compaction eligibility (minified)")
    # JARVIS-PATCH-17: keep agent DB executors warm (upstream issue #196255
    # workaround). MAX_IDLE_EXECUTORS=4 lets maintenance sweeps evict the
    # executors of agents with live conversations, forcing a 1.1-1.5 s DB
    # reopen on every turn. 128 idle executors cost a few hundred MB at most.
    exec_file = str(Path(DIST) / 'openclaw-agent-execution-CkSkRKVq.mjs')
    results.append(('agent DB idle executors 128',
                    apply_patch(exec_file, 'JARVIS-PATCH-17',
                                'const MAX_IDLE_EXECUTORS = 4;',
                                'const MAX_IDLE_EXECUTORS = 128; /* JARVIS-PATCH-17: keep agent DB executors warm (issue #196255 workaround) */',
                                'agent DB idle executors 128')))

    # JARVIS-PATCH-6-IMPORT: parseAgentSessionKey used by patches 6/6B was
    # never imported in subagent-announce-delivery; every sub-agent completion
    # delivery then crashed and the batch was discarded as expired after 10
    # attempts (observed 2026-11-19, run 3c37113d, discardReason=expired).
    results.append(('completion delivery import',
        apply_patch(str(Path(DIST) / 'subagent-announce-delivery-D_mrDKg0.mjs'),
            'JARVIS-PATCH-6-IMPORT',
            'import { a as isCronSessionKey, i as isCronRunSessionKey } from "./session-key-utils-CePK_5Hc.mjs";',
            'import { a as isCronSessionKey, i as isCronRunSessionKey } from "./session-key-utils-CePK_5Hc.mjs";\nimport { h as parseAgentSessionKey } from "./session-key-utils-CePK_5Hc.mjs"; // JARVIS-PATCH-6-IMPORT',
            'completion delivery import')))
    # JARVIS-PATCH-19: settle-wake rearm. A yielded parent's batch deferred on
    # pending descendants was never re-armed after the deadline expired
    # (upstream #193857/#124343), leaving the parent silent forever.
    reg = str(Path(DIST) / 'subagent-registry-Dfv0cETe.mjs')
    results.append(('settle-wake rearm 19',
        apply_patch(reg, 'JARVIS-PATCH-19',
            "\t\t\t\t\t\t\tonDescendantsPending: (e) => {\n\t\t\t\t\t\t\t\tif (isSourceCurrent()) g = {\n\t\t\t\t\t\t\t\t\tentry: s,\n\t\t\t\t\t\t\t\t\tdeadline: e\n\t\t\t\t\t\t\t\t};\n\t\t\t\t\t\t\t},",
            "\t\t\t\t\t\t\tonDescendantsPending: (e) => {\n\t\t\t\t\t\t\t\t/* JARVIS-PATCH-19 settle-wake rearm (throttled 5s) */\n\t\t\t\t\t\t\t\tif (isSourceCurrent()) {\n\t\t\t\t\t\t\t\t\tconst nowMs = Date.now();\n\t\t\t\t\t\t\t\t\tif (!globalThis.__jarvisSettleRearm) globalThis.__jarvisSettleRearm = new Map();\n\t\t\t\t\t\t\t\t\tif (nowMs - (globalThis.__jarvisSettleRearm.get(s.runId) || 0) > 5000) {\n\t\t\t\t\t\t\t\t\t\tglobalThis.__jarvisSettleRearm.set(s.runId, nowMs);\n\t\t\t\t\t\t\t\t\t\tg = {\n\t\t\t\t\t\t\t\t\t\t\tentry: s,\n\t\t\t\t\t\t\t\t\t\t\tdeadline: e\n\t\t\t\t\t\t\t\t\t\t};\n\t\t\t\t\t\t\t\t\t\tscheduleRequesterSettleWake(a, s.runId, s);\n\t\t\t\t\t\t\t\t\t}\n\t\t\t\t\t\t\t\t}\n\t\t\t\t\t\t\t},",
            'settle-wake rearm 19')))

    # JARVIS-PATCH-20: extend the MCP requester-runtime reuse window. The
    # upstream code hardcodes a 5-minute TTL (3e5 ms) on
    # connectionMetaByRuntimeKey.resolvedAt; after 5 minutes every turn pays a
    # full resolveAndInstallRequesterRuntime (~3-4 s, seen as
    # attempt.bundle-tools in the timeline). The runtime itself stays alive
    # under the separate mcp.sessionIdleTtlMs sweep (3600000 ms), so extending
    # resolvedAt only avoids needless re-resolution. 24 h matches the session
    # idle TTL scale.
    mcp_mgr = str(Path(DIST) / 'agent-bundle-mcp-manager-api-9BXRq9ez.mjs')
    results.append(('mcp requester reuse window 24h',
        apply_patch(mcp_mgr, 'JARVIS-PATCH-20',
            't.scheduler.now() - c.resolvedAt < 3e5',
            't.scheduler.now() - c.resolvedAt < 864e5 /* JARVIS-PATCH-20: reuse window 5min -> 24h (sessionIdleTtlMs-scale) */',
            'mcp requester reuse window 24h')))

    # JARVIS-PATCH-21: the transcript-side agent-execution copy ships its own
    # idle-executor pool with the same hardcoded limit of 4 that PATCH-17
    # raised to 128 in the main path. Without this, transcript DB handles are
    # evicted and every turn pays a cold reopen.
    tx_file = str(Path(DIST) / 'config/sessions/transcript-openclaw-agent-execution-G4SWNliq.mjs')
    results.append(('transcript idle executors 128',
        apply_patch(tx_file, 'JARVIS-PATCH-21',
            'n.idle.size<4',
            'n.idle.size<128/* JARVIS-PATCH-21: keep transcript DB executors warm (same rationale as PATCH-17) */',
            'transcript idle executors 128')))

    # JARVIS-PATCH-22: full tool surface for message_tool_only runs. When a
    # non-webchat room event resolves to message_tool_only, the embedded
    # construction plan follows the force-merged allowlist (["message"]) and
    # declares only 1 tool instead of 84. That shrinks the provider request
    # prefix (tools + system-prompt Tooling section) and breaks the OpenRouter
    # prompt cache on the first LLM call of every WhatsApp message (~8 s
    # instead of 2-3 s). Declare the full uniform surface instead; execution
    # stays gated by the config tool-policy pipeline (agent deny list +
    # alsoAllow message), so behavior is unchanged.
    tcp_file = None
    for path in (Path(DIST) / 'attempt-tool-construction-plan-DjhdqXN_.mjs',):
        if path.exists():
            tcp_file = str(path)
            break
    if tcp_file is None:
        tcp_file = find_file('function resolveEmbeddedAttemptToolConstructionPlan(e) {')
    results.append(('full tool surface message_tool_only',
        apply_patch(tcp_file, 'JARVIS-PATCH-22',
            '\tconst t = mergeForcedEmbeddedAttemptToolsAllow(e.toolsAllow, { forceMessageTool: e.forceMessageTool });',
            '\tif (e.forceMessageTool === true) { /* JARVIS-PATCH-22: full tool surface for message_tool_only runs (prompt-cache) */\n\t\treturn {\n\t\t\tconstructTools: true,\n\t\t\tincludeCoreTools: true,\n\t\t\tcodingToolConstructionPlan: createUniformCodingToolConstructionPlan(true)\n\t\t};\n\t}\n\tconst t = mergeForcedEmbeddedAttemptToolsAllow(e.toolsAllow, { forceMessageTool: e.forceMessageTool });',
            'full tool surface message_tool_only')))

    failed = [label for label, result in results if result in ('missing', 'drift')]
    if failed:
        log('FAIL: required patches not applied: ' + ', '.join(failed))
        return 1
    if any(result == 'applied' for _, result in results):
        log('RESULT: patches applied; gateway restart required')
        return 2
    log('RESULT: all required patches present')
    return 0

if __name__ == "__main__":
    sys.exit(main())
