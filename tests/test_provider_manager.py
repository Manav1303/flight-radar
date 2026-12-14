from app.provider_manager import (
    Provider,
    ProviderManager,
    TaskType,
    create_provider_manager,
)


def test_default_providers_are_disabled():
    manager = create_provider_manager()

    assert manager.eligible_providers(TaskType.FARE_SEARCH) == []
    assert manager.eligible_providers(TaskType.SCHEDULES) == []
