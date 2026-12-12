"""Reported-versus-estimated usage costs; no provider charge is guessed."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from .contracts import CostRecord, CostState, PriceVersion, ProviderUsage, UsageSource


_MILLION = Decimal("1000000")


def estimate_reservation_cost(
    input_token_ceiling: int, output_token_ceiling: int,
    price: PriceVersion | Sequence[PriceVersion] | None,
) -> CostRecord:
    """Price a conservative per-send cap across known aliases in one currency.

    The input ceiling is derived from the exact request text plus protocol
    overhead. Cached input uses the greater published rate. Output is reserved
    at the request's full output cap. Price cards with unmodelled billed items
    cannot be used for a strict reservation.
    """
    prices = (price,) if isinstance(price, PriceVersion) else tuple(price or ())
    if (
        not prices
        or input_token_ceiling < 0
        or output_token_ceiling < 0
        or len({item.currency for item in prices}) != 1
        or any(
            item.input_per_million is None
            or item.output_per_million is None
            or item.other_per_unit
            or not item.input_per_million.is_finite() or item.input_per_million < 0
            or not item.output_per_million.is_finite() or item.output_per_million < 0
            or (
                item.cached_input_per_million is not None
                and (not item.cached_input_per_million.is_finite() or item.cached_input_per_million < 0)
            )
            for item in prices
        )
    ):
        return CostRecord()
    input_rate = max(
        max(item.input_per_million, item.cached_input_per_million or item.input_per_million)
        for item in prices
    )
    output_rate = max(item.output_per_million for item in prices)
    input_cost = Decimal(input_token_ceiling) * input_rate / _MILLION
    output_cost = Decimal(output_token_ceiling) * output_rate / _MILLION
    source_urls = sorted({item.source_url for item in prices if item.source_url})
    return CostRecord(
        state=CostState.ESTIMATED,
        amount=input_cost + output_cost,
        currency=prices[0].currency,
        source_url=source_urls[0] if len(source_urls) == 1 else None,
        price_effective_from=max(item.effective_from for item in prices),
        components={
            "input_ceiling": input_cost,
            "output_ceiling": output_cost,
            "input_tokens_ceiling": Decimal(input_token_ceiling),
            "output_tokens_ceiling": Decimal(output_token_ceiling),
            "input_rate_ceiling": input_rate,
            "output_rate_ceiling": output_rate,
            "price_cards_considered": Decimal(len(prices)),
        },
    )


def estimate_cost(usage: ProviderUsage, price: PriceVersion | None) -> CostRecord:
    """Calculate only when reported token categories and applicable rates exist.

    An unknown cache split or an unknown required rate leaves the amount unknown.
    The returned record is always marked `estimated`; provider-reported spend is
    a separate concern and is never synthesized from token counters.
    """
    if price is None or usage.source is not UsageSource.REPORTED:
        return CostRecord()
    if usage.input_tokens is None or usage.output_tokens is None or price.input_per_million is None or price.output_per_million is None:
        return CostRecord()

    if usage.cached_input_tokens is None:
        # The adapter cannot know whether the provider applied a cache price.
        return CostRecord()
    cached = usage.cached_input_tokens
    non_cached = usage.non_cached_input_tokens
    if non_cached is None:
        if usage.input_tokens < cached:
            return CostRecord()
        non_cached = usage.input_tokens - cached
    elif cached + non_cached != usage.input_tokens:
        # Inconsistent counters cannot establish the applicable split.
        return CostRecord()

    if cached and price.cached_input_per_million is None:
        return CostRecord()
    cached_rate = price.cached_input_per_million or Decimal("0")
    non_cached_cost = Decimal(non_cached) * price.input_per_million / _MILLION
    cached_cost = Decimal(cached) * cached_rate / _MILLION
    output_cost = Decimal(usage.output_tokens) * price.output_per_million / _MILLION
    components = {
        "non_cached_input": non_cached_cost,
        "cached_input": cached_cost,
        "output": output_cost,
    }
    return CostRecord(
        state=CostState.ESTIMATED,
        amount=non_cached_cost + cached_cost + output_cost,
        currency=price.currency,
        source_url=price.source_url,
        price_effective_from=price.effective_from,
        components=components,
    )

