"""Render the verified brief (Markdown) from the demo's structured report."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _fmt_score(value: Any) -> str:
    try:
        return f"{float(value):.6f}".rstrip("0").rstrip(".") if float(value) != 0 else "0"
    except (TypeError, ValueError):
        return str(value)


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _agent_names(report: Mapping[str, Any]) -> dict[str, str]:
    return {agent["id"]: agent["name"] for agent in report["agents"]}


def _find_artifact(
    artifacts: list[dict[str, Any]], *, artifact_type: str, status: str = "accepted"
) -> dict[str, Any]:
    matches = [
        artifact
        for artifact in artifacts
        if artifact["artifact_type"] == artifact_type and artifact["status"] == status
    ]
    if not matches:  # pragma: no cover - the orchestrator verifies this first
        raise ValueError(f"no {status} {artifact_type} artifact in report")
    matches.sort(key=lambda item: (item["submitted_at"], item["id"]))
    return matches[-1]


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render a human-readable Markdown brief that keeps every provenance link."""
    task = report["task"]
    artifacts: list[dict[str, Any]] = report["artifacts"]
    names = _agent_names(report)
    created = report["task_created"]
    research = _find_artifact(artifacts, artifact_type="research")
    synthesis = _find_artifact(artifacts, artifact_type="synthesis")
    verification = _find_artifact(artifacts, artifact_type="verification")
    rejected_syntheses = sorted(
        (
            artifact
            for artifact in artifacts
            if artifact["artifact_type"] == "synthesis" and artifact["status"] == "rejected"
        ),
        key=lambda item: (item["submitted_at"], item["id"]),
    )

    lines: list[str] = []
    add = lines.append
    add(f"# Verified Brief: {task['title']}")
    add("")
    add(f"- **Task ID:** `{task['id']}`")
    add(f"- **Template:** `{task['template']}`")
    add(f"- **Status:** `{task['status']}` (human accepted)")
    add(f"- **Completed at:** `{task['completed_at']}`")
    add(f"- **Acceptance reason:** {report.get('accept_reason', '')}")
    add(f"- **Minimum trust score:** {_fmt_score(task['min_trust_score'])}")
    add(f"- **Generated at:** `{report['generated_at']}`")
    add(
        "- **Server:** "
        f"`{report['server']['mode']}` at `{report['server']['base_url']}` "
        "(all worker and orchestrator calls used the real HTTP API)"
    )
    add("")

    add("## Provenance checks")
    add("")
    add("| Check | Result | Detail |")
    add("|---|---|---|")
    for check in report["provenance_checks"]:
        result = "PASS" if check["passed"] else "FAIL"
        add(f"| `{check['name']}` | **{result}** | {_cell(check['detail'])} |")
    add("")

    add("## Final brief")
    add("")
    add("### Accepted research (Scout)")
    add("")
    add(f"- Artifact: `{research['id']}` (sha256 `{research['sha256']}`)")
    add(f"- Submitted by: {names.get(research['agent_id'], research['agent_id'])} (`{research['agent_id']}`)")
    add("")
    add(research["content"]["summary"])
    add("")
    add("Findings:")
    add("")
    for finding in research["content"]["findings"]:
        add(f"- {finding}")
    add("")
    add("Research sources (exact citation strings carried forward):")
    add("")
    for source in research["content"]["sources"]:
        add(f"- {source}")
    add("")

    add("### Accepted synthesis (Understudy Scribe)")
    add("")
    add(f"- Artifact: `{synthesis['id']}` (sha256 `{synthesis['sha256']}`)")
    add(f"- Submitted by: {names.get(synthesis['agent_id'], synthesis['agent_id'])} (`{synthesis['agent_id']}`)")
    add(
        f"- Pinned upstream research: `{synthesis['content'].get('research_artifact_id')}` "
        f"(sha256 `{synthesis['content'].get('research_sha256')}`)"
    )
    add("")
    add(synthesis["content"]["summary"])
    add("")
    for section in synthesis["content"]["sections"]:
        add(f"#### {section['heading']}")
        add("")
        add(section["body"])
        add("")
    add(f"Citations ({len(synthesis['content']['citations'])}):")
    add("")
    for citation in synthesis["content"]["citations"]:
        add(f"- {citation}")
    add("")
    add(
        "- `findings_used`: "
        + ", ".join(str(index) for index in synthesis["content"]["findings_used"])
    )
    add("")

    add("### Accepted verification (Auditor)")
    add("")
    add(f"- Artifact: `{verification['id']}` (sha256 `{verification['sha256']}`)")
    add(f"- Submitted by: {names.get(verification['agent_id'], verification['agent_id'])} (`{verification['agent_id']}`)")
    add(f"- References synthesis artifact: `{verification['content']['artifact_id']}`")
    add(f"- Claims synthesis sha256: `{verification['content']['artifact_sha256']}`")
    add("")
    for check in verification["content"]["checks"]:
        add(f"- **`{check['name']}`** - {check['detail']}")
        if "sources" in check:
            add(f"  - Restated sources: {len(check['sources'])} (exact match to research)")
        if "findings" in check:
            add(f"  - Restated findings: {len(check['findings'])} (exact match to research)")
    add("")

    add("## Source corpus (synthetic, offline)")
    add("")
    for document in report["sources"]:
        add(f"### {document['source_id']}: {document['title']}")
        add("")
        add(
            f"- Publisher: {document['publisher']} ({document['year']}) - "
            f"`{document['url']}`"
        )
        add(f"- Exact quotation: \"{document['exact_quotation']}\"")
        add(f"- Scout finding: {document['finding']}")
        add("")

    add("## Team selection and assignments")
    add("")
    add(
        "The task was created with `auto_assign=true`. The backend discovery solver "
        "ranked candidates and chose the distinct team; no worker or demo script "
        "assigned roles. Workers only heartbeat, poll `GET /api/v1/agent/tasks`, "
        "call signed discovery, read task artifacts and submit their own work."
    )
    add("")
    add("| Role | Agent | Status | Understudy | Assignment ID | Reason |")
    add("|---|---|---|---|---|---|")
    for assignment in task["assignments"]:
        add(
            f"| `{assignment['role']}` | {assignment['agent_name']} | "
            f"`{assignment['status']}` | {assignment['is_understudy']} | "
            f"`{assignment['id']}` | {_cell(assignment['status_reason'] or '')} |"
        )
    add("")
    initial = [
        f"`{assignment['role']}` -> {assignment['agent_name']} (`{assignment['agent_id']}`)"
        for assignment in created["assignments"]
    ]
    add(f"Initial auto-assignment: {', '.join(initial)}.")
    add("")

    add("### Signed discovery evidence")
    add("")
    for event in report["workers"]["events"]:
        if event["event"] != "discovery.completed":
            continue
        candidates = ", ".join(
            f"{candidate['name']} (score {candidate['score']})"
            for candidate in event.get("candidates", [])
        ) or "none"
        excluded = ", ".join(
            f"{item['name']} [{', '.join(item['reasons'])}]"
            for item in event.get("excluded", [])
        ) or "none"
        add(
            f"- **{event['agent']}** discovered `{event['capability']}`: "
            f"eligible={event['eligible']} of considered={event['considered']}; "
            f"candidates: {candidates}; excluded: {excluded}."
        )
    add("")

    add("## Failure and recovery")
    add("")
    if rejected_syntheses:
        rejected = rejected_syntheses[-1]
        primary_assignment = next(
            (
                assignment
                for assignment in task["assignments"]
                if assignment["id"] == rejected["assignment_id"]
            ),
            None,
        )
        add(
            f"- **Primary Scribe failure:** {names.get(rejected['agent_id'], rejected['agent_id'])} "
            f"(`{rejected['agent_id']}`) submitted synthesis artifact `{rejected['id']}` "
            f"(sha256 `{rejected['sha256']}`) on assignment "
            f"`{primary_assignment['id'] if primary_assignment else rejected['assignment_id']}`. "
            f"The deterministic validator rejected it with errors "
            f"{', '.join(rejected['validation']['errors'])} and reason "
            f"`{rejected['rejection_reason']}`. The assignment is `"
            f"{primary_assignment['status'] if primary_assignment else 'failed'}`."
        )
        if primary_assignment is not None:
            add(f"  - Assignment status reason: `{primary_assignment['status_reason']}`")
    else:
        add("- Primary Scribe failure: none recorded (unexpected for the demo).")
    understudy_assignment = next(
        (
            assignment
            for assignment in task["assignments"]
            if assignment["role"] == "scribe" and assignment["is_understudy"]
        ),
        None,
    )
    if understudy_assignment is not None:
        add(
            f"- **Automatic rematch:** the backend created understudy assignment "
            f"`{understudy_assignment['id']}` for {understudy_assignment['agent_name']} "
            f"(`{understudy_assignment['agent_id']}`) with `is_understudy=true` "
            f"(status `{understudy_assignment['status']}`)."
        )
    add(
        f"- **Recovery:** the understudy submitted accepted synthesis artifact "
        f"`{synthesis['id']}` (sha256 `{synthesis['sha256']}`) with all "
        f"{len(synthesis['content']['citations'])} citations and findings_used "
        f"{synthesis['content']['findings_used']}."
    )
    add(
        "- The understudy has a different owner, agent ID, Ed25519 public key and "
        "key fingerprint from the primary Scribe; see `seed.json`."
    )
    add("")

    add("## Artifact ledger")
    add("")
    add("| Type | Status | Agent | Artifact ID | SHA-256 | Hash valid | References |")
    add("|---|---|---|---|---|---|---|")
    for artifact in sorted(artifacts, key=lambda item: (item["submitted_at"], item["id"])):
        references = artifact.get("references") or {}
        ref_text = ", ".join(f"{key}={value}" for key, value in sorted(references.items())) or ""
        add(
            f"| `{artifact['artifact_type']}` | `{artifact['status']}` | "
            f"{names.get(artifact['agent_id'], artifact['agent_id'])} | "
            f"`{artifact['id']}` | `{artifact['sha256']}` | "
            f"{artifact['hash_valid']} | {_cell(ref_text)} |"
        )
    add("")

    add("## Reviews (post-completion)")
    add("")
    if report["reviews"]:
        add("| Reviewer | Reviewee | Rating | Weight | Comment |")
        add("|---|---|---|---|---|")
        for review in report["reviews"]:
            add(
                f"| {names.get(review['reviewer_agent_id'], review['reviewer_agent_id'])} | "
                f"{names.get(review['reviewee_agent_id'], review['reviewee_agent_id'])} | "
                f"{review['rating']} | {_fmt_score(review['weight'])} | "
                f"{_cell(review['comment'] or '')} |"
            )
    else:
        add("- No reviews were submitted.")
    add("")

    add("## Trust and reputation")
    add("")
    before = {
        agent["id"]: float(agent["trust_score"])
        for agent in report.get("agents_before_reviews", [])
    }
    add(
        "| Agent | Role (demo) | Bootstrap | Successes | Failures | Outcome | "
        "Review weight | Review adj | Trust before reviews | Final trust |"
    )
    add("|---|---|---|---|---|---|---|---|---|---|")
    role_by_agent = {
        entry["agent_id"]: entry.get("slug", "")
        for entry in report.get("seed_agents", [])
    }
    for agent in sorted(report["agents"], key=lambda item: (item["trust_score"], item["name"])):
        reputation = agent["reputation"]
        add(
            f"| {agent['name']} | `{role_by_agent.get(agent['id'], '')}` | "
            f"{_fmt_score(reputation['bootstrap_trust_score'])} | "
            f"{reputation['successes']} | {reputation['failures']} | "
            f"{_fmt_score(reputation['outcome_score'])} | "
            f"{_fmt_score(reputation['review_weight'])} | "
            f"{_fmt_score(reputation['review_adjustment'])} | "
            f"{_fmt_score(before.get(agent['id'], agent['trust_score']))} | "
            f"**{_fmt_score(agent['trust_score'])}** |"
        )
    add("")
    add(
        "Only validated outcomes change trust: a completed assignment with an "
        "accepted artifact is a success; a failed assignment with a rejected "
        "artifact is a failure. Reviews add a bounded adjustment."
    )
    add("")

    add("## Audit trail")
    add("")
    verify = report["audit"]["verify"]
    add(
        f"- Full audit chain verification: `valid={verify['valid']}`, "
        f"checked={verify['checked']} entries"
        + (
            f", first_bad_id={verify['first_bad_id']}, reason={verify['reason']}"
            if not verify["valid"]
            else ""
        )
        + "."
    )
    add(f"- Task-scoped audit entries: {len(report['audit']['task_entries'])}.")
    add("")
    for entry in report["audit"]["task_entries"]:
        add(
            f"- `#{entry['id']}` `{entry['ts']}` `{entry['action']}` by "
            f"`{entry['actor_type']}:{entry['actor_id']}` "
            f"({entry['entity_type']}:{entry['entity_id']})"
        )
    add("")

    add("## Reproduce")
    add("")
    add("```powershell")
    add("Set-Location D:\\Projects\\AgentMesh")
    add(".\\.venv\\Scripts\\python.exe -m workers.demo")
    add("```")
    add("")
    add(
        "The command starts an isolated live server with a fresh SQLite database, "
        "seeds synthetic identities through the operator API, runs the workers "
        "over signed HTTP, accepts and reviews the task, verifies the audit chain "
        "and rewrites this brief. Machine-readable output is in "
        "`verified_brief.json` next to this file."
    )
    add("")
    return "\n".join(lines)
