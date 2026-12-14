# Yap 分发

## v1.0.0 · 仅 macOS Beta

在对应发布提交上归档源码和两份使用手册。此版本不使用 Windows 启动配置和安装器。

```sh
git archive --format=zip -o ../Yap-v1.0.0-macOS-Beta.zip v1.0.0 README.md USER_GUIDE.md USER_GUIDE.html LICENSE .agents/plugins/marketplace.json plugins/conversation-map
```

## v0.5.24 · 历史双平台分发

以下步骤仅适用于 v0.5.24 标签。

插件源码只维护在 `plugins/conversation-map/`。两个 ZIP 使用同一提交的插件、技能、会话地图、后端和 `.agents/plugins/marketplace.json`。仓库默认的 `mcp.json` 供 macOS 从 GitHub 直接安装，Windows 只替换这一个文件并增加根目录的 `Install-Yap.cmd`。

发布前在插件清单、服务端 `SERVER_VERSION`、界面 `appInfo.version` 以及 README 下载链接中同步版本。以下命令在干净的发布提交上归档已有文件，不需要编译。请使用新的输出目录，避免带入旧版本文件。

```sh
version=v0.5.24
out="$(mktemp -d)"
git archive --format=zip -o "$out/Yap-$version-macOS-Beta.zip" HEAD README.md LICENSE .agents/plugins/marketplace.json plugins/conversation-map
unzip -q "$out/Yap-$version-macOS-Beta.zip" -d "$out/windows"
git show HEAD:packaging/windows/mcp.json > "$out/windows/plugins/conversation-map/mcp.json"
git show HEAD:packaging/windows/Install-Yap.cmd > "$out/windows/Install-Yap.cmd"
(
  cd "$out/windows" || exit 1
  zip -X -r "$out/Yap-$version-Windows-Preview.zip" README.md LICENSE .agents plugins Install-Yap.cmd
)
shasum -a 256 "$out"/*.zip
```

将两份 ZIP 附加到同一提交对应的 GitHub 预发布版本。下载后比对校验值，并分别在两个平台试用安装、载入本地聊天、分支发送、重开页签和原生会话跳转。记录尚未验证的项目。
