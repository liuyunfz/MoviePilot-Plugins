# MoviePilot 插件库

「115 秒传门禁」「连载订阅保护」和「官组站点绑定」支持 MoviePilot V2 和 V3。其余插件面向 MoviePilot V2，提供 PT 站点任务、论坛与云盘签到，以及 CloudDrive2 文件事件联动。

## 插件一览

| 插件 | 插件 ID | 版本 | 功能 | 使用说明 |
| --- | --- | --- | --- | --- |
| 115 秒传门禁 | `Rapid115Gate` | V2 用 1.2.0，V3 用 2.2.0 | 内置 115 和 CD2 独立授权，按 MP 整理目录接管，超过 10 GiB 的文件未命中秒传则退避重试 | [整理目录与退避配置](doc/rapid115gate.md) |
| 连载订阅保护 | `SeriesGuard` | V2 用 1.4.0，V3 用 2.4.0 | 追平后暂缓完成并预留下一批搜索集数，筛查历史并批量恢复漏追的剧集 | [配置与示例](doc/seriesguard.md) |
| 官组站点绑定 | `ReleaseGroupSiteBinding` | V2 用 1.0.0，V3 用 2.0.0 | 按官组限定下载来源，可导入官组、填充订阅站点和查看媒体卡片 | [配置与示例](doc/releasegroupsitebinding.md) |
| PT 自动任务 | `PTAutoTask` | 1.2.0 | 多站点签到、喊话、领取任务与福利，按站点汇总结果 | [配置与开发](doc/ptautotask.md) |
| CD2 Webhook 通知 CMS | `CloudDrive2Webhook` | 1.1.1 | 命中文件事件后通知 CMS，整理中可跳过 | [Webhook 接入](doc/clouddrive2webhook.md) |
| NodeSeek 签到 | `NodeSeekSign` | 1.2.4 | NodeSeek 签到，复用 FlareSolverr 实现账号密码自动登录 | [配置说明](doc/nodeseeksign.md) |
| F-Cloudpan 签到 | `FCloudpanSign` | 1.2.0 | 内置官方应用、直接授权、自动签到与积分/VIP 记录 | [应用授权指南](doc/fcloudpansign.md) |

## 安装与更新

1. 在 MoviePilot **插件商店 → 添加第三方仓库**中填写：

   ```text
   https://github.com/liuyunfz/MoviePilot-Plugins
   ```

2. 安装所需插件，按照对应使用说明填写配置。
3. 首次运行后查看插件详情与日志，确认账号、执行结果和通知设置。
4. 更新时在插件商店刷新本仓库并升级。商店按系统版本读取 [V2 索引](package.json) 或 [V3 索引](package.v3.json)。

本地调试可将 `plugins/<插件目录>`（V2）或 `plugins.v3/<插件目录>`（V3） 复制到 MoviePilot 的 `app/plugins` 下，再重载插件。签到和 Webhook 插件同时提供对应 ZIP 源码包。连载订阅保护提供 [V2 ZIP](plugins/seriesguard.zip) 和 [V3 ZIP](plugins.v3/seriesguard.zip)，解压后保留插件目录结构。115 秒传门禁提供 [V2 ZIP](plugins/rapid115gate.zip) 和 [V3 ZIP](plugins.v3/rapid115gate.zip)。ZIP 不包含 Cookie、配置、运行历史或 Python 缓存。

## 如何选择认证方式

- **PT 自动任务**：读取 MoviePilot 已配置站点的 Cookie。
- **NodeSeek**：使用目标站点 Cookie，或配置账号用于自动登录。
- **F-Cloudpan**：内置官方站点和公共应用；用户直接打开云盘链接确认授权，插件后台取得令牌，无需填写地址、Client ID、Secret 或配置回调。仅申请 `account:read`、`account:write`；同一用户的各设备共用最长 30 天授权期限，新增设备不延期。
- **CD2 Webhook**：使用 MoviePilot API Key，可附加 Webhook 令牌；CMS Token 单独配置。

凭据只填写在自己的 MoviePilot 配置中，不要放入 Issue、截图或提交文件。普通签到与随机奖励的收益规则由对应站点决定。

## 开发与验证

PT 自动任务移植自 [PT_AUTO_TASK](https://github.com/liuyunfz/PT_AUTO_TASK)，新增站点可参考 [站点开发说明](doc/develop_ptautotask.md)。F-Cloudpan 界面参考 [madrays/MoviePilot-Plugins](https://github.com/madrays/MoviePilot-Plugins) 的原生卡片布局。

离线定向测试：

```bash
python -m pip install requests 'APScheduler<4' pytz fastapi httpx pytest sqlalchemy
python -m pytest tests -q
```

测试覆盖连载订阅保护、任务结果、调度、Webhook 路径与凭据保护，以及 F-Cloudpan OAuth、令牌轮换和签到逻辑。F-Cloudpan 另完成本地真实 API 联调；其他站点和 CMS 的线上行为需在用户自己的环境中确认。测试不代表已经在完整 MoviePilot 容器或所有站点环境中验证。

## 许可证

本项目采用 [GPLv3](LICENSE)。
