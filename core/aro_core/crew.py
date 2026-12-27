"""Multi-agent orchestration: Role Crew, Research Swarm, and Org Hierarchy helpers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from aro_core.multi_agent import RoleSpec, load_role_specs, resolve_role
from aro_core.pipeline import run_parallel_tasks

ROLE_PROMPTS: dict[str, str] = {
    "orchestrator": "Decompose complex goals, assign specialist workers, verify outputs, synthesize final deliverable.",
    "researcher": "Search multiple sources, verify numbers/dates/URLs, cite exact primary evidence.",
    "coder": "Inspect repo map, write minimal clean code, run tests, generate unified diffs.",
    "critic": "Independently test deliverables, inspect edge cases, reject incomplete or plan-only claims.",
    "browser_worker": "Navigate isolated browser profiles, extract DOM snapshots/Markdown, capture screenshots.",
}


@dataclass
class CrewAssignment:
    role: str
    goal: str


class RoleCrew:
    """Executes coordinated multi-role crews and parallel research swarms using unified Capability Lenses."""

    def __init__(
        self,
        runner: Callable[[str, str], dict[str, Any]],
        roles: dict[str, RoleSpec] | None = None,
        agents_dir: Path | None = None,
    ) -> None:
        self.runner = runner
        if roles is not None:
            self.roles = roles
        elif agents_dir is not None:
            self.roles = load_role_specs(agents_dir)
        else:
            default_dir = Path(__file__).resolve().parents[2] / "agents"
            self.roles = load_role_specs(default_dir)

    def _role_description(self, role_name: str) -> tuple[str, str]:
        spec = resolve_role(self.roles, role_name)
        if spec is not None:
            return spec.name, spec.instructions
        return role_name, ROLE_PROMPTS.get(role_name, "Execute assigned subtask thoroughly.")

    def run_crew(self, assignments: list[CrewAssignment], max_workers: int = 4) -> dict[str, Any]:
        """Execute role-based worker tasks concurrently."""
        jobs = []
        for idx, item in enumerate(assignments):
            canonical, role_desc = self._role_description(item.role)
            enriched_goal = f"[ROLE: {canonical} — {role_desc}]\n{item.goal}"
            jobs.append((f"{item.role}#{idx+1}", lambda r=canonical, g=enriched_goal: self.runner(r, g)))
        return run_parallel_tasks(jobs, max_workers=max_workers)

    def research_swarm(self, topic: str, angles: list[str] | None = None) -> dict[str, Any]:
        """Fan out parallel research sub-agents across independent angles of a topic."""
        chosen = angles or [
            f"Primary facts, dates, numbers, and official sources for: {topic}",
            f"Comparisons, benchmarks, and limitations for: {topic}",
            f"Practical examples, implementations, and risks for: {topic}",
        ]
        assignments = [CrewAssignment(role="researcher", goal=angle) for angle in chosen]
        return self.run_crew(assignments, max_workers=min(4, len(assignments)))
