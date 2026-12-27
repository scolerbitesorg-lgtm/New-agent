"""Validate every configured model ID in provider_catalog.py with a real 1-token call.

Never marks a model verified without a real HTTP 200 response.
Dead/404 model IDs are explicitly recorded into `catalog_overrides.json` (never silently dropped).

Usage:
    python3 -m aro_core.validate_catalog [--out path/to/report.json] [--overrides path/to/catalog_overrides.json]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from aro_core.config import AROConfig
from aro_core.router import ModelRouter


def validate_keyed_models(overrides_path: Path | None = None) -> dict:
    """Call each model belonging to a KEYED provider with max_tokens=1 and report 200 vs 404/error."""
    cfg = AROConfig.load()
    router = ModelRouter()
    results: dict = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "verified": [],
        "failed": [],
        "skipped_unkeyed": 0,
        "overrides_file": str(overrides_path or (cfg.home / "catalog_overrides.json")),
    }

    dead_routes: list[str] = []
    for ep in router._all_routes():
        raw = router._resolve_raw_keys(ep)
        if not raw:
            results["skipped_unkeyed"] += 1
            continue
        keys = router.key_pool.split_keys(raw)
        if not keys:
            results["skipped_unkeyed"] += 1
            continue
        try:
            reply = router._invoke_single(
                ep,
                f"{ep.name}#probe",
                keys[0],
                [{"role": "user", "content": "hi"}],
                temperature=0.0,
                max_tokens=1,
            )
            results["verified"].append({"provider": ep.name, "model": reply["model"]})
        except Exception as exc:
            err = str(exc)
            results["failed"].append({"provider": ep.name, "model": ep.model, "error": err})
            if "HTTP 404" in err or "not found" in err.lower() or "does not exist" in err.lower():
                dead_routes.append(ep.name)

    if dead_routes:
        ov_path = Path(results["overrides_file"])
        ov_path.parent.mkdir(parents=True, exist_ok=True)
        existing: list[str] = []
        if ov_path.is_file():
            try:
                existing = [str(x) for x in json.loads(ov_path.read_text(encoding="utf-8")).get("disabled_routes", [])]
            except Exception:
                existing = []
        merged = sorted(set(existing) | set(dead_routes))
        ov_path.write_text(
            json.dumps(
                {
                    "updated_at": results["timestamp"],
                    "reason": "Failed live 1-token HTTP probe (404 / model not found)",
                    "disabled_routes": merged,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(
            f"[validate_catalog] Quarantined {len(dead_routes)} dead model ID(s) into {ov_path}: {dead_routes}",
            file=sys.stderr,
        )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate ARO model catalog with live 1-token calls")
    parser.add_argument("--out", default="", help="Optional JSON report path")
    parser.add_argument("--overrides", default="", help="Optional catalog_overrides.json path")
    args = parser.parse_args()

    ov = Path(args.overrides) if args.overrides else None
    out = validate_keyed_models(overrides_path=ov)
    rendered = json.dumps(out, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    if not out["verified"] and not out["failed"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
