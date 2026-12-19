"""Bind requests to the server-selected local database."""
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Annotated

from fastapi import Depends, Request


DATA_CHANGES = frozenset({"/api/v1/system/backups/restore", "/api/v1/system/sandbox/reset"})


class DataChanges:
    def __init__(self):
        self.lock = Lock()
        self.writers = 0
        self.exclusive = False

    @contextmanager
    def admit(self, exclusive=False):
        with self.lock:
            allowed = not self.exclusive and (not exclusive or not self.writers)
            if allowed:
                self.writers += 1
                self.exclusive = exclusive
        try:
            yield allowed
        finally:
            if allowed:
                with self.lock:
                    self.writers -= 1
                    self.exclusive = False


@dataclass(frozen=True)
class Workspace:
    database: Path
    workspace_id: str = "local"
    changes: DataChanges = field(default_factory=DataChanges)


def get_workspace(request: Request) -> Workspace:
    return request.app.state.workspace


Local = Annotated[Workspace, Depends(get_workspace)]
