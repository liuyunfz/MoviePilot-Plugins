"""Local release groups, versioned preset imports and download decisions."""

import json
import re
from copy import deepcopy
from pathlib import Path

DEFAULTS = {"enabled": False, "autofill": False, "days": 7, "limit": 100, "groups": [], "revision": 0}
IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

BRACKETS = re.compile(r"\[([^\[\]]+)\]|【([^【】]+)】|\(([^()]+)\)")
EXTENSION = re.compile(r"\.(?:mkv|mp4|avi|ts|m2ts|torrent)$", re.IGNORECASE)


def required_text(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ValueError(f"{label}须为 1～160 个字符")
    return value.strip()


def number(value, label, low, high):
    if isinstance(value, bool) or not str(value).isascii() or not str(value).isdecimal():
        raise ValueError(f"{label}须为整数")
    n = int(value)
    if not low <= n <= high:
        raise ValueError(f"{label}范围为 {low}～{high}")
    return n


def members(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 300:
        raise ValueError("每个分类须有 1～300 个成员")
    result = {}
    for item in values:
        name = required_text(item, "成员名")
        result.setdefault(name.casefold(), name)
    return list(result.values())


def preset(raw):
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("id"), str)
        or not IDENTIFIER.fullmatch(raw["id"])
    ):
        raise ValueError("分类 ID 无效")
    return {
        "id": str(raw["id"]),
        "name": required_text(raw.get("name"), "分类名"),
        "members": members(raw.get("members")),
    }


def catalog(raw):
    if not isinstance(raw, dict) or raw.get("schema") != 1 or not isinstance(raw.get("groups"), list):
        raise ValueError("规则库格式不兼容")
    groups = [preset(g) for g in raw["groups"]]
    if len({g["id"] for g in groups}) != len(groups) or not 1 <= len(groups) <= 1000:
        raise ValueError("规则库分类 ID 重复或数量异常")
    return {"schema": 1, "version": required_text(raw.get("version"), "规则库版本"), "groups": groups}


def bundled_catalog():
    return catalog(json.loads(Path(__file__).with_name("catalog.json").read_text(encoding="utf-8")))


def configuration(raw, active_sites=None, previous=None):
    if not isinstance(raw, dict):
        raise TypeError("配置须为对象")
    cfg = {**deepcopy(DEFAULTS), **{k: v for k, v in raw.items() if k in DEFAULTS}}
    if not all(isinstance(cfg[k], bool) for k in ("enabled", "autofill")):
        raise ValueError("开关值无效")
    for k, upper in (("days", 365), ("limit", 5000)):
        cfg[k] = number(cfg[k], "保留天数" if k == "days" else "记录上限", 1, upper)
    groups = cfg["groups"]
    if not isinstance(groups, list) or len(groups) > 1000:
        raise ValueError("分类列表无效")
    result, ids, names, owners, sources = [], set(), set(), {}, set()
    previous = {g["id"]: g for g in (previous or [])}
    for raw_group in groups:
        g = preset(raw_group)
        if g["id"] in ids or g["name"].casefold() in names:
            raise ValueError(f"分类 ID 或名称重复：{g['name']}")
        ids.add(g["id"])
        names.add(g["name"].casefold())
        sites = raw_group.get("sites", [])
        if not isinstance(sites, list):
            raise TypeError("请选择站点")
        g["sites"] = sorted({number(s, "站点 ID", 1, 2**63 - 1) for s in sites})
        g["enabled"] = raw_group.get("enabled", False)
        if not isinstance(g["enabled"], bool):
            raise TypeError("绑定启用状态无效")
        if raw_group.get("base"):
            g["base"] = preset(raw_group["base"])
            source = g["base"]["id"]
            if source in sources:
                raise ValueError("已导入同一个仓库官组")
            sources.add(source)
        if g["enabled"]:
            if not g["sites"]:
                raise ValueError(f"{g['name']} 尚未绑定站点")
            old = previous.get(g["id"], {})
            changed = not old.get("enabled") or old.get("sites") != g["sites"]
            if active_sites is not None and changed and set(g["sites"]) - active_sites:
                raise ValueError(f"{g['name']} 包含失效站点")
            for m in g["members"]:
                if m.casefold() in owners:
                    raise ValueError(f"{m} 同时属于 {owners[m.casefold()]} 和 {g['name']}")
                owners[m.casefold()] = g["name"]
        result.append(g)
    cfg["groups"] = result
    cfg["revision"] = number(cfg["revision"], "配置版本", 0, 2**63 - 1)
    return cfg


