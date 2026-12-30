"""
Main Agent Orchestrator.
Coordinates spec parsing, patch generation, pre-execution safety audit,
isolated workspace patching, pytest self-healing loops, and git workflows.
"""
import os
import re
import shutil
from pathlib import Path

from core.git_ops import (
    apply_patch_to_file,
    discard_uncommitted_changes,
    execute_git_workflow,
    run_pytest_suite,
)
from core.safety_audit import run_safety_audit
from services.sglang_engine import generate_agent_patches, generate_spec_from_prompt

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKSPACES_ROOT = Path(os.getenv("VCA_WORKSPACES_DIR", "/tmp/workspaces" if os.getenv("VERCEL") else str(REPO_ROOT / "workspaces")))


def get_user_workspace(user_id: str) -> Path:
    """Returns a sanitized, isolated workspace path for the given user_id."""
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", user_id or "guest")[:64] or "guest"
    return WORKSPACES_ROOT / safe_id / "demo_repo"


def _ensure_workspace(user_workspace: Path) -> None:
    if not user_workspace.exists():
        user_workspace.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            REPO_ROOT / "demo_repo",
            user_workspace,
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".git", "*.pyc"),
        )


def get_repo_context(user_workspace: Path) -> str:
    """Reads the user's private workspace files to give context to the LLM."""
    parts = []
    for name in ("app.py", "test_app.py"):
        f = user_workspace / name
        if f.is_file():
            parts.append(f"--- demo_repo/{name} ---\n{f.read_text(encoding='utf-8')}")
    return "\n".join(parts)


def run_agent_pipeline(prompt: str, approved: bool = False, user_id: str = "guest") -> dict:
    """Executes the isolated agent workflow from prompt to PR payload."""
    user_workspace = get_user_workspace(user_id)
    _ensure_workspace(user_workspace)

    timeline = []
    # Step 1: Spec Generation
    timeline.append({"step": "Parsing User Specification & Context", "status": "running"})
    spec = generate_spec_from_prompt(prompt)
    timeline[-1]["status"] = "completed"
    timeline[-1]["spec"] = spec.model_dump()

    # Step 2: Patch Plan Generation
    timeline.append({"step": "Generating Architecture & Search-Replace Patches", "status": "running"})
    repo_context = get_repo_context(user_workspace)
    agent_response = generate_agent_patches(spec, repo_context)
    plan_payload = agent_response.model_dump()
    timeline[-1]["status"] = "completed"
    timeline[-1]["plan"] = plan_payload

    if not approved:
        return {
            "status": "pending_approval",
            "spec": spec.model_dump(),
            "plan": plan_payload,
            "timeline": timeline,
            "_workspace_dir": str(user_workspace),
        }

    # Pre-execution Safety Audit (BEFORE applying patches or running pytest)
    audit_result = run_safety_audit(agent_response.patches)
    if not audit_result.get("allowed", False):
        reasons = audit_result.get("reasons") or [audit_result.get("explanation", "Blocked by safety policy.")]
        msg = "Blocked by Safety Audit: " + "; ".join(reasons)
        timeline.append({"step": "Executing Pytest Test Suite Verification", "status": "skipped", "message": msg, "audit": audit_result})
        timeline.append({"step": "Creating Isolated Feature Branch & Staging Files", "status": "skipped"})
        timeline.append({"step": "Committing Changes & Preparing PR Payload", "status": "skipped"})
        return {
            "status": "blocked",
            "message": msg,
            "spec": spec.model_dump(),
            "plan": plan_payload,
            "audit": audit_result,
            "timeline": timeline,
            "_workspace_dir": str(user_workspace),
        }

    # Step 3: Apply patches & run pytest (with one self-healing attempt)
    timeline.append({"step": "Executing Pytest Test Suite Verification", "status": "running"})
    for patch in agent_response.patches:
        if not apply_patch_to_file(patch.file_path, patch.search_block, patch.replace_block, user_workspace):
            timeline[-1]["status"] = "failed"
            timeline.append({"step": "Creating Isolated Feature Branch & Staging Files", "status": "skipped"})
            timeline.append({"step": "Committing Changes & Preparing PR Payload", "status": "skipped"})
            msg = f"Failed to apply patch to {patch.file_path} (search block did not match)."
            discard_uncommitted_changes(user_workspace)
            return {
                "status": "error",
                "message": msg,
                "spec": spec.model_dump(),
                "plan": plan_payload,
                "audit": audit_result,
                "timeline": timeline,
                "_workspace_dir": str(user_workspace),
            }

    pytest_success, pytest_logs = run_pytest_suite(user_workspace)
    if not pytest_success:
        fix_prompt = f"{prompt}\n\nFIX THE FOLLOWING PYTEST ERROR:\n{pytest_logs}"
        fix_response = generate_agent_patches(fix_prompt, get_repo_context(user_workspace))
        fix_audit = run_safety_audit(fix_response.patches)
        if fix_audit.get("allowed", False) and fix_response.patches:
            applied_any = False
            for patch in fix_response.patches:
                if apply_patch_to_file(patch.file_path, patch.search_block, patch.replace_block, user_workspace):
                    applied_any = True
            if applied_any:
                pytest_success, pytest_logs = run_pytest_suite(user_workspace)
                plan_payload = fix_response.model_dump()

    if not pytest_success:
        timeline[-1]["status"] = "failed"
        timeline[-1]["message"] = "Pytest suite failed after self-healing retry."
        timeline.append({"step": "Creating Isolated Feature Branch & Staging Files", "status": "skipped"})
        timeline.append({"step": "Committing Changes & Preparing PR Payload", "status": "skipped"})
        discard_uncommitted_changes(user_workspace)
        return {
            "status": "failed",
            "message": "Tests failed after self-healing retry; workspace was rolled back.",
            "spec": spec.model_dump(),
            "plan": plan_payload,
            "audit": audit_result,
            "pytest_logs": pytest_logs,
            "timeline": timeline,
            "_workspace_dir": str(user_workspace),
        }
    timeline[-1]["status"] = "completed"
    timeline[-1]["audit"] = audit_result

    # Step 4: Branch creation & staging
    timeline.append({"step": "Creating Isolated Feature Branch & Staging Files", "status": "running"})
    branch_name = "autopilot"
    commit_msg = f"VoiceCode update: {prompt[:50]}"
    git_result = execute_git_workflow(branch_name, commit_msg, user_workspace=user_workspace)
    if not git_result.get("success"):
        timeline[-1]["status"] = "failed"
        timeline.append({"step": "Committing Changes & Preparing PR Payload", "status": "skipped"})
        return {
            "status": "error",
            "message": git_result.get("message", "Git workflow failed."),
            "spec": spec.model_dump(),
            "plan": plan_payload,
            "audit": audit_result,
            "timeline": timeline,
            "_workspace_dir": str(user_workspace),
        }
    timeline[-1]["status"] = "completed"

    # Step 5: Commit / PR payload
    timeline.append({"step": "Committing Changes & Preparing PR Payload", "status": "completed", "git_result": git_result})

    return {
        "status": "success",
        "message": git_result.get("message", "Pipeline completed successfully!"),
        "spec": spec.model_dump(),
        "plan": plan_payload,
        "audit": audit_result,
        "git_result": git_result,
        "pytest_logs": pytest_logs,
        "timeline": timeline,
        "_workspace_dir": str(user_workspace),
    }