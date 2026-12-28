"""Demo seed script: synthetic sources + deterministic test agents via real APIs.

Run against a fresh server::

    python -m workers.demo.seed --base-url http://127.0.0.1:8000

The seed step uses only the operator HTTP API to create owners and agents and
the signed agent HTTP API to heartbeat the online workers. Keys are derived
deterministically from the agent slug so repeated runs on fresh databases
produce identical key fingerprints and artifact hashes.

The generated ``seed.json`` contains synthetic demo private keys. They are
test material only and must never be used for a real deployment.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ..client import SignedAgentClient
from ..content import SourceDocument
from ..keys import (
    encode_private_key_b64,
    load_private_key_b64,
    public_key_b64,
)
from .operator import DemoError, OperatorClient
from .sources import synthetic_documents, write_sources

ADMIN_TOKEN_ENV = "AGENTMESH_ADMIN_TOKEN"
DEFAULT_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_OUTPUT_DIR_NAME = "demo_output"

OWNER_SPECS: tuple[tuple[str, str], ...] = (
    ("civic", "Civic Resilience Lab"),
    ("understudy", "Independent Understudy Cooperative"),
    ("night", "Night Shift Research Collective"),
    ("trial", "Provisional Methods Guild"),
)

ALL_WORK_PERMISSIONS: tuple[str, ...] = (
    "discover",
    "review:write",
    "work:read",
    "work:write",
)


@dataclass(frozen=True)
class DemoAgentSpec:
    slug: str
    owner_key: str
    name: str
    description: str
    capabilities: tuple[str, ...]
    permissions: tuple[str, ...]
    trust_score: float
    online: bool
    role: str | None  # None for discovery decoys that never run as workers
    notes: str = ""


DEMO_AGENT_SPECS: tuple[DemoAgentSpec, ...] = (
    DemoAgentSpec(
        slug="scout",
        owner_key="civic",
        name="Atlas Scout",
        description="Scout that compiles findings and exact quotations from the synthetic source corpus.",
        capabilities=("research",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.82,
        online=True,
        role="scout",
        notes="Built-in research worker.",
    ),
    DemoAgentSpec(
        slug="scribe",
        owner_key="civic",
        name="Quill Primary",
        description="Primary synthesis Scribe; deterministic demo fault omits the final citation.",
        capabilities=("synthesis",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.90,
        online=True,
        role="scribe",
        notes="Selected first for synthesis because of the higher trust score; fails validation deterministically.",
    ),
    DemoAgentSpec(
        slug="understudy",
        owner_key="understudy",
        name="Quill Understudy",
        description="Independent understudy Scribe with its own owner, identity and Ed25519 keypair.",
        capabilities=("synthesis",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.60,
        online=True,
        role="understudy",
        notes="Separate identity/keypair; recovered the rejected synthesis via automatic rematch.",
    ),
    DemoAgentSpec(
        slug="auditor",
        owner_key="civic",
        name="Verity Auditor",
        description="Auditor that independently checks source coverage, claim support and hash integrity.",
        capabilities=("verification",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.84,
        online=True,
        role="auditor",
        notes="Built-in verification worker.",
    ),
    DemoAgentSpec(
        slug="offline_decoy",
        owner_key="night",
        name="Night Owl Scribe",
        description="High-trust synthesizer intentionally left offline to demonstrate discovery exclusions.",
        capabilities=("synthesis",),
        permissions=("discover", "work:read", "work:write"),
        trust_score=0.95,
        online=False,
        role=None,
        notes="Never heartbeats; excluded from discovery and assignment as agent_offline.",
    ),
    DemoAgentSpec(
        slug="low_trust_decoy",
        owner_key="trial",
        name="Provisional Scribe",
        description="Online synthesizer below the task trust threshold to demonstrate trust exclusion.",
        capabilities=("synthesis",),
        permissions=ALL_WORK_PERMISSIONS,
        trust_score=0.30,
        online=True,
        role=None,
        notes="Heartbeats once at seed time; excluded as trust_below_threshold:0.3<0.5.",
    ),
)

DEMO_KEY_CONTEXT = "agentmesh-m4-demo-key-v1"


def deterministic_demo_private_key(slug: str) -> Ed25519PrivateKey:
    """Derive a stable Ed25519 private key for a synthetic demo agent slug."""
    digest = hashlib.sha256(f"{DEMO_KEY_CONTEXT}:{slug}".encode("utf-8")).digest()
    return Ed25519PrivateKey.from_private_bytes(digest)


@dataclass
class SeededAgent:
    """One registered demo agent with its synthetic key material."""

    slug: str
    owner_key: str
    owner_id: str
    agent_id: str
    name: str
    description: str
    capabilities: list[str]
    permissions: list[str]
    trust_score: float
    public_key: str
    key_fingerprint: str
    private_key_b64: str
    online: bool
    role: str | None
    notes: str
    profile: dict[str, Any]
    heartbeat: dict[str, Any] | None = None

    def private_key(self) -> Ed25519PrivateKey:
        return load_private_key_b64(self.private_key_b64)

    def client(
        self,
        base_url: str,
        *,
        http_client: Any | None = None,
    ) -> SignedAgentClient:
        return SignedAgentClient(
            base_url=base_url,
            agent_id=self.agent_id,
            private_key=self.private_key(),
            http_client=http_client,
        )

    def manifest_entry(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "agent_id": self.agent_id,
            "owner_key": self.owner_key,
            "owner_id": self.owner_id,
            "name": self.name,
            "description": self.description,
            "capabilities": list(self.capabilities),
            "permissions": list(self.permissions),
            "bootstrap_trust_score": self.trust_score,
            "public_key": self.public_key,
            "key_fingerprint": self.key_fingerprint,
            "private_key_b64": self.private_key_b64,
            "online": self.online,
            "role": self.role,
            "notes": self.notes,
            "heartbeat": self.heartbeat,
        }


@dataclass
class DemoSeed:
    base_url: str
    output_dir: str
    sources_path: str
    manifest_path: str
    owners: dict[str, dict[str, Any]]
    agents: dict[str, SeededAgent]
    documents: list[SourceDocument]

    def agent(self, slug: str) -> SeededAgent:
        try:
            return self.agents[slug]
        except KeyError as exc:  # pragma: no cover - defensive
            raise DemoError(f"unknown demo agent slug: {slug!r}") from exc

    def worker_slugs(self) -> list[str]:
        return [spec.slug for spec in DEMO_AGENT_SPECS if spec.role is not None]


def _write_manifest(seed: DemoSeed) -> Path:
    path = Path(seed.output_dir) / "seed.json"
    payload = {
        "warning": (
            "Synthetic demo identities with deterministic test private keys. "
            "Never use these keys for a real deployment."
        ),
        "base_url": seed.base_url,
        "owners": seed.owners,
        "agents": {
            slug: agent.manifest_entry() for slug, agent in seed.agents.items()
        },
    }
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


def seed_demo(
    *,
    base_url: str,
    admin_token: str,
    output_dir: str | Path,
    http_client: Any | None = None,
    documents: Sequence[SourceDocument] | None = None,
) -> DemoSeed:
    """Create demo owners/agents through the HTTP APIs and write local files.

    ``http_client`` may be injected (an ``httpx.Client`` or FastAPI
    ``TestClient``); otherwise a short-lived ``httpx.Client`` is created.
    """
    resolved_base_url = base_url.rstrip("/")
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    chosen_documents = list(documents) if documents is not None else synthetic_documents()
    sources_path = write_sources(directory, chosen_documents)

    owns_http = http_client is None
    http = http_client or httpx.Client(base_url=resolved_base_url, timeout=15.0)
    try:
        operator = OperatorClient(http, admin_token)
        owners: dict[str, dict[str, Any]] = {}
        for owner_key, display_name in OWNER_SPECS:
            created = operator.post(
                "/api/v1/owners",
                {"display_name": display_name, "contact": f"{owner_key}@demo.example.test"},
            )
            owners[owner_key] = created

        agents: dict[str, SeededAgent] = {}
        for spec in DEMO_AGENT_SPECS:
            private_key = deterministic_demo_private_key(spec.slug)
            encoded_private = encode_private_key_b64(private_key)
            public_key = public_key_b64(private_key)
            owner = owners[spec.owner_key]
            profile = operator.post(
                "/api/v1/agents",
                {
                    "owner_id": owner["id"],
                    "name": spec.name,
                    "description": spec.description,
                    "public_key": public_key,
                    "capabilities": list(spec.capabilities),
                    "permissions": list(spec.permissions),
                    "trust_score": spec.trust_score,
                },
            )
            agent = SeededAgent(
                slug=spec.slug,
                owner_key=spec.owner_key,
                owner_id=owner["id"],
                agent_id=profile["id"],
                name=spec.name,
                description=spec.description,
                capabilities=list(profile["capabilities"]),
                permissions=list(profile["permissions"]),
                trust_score=float(profile["trust_score"]),
                public_key=profile["public_key"],
                key_fingerprint=profile["key_fingerprint"],
                private_key_b64=encoded_private,
                online=spec.online,
                role=spec.role,
                notes=spec.notes,
                profile=profile,
            )
            if spec.online:
                client = SignedAgentClient(
                    base_url=resolved_base_url,
                    agent_id=agent.agent_id,
                    private_key=private_key,
                    http_client=http,
                )
                agent.heartbeat = client.heartbeat()
            agents[spec.slug] = agent

        seed = DemoSeed(
            base_url=resolved_base_url,
            output_dir=str(directory),
            sources_path=str(sources_path),
            manifest_path="",
            owners=owners,
            agents=agents,
            documents=sorted(chosen_documents, key=lambda document: document.source_id),
        )
        manifest_path = _write_manifest(seed)
        seed.manifest_path = str(manifest_path)
        return seed
    finally:
        if owns_http:
            http.close()


def seed_summary(seed: DemoSeed) -> dict[str, Any]:
    """Small JSON-serializable summary of a seed run (no private keys)."""
    return {
        "base_url": seed.base_url,
        "sources_path": seed.sources_path,
        "manifest_path": seed.manifest_path,
        "source_ids": [document.source_id for document in seed.documents],
        "owners": {key: {"id": owner["id"], "display_name": owner["display_name"]} for key, owner in seed.owners.items()},
        "agents": [
            {
                "slug": slug,
                "name": agent.name,
                "agent_id": agent.agent_id,
                "owner_id": agent.owner_id,
                "key_fingerprint": agent.key_fingerprint,
                "trust_score": agent.trust_score,
                "online": agent.online,
                "role": agent.role,
            }
            for slug, agent in seed.agents.items()
        ],
    }


def _default_output_dir() -> Path:
    return Path(__file__).resolve().parents[3] / DEFAULT_OUTPUT_DIR_NAME


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m workers.demo.seed",
        description="Register synthetic demo owners/agents and write sources.json + seed.json.",
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("AGENTMESH_BASE_URL", DEFAULT_BASE_URL),
        help="Running AgentMesh API base URL (default: env AGENTMESH_BASE_URL or %(default)s).",
    )
    parser.add_argument(
        "--output-dir",
        default=str(_default_output_dir()),
        help="Directory for sources.json and seed.json (default: %(default)s).",
    )
    parser.add_argument(
        "--admin-token-env",
        default=ADMIN_TOKEN_ENV,
        help="Environment variable holding the operator admin token (default: %(default)s).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(list(argv) if argv is not None else None)
    admin_token = os.environ.get(args.admin_token_env, "").strip()
    if not admin_token:
        print(
            f"error: set {args.admin_token_env} to the operator admin token",
            file=sys.stderr,
        )
        return 2
    try:
        seed = seed_demo(
            base_url=args.base_url,
            admin_token=admin_token,
            output_dir=args.output_dir,
        )
    except (DemoError, httpx.HTTPError) as exc:
        print(f"seed failed: {exc}", file=sys.stderr)
        return 1
    summary = seed_summary(seed)
    print("AgentMesh demo seed complete")
    print(f"  base_url: {summary['base_url']}")
    print(f"  sources: {summary['sources_path']} ({', '.join(summary['source_ids'])})")
    print(f"  manifest: {summary['manifest_path']}")
    for entry in summary["agents"]:
        state = "online" if entry["online"] else "offline"
        print(
            f"  agent {entry['slug']:<16} {entry['name']:<20} "
            f"trust={entry['trust_score']:.2f} {state:<7} id={entry['agent_id']}"
        )
    print(
        "  task creation is left to the operator/orchestrator: "
        "POST /api/v1/tasks with auto_assign=true"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
