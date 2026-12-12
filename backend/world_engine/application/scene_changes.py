"""Read-only local changes. Inputs must be normal, observer-scoped projections."""
from __future__ import annotations

from collections.abc import Mapping


_FIELDS = ("public_description", "appearance", "public_role", "open_state_tags")
_KIND = {"person", "character", "item", "organization", "polity", "company", "faction", "government"}


def public_snapshot(projection, actor_id, location_id):
    """Strip private fields even for an observer looking back at their own scene."""
    result = {}
    for key, row in projection.get("entities", {}).items():
        if not isinstance(row, Mapping) or key == actor_id or row.get("status") != "active":
            continue
        if key != location_id and (row.get("kind") not in _KIND or row.get("location_id") != location_id):
            continue
        if not isinstance(row.get("name"), str) or not row["name"].strip():
            continue
        components = row.get("components") or {}
        selected = {field: components[field] for field in _FIELDS if field in components}
        # These are already visible through the local scene's public projection.
        if key == location_id and "macro_state" in components:
            selected["macro_state"] = {k: v for k, v in components["macro_state"].items()
                                       if k in ("public_rumors", "world_scars", "public_stances", "active_pulses")}
        if row.get("kind") in ("person", "character"):
            inner = components.get("inner_state", components)
            selected.update({k: inner[k] for k in ("mood", "public_reputation") if k in inner})
        result[key] = {k: row.get(k) for k in ("kind", "name", "location_id", "status")} | {"components": selected}
    market = projection.get("market_offers") or {}
    return {
        "entities": result,
        "local_work_postings": [{k: p.get(k) for k in ("posting_id", "title", "required_skill")}
                                for p in projection.get("local_work_postings", ())],
        "market_offers": {"offers": [{k: p.get(k) for k in ("listing_id", "resource_id", "unit_price_minor", "minimum_quantity")}
                                     for p in market.get("offers", ())]},
    }


def visible_changes(before, after, actor_id, location_id):
    old, new = [public_snapshot(p, actor_id, location_id) for p in (before, after)]
    changes = []

    def add(key, name, description):
        changes.append({"id": key, "name": name, "description": description[:360]})

    for key, row in new["entities"].items():
        last = old["entities"].get(key)
        if not last:
            if row["kind"] == "item":
                add(key, row["name"], "上次在这里没看到这件物品，这次可以查看。")
            continue
        prev, now = last["components"], row["components"]
        details = []
        for field, label in (("public_description", "公开描述"), ("public_role", "身份"),
                             ("mood", "神情"), ("appearance", "外观"), ("public_reputation", "公开评价"),
                             ("open_state_tags", "可见状态"), ("macro_state", "当地公开消息")):
            if prev.get(field) == now.get(field):
                continue
            value = now.get(field)
            details.append(f"{label}有变化" + (f"，现在是{value[:120]}" if isinstance(value, str) and value else ""))
        if last["name"] != row["name"]:
            details.append("公开名称已有变化")
        if details:
            add(key, row["name"], "。".join(details) + "。")

    for key, field, label, a, b in (
        ("posting_id", "title", "招募", old["local_work_postings"], new["local_work_postings"]),
        ("listing_id", "resource_id", "市场报价", old["market_offers"]["offers"], new["market_offers"]["offers"]),
    ):
        prior, current = [{x[key]: x for x in rows if x.get(key)} for rows in (a, b)]
        for ident in sorted(set(prior) | set(current)):
            now, then = current.get(ident), prior.get(ident)
            if now == then:
                continue
            status = "这次没有再看到" if not now else "这次新看到" if not then else "公开条件有变"
            add(ident, (now or then).get(field) or label, f"{label}，{status}。")
    return changes[:24]


def change_matters(changes, entities):
    for change in changes:
        key, name = change["id"], change["name"]
        target = entities.get(key, {})
        present = target.get("kind") in {"person", "character"}
        yield {
            "kind": "public_change", "id": key, "title": name,
            "summary": change["description"], "evidence_ids": [key],
            "people": [{"id": key, "name": name, "role": "contact"}] if present else [],
            "followup": {
                "mode": "roleplay" if present else "ask_gm",
                "text": f"{name}，最近你在忙些什么呢？" if present
                        else f"我注意到「{name}」和上次不同。眼下能核实什么？还有哪些地方需要问人？",
            },
        }
