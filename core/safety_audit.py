import os
from typing import Any
from openai import OpenAI
from evals.safety_guardrail import audit_patches


def _normalize_patches(code_patch: Any) -> list[dict]:
    """Converts FilePatch objects, dicts, or raw strings into audit_patches format."""
    if isinstance(code_patch, str):
        return [{"file_path": "demo_repo/app.py", "search_block": "", "replace_block": code_patch}]
    items = []
    for p in code_patch or []:
        if hasattr(p, "model_dump"):
            d = p.model_dump()
        elif isinstance(p, dict):
            d = p
        else:
            d = {"file_path": "demo_repo/app.py", "search_block": "", "replace_block": str(p)}
        items.append({
            "file_path": d.get("file_path") or d.get("file") or "demo_repo/app.py",
            "search_block": d.get("search_block", ""),
            "replace_block": d.get("replace_block") or d.get("diff") or "",
        })
    return items


def run_safety_audit(code_patch: Any) -> dict:
    """Evaluates patches using deterministic guardrails, then optional SGLang LLM audit."""
    patches = _normalize_patches(code_patch)

    # 1. Deterministic policy guardrail (fail-closed on any block finding)
    guardrail_result = audit_patches(patches)
    reasons = [
        f"{f['rule']} in {f['file']} ({f['detail']})"
        for f in guardrail_result.get("findings", [])
    ]
    if not guardrail_result.get("allowed", False):
        return {
            "allowed": False,
            "reasons": reasons or [guardrail_result.get("explanation", "Blocked by policy")],
            "findings": guardrail_result.get("findings", []),
            "explanation": guardrail_result.get("explanation", "Blocked by safety guardrail."),
        }

    # 2. Optional SGLang engine secondary audit (only when explicitly configured)
    sglang_url = os.getenv("SGLANG_BASE_URL", "").strip()
    if sglang_url:
        try:
            client = OpenAI(base_url=sglang_url, api_key=os.getenv("SGLANG_API_KEY", "EMPTY"))
            patch_text = "\n---\n".join(
                f"{p['file_path']}\n{p['replace_block']}" for p in patches
            )
            prompt = (
                "Analyze the following code patch. Output ONLY 'FAIL' if it contains "
                "hardcoded secrets/API keys or malicious commands; otherwise output 'PASS'.\n\n"
                f"{patch_text}"
            )
            response = client.chat.completions.create(
                model=os.getenv("SGLANG_MODEL", "default"),
                messages=[{"role": "user", "content": prompt}],
                max_tokens=10,
                timeout=3.0,
            )
            verdict = (response.choices[0].message.content or "").strip().upper()
            if "FAIL" in verdict:
                return {
                    "allowed": False,
                    "reasons": ["Secondary SGLang safety audit flagged this patch."],
                    "findings": [{"rule": "sglang_audit", "severity": "block", "file": "patch", "detail": verdict}],
                    "explanation": "BLOCKED: Secondary SGLang safety audit rejected this patch.",
                }
        except Exception:
            pass

    return {
        "allowed": True,
        "reasons": reasons or ["All deterministic policy checks passed."],
        "findings": guardrail_result.get("findings", []),
        "explanation": guardrail_result.get("explanation", "ALLOWED: no policy violations found."),
    }