def import_preview(groups, library):
    by_source = {g["base"]["id"]: g for g in groups if g.get("base")}
    rows = []
    for upstream in library["groups"]:
        local = by_source.get(upstream["id"])
        old = local["base"] if local else None
        status = "新增" if not old else ("已导入" if old == upstream else "可更新")
        prior = {s.casefold(): s for s in old["members"]} if old else {}
        new = {s.casefold(): s for s in upstream["members"]}
        current = {s.casefold(): s for s in local["members"]} if local else {}
        conflicts = (
            [
                k
                for k in set(prior) | set(new)
                if prior.get(k) != new.get(k) and current.get(k) not in (prior.get(k), new.get(k))
            ]
            if old
            else []
        )
        rows.append(
            {
                **upstream,
                "status": status,
                "added": [v for k, v in new.items() if prior.get(k) != v],
                "removed": [v for k, v in prior.items() if new.get(k) != v],
                "conflicts": sorted(conflicts),
                "sites": local["sites"] if local and local["enabled"] else [],
            }
        )
    return rows


def import_groups(groups, library, selection, choices):
    if not isinstance(choices, dict):
        raise TypeError("成员冲突选项无效")
    if (
        not isinstance(selection, list)
        or not selection
        or not all(isinstance(i, str) for i in selection)
    ):
        raise ValueError("请先选择官组")
    selection = set(selection)
    rows = import_preview(groups, library)
    if selection - {r["id"] for r in rows}:
        raise ValueError("所选官组不存在，请刷新规则库")
    result = deepcopy(groups)
    by_source = {g["base"]["id"]: g for g in result if g.get("base")}
    changes = []
    for row in rows:
        if row["id"] not in selection or row["status"] == "已导入":
            continue
        key = row["id"]
        base = preset(row)
        local = by_source.get(key)
        if local is None:
            result.append(
                {**deepcopy(base), "id": "repo_" + key, "base": base, "enabled": False, "sites": []}
            )
        else:
            current = {m.casefold(): m for m in local["members"]}
            choice = choices.get(key)
            if row["conflicts"] and choice not in ("local", "repo"):
                raise ValueError(f"{row['name']} 有成员冲突，请选择处理方式")
            for op in ("removed", "added"):
                for m in row[op]:
                    k = m.casefold()
                    if k in row["conflicts"] and choice == "local":
                        continue
                    if op == "removed":
                        current.pop(k, None)
                    else:
                        current[k] = m
            if local["name"] == local["base"]["name"]:
                local["name"] = row["name"]
            local.update(members=list(current.values()), base=base)
        changes.append({"name": row["name"], "action": row["status"]})
    return result, changes


class Matcher:
    def __init__(self, groups):
        self.lookup = {
            m.casefold(): (m, group) for group in groups if group["enabled"] for m in group["members"]
        }

    def decide(self, team, title, site, active):
        team = str(team or "").strip()
        if team:
            tokens = [team]
        else:
            title = EXTENSION.sub("", str(title or "").strip())
            tokens = [next(filter(None, parts)) for parts in BRACKETS.findall(title)]
            tail = BRACKETS.sub("", title).strip()
            # A release name itself may contain hyphens, e.g. Foo-Bar.
            for i, c in enumerate(tail):
                if c == "-" and tail[i + 1 :].strip().casefold() in self.lookup:
                    tokens.append(tail[i + 1 :].strip())
                    break
            else:
                _, separator, suffix = tail.rpartition("-")
                if separator:
                    tokens.append(suffix)
        hits = []
        for token in tokens:
            key = token.strip().casefold()
            if key in self.lookup:
                hits.append(self.lookup[key])
            else:
                for part in re.split(r"[&+/、]", key):
                    if part.strip() in self.lookup:
                        hits.append(self.lookup[part.strip()])
        groups = {g["id"]: g for _, g in hits}
        allowed = (
            set.intersection(*(set(g["sites"]) for g in groups.values())) & active if groups else set()
        )
        site_id = int(site) if str(site).isascii() and str(site).isdecimal() else None
        denied = bool(groups) and site_id not in allowed
        if not groups:
            reason = "未命中已启用的绑定"
        elif not site_id:
            reason = "无法确认来源站点"
        elif not allowed:
            reason = "没有共同的有效允许站点"
        else:
            reason = "来源站点不在允许范围内" if denied else "来源站点符合绑定"
        return {
            "denied": denied,
            "reason": reason,
            "groups": list(groups),
            "names": [g["name"] for g in groups.values()],
            "members": list(dict.fromkeys(m for m, _ in hits)),
            "allowed": sorted(allowed),
            "basis": "制作组字段" if team else "资源标题",
        }
