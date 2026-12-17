# 每日定时推送（MaiBot 版）

当前版本：v1.0.3

这是 `astrbot_plugin_nyscheduler` 的 MaiBot 移植版，保留原作的五类内容与全部命令：

- 每日 60 秒新闻
- 摸鱼日历
- 今日金价
- AI 资讯
- 历史今日

插件支持按群定时推送、管理员手动推送、拉取更新预览、公开聊天查询，以及每个内容独立设置推送时间、返回格式和接口地址。所有 WebUI 配置项、说明与提示均已汉化。

## 安装

发布页：[CharQin/maibot_plugin_nyscheduler](https://github.com/CharQin/maibot_plugin_nyscheduler/releases/tag/v1.0.3)<br>
安装包：[maibot_nyscheduler-1.0.3.zip](https://github.com/CharQin/maibot_plugin_nyscheduler/releases/download/v1.0.3/maibot_nyscheduler-1.0.3.zip)

1. 将 `maibot_nyscheduler` 文件夹放入麦麦插件目录（通常为 `data/plugins/`）。
2. 在麦麦 WebUI 的插件配置页填写「推送群组」「管理员账号」「全局推送时间」等配置。
3. 保存并重载插件；日志显示已启动定时任务即表示成功。

要求：

- MaiBot 1.4.9 / 1.4.x
- MaiBot 插件 SDK 2.23.0 或更高版本
- 可访问 `api.nycnm.cn` 或你填写的自定义接口
- 若使用 QQ 群推送，需要可用的 QQ 适配器（推荐 SnowLuma / OneBot）

## 接口密钥提示

默认定时接口（`api.nycnm.cn`）目前要求请求携带 `apikey`。请在「推送与网络 → 全局接口密钥」填写有效密钥；若使用自己的接口且不需要密钥，可留空。

## 推送目标格式

配置项「推送与网络 → 推送群组」：

- `qq:123456789`：推荐写法，推送到 QQ 群
- `123456789`：只填群号，默认按 QQ 群处理
- `qq:123456789:机器人QQ号`：多机器人时指定发送账号
- `stream:MaiBot聊天流ID`：直接指定已有聊天流，适合非 QQ 平台或特殊调试

原 AstrBot 的 `机器人名称:GroupMessage:群号` 不能直接沿用，请改成上面的 MaiBot 格式。

## 迁移注意事项

同一个 QQ 账号不能同时启用 AstrBot 原版 `astrbot_plugin_nyscheduler` 和本 MaiBot 移植版。两个插件都会监听相同指令，并对同一条消息各发送一次，看起来就像插件重复发送。迁移时请停用或移除 AstrBot 中的原插件，只保留 MaiBot 版本运行。

## 聊天命令

### 公开查询

```text
/新闻
/60s
/60秒
/早报
/摸鱼
/摸鱼日历
/金价
/黄金
/AI资讯
/AI新闻
/历史今日
```

根据对应内容的「返回格式」直接回复文本或图片。

### 管理员命令

先在「基本设置 → 管理员账号」填写 QQ 号（纯账号仅匹配 QQ 平台）或 `平台:用户ID`（非 QQ 平台必须带平台前缀）。管理命令如下：

```text
/新闻管理 status
/新闻管理 push
/新闻管理 update_news

/摸鱼管理 status
/摸鱼管理 push
/摸鱼管理 update

/金价管理 status
/金价管理 push
/金价管理 update

/AI资讯管理 status
/AI资讯管理 push
/AI资讯管理 update

/历史今日管理 status
/历史今日管理 push
/历史今日管理 update
```

操作名也支持中文：

- `status` / `状态`
- `push` / `推送`
- `update` / `更新`
- `今日`：在当前会话立即查看对应内容

`/新闻管理 status` 会显示五类内容的整体运行状态；其他管理的 `status` 只显示对应内容。`push` 会推送到「推送群组」中的全部目标，`update` 只拉取并预览接口内容，不会群发。

发送 `/定时推送帮助` 可查看命令摘要。

## 配置说明

配置文件按中文页面分区，所有字段均有中文名称、说明与提示：

- **基本设置**：启用插件、管理员账号、配置版本。
- **推送与网络**：推送群组、全局接口密钥、请求超时。
- **定时计划**：任务时区、全局推送时间。
- **每日 60 秒新闻 / 摸鱼日历 / 今日金价 / AI 资讯 / 历史今日**：
  - 是否启用定时推送。
  - 独立推送时间；留空跟随全局时间。
  - 返回格式：`文本` 或 `图片`。
  - 接口地址。

推送时间使用 24 小时制 `HH:MM`，支持多个时间点：

```text
08:00,12:00,18:30
```

英文逗号和中文逗号都可用。任务按「定时计划 → 任务时区」计算，默认 `Asia/Shanghai`。

AI 资讯自动推送会跳过星期日和星期一；公开查询和管理员手动推送不受此限制。

## 本地测试

在 MaiBot SDK 可导入的 Python 环境中运行：

```bash
python -m unittest maibot_plugin_nyscheduler.tests.test_content maibot_plugin_nyscheduler.tests.test_plugin -v
```

测试不会连接真实 QQ；内容接口测试使用本机临时 HTTP 服务。
## 数据与升级

- 本插件不保存内容缓存，每次推送都实时请求接口。
- 图片会下载后直接发送，不在磁盘长期保存。
- 修改配置后插件会自动停止并重建定时任务。
- 麦麦插件更新时请备份插件目录下的 `config.toml`。

## 上游与许可

- 移植仓库：[CharQin/maibot_plugin_nyscheduler](https://github.com/CharQin/maibot_plugin_nyscheduler)
- 上游项目：[ningyou8023/astrbot_plugin_nyscheduler](https://github.com/ningyou8023/astrbot_plugin_nyscheduler)
- 原作：柠柚
- 本项目遵循上游 AGPL-3.0 许可证，详见 `LICENSE`。

移植基线：MaiBot 1.4.9、MaiBot Plugin SDK 2.23.0。未使用真实 QQ 账号做线上推送测试；上线前请先用 `/新闻管理 push` 验证目标群与适配器权限。




