// ---------------------------------------------------------------------------
// email-subject-encoding
//
// Problem (2026-10-03): emails sent by Jarvis via the google-workspace MCP
// `send-email` tool arrived with a mojibake subject, e.g.
//   "RÃƒÂ©sumÃƒÂ© du jour Ã¢Â€Â” 03/10/2026"
// instead of "Résumé du jour — 03/10/2026".
//
// Root cause: the mcp-google server writes the subject verbatim into the raw
// `Subject:` header (build/index.js: `Subject: ${subject}`) with no RFC 2047
// encoding. Gmail re-reads that header as ASCII/Latin-1, so any non-ASCII
// character becomes double-encoded garbage. The body is fine because it
// declares `Content-Type: text/plain; charset=UTF-8`.
//
// Fix: this plugin hooks `before_tool_call` and rewrites `params.subject` to
// RFC 2047 encoded-word form (`=?UTF-8?B?...?=`) for the google-workspace
// tools that carry a subject (`send-email`, `create-draft`, `update-draft`).
// ASCII-only subjects are left untouched so Gmail search and plain titles
// keep working.
// ---------------------------------------------------------------------------

const SUBJECT_TOOLS = new Set([
  "google-workspace__send-email",
  "google-workspace__create-draft",
  "google-workspace__update-draft",
]);

// Encode a subject as an RFC 2047 encoded-word only if it contains non-ASCII.
function encodeSubject(subject) {
  if (typeof subject !== "string" || subject.length === 0) {
    return subject;
  }
  // Fast path: pure ASCII needs no encoding.
  if (/^[\x00-\x7F]*$/.test(subject)) {
    return subject;
  }
  const b64 = Buffer.from(subject, "utf8").toString("base64");
  return `=?UTF-8?B?${b64}?=`;
}

export default {
  id: "email-subject-encoding",
  name: "Email Subject Encoding",
  description:
    "Encodes non-ASCII email subjects as RFC 2047 before they reach the google-workspace MCP.",
  register(api) {
    api.on(
      "before_tool_call",
      (event) => {
        const params = event.params;
        if (!params || typeof params !== "object") {
          return;
        }
        const encoded = encodeSubject(params.subject);
        if (encoded === params.subject) {
          return;
        }
        return { params: { ...params, subject: encoded } };
      },
      { matcher: [...SUBJECT_TOOLS] }
    );
  },
};
