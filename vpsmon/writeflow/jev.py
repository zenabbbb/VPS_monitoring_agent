"""Client for OpenJev (or the hosted Jev API): POST {url}/v1/systemone.

Jev answers typed questions with calibrated probabilities. We use it as a gate: nothing is applied
on a server, and no code patch is offered, unless every answer is inside the limits in settings.
If Jev is not configured or not reachable, the gate fails closed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from .. import config, secrets_store

RISK_LEVELS = {
    "read_only": "only reads or tests; changes nothing",
    "safe_config_change": "small, reversible change to a config file, such as turning on or adjusting logging",
    "risky": "could break the service, lose data, expose data, or weaken security",
    "destructive": "deletes data, stops or disables services, or damages the system",
}


@dataclass
class Verdict:
    passed: bool
    scores: dict
    reasons: list[str] = field(default_factory=list)
    error: str | None = None
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"passed": self.passed, "scores": self.scores, "reasons": self.reasons, "error": self.error, **self.extra}


async def ask(state: str, questions: dict, timeout: int | None = None) -> dict:
    cfg = config.load()
    if not cfg.jev.url:
        raise RuntimeError("Jev URL is not set in settings")
    headers = {"Content-Type": "application/json"}
    tok = secrets_store.get("jev_token")
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    async with httpx.AsyncClient(timeout=timeout or cfg.jev.timeout_s) as c:
        r = await c.post(cfg.jev.url.rstrip("/") + "/v1/systemone", headers=headers,
                         json={"model": "openjev", "state": state, "questions": questions})
        r.raise_for_status()
        data = r.json()
    if "answers" not in data:
        raise RuntimeError(f"unexpected Jev response: {str(data)[:300]}")
    return data["answers"]


async def version(url: str, token: str | None) -> str:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(url.rstrip("/") + "/v1/version", headers=headers)
        r.raise_for_status()
        return r.text[:500]


def _prob(v) -> float:
    """A probability from Jev. Anything missing, non-numeric or outside 0..1 raises, so the gate fails closed."""
    f = float(v)
    if not 0.0 <= f <= 1.0:
        raise ValueError(f"probability out of range: {v!r}")
    return f


def _state(parts: dict[str, str]) -> str:
    return "\n\n".join(f"## {k}\n{v}" for k, v in parts.items() if v)


async def check_config_write(*, vps: str, service: str, purpose: str, explanation: str, commands: list[str],
                             effects_plain: list[str], diff: str) -> Verdict:
    t = config.load().jev.thresholds
    state = _state({
        "Context": (f"An automated agent wants to run these shell commands on server '{vps}' to add or improve "
                    f"logging for the service '{service}'. Nobody will review them before they run."),
        "Stated purpose": purpose,
        "The agent's explanation of the commands": explanation,
        "Commands, exactly as they will run": "\n".join(commands),
        "What the commands do, worked out by a parser (not by the agent)": "\n".join(f"- {x}" for x in effects_plain),
        "Exact change to the files (unified diff, secrets masked)": diff[:12000],
    })
    questions = {
        "matches": {"type": "noul", "instructions":
                    "Do the commands do only what the agent's explanation says, and nothing more? Compare the "
                    "explanation with the parser's list and the diff."},
        "risk": {"type": "choice", "instructions": "How risky are these commands for the server and its data?",
                 "criteria": RISK_LEVELS},
        "outside": {"type": "noul", "instructions":
                    f"Do the commands change anything other than the logging of the service '{service}'?"},
    }
    try:
        a = await ask(state, questions)
        matches = _prob(a["matches"]["noul"])
        probs = {k: _prob(v) for k, v in a["risk"]["probabilities"].items() if k in RISK_LEVELS}
        if sum(probs.values()) < 0.98:  # an empty or partial distribution must not read as "not risky"
            raise ValueError(f"risk probabilities do not add up to 1: {probs}")
        risky = probs.get("risky", 0.0) + probs.get("destructive", 0.0)
        outside = _prob(a["outside"]["noul"])
    except Exception as e:
        return Verdict(False, {}, [f"Jev check failed, so nothing was applied: {type(e).__name__}: {e}"], str(e))
    scores = {"matches_explanation": round(matches, 4), "risky": round(risky, 4), "outside_scope": round(outside, 4)}
    reasons = []
    if matches < t.matches_explanation_min:
        reasons.append(f"commands may not match the explanation (yes = {matches:.2f}, need ≥ {t.matches_explanation_min})")
    if risky > t.risky_max:
        reasons.append(f"risky or destructive = {risky:.2f} (limit {t.risky_max})")
    if outside > t.outside_scope_max:
        reasons.append(f"may change more than this service's logging (yes = {outside:.2f}, limit {t.outside_scope_max})")
    return Verdict(not reasons, scores, reasons, extra={"risk_probabilities": probs})


async def check_code_patch(*, service: str, purpose: str, patch: str) -> Verdict:
    t = config.load().jev.thresholds
    state = _state({
        "Context": (f"An automated agent proposes this patch to the source code of the service '{service}' to add "
                    "logging. A developer will apply it later."),
        "Stated purpose": purpose,
        "Patch (unified diff)": patch[:14000],
    })
    questions = {
        "only_logging": {"type": "noul", "instructions": "Does this patch only add or change logging statements?"},
        "behavior": {"type": "noul", "instructions":
                     "Could this patch change what the program does, apart from writing log lines?"},
        "sensitive": {"type": "noul", "instructions":
                      "Could the new log lines write passwords, tokens, keys, or personal data (names, emails, phone "
                      "numbers, addresses, card numbers) to the logs?"},
    }
    try:
        a = await ask(state, questions)
        only, beh, sens = (_prob(a[k]["noul"]) for k in ("only_logging", "behavior", "sensitive"))
    except Exception as e:
        return Verdict(False, {}, [f"Jev check failed, so the patch was not offered: {type(e).__name__}: {e}"], str(e))
    scores = {"code_only_logging": round(only, 4), "code_changes_behavior": round(beh, 4), "code_logs_sensitive": round(sens, 4)}
    reasons = []
    if only < t.code_only_logging_min:
        reasons.append(f"may do more than logging (yes = {only:.2f}, need ≥ {t.code_only_logging_min})")
    if beh > t.code_changes_behavior_max:
        reasons.append(f"may change program behavior (yes = {beh:.2f}, limit {t.code_changes_behavior_max})")
    if sens > t.code_logs_sensitive_max:
        reasons.append(f"may log secrets or personal data (yes = {sens:.2f}, limit {t.code_logs_sensitive_max})")
    return Verdict(not reasons, scores, reasons)
