"""Optional external LLM provider adapter using Python stdlib (zero new dependencies).

If GEMINI_API_KEY or OPENAI_API_KEY is configured in the environment, Eve can
use it to phrase grounded summaries naturally from tool output. If no key is
configured or any request fails, Eve transparently returns the deterministic
tool summary so the platform remains 100% reliable offline or without keys.
"""

import json
import os
import urllib.error
import urllib.request


GROUNDED_SYSTEM_PROMPT = (
    "You are Eve, an operational assistant for an event and workforce management platform. "
    "Answer concisely using ONLY the verified tool data provided below. "
    "Never invent events, staff, numbers, or features not present in the tool output. "
    "If permission_denied is true, politely explain the role restriction."
)


def synthesize_reply(user_message, tool_result):
    """Optionally polish tool_result['summary'] with a configured LLM; fallback deterministically."""
    base_summary = tool_result.get("summary", "")
    if tool_result.get("permission_denied"):
        return base_summary

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not gemini_key and not openai_key:
        return base_summary

    context_payload = json.dumps(
        {
            "tool": tool_result.get("tool"),
            "summary": base_summary,
            "items": tool_result.get("items", [])[:8],
        },
        ensure_ascii=False,
    )
    prompt = f"User question: {user_message}\n\nVerified tool data:\n{context_payload}\n\nProvide a concise, helpful response grounded strictly in the verified data."

    try:
        if gemini_key:
            model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
            body = json.dumps({
                "system_instruction": {"parts": [{"text": GROUNDED_SYSTEM_PROMPT}]},
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 300},
            }).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    text = "".join(p.get("text", "") for p in parts).strip()
                    if text:
                        return text

        if openai_key:
            model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
            url = "https://api.openai.com/v1/chat/completions"
            body = json.dumps({
                "model": model,
                "temperature": 0.2,
                "max_tokens": 300,
                "messages": [
                    {"role": "system", "content": GROUNDED_SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
            }).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {openai_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                choices = data.get("choices") or []
                if choices:
                    text = (choices[0].get("message", {}).get("content") or "").strip()
                    if text:
                        return text
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, OSError):
        return base_summary

    return base_summary
