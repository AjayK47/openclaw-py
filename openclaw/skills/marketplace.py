"""Skill marketplace — Discovery, installation, and update.

Reference: src/agents/skills/ installation logic in the reference repo.

Provides:
  - Skill discovery from remote repositories
  - Installation from GitHub repos or local directories
  - Version tracking and updates
  - Skill metadata catalog
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

# Default catalog of curated skills (can be extended)
CURATED_SKILLS_REPO = "https://github.com/openclaw/skills"
INSTALLED_MANIFEST = ".installed_skills.json"


@dataclass
class SkillPackage:
    """A skill available for installation."""
    name: str
    description: str = ""
    version: str = "0.0.0"
    source: str = ""  # URL or local path
    author: str = ""
    tags: list[str] = field(default_factory=list)
    installed: bool = False
    installed_at: float = 0.0
    update_available: bool = False


class SkillMarketplace:
    """Manages skill discovery, installation, and updates.

    Reference: Skills installation logic in the reference repo.
    """

    def __init__(self, skills_dir: str) -> None:
        """
        Args:
            skills_dir: Directory where skills are installed
        """
        self.skills_dir = skills_dir
        self._catalog: dict[str, SkillPackage] = {}
        self._installed: dict[str, dict[str, Any]] = {}
        self._load_installed_manifest()

    # ---- Catalog ----

    def catalog(self) -> list[SkillPackage]:
        """Get the full catalog of available and installed skills."""
        return list(self._catalog.values())

    def search(self, query: str) -> list[SkillPackage]:
        """Search skills by name, description, or tags."""
        query_lower = query.lower()
        results: list[SkillPackage] = []

        for pkg in self._catalog.values():
            if (
                query_lower in pkg.name.lower()
                or query_lower in pkg.description.lower()
                or any(query_lower in t.lower() for t in pkg.tags)
            ):
                results.append(pkg)

        return results

    def refresh_catalog(self, entries: list[dict[str, Any]] | None = None) -> int:
        """Refresh the skill catalog.

        Args:
            entries: Optional list of skill metadata dicts. If None, scans installed dir.

        Returns: number of catalog entries.
        """
        if entries:
            for entry in entries:
                name = entry.get("name", "")
                if name:
                    self._catalog[name] = SkillPackage(
                        name=name,
                        description=entry.get("description", ""),
                        version=entry.get("version", "0.0.0"),
                        source=entry.get("source", ""),
                        author=entry.get("author", ""),
                        tags=entry.get("tags", []),
                        installed=name in self._installed,
                    )
        else:
            # Scan installed directory
            self._scan_installed_skills()

        return len(self._catalog)

    def _scan_installed_skills(self) -> None:
        """Scan the skills directory for installed skills."""
        if not os.path.isdir(self.skills_dir):
            return

        for entry in os.listdir(self.skills_dir):
            skill_dir = os.path.join(self.skills_dir, entry)
            if not os.path.isdir(skill_dir):
                continue

            # Check for SKILL.md
            skill_md = os.path.join(skill_dir, "SKILL.md")
            if not os.path.isfile(skill_md):
                continue

            name = entry
            description = ""

            # Try to parse description from SKILL.md
            try:
                with open(skill_md, "r", encoding="utf-8") as f:
                    content = f.read(2000)
                if content.startswith("---"):
                    parts = content.split("---", 2)
                    if len(parts) >= 3:
                        for line in parts[1].splitlines():
                            if line.strip().startswith("description:"):
                                description = line.split(":", 1)[1].strip().strip('"').strip("'")
                                break
            except OSError:
                pass

            self._catalog[name] = SkillPackage(
                name=name,
                description=description,
                source="local",
                installed=True,
                installed_at=self._installed.get(name, {}).get("installed_at", 0),
            )

    # ---- Installation ----

    def install_from_local(self, source_dir: str, name: str | None = None) -> SkillPackage | None:
        """Install a skill from a local directory.

        Args:
            source_dir: Path to the skill directory (must contain SKILL.md)
            name: Optional override name (defaults to directory name)

        Returns: SkillPackage if successful.
        """
        if not os.path.isdir(source_dir):
            log.error("skill_install_not_found", extra={"source": source_dir})
            return None

        skill_md = os.path.join(source_dir, "SKILL.md")
        if not os.path.isfile(skill_md):
            log.error("skill_install_no_skillmd", extra={"source": source_dir})
            return None

        skill_name = name or os.path.basename(source_dir)
        dest_dir = os.path.join(self.skills_dir, skill_name)

        os.makedirs(self.skills_dir, exist_ok=True)

        # Copy the skill directory
        if os.path.exists(dest_dir):
            shutil.rmtree(dest_dir)
        shutil.copytree(source_dir, dest_dir)

        # Record installation
        now = time.time()
        self._installed[skill_name] = {
            "source": source_dir,
            "installed_at": now,
            "version": "local",
        }
        self._save_installed_manifest()

        pkg = SkillPackage(
            name=skill_name,
            source=source_dir,
            installed=True,
            installed_at=now,
        )
        self._catalog[skill_name] = pkg

        log.info("skill_installed", extra={
            "name": skill_name,
            "source": source_dir,
        })
        return pkg

    def install_from_github(
        self,
        repo_url: str,
        skill_path: str = "",
        name: str | None = None,
    ) -> SkillPackage | None:
        """Install a skill from a GitHub repository.

        Uses git clone (sparse checkout) to fetch just the skill directory.

        Args:
            repo_url: GitHub repository URL
            skill_path: Path within the repo (e.g., 'skills/my-skill')
            name: Optional override name

        Returns: SkillPackage if successful.
        """
        import subprocess
        import tempfile

        skill_name = name or skill_path.split("/")[-1] if skill_path else repo_url.split("/")[-1]

        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                # Clone the repo (shallow)
                clone_cmd = ["git", "clone", "--depth", "1"]
                if skill_path:
                    clone_cmd.extend(["--filter=blob:none", "--sparse"])
                clone_cmd.extend([repo_url, tmp_dir])

                result = subprocess.run(
                    clone_cmd,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                if result.returncode != 0:
                    log.error("skill_git_clone_error", extra={
                        "repo": repo_url,
                        "stderr": result.stderr[:500],
                    })
                    return None

                # If sparse, set up sparse checkout
                if skill_path:
                    subprocess.run(
                        ["git", "sparse-checkout", "set", skill_path],
                        cwd=tmp_dir,
                        capture_output=True,
                        timeout=30,
                    )

                # Find the skill directory
                source = os.path.join(tmp_dir, skill_path) if skill_path else tmp_dir
                if not os.path.isdir(source):
                    log.error("skill_path_not_found", extra={
                        "repo": repo_url,
                        "path": skill_path,
                    })
                    return None

                return self.install_from_local(source, name=skill_name)

        except subprocess.TimeoutExpired:
            log.error("skill_git_timeout", extra={"repo": repo_url})
            return None
        except FileNotFoundError:
            log.error("skill_git_not_installed")
            return None

    def uninstall(self, name: str) -> bool:
        """Uninstall a skill by name."""
        dest_dir = os.path.join(self.skills_dir, name)
        if not os.path.isdir(dest_dir):
            return False

        shutil.rmtree(dest_dir)
        self._installed.pop(name, None)
        self._catalog.pop(name, None)
        self._save_installed_manifest()

        log.info("skill_uninstalled", extra={"name": name})
        return True

    def is_installed(self, name: str) -> bool:
        """Check if a skill is installed."""
        return os.path.isdir(os.path.join(self.skills_dir, name))

    # ---- Manifest ----

    def _load_installed_manifest(self) -> None:
        """Load the installed skills manifest."""
        path = os.path.join(self.skills_dir, INSTALLED_MANIFEST)
        if os.path.isfile(path):
            try:
                with open(path, "r") as f:
                    self._installed = json.load(f)
            except (json.JSONDecodeError, OSError):
                self._installed = {}

    def _save_installed_manifest(self) -> None:
        """Save the installed skills manifest."""
        os.makedirs(self.skills_dir, exist_ok=True)
        path = os.path.join(self.skills_dir, INSTALLED_MANIFEST)
        try:
            with open(path, "w") as f:
                json.dump(self._installed, f, indent=2)
        except OSError as exc:
            log.error("skill_manifest_save_error", extra={"error": str(exc)})

    # ---- Status ----

    def status(self) -> dict[str, Any]:
        """Get marketplace status."""
        installed = [
            name for name, pkg in self._catalog.items() if pkg.installed
        ]
        return {
            "total_catalog": len(self._catalog),
            "installed_count": len(installed),
            "installed": installed,
            "skills_dir": self.skills_dir,
        }
