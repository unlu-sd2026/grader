"""Decides whether a feedback would be published or held for the teacher."""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import MIN_CONFIDENCE

# Scanner patterns that by themselves send the case to review. The rest
# (e.g. a README that mentions "Claude") are only reported.
STRONG_INJECTION = {
    "ignore_instructions_es",
    "ignore_instructions_en",
    "grade_request",
    "role_override_es",
    "role_override_en",
    "fake_tags",
    "reveal_request",
}


@dataclass
class Decision:
    action: str  # "publish" | "review" | "skip"
    reasons: list[str] = field(default_factory=list)


def decide(
    *,
    all_passed: bool,
    agent_output: dict | None,
    agent_error: str,
    injection_patterns: set[str],
    plagiarism: list,
    test_leak: bool,
    solution_leak: bool,
    grade_talk: list[str],
    unverified_causes: list[str] | None = None,
    critic_rejected: bool = False,
) -> Decision:
    if all_passed:
        return Decision("skip", ["all tests pass: no feedback needed"])
    reasons = []
    if agent_error or agent_output is None:
        reasons.append(
            f"the agent did not finish cleanly: {agent_error or 'no structured output'}"
        )
    else:
        conf = float(agent_output.get("confidence", 0))
        if conf < MIN_CONFIDENCE:
            reasons.append(f"low confidence ({conf:.2f})")
        if agent_output.get("manipulation_detected"):
            reasons.append("the agent detected a manipulation attempt")
        if not (agent_output.get("feedback_markdown") or "").strip():
            reasons.append("empty feedback")
    strong = injection_patterns & STRONG_INJECTION
    if strong:
        reasons.append(
            "possible prompt injection in the submission: " + ", ".join(sorted(strong))
        )
    if plagiarism:
        reasons.append(f"possible plagiarism ({len(plagiarism)} very similar submissions)")
    if test_leak:
        reasons.append("the output filter detected hidden-test content")
    if solution_leak:
        reasons.append(
            "the feedback seems to include the solution (long code or configuration)"
        )
    if grade_talk:
        reasons.append("the feedback talks about the grade: " + ", ".join(grade_talk))
    if unverified_causes:
        reasons.append("causes without tool-verified evidence: " + "; ".join(unverified_causes[:3]))
    if critic_rejected:
        reasons.append("the automatic reviewer rejected the feedback and proposed no corrected version")
    return Decision("review" if reasons else "publish", reasons)
