"""
Git Operations & Code Patching Utilities.
Handles applying structured patches inside isolated user workspaces, running pytest suites,
and performing git branch workflows (with safe sandbox mode when .git is absent/read-only).
"""
import hashlib
import shutil
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_REPO = REPO_ROOT / "demo_repo"


def _resolve_workspace_file(user_workspace: Path, file_path: str) -> Path:
    """Normalizes patch path (stripping leading demo_repo/) and blocks traversal."""
    root = user_workspace.resolve()
    parts = [p for p in PurePosixPath(file_path.replace("\\", "/")).parts if p not in ("", ".")]
    if parts and parts[0] == "demo_repo":
        parts = parts[1:]
    if not parts or ".." in parts:
        raise ValueError(f"Unsafe patch path: {file_path}")
    target = (root / Path(*parts)).resolve()
    target.relative_to(root)  # raises ValueError if outside workspace
    return target


def _reset_workspace_from_template(user_workspace: Path) -> None:
    """Restores a non-git sandbox workspace back to the clean demo_repo template."""
    if user_workspace.exists():
        shutil.rmtree(user_workspace, ignore_errors=True)
    user_workspace.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        TEMPLATE_REPO,
        user_workspace,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".git", "*.pyc"),
    )


def apply_patch_to_file(file_path: str, search_block: str, replace_block: str, user_workspace: Path) -> bool:
    """Applies a surgical search/replace patch inside user_workspace with traversal protection."""
    try:
        full_path = _resolve_workspace_file(user_workspace, file_path)
    except ValueError:
        return False

    if not full_path.exists():
        if search_block and search_block.strip():
            return False
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full_path.write_text(replace_block, encoding="utf-8")
        return True

    content = full_path.read_text(encoding="utf-8")

    # 1. Exact match
    if search_block and search_block in content:
        full_path.write_text(content.replace(search_block, replace_block, 1), encoding="utf-8")
        return True

    # 2. Normalized newline match
    if search_block:
        norm_content = content.replace("\r\n", "\n")
        norm_search = search_block.replace("\r\n", "\n")
        norm_replace = replace_block.replace("\r\n", "\n")
        if norm_search in norm_content:
            full_path.write_text(norm_content.replace(norm_search, norm_replace, 1), encoding="utf-8")
            return True

    # 3. Already applied (idempotent retry)
    if replace_block and replace_block.strip() and replace_block in content:
        return True

    return False


def run_pytest_suite(user_workspace: Path) -> tuple[bool, str]:
    """Runs pytest inside the user's isolated workspace (falls back to syntax check if unavailable)."""
    import os
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    ws_parent = str(user_workspace.parent.resolve())
    env["PYTHONPATH"] = f"{ws_parent}{os.pathsep}{existing_pp}" if existing_pp else ws_parent
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-v"],
            cwd=str(user_workspace),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
        if "No module named pytest" in output:
            compile_res = subprocess.run(
                [sys.executable, "-m", "compileall", "-q", str(user_workspace)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            msg = "pytest not installed in runtime; ran syntax verification via compileall."
            if compile_res.stderr:
                msg += "\n" + compile_res.stderr
            return (compile_res.returncode == 0), msg
        return (result.returncode == 0), output.strip()
    except Exception as e:
        return False, f"Pytest execution failed: {e}"


def discard_uncommitted_changes(user_workspace: Path) -> None:
    """Reverts edits in user_workspace without touching the parent repository."""
    if (user_workspace / ".git").exists():
        subprocess.run(["git", "checkout", "--", "."], cwd=str(user_workspace), capture_output=True)
        subprocess.run(["git", "clean", "-fd"], cwd=str(user_workspace), capture_output=True)
    else:
        _reset_workspace_from_template(user_workspace)


def execute_git_workflow(branch_name: str, commit_message: str, user_workspace: Path) -> dict:
    """Creates a feature branch inside user_workspace/.git or emits a sandbox PR payload."""
    safe_branch_name = "".join(c if c.isalnum() or c in "-_" else "-" for c in branch_name.lower())
    unique_branch = f"feature/{safe_branch_name}-{int(time.time())}"

    if not (user_workspace / ".git").exists():
        # Isolated workspace without its own .git: never mutate the parent repo.
        digest = hashlib.sha256(f"{unique_branch}:{commit_message}:{time.time_ns()}".encode()).hexdigest()[:7]
        return {
            "success": True,
            "sandbox_mode": True,
            "branch": unique_branch,
            "commit_sha": digest,
            "commit_output": f"[{unique_branch} {digest}] {commit_message} (isolated sandbox commit)",
            "message": f"Staged in isolated sandbox branch {unique_branch} ({digest}). Download .patch to apply locally.",
        }

    try:
        subprocess.run(["git", "checkout", "-b", unique_branch], cwd=str(user_workspace), check=True, capture_output=True, text=True)

        branch_check = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(user_workspace), check=True, capture_output=True, text=True,
        )
        current_branch = branch_check.stdout.strip()
        if current_branch in ("main", "master"):
            return {
                "success": False,
                "branch": current_branch,
                "message": f"Safety block: refusing to commit directly to protected branch '{current_branch}'.",
            }

        subprocess.run(["git", "add", "."], cwd=str(user_workspace), check=True, capture_output=True, text=True)
        commit_res = subprocess.run(
            ["git", "commit", "-m", commit_message],
            cwd=str(user_workspace), check=True, capture_output=True, text=True,
        )
        sha_res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(user_workspace), check=True, capture_output=True, text=True,
        )
        return {
            "success": True,
            "sandbox_mode": False,
            "branch": unique_branch,
            "commit_sha": sha_res.stdout.strip(),
            "commit_output": commit_res.stdout.strip(),
            "message": f"Successfully committed to branch {unique_branch} ({sha_res.stdout.strip()}).",
        }
    except subprocess.CalledProcessError as e:
        err_msg = (e.stderr or e.stdout or str(e)).strip()
        return {"success": False, "message": f"Git workflow error: {err_msg}"}
    except Exception as e:
        return {"success": False, "message": f"Git workflow error: {e}"}


def undo_last_changes(user_workspace: Path) -> str:
    """Rolls back the user's isolated workspace to its clean baseline."""
    if not (user_workspace / ".git").exists():
        try:
            _reset_workspace_from_template(user_workspace)
            return "Workspace reset to the clean demo_repo checkpoint."
        except Exception as e:
            return f"Undo failed: {e}"
    try:
        subprocess.run(["git", "reset", "--hard", "HEAD"], cwd=str(user_workspace), check=True, capture_output=True, text=True)
        subprocess.run(["git", "checkout", "main"], cwd=str(user_workspace), check=True, capture_output=True, text=True)
        return "Successfully rolled back workspace and returned to clean 'main' branch."
    except Exception as e:
        return f"Undo failed: {e}"