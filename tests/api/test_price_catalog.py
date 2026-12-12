"""Price file admission, time boundaries, tier billing and local-only preview."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from uuid import uuid4

from world_engine.adapters.models.contracts import ProviderConfig, ProviderKind, ProviderUsage, UsageSource
from world_engine.adapters.models.gateway import ModelGateway
from world_engine.application.operations import OperationsStore, ModelOperations
from world_engine.application.price_preview import route_prices
from world_engine.application.pricing import PriceCatalog, REVIEW_AFTER, REVIEWED
from world_engine.domain.models import AccessScope


def test_refresh_and_expiry_never_fall_back_to_unrelated_price(tmp_path):
    path = tmp_path / "model-prices.json"
    catalog = PriceCatalog(path)
    conf = ProviderConfig("a", ProviderKind.DEEPSEEK, "https://api.deepseek.com")
    assert catalog(conf, "deepseek-v4-flash", REVIEWED).effective_from == REVIEWED
    assert catalog(conf, "deepseek-flash", datetime(2026, 12, 14, tzinfo=timezone.utc))
    assert catalog.preview(conf, "deepseek-flash", REVIEW_AFTER).status == "expired"
    row = dict(
        provider_id="a", kind="deepseek", model="deepseek-flash", aliases=["custom-alias"],
        currency="CNY", base_url=conf.base_url, effective_from=REVIEW_AFTER.isoformat(),
        expires_at=(REVIEW_AFTER + timedelta(days=1)).isoformat(), input_rate="2",
        cached_rate="0.04", output_rate="8", source_url="https://example.org/rates",
    )
    path.write_text(json.dumps([row]))
    before = REVIEW_AFTER - timedelta(microseconds=1)
    assert catalog.preview(conf, "deepseek-flash", before).status == "future"
    saved = catalog(conf, "custom-alias", REVIEW_AFTER)
    assert saved.currency == "CNY" and saved.cached_input_per_million == Decimal(".04")
    assert not catalog(ProviderConfig("b", conf.kind, conf.base_url), "custom-alias", REVIEW_AFTER)
    assert not catalog(ProviderConfig("a", conf.kind, "https://other.test"), "custom-alias", REVIEW_AFTER)
    assert not catalog(conf, "deepseek-flash", REVIEW_AFTER + timedelta(days=1))
    for data in ([row, row], [dict(row, cached_rate="-1")], [dict(row, expires_at="2031-01-01")]):
        path.write_text(json.dumps(data))
        assert catalog.preview(conf, "deepseek-flash", REVIEW_AFTER).status == "invalid"
    assert saved.effective_from == REVIEW_AFTER and saved.currency == "CNY"


def test_long_context_and_peak_ceiling():
    catalog = PriceCatalog()
    gateway = ModelGateway(price_resolver=catalog)
    conf = ProviderConfig("a", ProviderKind.OPENAI_COMPATIBLE, "https://api.openai.com/v1")
    assert catalog(conf, "gpt-4.1-mini-2025-04-14", REVIEWED).input_per_million == Decimal(".4")
    for count, rate in [(272000, "0.10"), (272001, "0.20")]:
        usage = ProviderUsage(
            source=UsageSource.REPORTED, input_tokens=count, output_tokens=0, total_tokens=count,
            non_cached_input_tokens=count, cached_input_tokens=0, other_items={"cache_write_tokens": 0},
        )
        actual = gateway._cost(conf, "gpt-6-luna", None, usage, REVIEWED)
        assert actual.amount == count * Decimal(rate) / 1_000_000
    flash = ProviderConfig("a", ProviderKind.DEEPSEEK, "https://api.deepseek.com")
    info = catalog.preview(flash, "deepseek-flash", REVIEWED)
    assert info.ceiling.output_per_million == 2 * info.price.output_per_million


def test_scoped_price_preview(tmp_path, monkeypatch):
    store = OperationsStore(tmp_path / "ops.db")
    ops = ModelOperations(store, ModelGateway(price_resolver=PriceCatalog()))
    scope = AccessScope(tenant_id=uuid4(), user_id=uuid4())
    assert not route_prices(ops, scope)["items"]
    routes = {}
    for role, model, url in [
        ("gm_answer", "gpt-4.1-mini", "https://api.openai.com/v1"),
        ("npc_decision", "missing", "https://api.openai.com/v1"),
        ("narration", "local", "http://127.0.0.1:8080/v1"),
    ]:
        row = store.save_provider(scope, dict(
            kind="openai_compatible", name=role, base_url=url, default_model=model, enabled=True, secret_ref=None,
        ))
        routes[role] = {"provider_id": row["provider_id"], "model": model}
    store.save_settings(scope, store.settings(scope) | {"routes": routes})
    def preview(at):
        return {p["model"]: p for p in route_prices(ops, scope, now=at)["items"]}
    assert preview(REVIEWED)["local"]["status"] == "local"
    assert preview(REVIEW_AFTER)["missing"]["status"] == "missing"
    assert preview(REVIEW_AFTER)["gpt-4.1-mini"]["status"] == "expired"
    budget = dict(mode="strict", remaining="0", currency="USD", unpriced_unknown_attempts=0,
                  other_currency_unknown_attempts=0)
    monkeypatch.setattr(store, "budget_usage", lambda _: budget)
    assert "insufficient" in preview(REVIEWED)["gpt-4.1-mini"]["warnings"]
    budget["unpriced_unknown_attempts"] = 1
    assert "unreconciled" in preview(REVIEWED)["gpt-4.1-mini"]["warnings"]


def test_cache_write_tier_bounds_and_missing_breakdown():
    from world_engine.adapters.models.base import usage_from_openai
    from world_engine.adapters.models.costs import estimate_cost, estimate_reservation_cost

    conf = ProviderConfig("a", ProviderKind.OPENAI_COMPATIBLE, "https://api.openai.com/v1")
    quote = PriceCatalog().preview(conf, "gpt-6-luna", REVIEWED)
    assert estimate_reservation_cost(1000, 0, quote.ceiling).amount == Decimal("0.00025")
    for extra, expected in [
        ({"cache_write_tokens": 300}, Decimal("0.0000715")),
        ({}, Decimal("0.000079")),
        ({"cache_write_tokens": 601}, None),
        ({"cache_write_tokens": True}, None),
    ]:
        usage = usage_from_openai({
            "prompt_tokens": 1000, "completion_tokens": 0, "total_tokens": 1000,
            "prompt_tokens_details": {"cached_tokens": 400, **extra},
        })
        assert estimate_cost(usage, quote.price).amount == expected
