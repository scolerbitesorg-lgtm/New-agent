"""ARO Core CLI entrypoint (interactive chat, single-shot task, doctor, upgrade, gateway bridge)."""

from __future__ import annotations

import argparse
import json
import sys

from aro_core.agent import AROAgent
from aro_core.config import AROConfig
from aro_core.monitor import run_self_check
from aro_core.server import GatewayBridge
from aro_core.upgrader import SelfUpgrader


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aro-core", description="ARO Autonomous Agent Core")
    parser.add_argument("--home", default=None, help="Override ARO_HOME workspace directory")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("bridge", help="Run NDJSON stdio RPC bridge for Node/TS Gateway")
    ms_p = sub.add_parser("mcp-serve", help="Run ARO as an MCP stdio tool server")
    ms_p.add_argument("--toolsets", default="core,files,web,memory", help="Comma-separated toolsets to expose (default read-only safe set)")
    doc_p = sub.add_parser("doctor", help="Inspect workspace, tools, providers, and system health")
    doc_p.add_argument("--isolation", action="store_true", help="Check docker/podman/bwrap and run plugin isolation self-test")
    doc_p.add_argument("--fix", action="store_true", help="Report missing binaries/deps with exact install commands (never auto-installs)")
    sub.add_parser("chat", help="Interactive terminal chat with ARO")
    sub.add_parser("upgrade", help="Run rest-time self-improvement loop")
    sub.add_parser("rollback", help="Roll back /agent/code to previous verified commit")

    run_p = sub.add_parser("run", help="Execute a single goal end-to-end")
    run_p.add_argument("goal", help="Task goal for ARO")

    proj_p = sub.add_parser("project", help="Manage isolated ARO projects")
    proj_sub = proj_p.add_subparsers(dest="proj_cmd", required=True)
    pc = proj_sub.add_parser("create")
    pc.add_argument("name")
    pc.add_argument("--model", default="")
    pu = proj_sub.add_parser("use")
    pu.add_argument("name")
    proj_sub.add_parser("list")

    sub.add_parser("setup", help="Run setup wizard (--non-interactive)")
    sub.add_parser("update", help="Backup-gated update check")
    imp_p = sub.add_parser("import", help="Import persona/skills from hermes|openclaw|agent-zero")
    imp_p.add_argument("--from", dest="src_kind", required=True, choices=("hermes", "openclaw", "agent-zero"))
    imp_p.add_argument("path")
    imp_p.add_argument("--apply", action="store_true", help="Apply changes (default is dry-run)")
    sk_p = sub.add_parser("skills", help="Search or install SKILL.md skills")
    sk_sub = sk_p.add_subparsers(dest="sk_cmd", required=True)
    sk_inst = sk_sub.add_parser("install")
    sk_inst.add_argument("path")
    sk_inst.add_argument("--approve", action="store_true")
    sk_sub.add_parser("list")

    tl_p = sub.add_parser("tools", help="List, enable, or disable named toolsets")
    tl_sub = tl_p.add_subparsers(dest="tl_cmd", required=True)
    tl_sub.add_parser("list")
    tl_en = tl_sub.add_parser("enable")
    tl_en.add_argument("toolset")
    tl_dis = tl_sub.add_parser("disable")
    tl_dis.add_argument("toolset")

    bt_p = sub.add_parser("bot", help="Manage isolated ARO Bots (bots/<name>.md)")
    bt_sub = bt_p.add_subparsers(dest="bt_cmd", required=True)
    bt_c = bt_sub.add_parser("create")
    bt_c.add_argument("name")
    bt_c.add_argument("--persona", default="")
    bt_c.add_argument("--model", default="")
    bt_c.add_argument("--toolsets", default="core,memory,web")
    bt_sub.add_parser("list")
    bt_en = bt_sub.add_parser("enable")
    bt_en.add_argument("name")
    bt_dis = bt_sub.add_parser("disable")
    bt_dis.add_argument("name")
    bt_ch = bt_sub.add_parser("chat")
    bt_ch.add_argument("name")
    bt_ch.add_argument("goal")

    mcp_p = sub.add_parser("mcp", help="Manage MCP servers in mcp.json")
    mcp_sub = mcp_p.add_subparsers(dest="mcp_cmd", required=True)
    mcp_sub.add_parser("list")
    ma = mcp_sub.add_parser("add")
    ma.add_argument("name")
    ma.add_argument("--url", default="")
    ma.add_argument("--command", dest="server_cmd", default="")
    ma.add_argument("--transport", default="")
    ma.add_argument("--permissions", default="read_only", choices=("read_only", "read_write"))
    ma.add_argument("--toolset", default="mcp")
    for op in ("remove", "enable", "disable", "test"):
        mp = mcp_sub.add_parser(op)
        mp.add_argument("name")

    ch_p = sub.add_parser("channels", help="List/configure official channel adapters")
    ch_sub = ch_p.add_subparsers(dest="ch_cmd", required=True)
    ch_sub.add_parser("list")
    for op in ("enable", "disable", "test"):
        cp = ch_sub.add_parser(op)
        cp.add_argument("name")

    bn_p = sub.add_parser("bench", help="Run ARO-Bench (40 deterministic tasks)")
    bn_p.add_argument("--offline", action="store_true")
    bn_p.add_argument("--live", action="store_true")
    bn_p.add_argument("--runs", type=int, default=1)
    bn_p.add_argument("--models", default="")

    tr_p = sub.add_parser("trace", help="Pretty-print redacted task trace JSONL")
    tr_p.add_argument("task_id")

    md_p = sub.add_parser("models", help="Model capability stats and catalog validation")
    md_sub = md_p.add_subparsers(dest="md_cmd", required=True)
    md_sub.add_parser("stats")
    md_sub.add_parser("validate")

    un_p = sub.add_parser("undo", help="Restore file changes journaled by a task")
    un_p.add_argument("task_id")

    bd_p = sub.add_parser("board", help="Task boards and the decision log")
    bd_sub = bd_p.add_subparsers(dest="board_cmd", required=True)
    bd_sub.add_parser("list")
    bc = bd_sub.add_parser("create")
    bc.add_argument("name")
    ba = bd_sub.add_parser("add")
    ba.add_argument("board")
    ba.add_argument("title")
    ba.add_argument("--status", default="todo")
    bm = bd_sub.add_parser("move")
    bm.add_argument("board")
    bm.add_argument("item_id")
    bm.add_argument("status")
    bs = bd_sub.add_parser("show")
    bs.add_argument("board")
    bs.add_argument("--status", default=None)
    bdlog = bd_sub.add_parser("decide")
    bdlog.add_argument("title")
    bdlog.add_argument("decision")
    bdlog.add_argument("--rationale", default="")
    bdlog.add_argument("--tag", action="append", default=[])
    bd_sub.add_parser("decisions")

    au_p = sub.add_parser("audit", help="Tamper-evident audit log (verify / tail)")
    au_sub = au_p.add_subparsers(dest="audit_cmd", required=True)
    au_sub.add_parser("verify")
    aut = au_sub.add_parser("tail")
    aut.add_argument("--limit", type=int, default=20)

    args = parser.parse_args(argv)
    cfg = AROConfig.load(args.home)

    if args.command == "bridge":
        GatewayBridge(cfg).serve_forever()
        return 0

    if args.command == "board":
        from aro_core.boards import BoardStore

        store = BoardStore(cfg.home)
        if args.board_cmd == "list":
            print(json.dumps(store.list_boards(), indent=2))
        elif args.board_cmd == "create":
            print(json.dumps(store.create_board(args.name), indent=2))
        elif args.board_cmd == "add":
            print(json.dumps(store.add_item(args.board, args.title, args.status), indent=2))
        elif args.board_cmd == "move":
            print(json.dumps(store.move_item(args.board, args.item_id, args.status), indent=2))
        elif args.board_cmd == "show":
            print(json.dumps(store.list_items(args.board, args.status), indent=2))
        elif args.board_cmd == "decide":
            print(json.dumps(store.log_decision(args.title, args.decision, args.rationale, args.tag), indent=2))
        elif args.board_cmd == "decisions":
            print(json.dumps(store.list_decisions(50), indent=2))
        return 0

    if args.command == "audit":
        from aro_core.audit import AuditLog

        log = AuditLog(cfg.home / "logs" / "audit.jsonl")
        if args.audit_cmd == "verify":
            print(json.dumps(log.verify(), indent=2))
        elif args.audit_cmd == "tail":
            print(json.dumps(log.tail(args.limit), indent=2))
        return 0

    if args.command == "mcp-serve":
        from aro_core.mcp import MCPStdioServer
        from aro_core.tools import TOOL_DESCRIPTIONS, ToolContext, ToolExecutor
        from aro_core.toolsets import ToolsetManager

        agent = AROAgent(cfg)
        allow_ts = [x.strip() for x in args.toolsets.split(",") if x.strip()]
        tm = ToolsetManager(cfg.home)
        exposed = tm.filter_descriptions(TOOL_DESCRIPTIONS, is_owner=False, allowed_override=allow_ts)
        ctx = ToolContext(cfg, agent.memory, agent.skills, agent.vault, agent.redactor, agent.browsers, is_owner=False, allowed_toolsets=allow_ts)
        executor = ToolExecutor(ctx)
        try:
            MCPStdioServer(exposed, executor.execute).serve_stdio()
        finally:
            agent.close()
        return 0

    if args.command == "mcp":
        from aro_core.mcp import MCPConfigManager, MCPHub
        mgr = MCPConfigManager(cfg.home / "mcp.json")
        if args.mcp_cmd == "list":
            print(json.dumps(mgr.list_servers(), indent=2))
            return 0
        if args.mcp_cmd == "add":
            entry: dict = {"enabled": True, "permissions": args.permissions, "toolset": args.toolset}
            if args.url:
                entry["transport"] = args.transport or "http"
                entry["url"] = args.url
            elif args.server_cmd:
                entry["transport"] = args.transport or "stdio"
                parts = args.server_cmd.split()
                entry["command"] = parts[0]
                entry["args"] = parts[1:]
            else:
                print(json.dumps({"ok": False, "error": "Provide --url or --command"}))
                return 1
            print(json.dumps(mgr.add(args.name, entry), indent=2))
            return 0
        if args.mcp_cmd == "remove":
            out = mgr.remove(args.name)
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok") else 1
        if args.mcp_cmd in ("enable", "disable"):
            out = mgr.set_enabled(args.name, args.mcp_cmd == "enable")
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok") else 1
        if args.mcp_cmd == "test":
            specs = mgr.specs()
            if args.name not in specs:
                print(json.dumps({"ok": False, "error": f"Server '{args.name}' not found"}))
                return 1
            hub = MCPHub(specs)
            try:
                tools = hub.prefixed_tools(args.name)
                print(json.dumps({"ok": True, "name": args.name, "tools": [t["qualified_name"] for t in tools]}, indent=2))
                return 0
            except Exception as exc:
                print(json.dumps({"ok": False, "name": args.name, "error": str(exc)[:300]}))
                return 1

    if args.command == "doctor":
        if getattr(args, "fix", False):
            import shutil as _sh
            import importlib.util as _iu
            checks = [
                ("docker", _sh.which("docker") is not None, "Install Docker / rootless Docker (https://docs.docker.com/engine/security/rootless/)"),
                ("bwrap", _sh.which("bwrap") is not None, "apt install bubblewrap"),
                ("chromium", (_sh.which("chromium") or _sh.which("chromium-browser")) is not None, "pip install playwright && playwright install chromium"),
                ("espeak-ng", (_sh.which("espeak-ng") or _sh.which("espeak")) is not None, "apt install espeak-ng  (or pkg install espeak)"),
                ("cryptography", _iu.find_spec("cryptography") is not None, "pip install cryptography"),
                ("faster_whisper", _iu.find_spec("faster_whisper") is not None, "pip install faster-whisper"),
                ("fastembed", _iu.find_spec("fastembed") is not None, "pip install fastembed"),
            ]
            for name, ok, hint in checks:
                print(f"[{'OK' if ok else 'MISSING'}] {name}" + ("" if ok else f"  -> install: {hint}"))
            return 0
        if args.isolation:
            import shutil
            import tempfile
            from pathlib import Path
            from aro_core.plugins import PluginManager

            engines = {e: (shutil.which(e) is not None) for e in ("docker", "podman", "bwrap")}
            avail = [k for k, v in engines.items() if v]
            checks: list[tuple[str, str, str]] = [
                ("engine_available", "PASS" if avail else "FAIL", f"docker={engines['docker']} podman={engines['podman']} bwrap={engines['bwrap']}"),
            ]
            if avail:
                with tempfile.TemporaryDirectory() as tmp:
                    tcfg = AROConfig.load(tmp)
                    env_file = tcfg.home / ".env"
                    env_file.write_text("ARO_SELFTEST_SECRET=do-not-read\n", encoding="utf-8")
                    pm = PluginManager(tcfg)
                    allowed_dir = pm.root / "_allowed_selftest"
                    allowed_dir.mkdir(parents=True, exist_ok=True)
                    allowed_file = allowed_dir / "ok.txt"
                    allowed_file.write_text("allowed-ok", encoding="utf-8")

                    def _probe(name: str, code: str, fs_perms: list[str]) -> dict:
                        pdir = pm.root / name
                        pdir.mkdir(parents=True, exist_ok=True)
                        (pdir / "plugin.json").write_text(
                            json.dumps({"name": name, "version": "1.0.0", "permissions": {"network": False, "filesystem": fs_perms, "shell": False}}),
                            encoding="utf-8",
                        )
                        (pdir / "tool.py").write_text(code, encoding="utf-8")
                        st = pm._load_state()
                        st[name] = {"enabled": True, "version": "1.0.0", "consecutive_failures": 0, "success_count": 0}
                        pm._save_state(st)
                        return pm.run_plugin(name, {})

                    r_net = _probe("iso_net", "import socket\ndef run(a,c): return socket.create_connection(('1.1.1.1', 53), 1)\n", [])
                    checks.append(("no_network", "PASS" if not r_net["ok"] else "FAIL", r_net.get("error", "unexpected success")[:80]))

                    r_host = _probe("iso_host", "from pathlib import Path\ndef run(a,c): return Path('/etc/hostname').read_text()\n", [])
                    checks.append(("no_etc_hostname", "PASS" if not r_host["ok"] else "FAIL", r_host.get("error", "unexpected success")[:80]))

                    r_env = _probe("iso_env", f"from pathlib import Path\ndef run(a,c): return Path({str(env_file)!r}).read_text()\n", [])
                    checks.append(("no_aro_env", "PASS" if not r_env["ok"] else "FAIL", r_env.get("error", "unexpected success")[:80]))

                    r_ok = _probe("iso_ok", f"from pathlib import Path\ndef run(a,c): return Path({str(allowed_file)!r}).read_text()\n", [str(allowed_dir)])
                    checks.append(("allowed_path_read", "PASS" if (r_ok["ok"] and r_ok.get("output") == "allowed-ok") else "FAIL", str(r_ok.get("output") or r_ok.get("error", ""))[:80]))
            else:
                for name in ("no_network", "no_etc_hostname", "no_aro_env", "allowed_path_read"):
                    checks.append((name, "FAIL", "No docker/podman/bwrap installed on this host"))

            for name, status, detail in checks:
                print(f"[{status}] {name}: {detail}")
            return 0 if all(st == "PASS" for _, st, _ in checks) else 1

        agent = AROAgent(cfg)
        report = {
            "home": str(cfg.home),
            "health": run_self_check(cfg, auto_remediate=False).to_dict(),
            "playwright_available": agent.browsers.is_available(),
            "providers": agent.router.status(),
            "skills_count": len(agent.skills.list_skills()),
            "vault_keys": agent.vault.list_keys(),
        }
        print(json.dumps(report, indent=2))
        agent.close()
        return 0

    if args.command == "upgrade":
        agent = AROAgent(cfg)
        res = SelfUpgrader(cfg, agent.memory, agent.router).run_idle_cycle()
        print(json.dumps({"status": res.status, "branch": res.branch, "message": res.message}, indent=2))
        agent.close()
        return 0 if res.status != "discarded" else 1

    if args.command == "project":
        from aro_core.projects import ProjectManager
        pm = ProjectManager(cfg)
        if args.proj_cmd == "create":
            print(json.dumps(pm.create(args.name, model_preset=args.model), indent=2))
        elif args.proj_cmd == "use":
            print(json.dumps(pm.use(args.name), indent=2))
        else:
            print(json.dumps(pm.list_projects(), indent=2))
        return 0

    if args.command == "setup":
        from aro_core.ecosystem import run_setup_wizard
        print(json.dumps(run_setup_wizard(cfg, non_interactive=True), indent=2))
        return 0

    if args.command == "update":
        from aro_core.ecosystem import safe_update_with_rollback
        print(json.dumps(safe_update_with_rollback(cfg, apply_fn=lambda: True), indent=2))
        return 0

    if args.command == "import":
        from pathlib import Path
        from aro_core.ecosystem import import_from_agent
        res = import_from_agent(args.src_kind, Path(args.path), cfg, dry_run=(not args.apply))
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1

    if args.command == "tools":
        from aro_core.toolsets import ToolsetManager
        tm = ToolsetManager(cfg.home)
        if args.tl_cmd == "list":
            print(json.dumps(tm.status(), indent=2))
            return 0
        out = tm.enable(args.toolset) if args.tl_cmd == "enable" else tm.disable(args.toolset)
        print(json.dumps(out, indent=2))
        return 0 if out.get("ok") else 1

    if args.command == "bot":
        from aro_core.bots import BotManager
        bm = BotManager(cfg)
        try:
            if args.bt_cmd == "list":
                print(json.dumps(bm.list_bots(), indent=2))
                return 0
            if args.bt_cmd == "create":
                ts = [x.strip() for x in args.toolsets.split(",") if x.strip()]
                print(json.dumps(bm.create(args.name, persona=args.persona, model_preset=args.model, toolsets=ts), indent=2))
                return 0
            if args.bt_cmd in ("enable", "disable"):
                out = bm.set_enabled(args.name, args.bt_cmd == "enable")
                print(json.dumps(out, indent=2))
                return 0 if out.get("ok") else 1
            if args.bt_cmd == "chat":
                bot = bm.get(args.name)
                if bot is None or not bot.enabled:
                    print(json.dumps({"ok": False, "error": f"Bot '{args.name}' missing or disabled"}))
                    return 1
                agent = AROAgent(cfg)
                try:
                    res = agent.run_task(args.goal, bot_name=bot.name, allowed_toolsets=bot.toolsets, model_override=bot.model_preset or None)
                    print(json.dumps({"ok": res.status == "done", "status": res.status, "summary": res.summary}, indent=2))
                    return 0 if res.status == "done" else 1
                finally:
                    agent.close()
        finally:
            bm.close()

    if args.command == "bench":
        import sys as _sys
        from pathlib import Path as _P
        _sys.path.insert(0, str(_P(__file__).resolve().parents[2]))
        from bench.runner import run_bench
        return run_bench(mode="live" if args.live else "offline", runs=args.runs)

    if args.command == "trace":
        tp = cfg.home / "trace" / f"{args.task_id}.jsonl"
        if not tp.is_file():
            print(json.dumps({"ok": False, "error": f"Trace not found: {tp}"}))
            return 1
        for raw in tp.read_text(encoding="utf-8", errors="replace").splitlines():
            if raw.strip():
                print(raw)
        return 0

    if args.command == "models":
        from aro_core.model_caps import ModelCapabilityRegistry
        reg = ModelCapabilityRegistry(cfg.logs_dir / "model_caps.json")
        if args.md_cmd == "stats":
            print(json.dumps(reg.stats(), indent=2))
            return 0
        from aro_core.validate_catalog import validate_catalog
        print(json.dumps({"ok": True, "note": "Run with .env LLM keys on server for live 1-token catalog probe.", "stats": reg.stats()}, indent=2))
        return 0

    if args.command == "undo":
        from aro_core.undo import UndoJournal
        out = UndoJournal(cfg.home / "undo").restore(args.task_id)
        print(json.dumps(out, indent=2))
        return 0 if out.get("ok") else 1

    if args.command == "channels":
        ch_file = cfg.home / "channels.json"
        known = [
            "telegram", "whatsapp", "discord", "slack", "teams", "email", "imessage",
            "webchat", "matrix", "mattermost", "irc", "google_chat", "line", "nextcloud_talk", "twitch",
        ]
        state = json.loads(ch_file.read_text(encoding="utf-8")) if ch_file.is_file() else {}
        if args.ch_cmd == "list":
            print(json.dumps([{"id": c, "enabled": bool(state.get(c, True)), "status": "PARTIAL_NEEDS_KEY_OR_BIN"} for c in known], indent=2))
            return 0
        if args.ch_cmd in ("enable", "disable"):
            if args.name not in known:
                print(json.dumps({"ok": False, "error": f"Unknown channel '{args.name}'"}))
                return 1
            state[args.name] = args.ch_cmd == "enable"
            ch_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
            print(json.dumps({"ok": True, "channel": args.name, "enabled": state[args.name]}))
            return 0
        if args.ch_cmd == "test":
            print(json.dumps({"ok": args.name in known, "channel": args.name, "note": "Live send requires real token in .env"}))
            return 0 if args.name in known else 1

    if args.command == "skills":
        from pathlib import Path
        from aro_core.ecosystem import install_skill_from_path
        if args.sk_cmd == "install":
            res = install_skill_from_path(Path(args.path), cfg.skills_dir, approved=args.approve)
            print(json.dumps(res, indent=2))
            return 0 if res.get("ok") else 1
        agent = AROAgent(cfg)
        print(json.dumps([{"name": s.name, "safe": s.safe} for s in agent.skills.list_skills()], indent=2))
        agent.close()
        return 0

    if args.command == "rollback":
        agent = AROAgent(cfg)
        print(SelfUpgrader(cfg, agent.memory, agent.router).rollback_last())
        agent.close()
        return 0

    def _cli_emit(ev: dict) -> None:
        t = ev.get("type")
        if t == "step":
            action_label = ev.get("tool") or ev.get("action") or "working"
            print(f"[progress | {action_label}]")
        elif t == "tool_call":
            print(f"  -> tool: {ev.get('tool')} {json.dumps(ev.get('args', {}))[:140]}")
        elif t == "tool_result":
            status = "OK" if ev.get("ok") else f"ERR: {ev.get('error')}"
            print(f"  <- {status}")
        elif t == "notify":
            print(f"[NOTIFY] {ev.get('message')}")

    agent = AROAgent(cfg, emit_event=_cli_emit)
    try:
        if args.command == "run":
            res = agent.run_task(args.goal)
            print(f"\n[{res.status.upper()}] {res.summary}")
            if res.proof:
                print("Proof:", json.dumps(res.proof, indent=2))
            return 0 if res.status == "done" else 1

        if args.command == "chat":
            print(f"ARO Interactive CLI (workspace: {cfg.home}). Type 'exit' to quit.")
            while True:
                try:
                    goal = input("\nyou> ").strip()
                except EOFError:
                    break
                if not goal or goal.lower() in ("exit", "quit"):
                    break
                res = agent.run_task(goal)
                print(f"\naro [{res.status}]> {res.summary}")
            return 0
    finally:
        agent.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
