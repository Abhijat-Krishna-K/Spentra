"""Point-in-time state of the BMad setup, read straight from the repository.

Strictly read-only. Gate state comes from _bmad/custom/gates/gate.py itself (imported, never
copied), so the dashboard can never disagree with the real gate rules. QA entrypoint drift is
judged against sync_qa_skills.wrapper(). Nothing here approves, revokes, writes or syncs.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import tomllib
from datetime import datetime, timezone
from pathlib import Path

MODEL_MARK = re.compile(r"^model:\s*(\S+)\s*# skill-models\s*$", re.M)
MODEL_LINE = re.compile(r"^model:.*$", re.M)
OWN_MODEL_LINE = re.compile(r"^model:.*# skill-models\n", re.M)
KINDS = {"brief", "prd", "architecture", "spec", "plan", "research", "technical", "story"}
ARTIFACT_SUFFIXES = {".md", ".toml"}


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(cwd: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def git_last_dates(cwd: Path, *pathspecs: str) -> dict[str, str]:
    """Map path (relative to cwd) -> ISO date of its latest commit. One git call."""
    out = _git(cwd, "log", "--relative", "--format=%x00%cI", "--name-only", "--no-renames",
               "--", *pathspecs)
    dates: dict[str, str] = {}
    current = ""
    for line in (out or "").splitlines():
        if line.startswith("\x00"):
            current = line[1:]
        elif line.strip():
            dates.setdefault(line.strip(), current)
    return dates


def read_text_safe(path: Path, warnings: list[str], rel: str) -> str:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        warnings.append(f"{rel}: not valid UTF-8; read with replacement characters")
        text = raw.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n")


def parse_frontmatter(text: str, rel: str, warnings: list[str]) -> dict[str, str]:
    """Top-level `key: value` pairs only. Warns (never drops the file) on a broken block."""
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        warnings.append(f"{rel}: frontmatter opens with --- but never closes")
        return {}
    fields = {}
    for line in text[4:end].split("\n"):
        match = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if match:
            fields[match.group(1)] = match.group(2).strip().strip("'\"")
    return fields


# --- gates (delegated to gate.py) -------------------------------------------

def gate_state(root: Path) -> dict:
    try:
        gate = _load(root / "_bmad" / "custom" / "gates" / "gate.py", "bmad_gate_readonly")
        cfg = gate.load_gates()
        pvars = gate.path_vars(root)
    except Exception as exc:  # noqa: BLE001 - surface any failure as "unavailable", with reason
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    out_folder = Path(pvars["output_folder"])
    kinds = []
    for key, kind in cfg.get("kinds", {}).items():
        entry = {"kind": key, "label": kind.get("label", key)}
        try:
            path = gate.latest_artifact(kind, pvars)
            if path is None:
                entry["state"] = "none"
            else:
                issues = gate.problems(path, cfg["gates"])
                fields = gate.approval_fields(gate.read_text(path))
                try:
                    shown = path.relative_to(out_folder.parent).as_posix()
                except ValueError:
                    shown = path.name
                entry.update(state="blocked" if issues else "approved", path=shown,
                             issues=issues, approved_by=fields.get("approved_by", ""),
                             approved_on=fields.get("approved_on", ""),
                             invalidated=any(i.startswith("changed after") for i in issues))
        except Exception as exc:  # noqa: BLE001
            entry.update(state="error", issues=[f"{type(exc).__name__}: {exc}"])
        kinds.append(entry)

    gates = cfg.get("gates", {})
    session = cfg.get("session", {})
    ref = f"{gates.get('merge_remote', 'origin')}/{gates.get('merge_branch', 'main')}"
    tip = (_git(root, "log", "-1", "--format=%cI", ref) or "").strip()
    return {
        "available": True,
        "output_folder": str(out_folder),
        "kinds": kinds,
        "policy": {
            "require_merged": bool(gates.get("require_merged")),
            "merge_ref": ref,
            "merge_ref_tip_date": tip or None,
            "approvers_restricted": bool(gates.get("approvers")),
            "kinds_configured": list(cfg.get("kinds", {})),
            "stages": {s: {"requires": v.get("requires", []), "optional": v.get("optional", [])}
                       for s, v in cfg.get("stages", {}).items()},
            "blocked_skills": session.get("blocked", []),
            "read_only_personas": session.get("read_only_personas", []),
            "personas": session.get("personas", []),
            "stage_skills": session.get("stages", []),
        },
    }


# --- artifacts --------------------------------------------------------------

def classify(parts: tuple[str, ...]) -> str:
    name = parts[-1]
    stem = name.rsplit(".", 1)[0]
    if name == "tickets.toml":
        return "tickets"
    if name == "SPEC.md":
        return "spec"
    if name == "EXPERIENCE.md":
        return "ux"
    if stem.split("-")[0] in KINDS:
        return stem.split("-")[0]
    if stem.endswith("-requirement"):
        return "requirement"
    if stem.startswith("deferred-work"):
        return "deferred-work"
    if len(parts) >= 2 and parts[-2] == stem:
        return "other-main"
    return "supporting"


def artifact_inventory(root: Path, out_folder: Path, stale_days: int) -> dict:
    warnings: list[str] = []
    if not out_folder.is_dir():
        return {"available": False, "reason": f"output folder not found: {out_folder.name}"}
    dates = git_last_dates(out_folder, ".")
    now = datetime.now(timezone.utc)
    items = []
    ignored = 0
    for path in sorted(out_folder.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(out_folder).parts
        if path.suffix not in ARTIFACT_SUFFIXES or path.name.startswith("."):
            ignored += 1
            continue
        rel = "/".join(("_bmad-output", *rel_parts))
        try:
            text = read_text_safe(path, warnings, rel) if path.suffix == ".md" else ""
        except OSError as exc:
            warnings.append(f"{rel}: unreadable ({type(exc).__name__})")
            continue
        fields = parse_frontmatter(text, rel, warnings) if text else {}
        committed = dates.get("/".join(rel_parts))
        source = "git commit" if committed else "file modified time"
        updated = committed or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        try:
            age = (now - datetime.fromisoformat(updated)).days
        except ValueError:
            age = None
        initiative = rel_parts[0] if rel_parts[0].startswith("initiative-") else "(outside initiatives)"
        layout = "archive-v6" if ("archive-v6" in rel_parts or rel_parts[0] == "archive") else "current"
        items.append({
            "path": rel, "kind": classify(rel_parts), "initiative": initiative, "layout": layout,
            "last_updated": updated, "last_updated_source": source, "age_days": age,
            "stale": layout == "current" and age is not None and age > stale_days,
            "has_approval_fields": bool(fields.get("approved_by") and fields.get("approved_hash")),
            "frontmatter_status": fields.get("status", ""),
        })
    return {"available": True, "items": items, "ignored_files": ignored,
            "stale_days": stale_days, "warnings": warnings}


# --- configuration, models, hosts -------------------------------------------

def parse_manifest(path: Path) -> dict:
    """Tiny reader for the installer manifest (stdlib has no YAML). Tolerant by design."""
    if not path.is_file():
        return {"available": False}
    text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    installation, modules, ides = {}, [], []
    section, current = "", None
    for line in text.split("\n"):
        if re.match(r"^\w", line):
            section = line.split(":")[0].strip()
            current = None
            continue
        stripped = line.strip()
        if section == "installation":
            m = re.match(r"(version|lastUpdated):\s*(\S+)", stripped)
            if m:
                installation[m.group(1)] = m.group(2)
        elif section == "modules":
            if stripped.startswith("- name:"):
                current = {"name": stripped.split(":", 1)[1].strip()}
                modules.append(current)
            elif current is not None:
                m = re.match(r"(version|lastUpdated|source):\s*(\S+)", stripped)
                if m:
                    current[m.group(1)] = m.group(2)
        elif section == "ides" and stripped.startswith("- "):
            ides.append(stripped[2:].strip())
    return {"available": True, "installation": installation, "modules": modules, "ides": ides}


def installed_skills(root: Path) -> list[str]:
    base = root / ".claude" / "skills"
    return sorted(p.name for p in base.iterdir() if (p / "SKILL.md").is_file()) if base.is_dir() else []


def model_state(root: Path) -> dict:
    path = root / "_bmad" / "custom" / "models" / "models.toml"
    if not path.is_file():
        return {"available": False, "reason": "models.toml not found"}
    cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    mapping = {skill: tier for tier, skills in cfg.get("models", {}).items() for skill in skills}
    installed = installed_skills(root)
    drift = []
    for skill, tier in sorted(mapping.items()):
        skill_file = root / ".claude" / "skills" / skill / "SKILL.md"
        if not skill_file.is_file():
            drift.append({"skill": skill, "expected": tier, "found": "skill not installed"})
            continue
        front = skill_file.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        ours = MODEL_MARK.search(front.split("\n---", 2)[0])
        if ours and ours.group(1) == tier:
            continue
        other = MODEL_LINE.search(front.split("\n---", 2)[0])
        found = (f"{ours.group(1)} (managed)" if ours else
                 f"own model line: {other.group(0)[:40]}" if other else "no model line applied")
        drift.append({"skill": skill, "expected": tier, "found": found})
    tiers = {tier: len(skills) for tier, skills in cfg.get("models", {}).items()}
    return {
        "available": True, "tiers": tiers, "mapped": len(mapping), "installed": len(installed),
        "installed_list": installed,
        "unmapped_skills": [s for s in installed if s not in mapping],
        "mapped_not_installed": [s for s in mapping if s not in installed],
        "copilot_tiers_defined": sorted(cfg.get("copilot", {})),
        "copilot_map_empty": not cfg.get("copilot"),
        "drift": drift,
    }


def qa_sync_state(root: Path) -> dict:
    """Compare host QA entrypoints with what sync_qa_skills.py would generate (no writes)."""
    script = root / "scripts" / "sync_qa_skills.py"
    source = root / "bmad-modules" / "qa" / "skills"
    if not script.is_file() or not source.is_dir():
        return {"available": False, "reason": "QA module or sync script not found"}
    try:
        sync = _load(script, "bmad_sync_qa_readonly")
        names = sorted(p.name for p in source.iterdir()
                       if p.is_dir() and p.name.startswith("bmad-agent-") and (p / "SKILL.md").is_file())
        problems = []
        for host in (".claude", ".agents"):
            for name in names:
                target = root / host / "skills" / name / "SKILL.md"
                if not target.is_file():
                    problems.append({"host": host, "skill": name, "problem": "entrypoint missing"})
                    continue
                actual = OWN_MODEL_LINE.sub("", target.read_text(encoding="utf-8").replace("\r\n", "\n"))
                if actual != sync.wrapper(name, name):
                    problems.append({"host": host, "skill": name, "problem": "differs from generated entrypoint"})
        return {"available": True, "qa_skills": len(names), "problems": problems}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


def host_state(root: Path, personas: list[str]) -> dict:
    agents = root / ".github" / "agents"
    profiles = sorted(p.name.removesuffix(".agent.md") for p in agents.glob("*.agent.md")) if agents.is_dir() else []
    prompts = root / ".github" / "prompts"
    return {
        "profiles_present": profiles,
        "personas_without_profile": [p for p in personas if p not in profiles],
        "prompt_files": sorted(p.name for p in prompts.glob("*.prompt.md")) if prompts.is_dir() else [],
        "claude_hook_present": (root / "_bmad" / "custom" / "gates" / "claude_hook.py").is_file(),
        "last_sync_recorded": False,  # link/sync scripts keep no log, so "last sync" is unknown
    }


def customization_inventory(root: Path) -> dict:
    custom = root / "_bmad" / "custom"
    dates = git_last_dates(root, "_bmad/custom", "bmad-modules/qa")
    overrides = []
    for p in sorted(custom.glob("*.toml")) if custom.is_dir() else []:
        rel = p.relative_to(root).as_posix()
        overrides.append({"name": p.name, "last_commit": dates.get(rel)})
    qa_dir = root / "bmad-modules" / "qa" / "skills"
    qa = sorted(p.name for p in qa_dir.iterdir() if p.is_dir()) if qa_dir.is_dir() else []
    return {
        "overrides": overrides,
        "qa_skill_folders": qa,
        "checklists": sorted(p.name for p in (custom / "checklists").glob("*")) if (custom / "checklists").is_dir() else [],
        "prompt_enhancer_present": (custom / "prompt-enhancer").is_dir(),
    }


def qa_module_version(root: Path) -> str:
    path = root / "bmad-modules" / "qa" / "skills" / "module.yaml"
    if path.is_file():
        match = re.search(r"^version:\s*(\S+)", path.read_text(encoding="utf-8", errors="replace"), re.M)
        if match:
            return match.group(1)
    return "not declared"


def collect_repo_state(root: Path, stale_days: int) -> dict:
    gates = gate_state(root)
    out_folder = Path(gates["output_folder"]) if gates.get("available") else Path(os.path.normpath(root / "_bmad-output"))
    personas = gates.get("policy", {}).get("personas", []) if gates.get("available") else []
    manifest = parse_manifest(root / "_bmad" / "_config" / "manifest.yaml")
    if manifest.get("available"):
        manifest["qa_module_version"] = qa_module_version(root)
    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "gates": gates,
        "artifacts": artifact_inventory(root, out_folder, stale_days),
        "versions": manifest,
        "models": model_state(root),
        "qa_sync": qa_sync_state(root),
        "hosts": host_state(root, personas),
        "customization": customization_inventory(root),
    }
