from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict

try:
    import yaml  # pip install pyyaml
except Exception as e:
    print("FATAL: Missing dependency 'pyyaml'. Install: pip install pyyaml")
    raise

# -----------------------------
# Paths (repo-relative)
# -----------------------------
REPO_ROOT = Path(__file__).resolve().parents[2]
RED_DIR = REPO_ROOT / "red"

IDENTITY_PATH = RED_DIR / "identity.yaml"
MEMORY_CONTRACT_PATH = RED_DIR / "memory" / "contract.yaml"

RUNTIME_CONFIG_PATH = RED_DIR / "runtime" / "config.yaml"          # local, not committed
RUNTIME_CONFIG_EXAMPLE_PATH = RED_DIR / "runtime" / "config.example.yaml"


# -----------------------------
# Simple helpers
# -----------------------------
def _load_yaml(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(str(path))
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a YAML mapping (dict at top level).")
    return data


def _require(condition: bool, msg: str) -> None:
    if not condition:
        raise ValueError(msg)


def _env_bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "y", "on")


# -----------------------------
# Domain model
# -----------------------------
@dataclass(frozen=True)
class BootContext:
    repo_root: Path
    node_id: str
    identity: Dict[str, Any]
    runtime: Dict[str, Any]
    memory_contract: Dict[str, Any]


# -----------------------------
# Validation (governance first)
# -----------------------------
def _validate_identity(identity: Dict[str, Any]) -> None:
    _require(identity.get("name") == "Red", "identity.name must be 'Red'")
    _require("governance" in identity, "identity.yaml missing 'governance'")
    _require("mutation_policy" in identity, "identity.yaml missing 'mutation_policy'")

    gov = identity["governance"]
    _require(isinstance(gov, dict), "identity.governance must be a mapping")
    _require(gov.get("approval_required") is True, "identity.governance.approval_required must be true")
    _require(gov.get("audit_required") is True, "identity.governance.audit_required must be true")

    mp = identity["mutation_policy"]
    _require(isinstance(mp, dict), "identity.mutation_policy must be a mapping")
    for k in ("core", "modules", "runtime", "sandbox"):
        _require(k in mp, f"identity.mutation_policy missing '{k}'")


def _validate_memory_contract(contract: Dict[str, Any]) -> None:
    _require(contract.get("version") == 1, "memory.contract.yaml version must be 1")

    _require("qdrant" in contract, "memory contract missing 'qdrant'")
    q = contract["qdrant"]
    _require(isinstance(q, dict), "memory.qdrant must be a mapping")
    for k in ("host", "port", "collection"):
        _require(k in q, f"memory.qdrant missing '{k}'")

    _require("embeddings" in contract, "memory contract missing 'embeddings'")
    e = contract["embeddings"]
    _require(isinstance(e, dict), "memory.embeddings must be a mapping")
    _require("model" in e, "memory.embeddings missing 'model'")

    _require("ingest_rules" in contract, "memory contract missing 'ingest_rules'")
    ir = contract["ingest_rules"]
    _require(isinstance(ir, dict), "memory.ingest_rules must be a mapping")
    _require(isinstance(ir.get("include", []), list), "memory.ingest_rules.include must be a list")
    _require(isinstance(ir.get("exclude", []), list), "memory.ingest_rules.exclude must be a list")


def _load_runtime_config() -> Dict[str, Any]:
    """
    ai-control is the brain. We require a local config.yaml, but we show the user how to create it.
    """
    if not RUNTIME_CONFIG_PATH.exists():
        example_hint = f"Missing {RUNTIME_CONFIG_PATH}. Create it by copying {RUNTIME_CONFIG_EXAMPLE_PATH} -> config.yaml"
        raise FileNotFoundError(example_hint)

    runtime = _load_yaml(RUNTIME_CONFIG_PATH)
    _require("node" in runtime and isinstance(runtime["node"], dict), "runtime config missing 'node' mapping")
    _require("id" in runtime["node"], "runtime.node missing 'id'")
    return runtime


def bootstrap() -> BootContext:
    strict = _env_bool("RED_STRICT", default=True)

    # Load identity + validate
    identity = _load_yaml(IDENTITY_PATH)
    _validate_identity(identity)

    # Load runtime + validate
    runtime = _load_runtime_config()
    node_id = str(runtime["node"]["id"])

    # Load memory contract + validate
    mem = _load_yaml(MEMORY_CONTRACT_PATH)
    _validate_memory_contract(mem)

    # ai-control expectations
    if strict:
        _require(runtime.get("tailscale", {}).get("enabled", True) is True, "ai-control expects tailscale.enabled = true")
        _require(runtime.get("ollama", {}).get("url"), "runtime.ollama.url is required on ai-control")
        _require(runtime.get("qdrant", {}).get("url"), "runtime.qdrant.url is required on ai-control")

    return BootContext(
        repo_root=REPO_ROOT,
        node_id=node_id,
        identity=identity,
        runtime=runtime,
        memory_contract=mem,
    )


def _banner(ctx: BootContext) -> str:
    mp = ctx.identity.get("mutation_policy", {})
    q = ctx.memory_contract.get("qdrant", {})
    e = ctx.memory_contract.get("embeddings", {})
    return "\n".join(
        [
            "========================================",
            " Red bootstrap OK (ai-control)",
            "========================================",
            f"Repo root:   {ctx.repo_root}",
            f"Node id:     {ctx.node_id}",
            f"Identity:    {ctx.identity.get('name')} / {ctx.identity.get('designation')}",
            "Mutation policy:",
            f"  core:      {mp.get('core')}",
            f"  modules:   {mp.get('modules')}",
            f"  runtime:   {mp.get('runtime')}",
            f"  sandbox:   {mp.get('sandbox')}",
            "Memory contract:",
            f"  qdrant:    {q.get('host')}:{q.get('port')} / {q.get('collection')}",
            f"  embed:     {e.get('model')}",
            "========================================",
        ]
    )


def main() -> int:
    try:
        ctx = bootstrap()
        print(_banner(ctx))
        return 0
    except Exception as e:
        print("FATAL: bootstrap failed.")
        print(str(e))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
