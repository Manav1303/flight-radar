from dataclasses import dataclass, field
from enum import Enum

from app.database.quota import consume_quota


class TaskType(str, Enum):
    FARE_SEARCH = "fare_search"
    FARE_PRICE = "fare_price"
    SCHEDULES = "schedules"
    CONNECTIONS = "connections"


@dataclass
class Provider:
    name: str
    supported_tasks: set[TaskType]
    endpoint_by_task: dict[TaskType, str]
    monthly_limits: dict[TaskType, int | None] = field(default_factory=dict)
    enabled: bool = False


@dataclass
class ProviderManager:
    providers: list[Provider] = field(default_factory=list)

    def register(self, provider: Provider):
        if any(p.name == provider.name for p in self.providers):
            raise ValueError(f"Provider already registered: {provider.name}")
        self.providers.append(provider)

    def eligible_providers(self, task: TaskType) -> list[Provider]:
        return [
            provider
            for provider in self.providers
            if provider.enabled
            and task in provider.supported_tasks
            and task in provider.endpoint_by_task
        ]

    def reserve_provider(self, task: TaskType) -> Provider | None:
        """
        Select a compatible provider and reserve one request in Supabase.

        A provider is returned only after its quota reservation succeeds.
        No provider API call is made by this method.
        """
        for provider in self.eligible_providers(task):
            endpoint = provider.endpoint_by_task[task]
            limit = provider.monthly_limits.get(task)

            allowed = consume_quota(
                provider=provider.name,
                endpoint=endpoint,
                request_limit=limit,
            )

            if allowed:
                return provider

        return None


def create_provider_manager() -> ProviderManager:
    manager = ProviderManager()

    manager.register(
        Provider(
            name="Amadeus",
            supported_tasks={
                TaskType.FARE_SEARCH,
                TaskType.FARE_PRICE,
            },
            endpoint_by_task={
                TaskType.FARE_SEARCH: "flight_offers_search",
                TaskType.FARE_PRICE: "flight_offers_price",
            },
            enabled=False,
        )
    )

    manager.register(
        Provider(
            name="Duffel",
            supported_tasks={
                TaskType.FARE_SEARCH,
                TaskType.FARE_PRICE,
            },
            endpoint_by_task={
                TaskType.FARE_SEARCH: "offer_requests",
                TaskType.FARE_PRICE: "offer_retrieve",
            },
            enabled=False,
        )
    )

    return manager
