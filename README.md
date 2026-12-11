# Yap

**v0.5.23 · macOS Beta · MIT**

Yap 是 Codex 桌面端的会话地图。在聊天右侧回顾问答、工具过程和产物，也可以从已完成的轮次开出新分支。地图跟随 Codex 的主题。

## 支持范围

- 首发面向 macOS 上的本地 Codex 聊天。需要支持自定义插件和聊天页签的 Codex 桌面端，以及终端可用的 `codex`、Python 3.9+（`python3`）和 Git。从指定历史轮次创建分支还需要本地 Codex App Server 0.149.1 或更新版本。
- Windows 暂未支持。当前版本用 `python3` 启动本地服务，并在 macOS 上调用 `open` 跳回原会话。Windows 的 Python 启动、会话目录和侧栏流程有待验证。

## 安装

### 从 GitHub 安装

在 macOS 的终端运行下面两条命令。

```bash
codex plugin marketplace add 13673625414jcy-coder/yap
codex plugin add conversation-map@conversation-map-local
```

第二条命令也可以在桌面端完成。打开插件目录，选择「Yap · macOS Beta」来源，再安装「Yap」。[Codex 插件来源说明](https://developers.openai.com/plugins/build/plugins#add-a-marketplace-from-the-cli)

### 从源码压缩包安装

解压后，在包含 `.agents/` 和 `plugins/` 的目录运行以下命令。请保留这个目录，方便以后更新。

```bash
codex plugin marketplace add .
codex plugin add conversation-map@conversation-map-local
```

### 打开 Yap

打开一个本地 Codex 聊天，在右侧点「新建页签 → 更多工具 → 插件和 MCP → Yap」。地图会载入当前会话。宿主未提供会话 ID 时，可以粘贴 `codex://threads/<id>` 链接或 ID。安装后找不到 Yap 时，先关闭再打开桌面端。 [聊天页签协议](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md#thread-entrypoint)

页签宽度达到 720 像素时，主会话从左向右读，从同一轮开出的分支在下方各占一行。窄侧栏按轮次从上向下读，有多条路线时可以用「路线」切到相应分支。横排和纵排分别保存拖动位置。

## 更新

从 GitHub 安装的用户可以手动刷新来源，再更新已安装副本。

```bash
codex plugin marketplace upgrade conversation-map-local
codex plugin add conversation-map@conversation-map-local
```

从源码压缩包安装的用户，把新版解压到原来登记的目录路径，再运行上面的第二条命令。更新后重新打开 Yap 页签。如果页签仍使用旧版，重启 Codex 桌面端再打开。

维护者发布新版本时，同步修改插件清单、MCP 服务和页面握手中的版本号，把变更推到 GitHub 默认分支，并用对应的 `vX.Y.Z` 标签创建 GitHub Release，记录改动和兼容范围。普通安装跟随仓库默认分支。用 `--ref` 固定在某个版本标签的用户需要主动切换到新标签。

## 地图操作

- 卡片上的「产物」列出本轮有记录的文件变更、分支和产物链接。顶部「会话产物」把已载入的文件按仓库和应用归组，同一仓库不同检出目录里的同一文件合为一项，可展开查看来源轮次和引用行号。聊天分支、产物链接和归属未知的文件有各自的分组。
- 拖动详情栏的分隔线可以调整尺寸。拖动任意对话卡片右下角，会统一调整所有卡片的宽高。会话标题卡片和轮次卡片都可以拖动，松开后自动保存位置。按 Esc 取消正在进行的拖动。「恢复默认尺寸」恢复详情栏和卡片的尺寸。
- 新轮次和分支会自动入位。画布在空间足够时保留手动位置，位置发生重叠时使用自动位置。点击「自动整理」可把当前树排回默认位置，「撤销整理」可找回手动位置。
- 桌面地图只展示入口聊天及其分支。「更早轮次」用于加载当前选中聊天的历史。「收起后续」隐藏卡片后代，展开后保留之前的折叠状态。
- 点击卡片标题下方的「操作摘要」，即可在阅读栏展开本轮过程。摘要显示已记录的命令、文件读取与变更、插件调用等。过程按顺序显示公开进度说明、计划和工具调用，展开某次调用可查看结果。双击标题或点「详情」会打开完整会话并定位到该轮。选中文字可引用追问或开分支。
- 卡片上的「在 Codex 打开」返回桌面端的会话页。地图发起的分支仍在运行时，可以在地图看进度，运行结束后再打开原生会话。要定位到地图上的某一轮，可点卡片「详情」。 [Codex 会话链接](https://learn.chatgpt.com/docs/reference/commands#chats)
- 点缩放百分比可恢复 100%、适配当前范围或将选中卡片放大到视口。地图设置可调整滚轮操作、详情字号和快捷追问词。
- 在卡片上点「分支」可以写首问，在会话末尾点「追问」继续。目标会话空闲时会启动回复，占用时交给 Codex 会话队列。也可复制草稿到原生聊天。 [Codex 消息队列](https://learn.chatgpt.com/docs/developer-commands#codex-queue)
- 归档与取消归档通过 Codex 的原生接口执行。桌面连接不可用时，插件可以在确认同一存储和当前工作目录后提交给支持会话锁的本地服务。会话被 Codex 占用时，界面提供打开目标会话的原生入口。 [归档接口](https://learn.chatgpt.com/docs/app-server#archive-a-thread)

## 数据和分支

- 地图通过本地 Codex App Server 读取会话，显示用户消息、Codex 回复和工具数量。卡片上的长文字会截断，可在详情中查看。 [Codex App Server](https://learn.chatgpt.com/docs/app-server)
- 地图从 Codex 的 `forkedFromId` 读取已有分支的来源。接口缺少源轮次时，地图连到父聊天，并标出「轮次未知」。在地图里开出的分支可以基于选中的轮次画出连接。打开原聊天的链接以整条聊天为单位。 [聊天链接](https://learn.chatgpt.com/docs/reference/commands#chats)
- 点「创建并发送」才会创建子会话并处理首问。地图显示首问的运行或排队状态，再用已保存的回复更新卡片。重开地图会读取原请求的状态。有运行进展时，分支可以继续处理长任务。如果 Codex 要求人工确认，界面会提示到新会话查看已保存的内容后继续。 [Codex App Server](https://learn.chatgpt.com/docs/app-server)

## 许可证

Yap 使用 [MIT 许可证](LICENSE)。会话地图的交互思路参考了采用 MIT 许可证的 [dsh-synapse](https://github.com/liangmianya/dsh-synapse)。
