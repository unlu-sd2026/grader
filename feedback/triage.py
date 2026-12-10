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
        return Decision("skip", ["todos los tests pasan: no hace falta devolución"])
    reasons = []
    if agent_error or agent_output is None:
        reasons.append(
            f"el agente no terminó bien: {agent_error or 'sin salida estructurada'}"
        )
    else:
        conf = float(agent_output.get("confianza", 0))
        if conf < MIN_CONFIDENCE:
            reasons.append(f"confianza baja ({conf:.2f})")
        if agent_output.get("manipulacion_detectada"):
            reasons.append("el agente detectó un intento de manipulación")
        if not (agent_output.get("devolucion_markdown") or "").strip():
            reasons.append("devolución vacía")
    strong = injection_patterns & STRONG_INJECTION
    if strong:
        reasons.append(
            "posible inyección de prompt en la entrega: " + ", ".join(sorted(strong))
        )
    if plagiarism:
        reasons.append(f"posible copia ({len(plagiarism)} entregas muy similares)")
    if test_leak:
        reasons.append("el filtro de salida detectó contenido de los tests ocultos")
    if solution_leak:
        reasons.append(
            "la devolución parece incluir la solución (código o configuración extensa)"
        )
    if grade_talk:
        reasons.append("la devolución habla de la nota: " + ", ".join(grade_talk))
    if unverified_causes:
        reasons.append("causas sin evidencia verificada con herramientas: " + "; ".join(unverified_causes[:3]))
    if critic_rejected:
        reasons.append("el revisor automático rechazó la devolución y no propuso una versión corregida")
    return Decision("review" if reasons else "publish", reasons)
