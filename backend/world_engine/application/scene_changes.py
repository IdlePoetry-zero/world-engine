"""Read-only local changes. Inputs must be normal, observer-scoped projections."""
from __future__ import annotations

from collections.abc import Mapping

from .observable_affect import observable_affect


_FIELDS = ("public_description", "appearance", "public_role", "open_state_tags")
_KIND = {"person", "character", "item", "organization", "polity", "company", "faction", "government"}
_MAX_CHANGE_DESCRIPTION = 2_400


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
            # Re-project both sides, including snapshots stored before the
            # free-form mood field was restricted to observable labels.
            mood = observable_affect(inner.get("mood"))
            if mood is not None:
                selected["mood"] = mood
            if "public_reputation" in inner:
                selected["public_reputation"] = inner["public_reputation"]
        result[key] = {k: row.get(k) for k in ("kind", "name", "location_id", "status")} | {"components": selected}
    market = projection.get("market_offers") or {}
    return {
        "entities": result,
        "local_work_postings": [{k: p.get(k) for k in ("posting_id", "title", "required_skill", "work_shift")}
                                for p in projection.get("local_work_postings", ())],
        "market_offers": {
            "currency_resource_id": market.get("currency_resource_id"),
            "offers": [{k: p.get(k) for k in ("listing_id", "resource_id", "unit_price_minor", "minimum_quantity")}
                       for p in market.get("offers", ())],
        },
    }


def visible_changes(before, after, actor_id, location_id, *, limit=24):
    old, new = [public_snapshot(p, actor_id, location_id) for p in (before, after)]
    changes = []

    def add(key, name, description):
        changes.append({"id": key, "name": name, "description": description[:_MAX_CHANGE_DESCRIPTION]})

    for key, row in new["entities"].items():
        last = old["entities"].get(key)
        if not last:
            if row["kind"] == "item":
                details = _public_entity_details({}, row["components"])
                add(key, row["name"], "上次在这里没看到这件物品，这次可以查看。"
                    + (f"目前可见信息：{details}。" if details else ""))
            continue
        prev, now = last["components"], row["components"]
        details = _public_entity_details(prev, now)
        if last["name"] != row["name"]:
            details.append(f"公开名称：{_display(last['name'])} → {_display(row['name'])}")
        if details:
            add(key, row["name"], "。".join(details) + "。")

    prior_postings, current_postings = [
        {row["posting_id"]: row for row in rows if row.get("posting_id")}
        for rows in (old["local_work_postings"], new["local_work_postings"])
    ]
    for ident in sorted(set(prior_postings) | set(current_postings)):
        then, now = prior_postings.get(ident), current_postings.get(ident)
        if now is None:
            add(ident, then.get("title") or "公开岗位", "这次没有再看到这条公开岗位。")
        elif then is None:
            details = _posting_details({}, now)
            add(ident, now.get("title") or "公开岗位", "这次新看到公开岗位。" + (f"{details}。" if details else ""))
        else:
            details = _posting_details(then, now)
            if details:
                add(ident, now.get("title") or "公开岗位", "公开岗位信息变化：" + "；".join(details) + "。")

    prior_offers, current_offers = [
        {row["listing_id"]: row for row in rows if row.get("listing_id")}
        for rows in (old["market_offers"]["offers"], new["market_offers"]["offers"])
    ]
    prior_currency = old["market_offers"].get("currency_resource_id")
    current_currency = new["market_offers"].get("currency_resource_id")
    for ident in sorted(set(prior_offers) | set(current_offers)):
        then, now = prior_offers.get(ident), current_offers.get(ident)
        if now is None:
            add(ident, _display(then.get("resource_id")) or "市场报价", "这次没有再看到这条市场报价。")
        elif then is None:
            add(ident, _display(now.get("resource_id")) or "市场报价",
                "这次新看到市场报价。" + "；".join(_offer_details({}, now, current_currency)) + "。")
        else:
            details = _offer_details(then, now, current_currency, old_currency=prior_currency)
            if details:
                add(ident, _display(now.get("resource_id")) or "市场报价", "市场报价变化：" + "；".join(details) + "。")
    if limit is None:
        return changes
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        raise ValueError("visible change limit must be a nonnegative integer or None")
    return changes[:limit]


