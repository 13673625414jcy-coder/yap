# Yap

**v0.5.24 · macOS Beta · Windows Preview · MIT**

Yap 把本地 Codex 聊天和它的分支画成一张会话地图。在聊天右侧回看每轮问答、工具过程和产物，或者选中一轮继续分支提问。

## 选一个安装包

| 系统 | 下载 | 安装方式 |
| --- | --- | --- |
| macOS | [macOS Beta ZIP](https://github.com/13673625414jcy-coder/yap/releases/download/v0.5.24/Yap-v0.5.24-macOS-Beta.zip) | 解压后在终端安装，也可以直接从 GitHub 安装 |
| Windows 原生模式 | [Windows Preview ZIP](https://github.com/13673625414jcy-coder/yap/releases/download/v0.5.24/Yap-v0.5.24-Windows-Preview.zip) | 完整解压后双击 `Install-Yap.cmd` |

两个包共用会话地图和本地服务源码。Windows 预览版尚未完成桌面端真机验证，建议先在测试聊天里试用。GitHub 自动生成的 **Source code** 使用默认的 macOS 启动配置，Windows 用户请下载上表的专用 ZIP。

## 安装前准备

- 桌面端需要支持自定义插件和聊天页签。请在同一个系统账户中登录桌面端和 [Codex CLI](https://developers.openai.com/codex/cli/)，两者应使用同一份本地会话数据。
- 安装 Python 3.9 或更新版本。Yap 使用 Python 标准库。按仓库归组产物还需要 [Git](https://git-scm.com/downloads)。
- 建议使用 Codex CLI 0.171.0 或更高的稳定版。Yap 从指定轮次分支需要本地 App Server 0.149.1+，画布发送、新建和追问还会核对会话写锁支持、工作目录和会话身份。

## macOS 安装

先在终端确认 `python3 --version` 和 `codex --version` 能显示版本。下列两种安装方式选一种即可。

**直接从 GitHub 安装**

```bash
codex plugin marketplace add 13673625414jcy-coder/yap
codex plugin add conversation-map@conversation-map-local
```

**从 macOS ZIP 安装**

完整解压到固定目录，在包含 `.agents/` 和 `plugins/` 的目录打开终端。Finder 默认隐藏以点开头的目录，按 ⌘ + Shift + . 可以查看。

```bash
codex plugin marketplace add .
codex plugin add conversation-map@conversation-map-local
```

## Windows 安装

1. 使用 [Windows 原生模式](https://learn.chatgpt.com/docs/windows/windows-app) 和本机磁盘上的项目。预览版暂不覆盖 WSL、远程工作区和网络共享目录。
2. 在 Windows 的命令提示符中运行 `python.exe --version` 和 `codex --version`。确保能看到版本号。若打开应用商店，请安装 [Python](https://www.python.org/downloads/windows/) 并把 `python.exe` 加入 PATH。Yap 优先查找 `codex.exe`，也支持 npm 全局安装的 `codex.cmd`。
3. 将 **Windows Preview ZIP** 全部解压到固定目录，例如 `%LOCALAPPDATA%\Yap`。保留 `.agents` 和 `plugins` 的相对位置。
4. 双击解压目录里的 `Install-Yap.cmd`。它会检查 Python 和 CLI，再通过 Codex 登记本地来源并安装插件。看到 `Codex accepted the install` 后关闭窗口。

也可以在解压目录打开命令提示符（cmd），手动执行下面两步。第一步成功后再执行第二步。

```bat
codex plugin marketplace add .
codex plugin add conversation-map@conversation-map-local
```

## 打开 Yap

完全退出并重新打开桌面端。进入本地聊天，在右侧选择「新建页签 → 更多工具 → 插件和 MCP → Yap」。也可以在聊天里输入“打开 Yap 会话地图”。如果桌面端没有提供会话 ID，可以粘贴 `codex://threads/<id>` 链接或 ID。

页签宽度达到 720 像素时，主会话从左向右读，同一轮的分支在下方各占一行。窄侧栏按轮次从上向下读，可用「路线」切换分支。横排和纵排分别保存拖动位置。

首次试用时，可在测试聊天里拖动一张卡片，重开地图检查布局。再从一张已完成的卡片创建分支，发送“只回复收到，不修改文件”。这会创建真实的 Codex 聊天。等回复完成后，点「在 Codex 打开」检查能否切回新会话。

## 更新

- **从 GitHub 安装的 macOS 用户**可在终端依次执行下面两条命令。普通安装跟随默认分支。用 `--ref` 固定标签的用户需要主动选择新版标签。[Codex 插件来源说明](https://developers.openai.com/plugins/build/plugins#add-a-marketplace-from-the-cli)

```bash
codex plugin marketplace upgrade conversation-map-local
codex plugin add conversation-map@conversation-map-local
```

- **从 ZIP 安装的用户**请保留解压目录。等分支任务结束后关闭地图，从 [Releases](https://github.com/13673625414jcy-coder/yap/releases) 下载对应系统的新版 ZIP，将文件解压到原登记目录，在该目录执行 `codex plugin add conversation-map@conversation-map-local`。本地来源不会自动跟随 GitHub 更新。

更新后重启桌面端并重新打开 Yap。使用本地开发版的用户请先核对版本，避免覆盖更新的开发副本。

## 常见问题

- **找不到插件或仍是旧版**。运行 `codex plugin marketplace list` 核对 `conversation-map-local` 的来源，再用 `codex plugin list --json` 查看 `conversation-map` 的安装版本及启用状态。请避免同时登记多个同名来源。
- **地图能打开，无法读取或发送**。核对 CLI 和桌面端的账户、运行环境及 `CODEX_HOME`。若使用自定义 CLI，可把 `CONVERSATION_MAP_CODEX` 设为其完整可执行路径后重启桌面端。发送状态未确认时先查看原生会话，避免重复发送。
- **无法跳回会话**。Windows 依赖系统对 `codex://` 的协议关联。打开会话链接可返回对应聊天，若要在地图内定位到具体轮次，请点「详情」。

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
