from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from uuid import uuid4

from app.database.quota import consume_quota
from app.providers.base import (
    BaseProviderAdapter,
    ProviderDisabledError,
    QuotaExceededError,
)
from app.providers.schemas import (
    ProviderSearchRequest,
    ProviderSearchResult,
    utc_now,
)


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
    adapters: dict[str, BaseProviderAdapter] = field(default_factory=dict)
    quota_consumer: Callable[..., bool] = consume_quota

    def register(self, provider: Provider) -> None:
        if any(p.name == provider.name for p in self.providers):
            raise ValueError(f"Provider already registered: {provider.name}")
        self.providers.append(provider)

    def register_adapter(self, adapter: BaseProviderAdapter) -> None:
        if adapter.name in self.adapters:
            raise ValueError(f"Adapter already registered: {adapter.name}")
        self.adapters[adapter.name] = adapter

    def get_adapter(self, provider_name: str) -> BaseProviderAdapter | None:
        return self.adapters.get(provider_name)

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

            allowed = self.quota_consumer(
                provider=provider.name,
                endpoint=endpoint,
                request_limit=limit,
            )

            if allowed:
                return provider

        return None

    def execute_fare_search(
        self,
        request: ProviderSearchRequest,
        *,
        dry_run: bool = True,
    ) -> ProviderSearchResult:
        """
        Execute a fare search through an enabled, quota-reserved adapter.

        Dry run remains the default and never consumes quota or calls live APIs.
        """
        if dry_run:
            return ProviderSearchResult(
                provider="dry_run",
                request_id=f"dry-{uuid4().hex[:12]}",
                observed_at=utc_now(),
                offers=(),
                warnings=(
                    "Dry run enabled: no provider request or quota reservation performed.",
                ),
                dry_run=True,
                quota_consumed=False,
            )

        candidates = [
            provider
            for provider in self.eligible_providers(TaskType.FARE_SEARCH)
            if provider.name in self.adapters
        ]
        if not candidates:
            raise ProviderDisabledError(
                "No enabled fare search provider adapter is available",
                provider="ProviderManager",
            )

        for provider in candidates:
            endpoint = provider.endpoint_by_task[TaskType.FARE_SEARCH]
            limit = provider.monthly_limits.get(TaskType.FARE_SEARCH)
            allowed = self.quota_consumer(
                provider=provider.name,
                endpoint=endpoint,
                request_limit=limit,
            )
            if not allowed:
                continue

            adapter = self.adapters[provider.name]
            result = adapter.search_fares(request)
            return replace(result, quota_consumed=True)

        raise QuotaExceededError(
            "All eligible fare search providers exhausted their quota",
            provider="ProviderManager",
        )


def create_provider_manager() -> ProviderManager:
    manager = ProviderManager()

    manager.register(
        Provider(
            name="IgnAv",
            supported_tasks={
                TaskType.FARE_SEARCH,
            },
            endpoint_by_task={
                TaskType.FARE_SEARCH: "flight_search",
            },
            enabled=False,
        )
    )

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