def _public_entity_details(previous, current):
    labels = (
        ("public_description", "公开描述"), ("public_role", "公开身份"),
        ("mood", "公开神情"), ("appearance", "公开外观"),
        ("public_reputation", "公开评价"), ("open_state_tags", "可见状态"),
    )
    details = [
        f"{label}：{_display(previous.get(field))} → {_display(current.get(field))}"
        for field, label in labels if previous.get(field) != current.get(field)
        and (field != "mood" or (field in previous and field in current))
    ]
    before_macro = _display_public_macro_state(previous.get("macro_state"))
    after_macro = _display_public_macro_state(current.get("macro_state"))
    if before_macro != after_macro and (before_macro or after_macro):
        details.append(
            "当地公开消息："
            f"{before_macro or '上次没有可读的公开消息'} → "
            f"{after_macro or '这次没有可读的公开消息'}"
        )
    return details


def _display_public_macro_state(value):
    """Render only public prose from macro records; omit IDs, clocks and expiry metadata."""
    if not isinstance(value, Mapping):
        return ""
    sections = []
    for field, label in (
        ("active_pulses", "当地脉动"),
        ("world_scars", "已留下的公开变化"),
        ("public_rumors", "当地传闻"),
        ("public_stances", "公开组织动向"),
    ):
        rows = value.get(field)
        if not isinstance(rows, (list, tuple)):
            rows = (rows,) if isinstance(rows, (str, Mapping)) else ()
        entries = []
        for row in rows:
            if isinstance(row, str):
                entry = row.strip()
            elif isinstance(row, Mapping):
                if field == "active_pulses":
                    entry = _public_text(row.get("text"))
                    mood = _public_text(row.get("mood_hint"))
                    if entry and mood:
                        entry += f"（氛围：{mood}）"
                elif field == "world_scars":
                    title, summary = _public_text(row.get("title")), _public_text(row.get("summary"))
                    entry = f"{title}：{summary}" if title and summary else title or summary
                elif field == "public_stances":
                    org_name = _public_text(row.get("org_name"))
                    summary = _public_text(row.get("summary"))
                    entry = f"{org_name}：{summary}" if org_name and summary else org_name or summary
                else:
                    entry = _public_text(row.get("text") or row.get("summary"))
            else:
                entry = ""
            if entry:
                entries.append(entry)
        if entries:
            sections.append(f"{label}：{'；'.join(entries)}")
    return "；".join(sections)


def _public_text(value):
    return value.strip() if isinstance(value, str) else ""


def _posting_details(previous, current):
    details = []
    for field, label in (("title", "岗位名称"), ("required_skill", "技能要求"), ("work_shift", "班次薪资")):
        before, after = previous.get(field), current.get(field)
        if before != after and (field != "title" or before is not None):
            details.append(f"{label}：{_display(before)} → {_display(after)}")
        elif before is None and after is not None:
            details.append(f"{label}：{_display(after)}")
    return details


def _offer_details(previous, current, currency, *, old_currency=None):
    details = []
    for field, label in (("resource_id", "物资"), ("unit_price_minor", "单价（最小货币单位）"),
                         ("minimum_quantity", "最低数量")):
        before, after = previous.get(field), current.get(field)
        if field == "unit_price_minor":
            before = f"{before} {old_currency}" if before is not None and old_currency else before
            after = f"{after} {currency}" if after is not None and currency else after
        if before != after:
            details.append(f"{label}：{_display(before)} → {_display(after)}")
    return details


def _display(value):
    if value is None:
        return "未列明"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, Mapping):
        if not value:
            return "未列明"
        return "，".join(f"{key} {_display(item)}" for key, item in sorted(value.items()))[:120]
    if isinstance(value, (list, tuple)):
        return "、".join(_display(item) for item in value)[:120] or "未列明"
    return str(value).strip()[:120] or "未列明"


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
