# Scripting runtime verification, 22 December 2026

The live pilot was restarted successfully with Claude as the primary scripting provider and OpenAI as fallback. The public URL and tunnel remained unchanged. Application health, database health and worker health all passed after testing.

## Completed checks

| Check | Result |
| :--- | :--- |
| Real Claude generation through the restarted live app | Passed, English brief |
| Real OpenAI generation after two injected Claude transient failures | Passed, Hinglish brief, isolated app instance |
| Both providers unavailable | HTTP 503 with actionable error, saved work unchanged |
| Confirmed deal required before generation | Unconfirmed deal rejected |
| Reviewed brief required | Unreviewed brief rejected |
| Scene editing and saved versions | Passed through HTTP and Chrome UI |
| Unsaved or unapproved export | Rejected by server, sharing controls disabled in UI |
| Preview without explicit approval | Export rejected |
| Approval without checked confirmation | Rejected in browser and server checks |
| Approval without a current review token | Rejected |
| Approved version export | Passed through HTTP and browser download |
| Scene edits after approval | Sharing disabled immediately, new version requires approval |
| Reviewed brief revision | Previous script approval cannot authorize export |
| Outbound messages | Zero |

## Test boundaries and cleanup

The live app received one labelled synthetic deal with no recipient address. That deal was dismissed from the board after testing, retaining its audit history. The Claude request was real and used the existing local credentials.

Fallback and total failure injection ran only in a separate loopback instance using the same application code, with background workers disabled and separate temporary storage. Two real OpenAI generations succeeded, one through the HTTP flow and one through the browser. The test server was stopped after verification. No provider failure was injected into the live app.

The browser test created versions 3 and 4. Version 3 was explicitly reviewed and approved, and its download succeeded. Editing it disabled sharing immediately. Version 4 remained unapproved, and a direct export request returned HTTP 409.

These are functional smoke checks, not a production uptime guarantee. No application code changed during this restart and verification. The preceding implementation validation recorded 2170 passing tests in the full suite and 101 passing focused tests. That full suite was not rerun for this operational check.

## Evidence

1. [Restart and unchanged tunnel](../../data/reel_comparison/scripting_restart_20261222.json)
2. [Live Claude flow and HTTP approval gates](../../data/reel_comparison/scripting_live_http_flow_20261222.json)
3. [OpenAI fallback and total failure checks](../../data/reel_comparison/scripting_fallback_http_flow_20261222.json)
4. [Browser flow and final production health](../../data/reel_comparison/scripting_browser_flow_20261222.json)
5. [Earlier full suite validation](../../data/reel_comparison/scripting_route_validation_20261222.json)
