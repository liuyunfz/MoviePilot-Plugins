"""MoviePilot 原生表单和只读详情。文件名和路径只作为文本渲染。"""

from itertools import groupby

from .gate import MIB, absolute


def node(component, *children, text=None, **props):
    result = {"component": component, "props": props}
    if children:
        result["content"] = list(children)
    if text is not None:
        result["text"] = text
    return result


def label(text, css="text-body-2 text-medium-emphasis"):
    return node("div", text=text, **{"class": css, "style": "overflow-wrap:anywhere"})


def panel(title, *children):
    return node(
        "VCard",
        label(title, "text-subtitle-1 font-weight-bold mb-2 text-primary"),
        *children,
        variant="flat",
        border=True,
        rounded="lg",
        **{"class": "pa-4 mb-3"},
    )


def row(*fields):
    return node(
        "VRow", *(node("VCol", f, cols=12, sm=12 // len(fields)) for f in fields), **{"class": "mt-1"}
    )


def field(key, title, component=None, **props):
    return node(
        component or ("VSelect" if "items" in props else "VTextField"),
        model=key,
        label=title,
        variant="outlined",
        density="comfortable",
        hideDetails="auto",
        **props,
    )


def choices(directories, storages):
    """只将目录和存储标识放入表单，绝不传递连接配置。"""
    by_ref = {}
    for storage in storages:
        by_ref.setdefault(storage.type, storage)
        if getattr(storage, "id", None):
            by_ref[storage.id] = storage
    items = [{"title": "全部内置 115", "value": "all"}]
    mounts, paths = set(), {"/"}
    for directory in directories:
        ref = directory.library_storage or "local"
        storage = by_ref.get(ref)
        key = getattr(storage, "id", None) or ref
        provider = getattr(storage, "type", None) or ref
        name = getattr(storage, "name", None) or {
            "local": "本地挂载",
            "u115": "内置 115",
        }.get(provider, provider)
        try:
            target = absolute(directory.library_path)
            source = str(absolute(directory.download_path)) if directory.download_path else ""
        except ValueError:
            continue
        kind = "builtin" if provider == "u115" else "cd2"
        suggested = ""
        if kind == "builtin":
            paths.add(str(target))
        else:
            if target == absolute("/"):
                continue
            if provider == "local":
                mounts.add(str(target))
            prefix = target.parts[1].lower()
            # 仅在 CD2 的首段明显是 115 盘名时建议去掉它。本地绑定路径无法自动推断。
            if prefix.startswith("115"):
                candidate = "/" + "/".join(target.parts[2:])
                paths.add(candidate)
                if provider != "local":
                    suggested = candidate
            elif provider != "local" and not any(
                tag in f"{provider} {name}".lower() for tag in ("clouddrive", "cd2")
            ):
                continue
            paths.add("/" + target.name)
        if (directory.storage or "local") != "local" or directory.transfer_type not in (
            None,
            "",
            "copy",
            "move",
        ):
            continue
        value = {
            "kind": kind,
            "storage": key,
            "source": source,
            "target": str(target),
            "suggested": suggested,
        }
        if any(item["value"] == value for item in items):
            continue
        title = f"{directory.name}（{name}）" if directory.name else name
        items.append(
            {
                "title": title,
                "value": value,
                "props": {
                    "subtitle": f"{source or '本地'} → {target}",
                    "lines": "three",
                    "style": "overflow-wrap:anywhere",
                },
            }
        )
    items.append({"title": "全部内置 115 ＋ 手动指定本地挂载", "value": "manual"})
    return items, sorted(mounts), sorted(paths)


def form(directory_helper, storage_helper, logger, saved=None):
    try:
        directories = directory_helper.get_dirs()
    except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
        logger.warning(f"【秒传门禁】读取整理目录失败 ({type(exc).__name__})")
        directories = []
    try:
        storages = storage_helper.get_storagies()
    except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
        logger.warning(f"【秒传门禁】读取存储列表失败 ({type(exc).__name__})")
        storages = []
    items, mounts, paths = choices(directories, storages)
    saved = saved or {}
    current = saved.get("scope", "manual" if saved.get("mount") else "all")
    if isinstance(current, dict) and not any(item["value"] == current for item in items):
        items.append(
            {
                "title": f"已保存 · {current.get('target')}（请核对原配置）",
                "value": current,
            }
        )
    defaults = {
        "enabled": False,
        "limit": 10240,
        "retries": 10,
        "first": 5,
        "cap": 240,
        "mount": "",
        "remote": "/",
    }
    defaults.update(scope=current, cloud_path="")
    selector = field(
        "scope",
        "接管的整理目录",
        items=items,
        hint=(
            "{{ scope.target ? (scope.source || '本地') + ' → ' + scope.target"
            " : '选择具体配置可限定下载目录、目标存储和媒体库。' }}"
        ),
        persistentHint=True,
        **{
            "onUpdate:modelValue": "(value) => { model.scope = value; model.cloud_path = value.suggested || '' }"
        },
    )
    cd2 = [
        label("仅适用于 CD2 的 115 目录。请在 MP 授权同一 115 账号。"),
        node(
            "div",
            row(
                field(
                    "cloud_path",
                    "对应的 115 网盘目录",
                    component="VCombobox",
                    items=paths,
                    placeholder="{{ scope.suggested || '选择常用目录或输入绝对路径' }}",
                    persistentPlaceholder=True,
                    clearable=True,
                    hint="请核对 115 内的实际路径，可选择或输入。",
                    persistentHint=True,
                ),
            ),
            show="scope.kind === 'cd2'",
        ),
        node(
            "div",
            row(
                field(
                    "mount",
                    "CD2 本地挂载目录",
                    component="VCombobox",
                    items=mounts,
                    clearable=True,
                ),
                field("remote", "对应的 115 网盘目录", component="VCombobox", items=paths),
            ),
            show="scope === 'manual'",
        ),
    ]
    if hasattr(storage_helper, "get_storage_id"):
        defaults["account"] = ""
        accounts = [{"title": "默认（首个 115）", "value": ""}]
        accounts.extend(
            {"title": s.name or s.id, "value": s.id} for s in storages if s.type == "u115" and s.id
        )
        if len(accounts) > 1:
            cd2.append(row(field("account", "115 存储账号", items=accounts)))
        else:
            cd2.append(row(field("account", "115 实例 ID", placeholder="留空使用首个 115")))
    return [
        node(
            "VForm",
            panel(
                "接管范围",
                node(
                    "VSwitch",
                    model="enabled",
                    label="启用 115 秒传门禁",
                    inset=True,
                    color="primary",
                    hideDetails=True,
                ),
                row(selector),
                node(
                    "div",
                    *cd2,
                    show="scope === 'manual' || scope.kind === 'cd2'",
                    **{"class": "border-t mt-4 pt-3"},
                ),
            ),
            panel(
                "普通上传门槛",
                row(
                    field(
                        "limit",
                        "普通上传大小上限",
                        type="number",
                        min=0,
                        max=1048576,
                        suffix="MiB",
                    )
                ),
                label(
                    "默认 10240 MiB（10 GiB）。超过门槛只允许秒传，填 0 可保护全部非空文件。",
                    "text-body-2 text-medium-emphasis mt-3",
                ),
            ),
            panel(
                "退避重试",
                label("未命中时，等待间隔逐次翻倍，直到间隔上限。重试耗尽后保留源文件。"),
                row(
                    field(
                        "retries",
                        "最多重试",
                        type="number",
                        min=0,
                        max=30,
                        suffix="次",
                        hint="0–30 次，首次不计",
                        persistentHint=True,
                    ),
                    field(
                        "first",
                        "首次间隔",
                        type="number",
                        min=1,
                        max=1440,
                        suffix="分钟",
                    ),
                    field("cap", "间隔上限", type="number", min=1, max=1440, suffix="分钟"),
                ),
            ),
        )
    ], defaults


def chip(text, color="primary"):
    return node("VChip", text=text, color=color, variant="tonal", size="small")


def badges(*items):
    return node("div", *items, **{"class": "d-flex flex-wrap align-center ga-2 my-2"})


def page(host, error):
    if not host:
        return [
            node(
                "VAlert",
                type="error" if error else "info",
                variant="tonal",
                text=error or "门禁未启用。请在设置中开启，保存后查看生效策略。",
            )
        ]
    policy = host.gate.policy
    size = policy.limit // MIB
    limit = f"{size // 1024} GiB" if size % 1024 == 0 else f"{size} MiB"
    summary = [
        badges(
            chip("已启用", "success"),
            chip("仅秒传" if not size else f"超过 {limit} 仅秒传"),
            chip(f"最多重试 {policy.retries} 次" if policy.retries else "不自动重试"),
        )
    ]
    summary.append(label(f"接管范围　{policy.description()}"))
    if policy.mount and not policy.remote:
        summary.append(
            node(
                "VAlert",
                type="warning",
                variant="tonal",
                text="请先选择 115 网盘目录。当前范围的整理将被拦截。",
            )
        )
    if policy.retries:
        minutes = [policy.interval(i) for i in range(1, policy.retries + 1)]
        steps = []
        for interval, group in groupby(minutes):
            count = len(list(group))
            steps.append(chip(f"{interval} 分钟" + (f" × {count}" if count > 1 else "")))
        summary += [
            node("div", **{"class": "border-t my-4"}),
            label("每次重试前的等待时间"),
            badges(*steps),
            label("实际间隔最多提前 10%，最短 1 分钟。达到上限后保留源文件。"),
        ]
    total, records = host.status()
    tasks = []
    if total is None:
        tasks.append(label("暂时无法读取等待列表，请查看 MP 整理队列及插件日志。"))
    elif not total:
        tasks.append(label("当前没有等待重试的文件。"))
    else:
        if total > len(records):
            tasks.append(label(f"按下次执行时间显示前 {len(records)} 项"))
        for name, retry, due, reason in records:
            tasks.extend(
                [
                    node("div", **{"class": "border-t my-3"}),
                    label(name, "text-body-1 font-weight-medium"),
                    badges(chip(f"第 {retry} 次重试", "warning"), chip(due)),
                    label(reason),
                ]
            )
    return [
        panel("生效策略", *summary),
        panel("等待重试" + (f" · {total}" if total else ""), *tasks),
    ]
