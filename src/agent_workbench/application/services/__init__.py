"""Application-layer domain services (R2).

Each service owns exactly one domain of :class:`ApplicationService`. During
R2.1 they are **skeletons**: the constructor wiring and the dependency direction
are real, but method bodies still live in ``application/service.py`` until the
matching R2.2 batch moves them. Moving a method here is a pure relocation: no
new SQL, no new events, no behaviour change.

Dependency rule (enforced by ``tests/test_service_skeleton.py``):
``services -> domain/storage/runtime/tools``. Services must never import
``agent_workbench.api`` or ``agent_workbench.application.service``.
"""

from __future__ import annotations

from typing import Any

from agent_workbench.application.service_base import ServiceBase, Services
from agent_workbench.application.services.collaboration import CollaborationService
from agent_workbench.application.services.harness import HarnessService
from agent_workbench.application.services.memory import MemoryDomainService
from agent_workbench.application.services.model import ModelService
from agent_workbench.application.services.permissions import PermissionService
from agent_workbench.application.services.session import SessionService
from agent_workbench.application.services.supervision import SupervisionService
from agent_workbench.application.services.task import TaskService
from agent_workbench.runtime.events import EventBus
from agent_workbench.storage.repositories import Repository


def build_services(
    *,
    repo: Repository,
    runtime: Any | None = None,
    event_bus: EventBus | None = None,
    credentials: Any | None = None,
    supervisor: Any | None = None,
    send_message: Any | None = None,
    memory: Any | None = None,
    memory_policy: Any | None = None,
    deletions: Any | None = None,
) -> Services:
    """Instantiate the seven services with only the shared ports."""
    kwargs: dict[str, Any] = {"repo": repo, "runtime": runtime, "event_bus": event_bus}
    model_service = ModelService(**kwargs, credentials=credentials)
    return Services(
        session=SessionService(**kwargs, models=model_service),
        task=TaskService(**kwargs),
        memory=MemoryDomainService(
            **kwargs, memory=memory, memory_policy=memory_policy, deletions=deletions
        ),
        collaboration=CollaborationService(**kwargs),
        supervision=SupervisionService(**kwargs, supervisor=supervisor, send_message=send_message),
        model=model_service,
        harness=HarnessService(**kwargs),
        permissions=PermissionService(**kwargs),
    )


__all__ = [
    "CollaborationService",
    "HarnessService",
    "MemoryDomainService",
    "ModelService",
    "PermissionService",
    "ServiceBase",
    "Services",
    "SessionService",
    "SupervisionService",
    "TaskService",
    "build_services",
]




