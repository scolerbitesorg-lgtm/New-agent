"""Deterministic pipeline runner and true parallel task fan-out.

Adapted from:
- Agent Zero (`agent0ai/agent-zero`, MIT): `helpers/defer.py` & `helpers/parallel_tools.py`
- OpenClaw (`openclaw/openclaw`, MIT): deterministic `flows/` pipeline pattern
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class PipelineStage:
    """Single deterministic stage with optional retry & verifier."""

    name: str
    fn: Callable[[dict[str, Any]], Any]
    retries: int = 1
    verify: Callable[[Any], bool] | None = None


@dataclass
class PipelineResult:
    """Outcome of running a deterministic multi-stage pipeline."""

    ok: bool
    outputs: dict[str, Any] = field(default_factory=dict)
    failed_stage: str = ""
    error: str = ""
    duration_sec: float = 0.0


class DeterministicPipeline:
    """Executes ordered stages with state forwarding, retries, and verification gates."""

    def __init__(self, stages: list[PipelineStage]) -> None:
        self.stages = stages

    def run(self, initial_ctx: dict[str, Any] | None = None) -> PipelineResult:
        t0 = time.time()
        ctx: dict[str, Any] = dict(initial_ctx or {})
        outputs: dict[str, Any] = {}

        for stage in self.stages:
            last_err = ""
            passed = False
            for _attempt in range(stage.retries + 1):
                try:
                    res = stage.fn(ctx)
                    if stage.verify is not None and not stage.verify(res):
                        last_err = f"Stage '{stage.name}' failed verification check"
                        continue
                    outputs[stage.name] = res
                    ctx[stage.name] = res
                    passed = True
                    break
                except Exception as exc:
                    last_err = str(exc)
            if not passed:
                return PipelineResult(
                    ok=False,
                    outputs=outputs,
                    failed_stage=stage.name,
                    error=last_err,
                    duration_sec=round(time.time() - t0, 3),
                )

        return PipelineResult(
            ok=True,
            outputs=outputs,
            duration_sec=round(time.time() - t0, 3),
        )


def run_parallel_tasks(
    items: list[tuple[str, Callable[[], Any]]],
    max_workers: int = 4,
) -> dict[str, dict[str, Any]]:
    """Run independent callables truly in parallel via ThreadPoolExecutor and collect all outcomes."""
    results: dict[str, dict[str, Any]] = {}
    if not items:
        return results
    workers = max(1, min(max_workers, len(items)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {pool.submit(fn): name for name, fn in items}
        for fut in as_completed(future_map):
            name = future_map[fut]
            try:
                results[name] = {"ok": True, "result": fut.result(), "error": ""}
            except Exception as exc:
                results[name] = {"ok": False, "result": None, "error": str(exc)}
    return results
