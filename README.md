# Navik

Navik is a browser-based AI coding workspace. You can chat about a project, edit files in Monaco, review proposed changes, run code in a configured sandbox, and export your work locally. Project chat can call read-only workspace tools, retrieve relevant saved code, cite file ranges, and use decisions you explicitly save in Project Memory.

**Developer** Vinay Panchal

## Stack

| Layer | Technologies |
| --- | --- |
| Frontend | React, TypeScript, Vite, Zustand, Monaco Editor |
| Backend | FastAPI, Pydantic, Server-Sent Events |
| Persistence | MongoDB for application records and filesystem storage for workspace files |
| Model provider | Groq |
| Execution | Docker-backed sandbox for configured runtimes |
| Workspace tools | Python MCP SDK over local stdio |

## Development phases

| Phase | Delivered |
| --- | --- |
| **1 — Project foundation** | Bootstrapped the React/Vite frontend and FastAPI backend, including local configuration and health checks. |
| **2 — Streaming chat** | Added streamed assistant responses, conversation history, and MongoDB persistence. |
| **3 — Projects and workspaces** | Added project creation and selection, filesystem-backed workspaces, and approval records. |
| **4 — Model integration** | Integrated Groq, refined streaming events and error handling, and bounded the context sent to the model. |
| **5 — Agent tools and approvals** | Added a tool registry and executor, a calculator tool, and handling for approval and tool failures. |
| **6 — Authentication and isolation** | Unified the chat interface, added required sign-in with JWT access and refresh flows, and scoped projects, workspaces, messages, and approvals to the signed-in user. |
| **7 — Workspace execution** | Added sandboxed execution, dependency review, execution controls, debugging, and application preview workflows. The user can inspect errors, request a correction, and rerun the code. |
| **8 — Workspace MCP** | Connected the Agent to a built-in read-only MCP server. Added file listing, reading and literal search, a per-user toggle, and lifecycle verification. |
| **9 — Project-aware answers and memory** | Added local workspace retrieval, clickable code citations, user-managed Project Memory, and final API and browser verification. |

The final roadmap ends at Phase 9. The earlier Git and GitHub integration was removed from the product scope. Navik uses local file and project export.

### Phase 8 milestones

| Milestone | Delivered |
| --- | --- |
| **8.1 — MCP connection** | Discovers and invokes `workspace_list_files` through the Agent tool registry. |
| **8.2 — File reading and search** | Adds `workspace_read_file` and `workspace_search_files` with bounded results, relative paths, and line numbers. |
| **8.3 — Connector setting** | Saves the Workspace MCP toggle per user. Disabling it prevents subprocess launches on subsequent runs. |
| **8.4 — Verification** | Confirms tool execution, project isolation, setting persistence, and subprocess cleanup. Browser verification was completed in the final Phase 9.4 pass. |

### Phase 9 milestones

| Milestone | Delivered |
| --- | --- |
| **9.1 — Local retrieval** | Ranks bounded snippets from saved workspace files using query-term coverage and inverse frequency. Saved edits, renames, and deletions are reflected on subsequent retrievals. |
| **9.2 — Code citations** | Validates citation IDs against retrieved snippets, stores citations with chat history, and opens cited files in Monaco at the relevant line ranges. |
| **9.3 — Project Memory** | Lets users explicitly add, view, edit, and delete up to 20 entries per project, with a 500-character limit per entry. Subsequent project chats use the current saved entries within the context budget. |
| **9.4 — Final verification** | Verified MCP, citation navigation, unsaved editor buffers, deleted-source errors, memory persistence and isolation, and loading, empty, error, and retry states. |

## Run locally on Windows

From the repository root, install the frontend dependencies in PowerShell.

```powershell
npm install
```

Start MongoDB and configure the backend in `backend/.env` using the checkout's configuration instructions. Set the MongoDB connection, JWT signing secret, and Groq credentials locally. Start Docker Desktop if terminal execution is enabled in your configuration.

In a second PowerShell terminal, set up and start the backend.

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app
```

Start the frontend from the repository root.

```powershell
npm run dev
```

Open [Navik](http://localhost:5173), sign in, and select or create a project. The local backend defaults to port 8000.

## Use the workspace

1. Open **Workspace** to view and edit project files. **Save** updates the workspace. **Save to computer…** exports the current editor contents, including unsaved edits. **Download project ZIP** exports saved project files while preserving their folder structure.
2. With a project selected, open a chat and ask a question such as “Where is the invoice total calculated?” Project-backed chats use the Agent stream automatically. Click a citation to open its file and highlight the referenced lines.
3. In **Settings → Workspace MCP**, enable or disable the built-in workspace tools. Use **Agent activity** to see actual tool calls.
4. In **Workspace → Project Memory**, save project decisions and preferences that should carry into future chats. Edit or delete entries from the same panel.

## Verification

| Check | Final reported result |
| --- | --- |
| Full backend suite | **131 passed**, 12 opt-in Docker or Groq tests skipped on Python 3.13.11 |
| Authenticated API | MCP tool execution, citation persistence, and Project Memory behavior passed |
| Frontend lint and production build | Passed. The build reported a bundle-size warning. |
| Browser smoke tests | All pending Phase 9.4 checks passed in Microsoft Edge on Windows, with Python 3.12.7 and MCP SDK 1.30.0 |

Run backend tests from `backend` and frontend checks from the repository root.

```powershell
python -m pytest -q -rs --tb=short
npm run lint
npm run build
```

The backend suite reported an existing duplicate preview OpenAPI operation ID warning. The Python 3.12.7 result covers the browser smoke run. The full backend test count is from Python 3.13.11.
