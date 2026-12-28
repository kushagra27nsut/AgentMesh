# AI Usage Log

*Prepared 28 December 2026 for the hackathon submission.*

This log records the AI assistance involved in building and preparing AgentMesh. It is a summary from the project record and the final preparation session — not a verbatim transcript. Exact prompts, token counts, wall-clock time and per-file authorship were not recorded and are not estimated here.

## Tools and roles

| Tool | Role in this project | Model name |
|---|---|---|
| **ChatGPT** (OpenAI) | Used by the project owner for planning, architecture reviews, security reviews, drafting implementation prompts, and milestone evaluation. | Not verified in the repository; no model/version is stated here. |
| **OpenCode** (coding agent harness) | Repository inspection, coding, tests, documentation, implementation, and final submission preparation. | The final preparation session ran **DeepSeek V4.1 Flash 1214 Free** (`deepseek-v4.1-flash-free`, provider `opencode`) as reported by the session environment. Model IDs for earlier OpenCode sessions are not recorded in the repository. |

No time-spent figures, prompt texts, or additional tools are claimed beyond the above.

## What was AI-generated

- **Implementation:** backend (FastAPI, SQLite models, Ed25519 request authentication, nonce replay protection, discovery/ranking/assignment solver, deterministic validators, workflow, trust and review logic, hash-chained audit log, emergency stop), the HTTP-only worker package and M4 demo, the M6 attack harness, and the M5 React/Vite/TypeScript operator console. This was produced by OpenCode in response to human-defined requirements and milestone prompts.
- **Tests:** the backend pytest suite and frontend Vitest suites were written by OpenCode and executed during development and preparation.
- **Documentation:** README, `docs/*.md`, these two submission documents, and code comments. The M5 screenshots in `docs/screenshots/` were captured by OpenCode's browser tooling during live verification.
- **Submission preparation:** the repository safety audit, reproducibility runs and drafts in `docs/submission/` were performed by OpenCode in this final session.

## Human decisions and verification

- The human project owner defined the problem, milestone scope, acceptance criteria and constraints (for example: modular-monolith Python backend; Ed25519 identity; M5 limited to the frontend with no backend behavior changes; no backend redesign for submission). Milestone completion was accepted in the working conversation; AI did not approve its own milestones.
- The human owner chose the stack and demo/attack scope, provided the go-ahead for each milestone, and is responsible for reviewing these documents and authorizing the final submission.
- **Verification claims:** test counts and command results cited in the submission documents are copied from commands run in this working tree on 28 December 2026 (OpenCode tool output): 199 backend tests passed; frontend typecheck, lint, 51 tests and build passed; backend and Vite dev startup checks passed. They are reproducible with the README commands. They are AI-executed verification, not a human attestation that the human personally re-ran each command.
- Nothing in this log should be read as claiming the human hand-wrote code or that OpenAI reviewed the final submission. Any review, editing or demonstration the human performs before submitting is their own contribution and is not recorded here.

## Not recorded / not invented

- Specific ChatGPT model or version, prompt wording, conversation dates, duration of any session, or the amount of human editing applied to AI output.
- Any AI tool not identified above or in the session environment. If other assistance was used outside this record, it is not captured here.
