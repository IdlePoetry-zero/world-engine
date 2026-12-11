"""Schema transport and privacy-preserving correction instructions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import re
from uuid import uuid4

from .contracts import ChatMessage, ModelRequest
from .errors import ProviderError, ProviderErrorCode


def transport_schema(schema: Mapping) -> dict:
    """Strip annotations only, preserving property names, literals and optionality."""
    result = {}
    for key, value in schema.items():
        if key in {"default", "examples", "$comment"}:
            continue
        if key in {"properties", "$defs", "definitions", "patternProperties"}:
            result[key] = {k: transport_schema(v) if isinstance(v, Mapping) else v for k, v in value.items()}
        elif key in {"anyOf", "oneOf", "allOf", "prefixItems"}:
            result[key] = [transport_schema(item) if isinstance(item, Mapping) else item for item in value]
        elif key in {"items", "additionalProperties", "not", "if", "then", "else"} and isinstance(value, Mapping):
            result[key] = transport_schema(value)
        else:
            result[key] = value
    return result


def strict_compatible(schema: Mapping, *, root=True) -> bool:
    """Prefer ordinary JSON mode to changing the meaning of optional fields."""
    if root and (schema.get("type") != "object" or "anyOf" in schema):
        return False
    if {"oneOf", "allOf", "not", "if", "then", "else", "patternProperties", "discriminator"} & schema.keys():
        return False
    if schema.get("type") == "object" or "properties" in schema:
        if schema.get("additionalProperties") is not False:
            return False
        if set(schema.get("properties", {})) != set(schema.get("required", [])):
            return False
    children = [*schema.get("properties", {}).values(), *schema.get("$defs", {}).values(),
                *schema.get("anyOf", [])]
    if "items" in schema:
        children.append(schema["items"])
    return all(isinstance(item, Mapping) and strict_compatible(item, root=False) for item in children)


def safe_field_path(parts) -> str:
    # Do not echo arbitrary keys, user input, values or exception descriptions.
    path = []
    for part in list(parts)[:10]:
        if isinstance(part, int):
            path.append(str(part))
        elif isinstance(part, str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,47}", part):
            path.append(part)
        else:
            path.append("?")
    return ".".join(path) or "$"


def invalid_structure(provider_request_id, field: str, problem: str) -> ProviderError:
    error = ProviderError(ProviderErrorCode.INVALID_OUTPUT, "Provider JSON did not match the configured schema",
                          possibly_billed=True, provider_request_id=provider_request_id)
    error.repair_hint = f"{field} ({problem})"
    return error


def correction_request(request: ModelRequest, hint: str) -> ModelRequest:
    instruction = ChatMessage(
        "system",
        f"上次提交的 JSON 未通过校验，字段及原因为 {hint}。请根据原始输入重新生成一份完整 JSON，"
        "只修复格式和字段约束。保留原意、已授权的对象、数量及期限。不得补造事实或扩大授权。"
        "只输出符合原始 schema 的 JSON。",
    )
    context = request.trace_context
    return replace(request, messages=(instruction, *request.messages),
                   trace_context=replace(context, request_id=str(uuid4()), parent_trace=context.request_id))
