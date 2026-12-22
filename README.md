# Orbit — Device Orchestrator (UI refresh)

A local-first prototype for goal-driven device workflows. It converts a goal into a validated task dependency graph, pauses for approval on sensitive actions, executes ready tasks in parallel, and streams inspectable events to the dashboard.

## Run on Windows (PowerShell)

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# Optional: enables custom LLM planning. Without a key, use the built-in examples.
$env:GROQ_API_KEY="your_groq_key"
uvicorn web:api --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000.

## What's new in this version

- Rebuilt responsive dashboard with a clear goal composer, run overview, workflow map, task inspector, and activity stream.
- Dependency-depth lanes make the plan easier to scan; task nodes are selectable and show capability descriptions, device, risk, dependencies, inputs, outputs, conditions, and errors.
- Long task data is scrollable and can be expanded/collapsed. Activity events can be expanded individually or all at once and filtered.
- Run status and task counters update as events arrive. Approval requests are separated into review cards; risky actions are unchecked by default and must be explicitly approved.
- API now exposes capability metadata, run status, timestamped phase events, and clearer approval-state errors.
- Uses a per-run LangGraph thread ID rather than sharing the same thread ID across concurrent runs.

## Safety and scope

This remains a prototype. Most capabilities are simulated unless a handler is registered in `capabilities.py`. The UI labels simulated execution and makes approval explicit, but it is not a sandbox for arbitrary code or a production security boundary. Do not expose this server publicly, put API keys in source control, or register real handlers until each handler has been reviewed and tested. Keep approval gates for messaging, payments, deletion, form submission, shell/code execution, and other consequential actions.

## Architecture

`planner.py` produces and validates a dependency-aware task DAG. `orchestrator.py` uses LangGraph to gate ready work, request approvals, and fan out independent tasks. `capabilities.py` defines the action catalog, LLM adapters, demo responses, and handler registration. `web.py` streams run events through a small FastAPI API. `index.html` is the self-contained dashboard; no frontend build step is required.

## Known limitations

- Run history and checkpoints are in memory; restarting the server loses them.
- There is no cancel/pause endpoint or durable event stream yet.
- Failure recovery/replanning and device routing are not implemented.
- The current LLM planner validates capability names, arguments, references, and dependency cycles, but should receive stronger policy checks before live use.

## Phase 1 integration: Gmail + Google Calendar (optional)

This is intentionally a small adapter, not a rewrite. Orbit's existing
`email.search`, `email.send`, `calendar.list`, `calendar.find_free`,
`calendar.create_event`, and `calendar.delete_event` capabilities are connected
to Google when OAuth credentials are present. Without credentials, the current
mock behavior remains in place. Email sending and calendar changes continue to
use Orbit's existing approval gate.

### One-time Google setup

1. In Google Cloud Console, create/select a project and enable **Gmail API** and
   **Google Calendar API**.
2. Configure the OAuth consent screen for your account (use **Testing** while
   developing and add your Google account as a test user).
3. Create an OAuth client ID with application type **Desktop app**.
4. Download its JSON file into this project folder as `credentials.json`.
5. Install dependencies and authorize once:

   ```powershell
   pip install -r requirements.txt
   python google_integration.py
   ```

6. A browser window opens for Google consent. After approval, Orbit stores a
   local `token.json`. Keep both `credentials.json` and `token.json` private.
7. If Gmail works but Calendar returns a permission/403 error, your existing
   `token.json` may have been authorized before Calendar scopes were added.
   Stop Orbit, delete only `token.json` (keep `credentials.json`), run
   `python google_integration.py` again, approve the updated permissions, and
   restart Orbit. The adapter now detects this stale-token case and explains it.
8. Restart Orbit normally:

   ```powershell
   uvicorn web:api --host 127.0.0.1 --port 8000
   ```

Optional environment variables: `GOOGLE_CLIENT_SECRET_FILE`, `GOOGLE_TOKEN_FILE`,
and `ORBIT_TIMEZONE` (defaults to `Asia/Kolkata`). If you add credentials after
Orbit is already running, restart the server so the handlers register.

### Scope and limitations

- Gmail search returns up to 10 messages with headers and snippets; it does not
  download message bodies or attachments.
- Sending supports plain-text email only; attachment sending is deliberately
  rejected rather than silently ignored.
- Calendar free time is calculated from the primary calendar during 09:00–18:00
  in the configured timezone. It does not inspect other calendars or working
  hours settings.
- OAuth is for a local development run. Do not deploy this credential/token
  flow as-is to a public multi-user service.
- Playwright/browser automation is deferred from this minimal first pass.
