from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
RED_DIR = REPO_ROOT / "red"

IDENTITY_PATH = RED_DIR / "identity.yaml"
MEMORY_CONTRACT_PATH = RED_DIR / "memory" / "contract.yaml"

# Hard safety exclusions: never print these, even if present.
HARD_EXCLUDES = [
    "red/runtime/config.yaml",
    "**/.env",
    "**/.env.*",
    "**/*.key",
    "**/*.pem",
    "**/secrets/**",
    "**/credentials/**",
]

# Light excludes: noisy / irrelevant to "self" summary.
NOISE_EXCLUDES = [
    ".git/**",
    ".venv/**",
    "**/__pycache__/**",
    "**/*.pyc",
    "logs/**",
    "red/sandbox/**",
]


@dataclass(frozen=True)
class RepoSnapshot:
    identity: Dict[str, Any]
    memory_contract: Dict[str, Any]
    tree: List[str]


def _load_yaml(path: Path) -> Dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a YAML mapping (dict at top level).")
    return data


def _matches_any(path_str: str, patterns: Iterable[str]) -> bool:
    # fnmatch works with Unix-style globs; normalize to forward slashes.
    p = path_str.replace("\\", "/")
    return any(fnmatch.fnmatch(p, pat) for pat in patterns)


def _safe_relpath(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _walk_repo_tree() -> List[str]:
    out: List[str] = []
    for p in REPO_ROOT.rglob("*"):
        if p.is_dir():
            continue
        rel = _safe_relpath(p)

        if _matches_any(rel, HARD_EXCLUDES) or _matches_any(rel, NOISE_EXCLUDES):
            continue

        # Also avoid accidentally printing large binaries
        if p.stat().st_size > 1_000_000:  # 1 MB
            continue

        out.append(rel)
    return sorted(out)


def snapshot() -> RepoSnapshot:
    identity = _load_yaml(IDENTITY_PATH)
    memory = _load_yaml(MEMORY_CONTRACT_PATH)
    tree = _walk_repo_tree()
    return RepoSnapshot(identity=identity, memory_contract=memory, tree=tree)


def _format_kv(title: str, rows: List[Tuple[str, str]]) -> str:
    lines = [f"## {title}", ""]
    w = max((len(k) for k, _ in rows), default=0)
    for k, v in rows:
        lines.append(f"- **{k.ljust(w)}** : {v}")
    lines.append("")
    return "\n".join(lines)


def render_report(s: RepoSnapshot) -> str:
    ident = s.identity
    gov = ident.get("governance", {}) or {}
    mp = ident.get("mutation_policy", {}) or {}
    purpose = ident.get("purpose", []) or []

    mem = s.memory_contract
    q = mem.get("qdrant", {}) or {}
    e = mem.get("embeddings", {}) or {}
    ir = mem.get("ingest_rules", {}) or {}
    inc = ir.get("include", []) or []
    exc = ir.get("exclude", []) or []
    ret = mem.get("retrieval", {}) or {}

    lines: List[str] = []
    lines.append("# Red Self-Inspection Report")
    lines.append("")
    lines.append(f"- **Repo root**: `{REPO_ROOT}`")
    lines.append(f"- **Host**: `{os.uname().nodename}`")
    lines.append("")

    # Identity
    lines.append(
        _format_kv(
            "Identity",
            [
                ("name", str(ident.get("name"))),
                ("designation", str(ident.get("designation"))),
                ("owner", str(ident.get("owner"))),
            ],
        )
    )

    # Purpose
    lines.append("## Purpose")
    lines.append("")
    if purpose:
        for item in purpose:
            lines.append(f"- {item}")
    else:
        lines.append("- (no purpose listed)")
    lines.append("")

    # Governance
    lines.append(
        _format_kv(
            "Governance",
            [
                ("approval_required", str(gov.get("approval_required"))),
                ("audit_required", str(gov.get("audit_required"))),
            ],
        )
    )

    # Mutation policy
    lines.append(
        _format_kv(
            "Mutation Policy",
            [
                ("core", str(mp.get("core"))),
                ("modules", str(mp.get("modules"))),
                ("runtime", str(mp.get("runtime"))),
                ("sandbox", str(mp.get("sandbox"))),
            ],
        )
    )

    # Memory contract summary
    lines.append(
        _format_kv(
            "Memory Contract",
            [
                ("version", str(mem.get("version"))),
                ("qdrant", f'{q.get("host")}:{q.get("port")} / {q.get("collection")}'),
                ("embedding_model", str(e.get("model"))),
                ("retrieval.top_k", str(ret.get("top_k"))),
                ("retrieval.min_score", str(ret.get("min_score"))),
                ("retrieval.cite_sources", str(ret.get("cite_sources"))),
            ],
        )
    )

    lines.append("## Memory Ingest Rules")
    lines.append("")
    lines.append("**Include:**")
    for x in inc:
        lines.append(f"- `{x}`")
    lines.append("")
    lines.append("**Exclude:**")
    for x in exc:
        lines.append(f"- `{x}`")
    lines.append("")

    # Repo tree (what Red considers relevant to inspect)
    lines.append("## Repo Files Considered (safe view)")
    lines.append("")
    lines.append("> This list excludes runtime secrets, sandbox artifacts, and noisy caches.")
    lines.append("")
    for rel in s.tree:
        lines.append(f"- `{rel}`")
    lines.append("")

    return "\n".join(lines)


def main() -> int:
    try:
        s = snapshot()
        print(render_report(s))
        return 0
    except Exception as e:
        print("FATAL: self-inspection failed.")
        print(str(e))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
