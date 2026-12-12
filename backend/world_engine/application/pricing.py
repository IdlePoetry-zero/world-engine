"""Endpoint-bound, versioned text prices. Only operator files can extend the catalog."""

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from world_engine.adapters.models.contracts import PriceVersion, ProviderConfig, ProviderKind


VERIFIED_FROM = datetime(2026, 11, 14, tzinfo=timezone.utc)
REVIEWED = datetime(2026, 12, 12, tzinfo=timezone.utc)
REVIEW_AFTER = datetime(2026, 12, 31, tzinfo=timezone.utc)
SOURCE = "https://api-docs.deepseek.com/quick_start/pricing/"
HOLIDAY_CALENDAR_SOURCE = "https://www.beijing.gov.cn/zhengce/zhengcefagui/202511/t20251104_4258873.html"
Rate = Annotated[Decimal, Field(gt=0, max_digits=16, decimal_places=9, allow_inf_nan=False)]
Name = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^\S+$")]


class Tariff(BaseModel):
    """A complete, confirmed rate per million text tokens, for one endpoint and interval."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: ProviderKind
    provider_id: Name
    base_url: Name
    model: Name
    aliases: tuple[Name, ...] = ()
    currency: str = Field(pattern="^[A-Z]{3}$")
    source_url: str = Field(pattern=r"^https://\S+$", max_length=500)
    effective_from: AwareDatetime
    expires_at: AwareDatetime
    input_rate: Rate
    cached_rate: Rate
    cache_write_rate: Rate | None = None
    output_rate: Rate

    @model_validator(mode="after")
    def check(self):
        if self.expires_at <= self.effective_from or self.cached_rate > self.input_rate:
            raise ValueError("Invalid price interval or cache discount")
        if len(set(self.aliases + (self.model,))) != len(self.aliases) + 1:
            raise ValueError("Duplicate model alias")
        ProviderConfig(self.provider_id, self.kind, self.base_url)
        return self


@dataclass(frozen=True)
class Quote:
    status: str
    price: PriceVersion | None = None
    expires_at: datetime | None = None
    ceiling: PriceVersion | None = None
    long_input_threshold: int | None = None


_CARDS = TypeAdapter(list[Tariff])
_FLASH = {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp", "deepseek-v4.1-flash-1017"}


def _builtin(config: ProviderConfig, model: str, utc: datetime) -> Quote:
    endpoint = config.base_url.rstrip("/")
    flash = (
        config.kind == ProviderKind.DEEPSEEK and endpoint == "https://api.deepseek.com"
        and model in _FLASH
    )
    if flash:
        # No PRC holidays in either reviewed interval. Never extrapolate past expiry.
        start = VERIFIED_FROM if model == "deepseek-flash" and utc < REVIEWED else REVIEWED
        source, rates = SOURCE, ("0.3", "0.006", "1.2")
    elif config.kind == ProviderKind.OPENAI_COMPATIBLE and endpoint == "https://api.openai.com/v1":
        if model == "gpt-6-luna" and REVIEWED <= utc < REVIEW_AFTER:
            source = "https://developers.openai.com/api/docs/models/gpt-6-luna"
            price = PriceVersion(
                config.provider_id, model, "USD", source, REVIEWED,
                Decimal("0.10"), Decimal("0.01"), Decimal("0.50"), cache_write_per_million=Decimal("0.125"),
            )
            return Quote("priced", price, REVIEW_AFTER, replace(
                price, input_per_million=Decimal("0.20"), cached_input_per_million=Decimal("0.02"),
                output_per_million=Decimal("0.75"), cache_write_per_million=Decimal("0.25"),
            ), 272_000)
        if model == "gpt-6-luna":
            return Quote("expired", expires_at=REVIEW_AFTER) if utc >= REVIEW_AFTER else Quote("future")
        canonical = model.removesuffix("-2025-04-14")
        if canonical not in {"gpt-4.1-mini", "gpt-4.1-nano"}:
            return Quote("missing")
        rates = ("0.1", "0.025", "0.4") if canonical.endswith("nano") else ("0.4", "0.1", "1.6")
        source = f"https://developers.openai.com/api/docs/models/{canonical}"
        start = REVIEWED
    else:
        return Quote("missing")
    if utc < start:
        return Quote("future")
    if utc >= REVIEW_AFTER:
        return Quote("expired", expires_at=REVIEW_AFTER)
    top = PriceVersion(config.provider_id, model, "USD", source, start, *map(Decimal, rates))
    peak = utc.weekday() < 5 and (1 <= utc.hour < 4 or 6 <= utc.hour < 10)
    if flash and not peak:
        return Quote("priced", replace(
            top, input_per_million=Decimal("0.15"), cached_input_per_million=Decimal("0.003"),
            output_per_million=Decimal("0.6"),
        ), REVIEW_AFTER, top)
    return Quote("priced", top, REVIEW_AFTER)


class PriceCatalog:
    """An operator file overrides the whole named binding, including gaps and expiry."""

    def __init__(self, path: Path | None = None):
        self.path = path

    def preview(self, config: ProviderConfig, model: str, at: datetime) -> Quote:
        if at.tzinfo is None or at.utcoffset() is None:
            return Quote("invalid")
        utc = at.astimezone(timezone.utc)
        rows = []
        if self.path is not None:
            try:
                raw = self.path.read_bytes()
                if len(raw) > 1_048_576:
                    return Quote("invalid")
                rows = _CARDS.validate_json(raw)
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                return Quote("invalid")
        bound = sorted((row for row in rows if (
            (row.provider_id, row.kind, row.base_url.rstrip("/")) ==
            (config.provider_id, config.kind, config.base_url.rstrip("/"))
            and model in (row.model, *row.aliases)
        )), key=lambda row: row.effective_from)
        if not bound:
            return _builtin(config, model, utc)
        if any(b.effective_from < a.expires_at for a, b in zip(bound, bound[1:])):
            return Quote("invalid")
        current = next((row for row in bound if row.effective_from <= utc < row.expires_at), None)
        if current is None:
            if utc < bound[-1].effective_from:
                return Quote("future")
            return Quote("expired", expires_at=bound[-1].expires_at)
        price = PriceVersion(
            config.provider_id, model, current.currency, current.source_url, current.effective_from,
            current.input_rate, current.cached_rate, current.output_rate, cache_write_per_million=current.cache_write_rate,
        )
        return Quote("priced", price, current.expires_at)

    def __call__(self, config: ProviderConfig, model: str, at: datetime) -> PriceVersion | None:
        return self.preview(config, model, at).price


def bundled_price(config: ProviderConfig, model: str, attempt_start: datetime) -> PriceVersion | None:
    return PriceCatalog()(config, model, attempt_start)
