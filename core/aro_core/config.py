"""Configuration, environment resolution, and OpenClaw-style workspace bootstrap."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

WORKSPACE_SUBDIRS = (
    "workspace",
    "skills",
    "skills_vault",
    "memory",
    "tasks",
    "tasks/trajectories",
    "vault",
    "logs",
    "code",
    "profiles",
    "artifacts",
)

MARKDOWN_CONFIG_FILES = (
    "SOUL.md",
    "AGENTS.md",
    "USER.md",
    "TOOLS.md",
    "MEMORY.md",
)


def _is_writable_dir(path: Path) -> bool:
    """Return True if path exists and is writable, or its parent can create it."""
    try:
        if path.exists():
            return path.is_dir() and os.access(path, os.W_OK)
        parent = path.parent
        return parent.exists() and os.access(parent, os.W_OK)
    except OSError:
        return False


def resolve_aro_home(explicit: str | Path | None = None) -> Path:
    """Resolve ARO workspace root: explicit -> ARO_HOME -> /agent (if writable) -> ~/.aro."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_home = os.environ.get("ARO_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    server_root = Path("/agent")
    if _is_writable_dir(server_root):
        return server_root
    return (Path.home() / ".aro").resolve()


def find_repo_root() -> Path:
    """Locate the ARO repository root containing templates/ and webui/."""
    here = Path(__file__).resolve()
    for parent in (here.parent.parent.parent, Path.cwd()):
        if (parent / "templates").is_dir():
            return parent
    return here.parent.parent.parent


def load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE lines from a .env file without overriding existing env vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def resolve_code_sandbox(explicit: str | None = None) -> str:
    """Resolve `code_run` isolation mode: docker when available (default), else local."""
    val = (explicit or os.environ.get("ARO_CODE_SANDBOX", "")).strip().lower()
    if val in ("docker", "local"):
        return val
    return "docker" if shutil.which("docker") else "local"


@dataclass
class AROConfig:
    """Runtime configuration and resolved workspace paths for ARO (no step/budget limits)."""

    home: Path
    repo_root: Path
    max_browsers: int = 4
    max_subagent_depth: int = 3
    idle_upgrade_minutes: int = 15
    code_sandbox: str = "local"

    @property
    def skills_dir(self) -> Path:
        return self.home / "skills"

    @property
    def skills_vault_dir(self) -> Path:
        return self.home / "skills_vault"

    @property
    def memory_dir(self) -> Path:
        return self.home / "memory"

    @property
    def tasks_dir(self) -> Path:
        return self.home / "tasks"

    @property
    def trajectories_dir(self) -> Path:
        return self.home / "tasks" / "trajectories"

    @property
    def vault_dir(self) -> Path:
        return self.home / "vault"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def code_dir(self) -> Path:
        return self.home / "code"

    @property
    def profiles_dir(self) -> Path:
        return self.home / "profiles"

    @property
    def artifacts_dir(self) -> Path:
        return self.home / "artifacts"

    @property
    def db_path(self) -> Path:
        return self.memory_dir / "aro.db"

    @classmethod
    def load(cls, home_override: str | Path | None = None) -> "AROConfig":
        """Load config from environment and .env, then bootstrap workspace directories."""
        repo_root = find_repo_root()
        load_dotenv(repo_root / ".env")
        home = resolve_aro_home(home_override)
        load_dotenv(home / ".env")
        cfg = cls(
            home=home,
            repo_root=repo_root,
            max_browsers=int(os.environ.get("ARO_MAX_BROWSERS", "4")),
            max_subagent_depth=int(os.environ.get("ARO_MAX_SUBAGENT_DEPTH", "3")),
            idle_upgrade_minutes=int(os.environ.get("ARO_IDLE_UPGRADE_MINUTES", "15")),
            code_sandbox=resolve_code_sandbox(),
        )
        cfg.bootstrap()
        return cfg

    def bootstrap(self) -> None:
        """Create required /agent subdirectories, Markdown configs, and starter skills."""
        for rel in WORKSPACE_SUBDIRS:
            (self.home / rel).mkdir(parents=True, exist_ok=True)

        templates_dir = self.repo_root / "templates"
        for filename in MARKDOWN_CONFIG_FILES:
            dest = self.memory_dir / filename
            if not dest.exists():
                src = templates_dir / filename
                if src.is_file():
                    shutil.copy2(src, dest)
                else:
                    dest.write_text(f"# {filename}\n\nManaged by ARO.\n", encoding="utf-8")

        upgrades_file = self.memory_dir / "upgrades.md"
        if not upgrades_file.exists():
            upgrades_file.write_text(
                "# ARO Upgrade Changelog\n\nAll self-improvement iterations are recorded here.\n",
                encoding="utf-8",
            )

        skills_tpl = templates_dir / "skills"
        if skills_tpl.is_dir():
            for skill_dir in skills_tpl.iterdir():
                if skill_dir.is_dir():
                    target = self.skills_dir / skill_dir.name
                    if not target.exists():
                        shutil.copytree(skill_dir, target)

        vault_tpl = templates_dir / "skills_vault"
        if vault_tpl.is_dir():
            for skill_dir in vault_tpl.iterdir():
                if skill_dir.is_dir():
                    target = self.skills_vault_dir / skill_dir.name
                    if not target.exists():
                        shutil.copytree(skill_dir, target)
