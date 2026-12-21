from pydantic import SecretStr

from logwarden.providers.configuration import ProviderType, is_local_ollama_model
from logwarden.providers.contracts import MAX_MODEL_NAME_LENGTH
from logwarden.providers.probe import request_metadata
from logwarden.providers.schemas import ConnectionStatus, ProviderModel, ProviderModelsResponse, ProviderSettings

MAX_CATALOG_ITEMS = 10_000


def _model(item: dict, kind: ProviderType) -> ProviderModel | None:
    model_id = item["id"].strip()
    if len(model_id) > MAX_MODEL_NAME_LENGTH or not model_id.isprintable() or "://" in model_id:
        return None
    if kind == ProviderType.OLLAMA and not is_local_ollama_model(model_id):
        return None
    name = item.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 256 or not name.isprintable():
        name = model_id
    context = item.get("context_length")
    if type(context) is not int or not 0 < context <= 2**31 - 1:
        context = None
    return ProviderModel(id=model_id, name=name.strip(), context_length=context)


async def discover_models(config: ProviderSettings, api_key: SecretStr | None) -> ProviderModelsResponse:
    result, items = await request_metadata(config, api_key, catalog=True)
    if len(items) > MAX_CATALOG_ITEMS:
        return ProviderModelsResponse(status=ConnectionStatus.INVALID_RESPONSE, latency_ms=result.latency_ms)

    key = api_key.get_secret_value().strip() if api_key else ""
    models = {}
    for item in items:
        model = _model(item, config.provider_type)
        if model is None:
            continue
        if key and (key in model.id or key in model.name):
            return ProviderModelsResponse(status=ConnectionStatus.INVALID_RESPONSE, latency_ms=result.latency_ms)
        models.setdefault(model.id, model)

    return ProviderModelsResponse(
        status=result.status,
        latency_ms=result.latency_ms,
        models=sorted(models.values(), key=lambda model: (model.id.casefold(), model.id)),
    )
