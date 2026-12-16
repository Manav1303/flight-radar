import pytest

from app.agents.base import (
    AgentContext,
    AgentResult,
    AgentStatus,
    BaseAgent,
)
from app.agents.events import AgentEvent, EventBus
from app.agents.orchestrator import Orchestrator
from app.agents.registry import AgentRegistry


class DummyAgent(BaseAgent):
    def __init__(self, name, output=None, status=AgentStatus.SUCCESS):
        self.name = name
        self.output = output or {}
        self.status = status

    def run(self, context):
        return AgentResult(
            agent_name=self.name,
            status=self.status,
            data=self.output,
        )


def test_registry_registers_and_retrieves_agent():
    registry = AgentRegistry()
    agent = DummyAgent("airport")

    registry.register(agent)

    assert registry.get("airport") is agent
    assert registry.names() == ["airport"]


def test_registry_rejects_duplicate_agents():
    registry = AgentRegistry()
    registry.register(DummyAgent("airport"))

    with pytest.raises(ValueError):
        registry.register(DummyAgent("airport"))


def test_event_bus_publishes_events():
    bus = EventBus()
    received = []

    bus.subscribe("test.event", received.append)
    bus.publish(AgentEvent("test.event", "test", {"value": 1}))

    assert len(received) == 1
    assert received[0].payload["value"] == 1


def test_orchestrator_runs_agents_and_shares_context():
    registry = AgentRegistry()
    registry.register(DummyAgent("airport", {"airports": ["YYZ", "YTZ"]}))
    registry.register(DummyAgent("route", {"routes": 2}))

    context = AgentContext(scan_id="test-scan")
    orchestrator = Orchestrator(registry)

    results = orchestrator.run(context, ["airport", "route"])

    assert len(results) == 2
    assert all(result.status == AgentStatus.SUCCESS for result in results)
    assert context.data["airport"]["airports"] == ["YYZ", "YTZ"]
    assert context.data["route"]["routes"] == 2


def test_orchestrator_stops_after_agent_failure():
    registry = AgentRegistry()
    registry.register(
        DummyAgent("airport", status=AgentStatus.FAILED)
    )
    registry.register(DummyAgent("route"))

    context = AgentContext(scan_id="test-scan")
    orchestrator = Orchestrator(registry)

    results = orchestrator.run(context, ["airport", "route"])

    assert len(results) == 1
    assert results[0].status == AgentStatus.FAILED
    assert "route" not in context.data


def test_orchestrator_publishes_lifecycle_events():
    registry = AgentRegistry()
    registry.register(DummyAgent("airport"))

    bus = EventBus()
    received = []
    bus.subscribe("agent.started", received.append)
    bus.subscribe("agent.completed", received.append)

    orchestrator = Orchestrator(registry, bus)
    orchestrator.run(AgentContext(scan_id="test-scan"), ["airport"])

    assert [event.event_type for event in received] == [
        "agent.started",
        "agent.completed",
    ]
