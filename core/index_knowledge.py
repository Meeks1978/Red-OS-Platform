from __future__ import annotations

import fnmatch
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
RED_DIR = REPO_ROOT / "red"
MEMORY_CONTRACT_PATH = RED_DIR / "memory" / "contract.yaml"

# Hard safety exclusions: never read these.
HARD_EXCLUDES = [
    "red/runtime/config.yaml",
    "**/.env",
    "**/.env.*",
    "**/*.key",
    "**/*.pem",
    "**/*.crt",
    "**/*.p12",
    "**/*.keystore",
    "**/secrets/**",
    "**/credentials/**",
]

# Noise we don't index as "knowledge"
NOISE_EXCLUDES = [
    ".git/**",
    ".venv/**",
    "**/__pycache__/**",
    "**/*.pyc",
    "logs/**",
    "red/sandbox/**",
]

# Default knowledge roots (if docs/ doesn't exist, that's okay)
DEFAULT_KNOWLEDGE_GLOBS = [
    "docs/**",
    "red/modules/**",
    "red/runtime/README.md",
    "red/core/README.md",
    "README.md",
]


@dataclass(frozen=True)
class DocEntry:
    relpath: str
    sha256: str
    bytes: int
    title: str
    summary: str
    first_heading: Optional[str]


def _load_yaml(path: Path) -> Dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a YAML mapping (dict at top level).")
    return data


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _matches_any(rel: str, patterns: Iterable[str]) -> bool:
    p = rel.replace("\\", "/")
    return any(fnmatch.fnmatch(p, pat) for pat in patterns)


def _hash_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _read_text_safe(path: Path) -> str:
    # Read UTF-8 with fallback replacement to avoid crashing on odd encodings.
    return path.read_text(encoding="utf-8", errors="replace")


def _extract_title_and_heading(text: str, fallback: str) -> Tuple[str, Optional[str]]:
    """
    Try to pull a reasonable title / first heading from markdown-ish text.
    """
    lines = [ln.strip() for ln in text.splitlines()]
    # Title: first non-empty line or first '#'
    first_heading = None
    for ln in lines:
        if not ln:
            continue
        if ln.startswith("#"):
            first_heading = ln.lstrip("#").strip()
            return first_heading, first_heading
        return ln[:120], None
    return fallback, None


def _summarize_deterministic(text: str, max_lines: int = 12) -> str:
    """
    Deterministic summary: pick informative lines without an LLM.
    Rule: keep headings + bullet points + key sentences, capped.
    """
    keep: List[str] = []
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith("#") or ln.startswith("-") or ln.startswith("*") or ln.startswith("##"):
            keep.append(ln)
        elif len(ln) < 140 and any(k in ln.lower() for k in ("purpose", "policy", "contract", "module", "usage", "how", "setup", "config")):
            keep.append(ln)
        if len(keep) >= max_lines:
            break

    if not keep:
        # fallback: first few non-empty lines
        for raw in text.splitlines():
            ln = raw.strip()
            if ln:
                keep.append(ln)
            if len(keep) >= min(6, max_lines):
                break

    return " / ".join(keep)[:800]


def _allowed_by_memory_contract(rel: str, contract: Dict[str, Any]) -> bool:
    """
    Enforce memory ingest rules:
    - must match at least one include
    - must match no exclude
    """
    ir = contract.get("ingest_rules", {}) or {}
    include = ir.get("include", []) or []
    exclude = ir.get("exclude", []) or []

    if not include:
        return False

    if not any(fnmatch.fnmatch(rel, pat) for pat in include):
        return False

    if any(fnmatch.fnmatch(rel, pat) for pat in exclude):
        return False

    return True


