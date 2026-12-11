"""Use a synthetic, non-mutating prompt with an explicitly selected cloud model."""

import argparse
import asyncio
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from world_engine.adapters.models import (
    ChatMessage, EnvironmentSecretResolver, GenerationProfile, ModelGateway, ModelRequest, ProviderKind, RoleTask,
)
from world_engine.adapters.models.errors import ProviderError
from world_engine.application.operations import ModelOperations, OperationsStore
from world_engine.domain.models import AccessScope


PROVIDERS = {
    "deepseek": (ProviderKind.DEEPSEEK, "https://api.deepseek.com", "WORLD_ENGINE_DEEPSEEK_API_KEY"),
    "openai": (ProviderKind.OPENAI_COMPATIBLE, "https://api.openai.com/v1", "WORLD_ENGINE_OPENAI_API_KEY"),
    "anthropic": (ProviderKind.ANTHROPIC, "https://api.anthropic.com", "WORLD_ENGINE_ANTHROPIC_API_KEY"),
}


async def smoke(provider, model):
    kind, endpoint, key = PROVIDERS[provider]
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    gateway = ModelGateway(secret_resolver=EnvironmentSecretResolver({key}))
    try:
        with tempfile.TemporaryDirectory() as temporary:
            store = OperationsStore(Path(temporary) / "smoke.db")
            config = store.save_provider(scope, {
                "kind": kind.value, "name": provider, "base_url": endpoint, "default_model": model,
                "enabled": True, "secret_ref": f"env:{key}", "max_retries": 1,
                "capability_overrides": {"json_mode": True, "json_schema": True} if provider == "openai" else {},
            })
            store.save_settings(scope, {"local_only": False, "routes": {"intent": {"provider_id": config["provider_id"]}}})
            request = ModelRequest(
                role_task=RoleTask.INTENT,
                messages=(ChatMessage("user", "仅返回 JSON。把两天换算为整数小时，字段名 hours。"),),
                output_schema={"type": "object", "properties": {"hours": {"type": "integer"}},
                               "additionalProperties": False, "required": ["hours"]},
                profile=GenerationProfile(max_output_tokens=128),
            )
            result = await ModelOperations(store, gateway).generate(scope, request)
            ok = result.normalized_output == {"hours": 48}
            print(provider, "ok" if ok else "incorrect_result", "traces", len(store.list_calls(scope)))
            return int(not ok)
    except ProviderError as error:
        print(provider, error.code.value)
        return 1
    finally:
        await gateway.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cloud", required=True, choices=PROVIDERS)
    parser.add_argument("--model", required=True)
    options = parser.parse_args()
    raise SystemExit(asyncio.run(smoke(options.cloud, options.model)))
