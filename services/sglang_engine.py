import os
import re
from dotenv import load_dotenv
from openai import OpenAI
from core.schemas import AgentResponse, CodingSpec, FilePatch

load_dotenv()


def _llm_configured() -> bool:
    sglang_url = os.getenv("SGLANG_BASE_URL", "").strip()
    if sglang_url:
        return True
    fallback_key = os.getenv("FALLBACK_LLM_API_KEY", "").strip()
    return bool(fallback_key and fallback_key != "dummy-key")


def get_llm_client() -> tuple[OpenAI, str]:
    """Initializes and returns the OpenAI-compatible client (SGLang or Grok fallback)."""
    sglang_url = os.getenv("SGLANG_BASE_URL", "").strip()
    if sglang_url:
        base_url = sglang_url
        api_key = os.getenv("SGLANG_API_KEY", "EMPTY")
        model = os.getenv("SGLANG_MODEL", "Qwen/Qwen2.5-Coder-7B-Instruct")
    else:
        base_url = os.getenv("FALLBACK_LLM_BASE_URL", "https://api.x.ai/v1")
        api_key = os.getenv("FALLBACK_LLM_API_KEY", "dummy-key")
        model = os.getenv("FALLBACK_LLM_MODEL", "grok-3-mini-fast")

    client = OpenAI(base_url=base_url, api_key=api_key, timeout=15.0)
    return client, model


def _deterministic_fallback_patch(goal: str, repo_context: str) -> AgentResponse:
    """Produces a valid, runnable fallback patch for demo prompts when no LLM endpoint is reachable."""
    upper = goal.upper()
    promo_match = re.search(r"\b([A-Z]{2,10}\d{1,2})\b", upper)
    pct_match = re.search(r"(\d{1,2})\s*%", goal)
    min_match = re.search(r"over\s*\$?\s*(\d+(?:\.\d+)?)", goal, re.I)

    if "VIP20" in upper or (promo_match and "PROMO" in upper and "SAVE50" not in upper):
        code = "VIP20" if "VIP20" in upper else promo_match.group(1)
        pct = int(pct_match.group(1)) if pct_match else (20 if code == "VIP20" else 15)
        multiplier = round(1 - (pct / 100.0), 2)
        min_amt = float(min_match.group(1)) if min_match else (50.0 if code == "VIP20" else 0.0)
        cond = (
            f'    if code == "{code}":\n'
            f'        if subtotal < {min_amt:.1f}:\n'
            f'            raise ValueError("{code} requires a minimum subtotal of ${min_amt:.0f}.")\n'
            f'        return round(subtotal * {multiplier:.2f}, 2)\n'
            if min_amt > 0
            else f'    if code == "{code}":\n        return round(subtotal * {multiplier:.2f}, 2)\n'
        )
        anchor = '    if code == "SAVE20":\n        return round(subtotal * 0.80, 2)\n'
        if anchor in repo_context:
            return AgentResponse(
                plan_summary=f"Demo fallback: added {code} promo code ({pct}% off{f' over ${min_amt:.0f}' if min_amt > 0 else ''}).",
                patches=[
                    FilePatch(
                        file_path="demo_repo/app.py",
                        search_block=anchor,
                        replace_block=anchor + "\n" + cond,
                        explanation=f"Supports {code} promo code with minimum subtotal validation." if min_amt > 0 else f"Supports {code} promo code.",
                    )
                ],
            )

    if "SAVE50" in upper:
        anchor = '    if code == "SAVE50":\n        return round(subtotal * 0.50, 2)'
        if anchor in repo_context:
            replacement = '    if code == "SAVE50":\n        # Verified 50% promotional discount\n        return round(subtotal * 0.50, 2)'
            return AgentResponse(
                plan_summary="Demo fallback: SAVE50 promo code is already active; annotated rule for audit clarity.",
                patches=[
                    FilePatch(
                        file_path="demo_repo/app.py",
                        search_block=anchor,
                        replace_block=replacement,
                        explanation="Confirmed SAVE50 50% discount rule in apply_discount.",
                    )
                ],
            )

    anchor = '    return jsonify({"status": "ok", "service": "demo-checkout-api"}), 200'
    if anchor in repo_context:
        return AgentResponse(
            plan_summary=f"Demo fallback patch prepared for: {goal}",
            patches=[
                FilePatch(
                    file_path="demo_repo/app.py",
                    search_block=anchor,
                    replace_block='    return jsonify({"status": "ok", "service": "demo-checkout-api", "autopilot": True}), 200',
                    explanation="Demo fallback marker edit (configure SGLANG_BASE_URL or FALLBACK_LLM_API_KEY for live LLM edits).",
                )
            ],
        )

    return AgentResponse(
        plan_summary=f"No live LLM configured for custom request: {goal}",
        patches=[],
    )


def generate_spec_from_prompt(prompt: str) -> CodingSpec:
    """Converts a raw user prompt into a structured CodingSpec JSON."""
    if not _llm_configured():
        return CodingSpec(
            goal=prompt,
            files_hint=["demo_repo/app.py"],
            acceptance_criteria=["Passes safety audit", "Passes pytest suite"],
        )

    client, model = get_llm_client()
    system_prompt = (
        "You are an expert software architect AI. Analyze the user request and extract a JSON spec "
        "containing: goal, files_hint (list of relevant files like demo_repo/app.py), "
        "and acceptance_criteria."
    )

    try:
        completion = client.beta.chat.completions.parse(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            response_format=CodingSpec,
        )
        parsed_response = completion.choices[0].message.parsed
        if parsed_response is None:
            raise ValueError("AI returned None instead of CodingSpec.")
        return parsed_response
    except Exception as e:
        print(f"[SGLang/LLM Warning] Spec generation fallback triggered: {e}")
        return CodingSpec(
            goal=prompt,
            files_hint=["demo_repo/app.py"],
            acceptance_criteria=["Passes safety audit", "Passes pytest suite"],
        )


def generate_agent_patches(spec: CodingSpec | str, repo_context: str) -> AgentResponse:
    """Generates structured code edits (search/replace blocks) based on the spec."""
    safe_goal = spec if isinstance(spec, str) else spec.goal
    safe_hint = [] if isinstance(spec, str) else spec.files_hint

    if not _llm_configured():
        return _deterministic_fallback_patch(safe_goal, repo_context)

    client, model = get_llm_client()
    system_prompt = (
        "You are an expert coding agent. Given the goal and repository context, generate precise "
        "file patches using exact search blocks and replace blocks matching the Pydantic schema."
    )
    user_message = f"Goal: {safe_goal}\nFiles Hint: {safe_hint}\n\nRepository Context:\n{repo_context}"

    try:
        completion = client.beta.chat.completions.parse(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            response_format=AgentResponse,
        )
        parsed_response = completion.choices[0].message.parsed
        if parsed_response is None:
            raise ValueError("AI returned None instead of AgentResponse.")
        return parsed_response
    except Exception as e:
        print(f"[SGLang/LLM Warning] Patch generation fallback triggered: {e}")
        return _deterministic_fallback_patch(safe_goal, repo_context)