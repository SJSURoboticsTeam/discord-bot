"""Turn a group of check-in updates into a short summary.

Uses Claude when ANTHROPIC_API_KEY is set; otherwise (or on any error) falls back
to a free, rule-based summary.
"""
import logging

import httpx

import config as C

log = logging.getLogger("tracker.summarize")


def _clip(text: str, limit: int = 180) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def rule_based(entries: list[dict], expected: int) -> str:
    lines = [f"{len(entries)}/{max(expected, len(entries))} check-ins submitted."]
    late = [e for e in entries if e.get("late")]
    if late:
        lines.append(f"Late: {', '.join(e['name'] for e in late)}.")

    lines.append("")
    lines.append("Progress:")
    lines += [f"• {e['name']}: {_clip(e['progress'])}" for e in entries]

    blockers = [e for e in entries if (e.get("blockers") or "").strip()]
    lines.append("")
    if blockers:
        lines.append(f"Blockers / conflicts / dependencies ({len(blockers)}):")
        lines += [f"• {e['name']}: {_clip(e['blockers'])}" for e in blockers]
    else:
        lines.append("No blockers reported.")

    steps = [e for e in entries if (e.get("next_steps") or "").strip()]
    if steps:
        lines.append("")
        lines.append("Next steps:")
        lines += [f"• {e['name']}: {_clip(e['next_steps'], 140)}" for e in steps]
    return "\n".join(lines)


async def _llm(title: str, entries: list[dict], expected: int) -> str:
    body = "\n\n".join(
        f"Member: {e['name']}{' (late)' if e.get('late') else ''}\n"
        f"Progress: {e['progress']}\n"
        f"Blockers/conflicts/dependencies: {e.get('blockers') or 'none'}\n"
        f"Next steps: {e.get('next_steps') or 'n/a'}"
        for e in entries
    )
    prompt = (
        f"You are summarizing weekly check-ins for the '{title}' part of a university "
        f"robotics team building a Mars rover. {len(entries)} of {max(expected, len(entries))} "
        "expected members submitted.\n\n"
        "Write a concise summary for team leads in plain text (no markdown headers), at most "
        "~120 words, in this order: 1) overall progress in 2-3 sentences, 2) a line starting "
        "'Blockers:' listing each blocker, conflict, or cross-team dependency with who raised it "
        "(or 'Blockers: none'), 3) a line starting 'Next:' with the main next steps. "
        "Only use facts from the updates.\n\n"
        f"Updates:\n{body}"
    )
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": C.ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": C.ANTHROPIC_MODEL,
                "max_tokens": 600,
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        resp.raise_for_status()
        data = resp.json()
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    if not text.strip():
        raise ValueError("empty LLM response")
    return text.strip()


async def summarize(title: str, entries: list[dict], expected: int) -> tuple[str, str]:
    """Returns (summary_text, generated_by)."""
    if not entries:
        msg = f"No check-ins submitted ({expected} expected)." if expected else "No check-ins this week."
        return msg, "rules"
    if C.ANTHROPIC_API_KEY:
        try:
            return await _llm(title, entries, expected), "llm"
        except Exception as exc:  # noqa: BLE001 — never let a summary failure stop the run
            log.warning("LLM summary failed for %s, using rule-based summary: %s", title, exc)
    return rule_based(entries, expected), "rules"
