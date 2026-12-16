"""Plan, review and execute the Anki configuration writes in order."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any

from ..sync_record import CollectionIdentity
from .connect_client import AnkiConnectError, validate_write_result
from .managed_notes import AnkiTransport, collection_identity


@dataclass(frozen=True)
class ConfigurationStep:
    action: str
    params: dict[str, Any]
    description: str
    completion: str


@dataclass(frozen=True)
class ConfigurationPlan[Result]:
    target: str
    source: object
    steps: tuple[ConfigurationStep, ...]
    result: Result
    collection: CollectionIdentity | None = None

    @property
    def details(self) -> str:
        lines = [self.target]
        if self.collection is not None:
            lines.append(f"Anki profile ‘{self.collection.profile}’ at {self.collection.url}")
        lines.extend(step.description for step in self.steps)
        return "\n\n".join(lines)


def review_configuration[Result](
    url: str,
    invoke: AnkiTransport,
    read_plan: Callable[[str, AnkiTransport], ConfigurationPlan[Result]],
) -> ConfigurationPlan[Result]:
    identity = collection_identity(url, invoke)
    plan = read_plan(url, invoke)
    if collection_identity(url, invoke) != identity:
        raise AnkiConnectError("The active Anki profile changed. Review the changes again.")
    return replace(plan, collection=identity)


def apply_configuration[Result](
    url: str,
    invoke: AnkiTransport,
    read_plan: Callable[[str, AnkiTransport], ConfigurationPlan[Result]],
    approved_plan: ConfigurationPlan[Result] | None,
) -> Result:
    # Direct API calls plan once. An interactive review must still match at apply time.
    if approved_plan is None:
        plan = read_plan(url, invoke)
    else:
        plan = review_configuration(url, invoke, read_plan)
        if plan != approved_plan:
            raise AnkiConnectError(
                "The Anki profile or settings changed since review. Review the changes again."
            )

    cloned_id = None
    completed = []
    for step in plan.steps:
        params = deepcopy(step.params)
        # Anki allocates this ID during cloning, after the review.
        if cloned_id is not None:
            if step.action == "saveDeckConfig":
                params["config"]["id"] = cloned_id
            elif step.action == "setDeckConfigId":
                params["configId"] = cloned_id
        try:
            if (
                completed
                and plan.collection
                and collection_identity(url, invoke) != plan.collection
            ):
                raise AnkiConnectError("The active Anki profile changed.")
            result = invoke(url, step.action, params)
            validate_write_result(step.action, result, params=params)
            if step.action == "cloneDeckConfigId" and result == params["cloneFrom"]:
                raise AnkiConnectError(
                    "Anki returned the source preset ID when cloning.", uncertain=True
                )
        except (AnkiConnectError, OSError) as exc:
            operation = step.description.splitlines()[0]
            uncertain = getattr(exc, "uncertain", True)
            lines = [f"Failed step — {operation}", getattr(exc, "detail", str(exc))]
            if completed:
                lines.extend(["Completed in Anki", *completed])
                if not uncertain:
                    lines.append("Check Anki before trying again.")
            raise AnkiConnectError(
                "\n".join(lines), raw_error=getattr(exc, "raw_error", None), uncertain=uncertain
            ) from exc
        completed.append(step.completion)
        if step.action == "cloneDeckConfigId":
            cloned_id = result
    return plan.result
