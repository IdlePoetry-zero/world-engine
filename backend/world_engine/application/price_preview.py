"""Read only the current user's configured destinations. No discovery or inference."""

from datetime import datetime
from decimal import Decimal

from world_engine.adapters.models.contracts import utc_now


def route_prices(operations, scope, *, now: datetime | None = None):
    store = operations.store
    checked = now or utc_now()
    settings = store.settings(scope)
    usage = store.budget_usage(scope)
    strict = usage["mode"] == "strict"
    providers = {row["provider_id"]: row for row in store.list_providers(scope)}
    groups = {}
    for role, route in settings["routes"].items():
        for index, target in enumerate([route, *route.get("fallbacks", [])]):
            provider = providers.get(target.get("provider_id"))
            if provider is None:
                continue
            model = target.get("model") or provider.get("default_model") or ""
            key = provider["provider_id"], model
            if key in groups:
                groups[key]["routes"].append({"role": role, "fallback": index})
                continue
            config = store.config(provider)
            issues = []
            item = groups[key] = {
                "provider": provider["name"], "model": model,
                "routes": [{"role": role, "fallback": index}], "warnings": issues,
            }
            if not provider["enabled"]:
                issues.append("disabled")
            if config.is_local_endpoint:
                item["status"] = "local"
                continue
            if settings["local_only"] or not settings["cloud_allowed"]:
                issues.append("local_only")
            if usage["unpriced_unknown_attempts"] or usage["other_currency_unknown_attempts"]:
                issues.append("unreconciled")
            elif strict and Decimal(usage["remaining"]) <= 0:
                issues.append("insufficient")
            info = operations.gateway.price_info(config, model, checked)
            if info is not None:
                item["expires_at"] = info.expires_at
                item["long_input_threshold"] = info.long_input_threshold
                price = info.price
            else:
                price = operations.gateway._price(config, model, checked)
            if not price or price.input_per_million is None or price.output_per_million is None:
                item["status"] = info.status if info else "missing"
                continue
            if strict and price.currency != usage["currency"]:
                issues.append("currency")
            item.update(
                status="priced", currency=price.currency, source=price.source_url,
                effective_from=price.effective_from, input=str(price.input_per_million),
                output=str(price.output_per_million),
                cached=str(price.cached_input_per_million) if price.cached_input_per_million is not None else None,
            )
            if price.cache_write_per_million is not None:
                item["cache_write"] = str(price.cache_write_per_million)
                if info and info.ceiling and info.ceiling.cache_write_per_million is not None:
                    item["max_cache_write"] = str(info.ceiling.cache_write_per_million)
            if info and info.ceiling:
                item["max"] = [str(info.ceiling.input_per_million), str(info.ceiling.cached_input_per_million),
                               str(info.ceiling.output_per_million)]
    return {"items": list(groups.values()), "checked_at": checked, "budget": usage}
