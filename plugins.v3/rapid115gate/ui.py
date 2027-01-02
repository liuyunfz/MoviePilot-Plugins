"""MoviePilot 原生表单和只读详情。文件名和路径只作为文本渲染。"""

from itertools import groupby

from .gate import MIB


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


def field(key, title, **props):
    return node(
        "VSelect" if "items" in props else "VTextField",
        model=key,
        label=title,
        variant="outlined",
        density="comfortable",
        hideDetails="auto",
        **props,
    )


def form(accounts=None):
    defaults = {
        "enabled": False,
        "limit": 10240,
        "retries": 10,
        "first": 5,
        "cap": 240,
        "mount": "",
        "remote": "/",
    }
    paths = [
        field("mount", "MP 内的挂载目录", placeholder="/mnt/cd2/115", persistentPlaceholder=True),
        field("remote", "对应的云端目录", placeholder="/影视"),
    ]
    if accounts is not None:
        defaults["account"] = ""
        if accounts:
            paths.append(field("account", "115 存储账号", items=accounts))
        else:
            paths.append(field("account", "115 实例 ID", placeholder="留空使用首个 115"))
    return [
        node(
            "VForm",
            panel(
                "普通上传门槛",
                node(
                    "VSwitch",
                    model="enabled",
                    label="启用 115 秒传门禁",
                    inset=True,
                    color="primary",
                    hideDetails=True,
                ),
                row(field("limit", "普通上传大小上限", type="number", min=0, max=1048576, suffix="MiB")),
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
                    field("first", "首次间隔", type="number", min=1, max=1440, suffix="分钟"),
                    field("cap", "间隔上限", type="number", min=1, max=1440, suffix="分钟"),
                ),
            ),
            panel(
                "CD2 挂载映射（可选）",
                label(
                    "只用内置 115 时留空挂载目录。使用 CD2 时，须在 MP 授权同一账号，秒传直接写入对应云端目录。"
                ),
                row(*paths),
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
    if policy.mount:
        summary.append(label(f"CD2 映射　{policy.mount} → {policy.remote}"))
    else:
        summary.append(label("仅保护内置 115，未配置 CD2 挂载。"))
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
    return [panel("生效策略", *summary), panel("等待重试" + (f" · {total}" if total else ""), *tasks)]
