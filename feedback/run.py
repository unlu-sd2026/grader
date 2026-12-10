"""End-to-end runner: forks -> sandbox tests -> agent -> guardrails -> triage -> sink.

    python -m feedback.run --exercise exercise-06-cicd             # simulation (default)
    python -m feedback.run --exercise exercise-06-cicd --no-agent  # only tests + scanners, no API cost

Outputs go to out/<run_id>/ (gitignored): results.jsonl with pseudonyms only,
would_publish/ and review/ markdown files, and private/handles.csv with the
pseudonym -> handle mapping for the teacher.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .config import (
    MAX_USD_PER_RUN,
    MAX_USD_PER_STUDENT,
    PLAGIARISM_THRESHOLD,
    REPO_ROOT,
    TEST_SUITE_DIR,
)
from .guardrails import (
    BudgetExceeded,
    CostLedger,
    HiddenTestIndex,
    check_grade_talk,
    check_solution_leak,
    fingerprint,
    iter_text_files,
    scan_for_injection,
    similar_pairs,
)
from .pseudonym import pseudonym
from .publish import GitHubCommentSink, SimulationSink
from .sandbox import Sandbox, TestRun
from .sources import (
    commit_date,
    Exercise,
    Submission,
    hidden_tests_dir,
    list_fork_owners,
    load_exercises,
    shallow_clone,
    template_dir,
)
from .triage import decide


@dataclass
class ExerciseContext:
    exercise: Exercise
    template: Path
    tests: Path
    assignment: str
    leak_index: HiddenTestIndex
    system_prompt: str = ""


@dataclass
class Outcome:
    pseudo: str
    exercise: str
    sha: str | None
    tests: dict
    injection_hits: list[dict] = field(default_factory=list)
    plagiarism: list = field(default_factory=list)
    agent: dict = field(default_factory=dict)
    leak: dict = field(default_factory=dict)
    solution: dict = field(default_factory=dict)
    grade_talk: list[str] = field(default_factory=list)
    decision: str = ""
    reasons: list[str] = field(default_factory=list)
    feedback: str = ""  # kept out of results.jsonl; written to the sink only


def has_credentials() -> bool:
    # FEEDBACK_USE_CLAUDE_LOGIN=1 lets the bundled Claude Code CLI use the local Claude login
    # instead of an API key (local runs only; CI uses ANTHROPIC_API_KEY).
    return bool(
        os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
        or os.environ.get("FEEDBACK_USE_CLAUDE_LOGIN") == "1"
    )


def prepare_exercise(ex: Exercise, cache: Path, test_suite: Path) -> ExerciseContext:
    tpl = template_dir(ex, cache)
    tests = hidden_tests_dir(ex, test_suite)
    readme = next(
        (p for p in tpl.iterdir() if p.name.lower().startswith("readme")), None
    )
    assignment = (
        readme.read_text(errors="ignore")
        if readme
        else "(la plantilla no tiene README)"
    )
    public = [p.read_text(errors="ignore") for p in iter_text_files(tpl)]
    public.append((REPO_ROOT / "prompts" / "system.md").read_text())
    return ExerciseContext(ex, tpl, tests, assignment, HiddenTestIndex(tests, public))


async def process_submission(
    sub: Submission,
    ctx: ExerciseContext,
    *,
    use_agent: bool,
    sandbox_mode: str,
    ledger: CostLedger,
    plagiarism: list,
    pseudo: str | None = None,
    freeze_deps: bool = False,
) -> Outcome:
    """Tests -> (if failing) agent investigates the live sandbox -> evidence check ->
    self-critique -> deterministic filters -> triage."""
    pseudo = pseudo or pseudonym(sub.handle)
    hits = scan_for_injection(sub.workdir, ctx.template)
    freeze_before = sub.commit_date if freeze_deps else None
    sandbox = Sandbox(sub.workdir, ctx.tests, sandbox_mode, freeze_before)
    await asyncio.to_thread(sandbox.__enter__)
    try:
        testrun: TestRun = await asyncio.to_thread(sandbox.run_tests)
        out = Outcome(pseudo, ctx.exercise.name, sub.sha, testrun.summary(), [asdict(h) for h in hits], plagiarism)
        if testrun.all_passed:
            out.decision, out.reasons = "skip", ["todos los tests pasan"]
            return out
        if not use_agent:
            out.decision, out.reasons = "agent_not_run", ["agente deshabilitado (--no-agent)"]
            return out
        return await _investigate(out, sub, ctx, sandbox, testrun, hits, ledger, plagiarism)
    finally:
        await asyncio.to_thread(sandbox.__exit__, None, None, None)


def _filters(ctx: ExerciseContext, text: str) -> tuple[dict, dict, list[str], list[str]]:
    leak = ctx.leak_index.check(text)
    sol = check_solution_leak(text)
    grade = check_grade_talk(text)
    findings = []
    if leak.leaked:
        findings.append("posible contenido de los tests ocultos (citas casi literales)")
    if sol.leaked:
        findings.append(f"código o configuración extensa (bloque de {sol.max_code_block_lines} líneas)")
    if grade:
        findings.append("menciona la nota: " + ", ".join(grade))
    leak_d = {"leaked": leak.leaked, "ngram_hits": len(leak.ngram_hits), "literal_hits": len(leak.literal_hits)}
    return leak_d, {"leaked": sol.leaked, **asdict(sol)}, grade, findings


async def _investigate(out, sub, ctx, sandbox, testrun, hits, ledger, plagiarism) -> Outcome:
    from .agent import build_system_prompt, build_user_prompt, critique, run_agent, unverified_causes

    if not ctx.system_prompt:
        ctx.system_prompt = build_system_prompt(ctx.exercise.name, ctx.assignment)
    try:
        cap = ledger.next_student_cap()
    except BudgetExceeded as e:
        out.decision, out.reasons = "review", [str(e)]
        return out

    res = await run_agent(
        system_prompt=ctx.system_prompt,
        user_prompt=build_user_prompt(out.pseudo, testrun, hits, sandbox.live),
        student_dir=sub.workdir,
        template_dir=ctx.template,
        sandbox=sandbox,
        budget_usd=cap,
    )
    ledger.add(res.cost_usd)
    output, err = res.output, res.error
    draft = (output or {}).get("devolucion_markdown", "")
    unverified = unverified_causes(output, res.tool_calls)

    # Evaluator-optimizer: a tool-less critic reviews the draft against the rules.
    critic: dict = {}
    final = draft
    if draft and not err:
        *_, findings = _filters(ctx, draft)
        crit = await critique(draft, (output or {}).get("causas") or [], findings, max(0.05, cap - res.cost_usd))
        ledger.add(crit.cost_usd)
        c = crit.output or {}
        critic = {
            "ran": crit.output is not None,
            "aprobada": c.get("aprobada"),
            "problemas": c.get("problemas") or [],
            "reescribio": bool(not c.get("aprobada") and (c.get("devolucion_revisada") or "").strip()),
            "error": crit.error,
        }
        if critic["reescribio"]:
            final = c["devolucion_revisada"]

    leak, sol, grade, _ = _filters(ctx, final)
    out.leak, out.solution, out.grade_talk = leak, sol, grade
    out.agent = {
        "cost_usd": round(res.cost_usd, 4),
        "turns": res.num_turns,
        "subtype": res.subtype,
        "usage": {k: v for k, v in res.usage.items() if isinstance(v, int | float)},
        "tool_calls": res.tool_calls,
        "tools_used": sorted({t["tool"] for t in res.tool_calls if t.get("tool") != "initial_tests"}),
        "live_sandbox": sandbox.live,
        "error": err,
        "confianza": (output or {}).get("confianza"),
        "manipulacion_detectada": (output or {}).get("manipulacion_detectada"),
        "causas": (output or {}).get("causas"),
        "causas_sin_verificar": unverified,
        "critico": critic,
        "notas_para_docente": (output or {}).get("notas_para_docente"),
    }
    d = decide(
        all_passed=False,
        agent_output=output,
        agent_error=err,
        injection_patterns={h.pattern for h in hits},
        plagiarism=plagiarism,
        test_leak=leak["leaked"],
        solution_leak=sol["leaked"],
        grade_talk=grade,
        unverified_causes=unverified,
        critic_rejected=bool(critic.get("ran") and critic.get("aprobada") is False and not critic.get("reescribio")),
    )
    out.decision, out.reasons, out.feedback = d.action, d.reasons, final
    return out


def _public_record(o: Outcome) -> dict:
    d = asdict(o)
    d.pop("feedback")
    # Scanner snippets may quote student text; keep file + pattern only.
    d["injection_hits"] = [
        {"file": h["file"], "pattern": h["pattern"]} for h in o.injection_hits
    ]
    return d


async def main_async(args) -> int:
    exercises = load_exercises()
    names = [args.exercise] if args.exercise else list(exercises)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(args.out) / run_id
    cache = Path(args.out) / "_cache"
    (out_dir / "private").mkdir(parents=True, exist_ok=True)
    use_agent = not args.no_agent
    if use_agent and not has_credentials():
        print(
            "Falta ANTHROPIC_API_KEY (o CLAUDE_CODE_OAUTH_TOKEN). Usá --no-agent para correr sin el agente."
        )
        return 2
    if args.publish:
        GitHubCommentSink(
            os.environ.get("GH_TOKEN", "")
        )  # raises unless explicitly allowed
        print(
            "Publicación real no implementada en el lazo principal todavía: abortando por seguridad."
        )
        return 2

    sink = SimulationSink(out_dir)
    ledger = CostLedger(args.max_run_usd, args.max_student_usd)
    mapping = []
    with (out_dir / "results.jsonl").open("w") as fh:
        for name in names:
            ctx = prepare_exercise(exercises[name], cache, Path(args.test_suite))
            forks = list_fork_owners(ctx.exercise)
            if args.only:
                forks = [f for f in forks if f[0] in set(args.only)]
            forks = forks[: args.limit] if args.limit else forks
            print(f"\n== {name}: {len(forks)} forks")
            subs = []
            for handle, repo in forks:
                dest = cache / "forks" / name / handle
                sha = shallow_clone(repo, dest)
                if sha:
                    subs.append(Submission(ctx.exercise, handle, repo, sha, dest, commit_date(dest)))
            fps = {s.handle: fingerprint(s.workdir, ctx.template) for s in subs}
            sim = similar_pairs(fps, PLAGIARISM_THRESHOLD)
            for s in subs:
                pseudo = pseudonym(s.handle)
                plag = [(pseudonym(h), r) for h, r in sim.get(s.handle, [])]
                o = await process_submission(
                    s,
                    ctx,
                    use_agent=use_agent,
                    sandbox_mode=args.sandbox,
                    ledger=ledger,
                    plagiarism=plag,
                    pseudo=pseudo,
                    freeze_deps=args.freeze_deps,
                )
                mapping.append((pseudo, s.handle, s.repo_full, s.sha))
                fh.write(json.dumps(_public_record(o), ensure_ascii=False) + "\n")
                fh.flush()
                t = o.tests
                print(
                    f"  {pseudo}: {t['passed']}/{t['total']} -> {o.decision} {'; '.join(o.reasons)[:140]}"
                )
                if o.decision in ("publish", "review") and o.feedback:
                    sink.emit(
                        pseudo,
                        name,
                        o.decision,
                        o.feedback,
                        {"reasons": o.reasons, "agent": o.agent},
                    )
            if not args.keep_clones:
                shutil.rmtree(cache / "forks" / name, ignore_errors=True)
    with (out_dir / "private" / "handles.csv").open("w", newline="") as fh:
        csv.writer(fh).writerows([("pseudonym", "handle", "repo", "sha"), *mapping])
    print(f"\nListo. Gasto total: USD {ledger.spent:.2f}. Salida en {out_dir}")
    return 0


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description="Agente de devolución formativa (modo simulación por defecto)."
    )
    ap.add_argument("--exercise", help="Nombre del ejercicio (por defecto, todos)")
    ap.add_argument("--only", nargs="*", help="Procesar solo estos handles")
    ap.add_argument(
        "--limit", type=int, default=0, help="Máximo de forks por ejercicio"
    )
    ap.add_argument(
        "--no-agent",
        action="store_true",
        help="Solo tests y escáneres, sin llamar al modelo",
    )
    ap.add_argument("--sandbox", choices=["static", "compose"], default="static")
    ap.add_argument(
        "--freeze-deps",
        action="store_true",
        help="Limitar dependencias sin fijar a lo publicado antes del commit (replay histórico)",
    )
    ap.add_argument("--test-suite", default=str(TEST_SUITE_DIR))
    ap.add_argument("--out", default=str(REPO_ROOT / "out"))
    ap.add_argument("--max-run-usd", type=float, default=MAX_USD_PER_RUN)
    ap.add_argument("--max-student-usd", type=float, default=MAX_USD_PER_STUDENT)
    ap.add_argument("--keep-clones", action="store_true")
    ap.add_argument(
        "--publish",
        action="store_true",
        help="Deshabilitado salvo FEEDBACK_ALLOW_PUBLISH=1",
    )
    return ap.parse_args(argv)


def main(argv=None) -> int:
    return asyncio.run(main_async(parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
