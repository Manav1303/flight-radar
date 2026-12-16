from app.agents.base import (
    AgentContext,
    AgentResult,
    AgentStatus,
)
from app.agents.events import AgentEvent, EventBus
from app.agents.registry import AgentRegistry


class Orchestrator:
    def __init__(
        self,
        registry: AgentRegistry,
        event_bus: EventBus | None = None,
    ):
        self.registry = registry
        self.event_bus = event_bus or EventBus()

    def run(
        self,
        context: AgentContext,
        agent_names: list[str],
    ) -> list[AgentResult]:
        results = []

        for name in agent_names:
            agent = self.registry.get(name)

            self.event_bus.publish(
                AgentEvent("agent.started", name, {"scan_id": context.scan_id})
            )

            try:
                result = agent.run(context)

                if result.agent_name != name:
                    raise ValueError(
                        f"Agent result name mismatch: expected {name}"
                    )

                if result.status == AgentStatus.SUCCESS:
                    context.data[name] = result.data

                results.append(result)

                event_type = (
                    "agent.completed"
                    if result.status == AgentStatus.SUCCESS
                    else "agent.failed"
                )

                self.event_bus.publish(
                    AgentEvent(event_type, name, {"scan_id": context.scan_id})
                )

                if result.status != AgentStatus.SUCCESS:
                    break

            except Exception as error:
                result = AgentResult(
                    agent_name=name,
                    status=AgentStatus.FAILED,
                    error=str(error),
                )
                results.append(result)

                self.event_bus.publish(
                    AgentEvent(
                        "agent.failed",
                        name,
                        {"scan_id": context.scan_id, "error": str(error)},
                    )
                )
                break

        return results