def _candidate_files() -> List[Path]:
    """
    Find candidates under DEFAULT_KNOWLEDGE_GLOBS, then apply safety exclusions.
    """
    found: List[Path] = []

    for glob in DEFAULT_KNOWLEDGE_GLOBS:
        # rglob expects patterns relative to base; use REPO_ROOT as base.
        # For single files, this works too if they exist.
        if glob.endswith("/**"):
            base = REPO_ROOT / glob[:-3]  # strip /**
            if base.exists():
                for p in base.rglob("*"):
                    if p.is_file():
                        found.append(p)
        else:
            p = REPO_ROOT / glob
            if p.exists() and p.is_file():
                found.append(p)

    # Deduplicate
    uniq = []
    seen = set()
    for p in found:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            uniq.append(p)

    # Filter out excluded/noise/hard
    out: List[Path] = []
    for p in uniq:
        rel = _rel(p)
        if _matches_any(rel, HARD_EXCLUDES) or _matches_any(rel, NOISE_EXCLUDES):
            continue
        # Skip huge files & binaries
        if p.stat().st_size > 2_000_000:  # 2MB
            continue
        # Only index text-ish files by extension
        if p.suffix.lower() not in (".md", ".txt", ".yaml", ".yml", ".py", ".json"):
            # allow README without extension (rare)
            if p.name.lower().startswith("readme"):
                out.append(p)
            continue
        out.append(p)

    return sorted(out, key=lambda x: _rel(x))


def build_index() -> Tuple[Dict[str, Any], List[DocEntry]]:
    contract = _load_yaml(MEMORY_CONTRACT_PATH)

    entries: List[DocEntry] = []
    for p in _candidate_files():
        rel = _rel(p)

        # Enforce ingest rules for "knowledge index"
        # BUT: allow READMEs even if not included (useful for humans)
        included = _allowed_by_memory_contract(rel, contract)
        is_readme = p.name.lower().startswith("readme")

        if not (included or is_readme):
            continue

        raw_bytes = p.read_bytes()
        sha = _hash_bytes(raw_bytes)
        text = _read_text_safe(p)
        title, heading = _extract_title_and_heading(text, fallback=p.name)
        summary = _summarize_deterministic(text)

        entries.append(
            DocEntry(
                relpath=rel,
                sha256=sha,
                bytes=len(raw_bytes),
                title=title,
                summary=summary,
                first_heading=heading,
            )
        )

    meta = {
        "repo_root": str(REPO_ROOT),
        "host": os.uname().nodename,
        "count": len(entries),
        "memory_collection": (contract.get("qdrant", {}) or {}).get("collection"),
        "embedding_model": (contract.get("embeddings", {}) or {}).get("model"),
    }
    return meta, entries


def render_index(meta: Dict[str, Any], entries: List[DocEntry]) -> str:
    lines: List[str] = []
    lines.append("# Red Knowledge Index (deterministic)")
    lines.append("")
    lines.append(f"- **Repo root**: `{meta.get('repo_root')}`")
    lines.append(f"- **Host**: `{meta.get('host')}`")
    lines.append(f"- **Docs indexed**: `{meta.get('count')}`")
    lines.append(f"- **Memory collection**: `{meta.get('memory_collection')}`")
    lines.append(f"- **Embedding model**: `{meta.get('embedding_model')}`")
    lines.append("")

    # Group by top-level prefix for readability
    def group_key(relpath: str) -> str:
        parts = relpath.split("/")
        return parts[0] if parts else relpath

    groups: Dict[str, List[DocEntry]] = {}
    for e in entries:
        groups.setdefault(group_key(e.relpath), []).append(e)

    for g in sorted(groups.keys()):
        lines.append(f"## {g}/")
        lines.append("")
        for e in groups[g]:
            lines.append(f"### `{e.relpath}`")
            lines.append(f"- **sha256**: `{e.sha256[:12]}…`")
            lines.append(f"- **bytes**: `{e.bytes}`")
            if e.first_heading:
                lines.append(f"- **heading**: {e.first_heading}")
            lines.append(f"- **summary**: {e.summary}")
            lines.append("")
    return "\n".join(lines)


def write_artifact(text: str) -> Path:
    out_dir = RED_DIR / "sandbox" / "artifacts"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "knowledge_index.md"
    out_path.write_text(text, encoding="utf-8")
    return out_path


def main() -> int:
    try:
        meta, entries = build_index()
        report = render_index(meta, entries)
        print(report)
        out_path = write_artifact(report)
        print(f"\nWROTE: {out_path}\n")
        return 0
    except Exception as e:
        print("FATAL: knowledge indexing failed.")
        print(str(e))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
