"""The loaded project, reloaded when its files change."""
from __future__ import annotations

import threading
from pathlib import Path

from opentabular.project import Project


class ProjectHolder:
    """Holds the loaded project and reloads it when its files change."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.project = Project.load(self.path)
        self.signature = self._signature()

    def _signature(self) -> tuple:
        root = self.project.root
        files = list(root.rglob("*.tmdl")) + list(root.glob("*.yml")) + list(root.glob("*.yaml"))
        return tuple(sorted((str(f), f.stat().st_mtime_ns) for f in files if f.is_file()))

    def get(self) -> Project:
        """Call with the lock held."""
        sig = self._signature()
        if sig != self.signature:
            self.project = Project.load(self.path)  # raises if the edit broke the model
            self.signature = sig
        return self.project

    def apps(self) -> list[str]:
        folder = self.project.root / "apps"
        return sorted(p.stem for p in folder.glob("*.html")) if folder.is_dir() else []
