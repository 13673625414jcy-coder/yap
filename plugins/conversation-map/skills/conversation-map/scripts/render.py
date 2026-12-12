#!/usr/bin/env python3
"""从 Codex App Server 读取指定对话并导出本地地图。"""

import argparse
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
from time import monotonic
from urllib.parse import unquote, urlsplit


TEMPLATE = Path(__file__).resolve().parent.parent / "assets" / "conversation-map.html"
DATA_TAG = '<script type="application/json" id="map-data">'
END_TAG = "</script>"
JSON_ESCAPES = str.maketrans({"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"})
REQUEST_TIMEOUT = 25
TOOL_ITEMS = {
    "commandExecution",
    "fileChange",
    "mcpToolCall",
    "dynamicToolCall",
    "collabToolCall",
    "collabAgentToolCall",
    "webSearch",
    "imageView",
    "imageGeneration",
    "sleep",
}
TURN_STATUSES = {"completed", "interrupted", "failed", "inProgress"}


class ExportError(Exception):
    pass


class RpcError(ExportError):
    def __init__(self, method, error):
        self.code = error.get("code")
        super().__init__(f"{method} 失败（JSON-RPC {self.code}）：{error.get('message', '未知错误')}")


def resolve_codex(configured):
    if configured:
        return os.path.expanduser(configured)
    if os.name == "nt":
        # 与 Install-Yap.cmd 一致，优先使用 PATH 上的原生程序，其次是 npm 入口。
        cli = shutil.which("codex.exe") or shutil.which("codex.cmd")
        if cli:
            return cli
        local = Path.home() / ".local" / "bin" / "codex.exe"
        return str(local) if local.is_file() else "codex.exe"
    if sys.platform == "darwin":
        bundled = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
        if os.access(bundled, os.X_OK):
            return str(bundled)
    from_path = shutil.which("codex")
    if from_path:
        return from_path
    local_cli = Path.home() / ".local" / "bin" / "codex"
    return str(local_cli) if os.access(local_cli, os.X_OK) else "codex"


class AppServer:
    def __init__(self, executable, *, live=False):
        self.executable = executable
        self.live = live
        self.responses = Queue()
        self.request_id = 0

    def __enter__(self):
        command = [self.executable]
        if os.name == "nt" and self.executable.lower().endswith(".cmd"):
            # 直接执行 npm 安装的官方 JS 入口，避免通过 cmd.exe 拼接路径和参数。
            prefix = Path(self.executable).parent
            entry = prefix / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            node = str(prefix / "node.exe") if (prefix / "node.exe").is_file() else shutil.which("node.exe")
            if not node or not entry.is_file():
                raise ExportError("无法启动 npm 版 Codex。请检查 Node.js 和全局 @openai/codex，或指定 codex.exe。")
            command = [node, str(entry)]
        command.append("app-server")
        if self.live:
            command.append("proxy")
            socket_path = os.environ.get("CONVERSATION_MAP_APP_SERVER_SOCKET")
            if socket_path:
                command.extend(["--sock", os.path.expanduser(socket_path)])
        else:
            command.extend(["--listen", "stdio://"])
        try:
            self.process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except FileNotFoundError as error:
            if os.name == "nt":
                raise ExportError("找不到 Windows 版 Codex CLI。请把 codex.exe 或 npm 的 codex.cmd 加入 PATH 后重启桌面端。") from error
            raise ExportError("找不到 Codex CLI。请先安装 CLI，或用 --codex 指定可执行文件。") from error

        self.reader = Thread(target=self.read_responses, daemon=True)
        self.reader.start()
        return self

    def __exit__(self, *_):
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.reader.join(timeout=1)

    def read_responses(self):
        try:
            with self.process.stdout as stream:
                for line in stream:
                    self.responses.put(json.loads(line))
        except (OSError, ValueError) as error:
            self.responses.put(ExportError(f"无法读取 App Server 响应（{type(error).__name__}）。"))
        finally:
            self.responses.put(None)

    def send(self, message):
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def request(self, method, params, *, on_message=None, timeout=REQUEST_TIMEOUT):
        self.request_id += 1
        self.send({"id": self.request_id, "method": method, "params": params})
        deadline = monotonic() + timeout
        while True:
            try:
                message = self.responses.get(timeout=max(0, deadline - monotonic()))
            except Empty as error:
                raise ExportError(f"等待 {method} 响应超时。") from error

            if message is None:
                raise ExportError(f"App Server 在响应 {method} 前退出。可用 --codex 指定与桌面端匹配的 CLI。")
            if isinstance(message, ExportError):
                raise message
            if not isinstance(message, dict):
                raise ExportError("App Server 返回了无法识别的消息。")
            if "method" in message or message.get("id") != self.request_id:
                if on_message is not None and "method" in message:
                    on_message(message)
                if monotonic() >= deadline:
                    raise ExportError(f"等待 {method} 响应超时。")
                continue
            if "error" in message:
                raise RpcError(method, message["error"])
            result = message.get("result")
            if not isinstance(result, dict):
                raise ExportError(f"App Server 返回了无法识别的 {method} 结果。")
            return result

    def initialize(self, *, approval_events=False):
        # 较早版本需要显式开启分页协议。
        capabilities = {"experimentalApi": True}
        if approval_events:
            capabilities.update(requiredHumanApproval=True, mcpServerOpenaiFormElicitation=True)
        result = self.request("initialize", {
            "clientInfo": {"name": "conversation_map", "title": "Conversation Map", "version": "0.1.0"},
            "capabilities": capabilities,
        })
        self.send({"method": "initialized", "params": {}})
        return result


def read_legacy_turn_page(server, thread_id, limit, *, before_id=None):
    response = server.request("thread/read", {"threadId": thread_id, "includeTurns": True})
    thread = response.get("thread")
    if not isinstance(thread, dict) or thread.get("id") != thread_id or not isinstance(thread.get("turns"), list):
        raise ExportError("旧版 App Server 未返回对话轮次。")
    turns = thread["turns"]
    if before_id is not None:
        boundary = next((index for index, turn in enumerate(turns) if turn.get("id") == before_id), None)
        if boundary is None:
            raise ExportError("历史续页的位置已变化，请刷新地图。")
        turns = turns[:boundary]
    page = turns[-limit:]
    cursor = f"legacy:{page[0]['id']}" if len(turns) > limit else None
    return page, cursor


def read_turn_page(server, thread_id, limit, *, cursor=None, items_view="full"):
    if cursor is not None:
        prefix, separator, value = cursor.partition(":")
        if not separator or not value or prefix not in {"legacy", "rpc"}:
            raise ExportError("历史续页参数无效，请刷新地图。")
        if prefix == "legacy":
            return read_legacy_turn_page(server, thread_id, limit, before_id=value)
        cursor = value

    newest_first = []
    seen_cursors = {cursor} if cursor is not None else set()
    page_size = 100 if items_view == "notLoaded" else 10
    while len(newest_first) < limit:
        params = {
            "threadId": thread_id,
            "limit": min(page_size, limit - len(newest_first)),
            "sortDirection": "desc",
            "itemsView": items_view,
        }
        if cursor is not None:
            params["cursor"] = cursor
        try:
            page = server.request("thread/turns/list", params)
        except RpcError as error:
            if cursor is not None or error.code != -32601:
                raise
            # 旧版协议或旧线程存储没有分页接口。
            return read_legacy_turn_page(server, thread_id, limit)

        page_turns = page.get("data")
        if not isinstance(page_turns, list) or len(page_turns) > params["limit"]:
            raise ExportError("App Server 未返回对话轮次。")
        newest_first.extend(page_turns)
        cursor = page.get("nextCursor")
        if not cursor:
            break
        if not isinstance(cursor, str) or cursor in seen_cursors or not page_turns:
            raise ExportError("App Server 没有返回有效的后续对话页。")
        seen_cursors.add(cursor)

    return list(reversed(newest_first)), f"rpc:{cursor}" if cursor else None


def read_turns(server, thread_id, limit, *, items_view="full"):
    turns, cursor = read_turn_page(server, thread_id, limit, items_view=items_view)
    return turns, cursor is not None


def trim(text, limit):
    text = text.strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def short_title(text, fallback):
    return trim(" ".join(text.split()), 72) or fallback


def timestamp(value, *, scale=1):
    return value * scale if type(value) is int and value > 0 else None


ARTIFACT_LINK = re.compile(
    r"\[([^\]\n]{1,160})\]\((<[^<>\n]{1,1024}>|(?:[^()<>\n]|\([^()<>\n]{0,256}\)){1,1024})\)"
)
ARTIFACT_LINE = re.compile(r"(?::(\d{1,8})(?::\d{1,8})?|#L(\d{1,8}))$")
ARTIFACT_CREATION = re.compile(r"(?:^|[_./-])(?:create|generate|export|upload|render)(?:$|[_./-])", re.I)
PRIVATE_ARTIFACT_PATH = re.compile(r"(?:^|[/\\])(?:\.env(?:[./\\]|$)|\.ssh[/\\]|auth\.json$|credentials(?:[/\\]|$))", re.I)


def windows_local_path(path):
    # Codex 可能返回扩展路径 \\?\C:\...，Markdown 链接也可能写成 /C:/...。
    path = path.replace("/", "\\")
    path = re.sub(r"^(?:\\\\\?\\|\\)(?=[A-Za-z]:\\)", "", path)
    # 拒绝 UNC、设备路径、依赖当前盘符的路径和备用数据流。
    if path.startswith("\\") or (":" in path and not re.fullmatch(r"[A-Za-z]:\\[^:]*", path)):
        return None
    return path


def artifact_path(path, cwd):
    if not isinstance(path, str) or not path or len(path) > 1024 or re.search(r"[\x00-\x1f\x7f]", path):
        return None
    if path.startswith("sandbox:/"):
        path = path.removeprefix("sandbox:")
    if os.name == "nt":
        path = windows_local_path(path)
    if not path or path.startswith("//") or PRIVATE_ARTIFACT_PATH.search(path):
        return None
    if not os.path.isabs(path):
        if os.name == "nt" and isinstance(cwd, str):
            cwd = windows_local_path(cwd)
        if not isinstance(cwd, str) or not os.path.isabs(cwd) or "://" in path:
            return None
        path = os.path.join(cwd, path)
    path = os.path.normpath(path)
    return None if len(path) > 1024 or PRIVATE_ARTIFACT_PATH.search(path) else path


def turn_artifacts(items, answers, cwd):
    artifacts = {}
    operations = {"add": "created", "update": "modified", "delete": "deleted"}
    for item in items:
        if item.get("type") == "fileChange" and item.get("status") == "completed":
            changes = item.get("changes")
            for change in changes if isinstance(changes, list) else []:
                if not isinstance(change, dict) or not isinstance(change.get("kind"), dict):
                    continue
                kind = change["kind"]
                moved = kind.get("movePath") or kind.get("move_path")
                path = artifact_path(moved or change.get("path"), cwd)
                change_type = kind.get("type")
                operation = "renamed" if moved else (operations.get(change_type) if isinstance(change_type, str) else None)
                if path and operation:
                    key = ("file", os.path.normcase(path))
                    old = artifacts.get(key)
                    if old and old["operation"] == "created" and operation == "modified":
                        operation = "created"
                    artifacts[key] = {"kind": "file", "target": path, "operation": operation}
        elif item.get("type") == "mcpToolCall" and item.get("status") == "completed":
            tool = item.get("tool")
            result = item.get("result")
            if not isinstance(tool, str) or not ARTIFACT_CREATION.search(tool) or not isinstance(result, dict):
                continue
            blocks = result.get("content")
            for block in blocks if isinstance(blocks, list) else []:
                if not isinstance(block, dict) or block.get("type") != "resource_link":
                    continue
                annotations = block.get("annotations")
                audience = annotations.get("audience") if isinstance(annotations, dict) else None
                if audience is not None and (not isinstance(audience, list) or "user" not in audience):
                    continue
                target = block.get("uri")
                if not isinstance(target, str) or len(target) > 1024 or re.search(r"[\s\x00-\x1f]", target):
                    continue
                try:
                    url = urlsplit(target)
                except ValueError:
                    continue
                if url.scheme == "https" and url.hostname and not (url.username or url.password or url.query):
                    name = block.get("title") or block.get("name")
                    artifacts["link", target] = {"kind": "link", "target": target,
                                                "title": trim(name, 160) if isinstance(name, str) else url.hostname,
                                                "operation": "created"}

    for answer in answers:
        for match in ARTIFACT_LINK.finditer(answer):
            title, location = match.groups()
            location = location.removeprefix("<").removesuffix(">")
            file_uri = location.startswith("file:///")
            if file_uri:
                location = location.removeprefix("file://")
            suffix = ARTIFACT_LINE.search(location)
            if suffix:
                location = location[:suffix.start()]
            # 只接受本机绝对路径，避免把网页地址或共享路径当作工作区文件。
            # 普通 POSIX 文件名中的 %20 可以是字面文字，保留 macOS 原路径。
            path = artifact_path(unquote(location) if file_uri or os.name == "nt" else location, None)
            if path:
                record = artifacts.setdefault(("file", os.path.normcase(path)), {
                    "kind": "file", "target": path, "title": title, "operation": "linked",
                })
                if suffix:
                    line = int(suffix.group(1) or suffix.group(2))
                    lines = record.setdefault("lines", [])
                    if line > 0 and line not in lines and len(lines) < 12:
                        lines.append(line)
    return list(artifacts.values())


def public_item_text(item):
    text = item.get("text")
    if not isinstance(text, str):
        return ""
    annotations = item.get("annotations")
    audience = annotations.get("audience") if isinstance(annotations, dict) else None
    if audience is not None and (not isinstance(audience, list) or "user" not in audience):
        return ""
    moderation = item.get("moderation") or {}
    if not isinstance(moderation, dict):
        return ""
    display = moderation.get("display") or {}
    if not isinstance(display, dict):
        return ""
    mode = display.get("mode")
    return "" if mode in ("hide", "block") or (moderation.get("moderated") and mode != "show") else text


def public_note(item):
    if item.get("type") == "plan":
        kind = "plan"
    elif item.get("type") == "agentMessage" and item.get("phase") == "commentary":
        kind = "commentary"
    else:
        return None
    text = public_item_text(item)
    return (kind, text) if text.strip() else None


def turn_activity(items, artifacts, cwd, partial):
    reads = set()
    commands = plugin_calls = other_tools = notes = 0
    for item in items:
        kind = item.get("type")
        if kind == "commandExecution":
            commands += 1
            if item.get("status") != "completed" or item.get("exitCode") not in (0, None):
                continue
            # 只统计 Codex 明确标为读取且有文件路径的动作。搜索目录和命令参数不推测为已读文件。
            command_cwd = item.get("cwd") or cwd
            actions = item.get("commandActions")
            for action in actions if isinstance(actions, list) else ():
                if isinstance(action, dict) and action.get("type") == "read":
                    path = artifact_path(action.get("path"), command_cwd)
                    if path:
                        reads.add(os.path.normcase(path))
        elif kind == "mcpToolCall" or (kind == "dynamicToolCall" and item.get("pluginId")):
            plugin_calls += 1
        elif kind in TOOL_ITEMS and kind != "fileChange":
            other_tools += 1
        elif public_note(item):
            notes += 1
    return {
        "commands": commands, "readFiles": len(reads), "pluginCalls": plugin_calls,
        "changedFiles": sum(1 for entry in artifacts if entry["kind"] == "file" and entry["operation"] != "linked"),
        "otherTools": other_tools, "notes": notes, "partial": partial,
    }


def turn_node(turn, turn_number, *, question_limit=3000, answer_limit=6000, cwd=None):
    questions = []
    published_answers = []
    legacy_answer = ""
    tool_count = 0

    items = [item for item in (turn.get("items") or []) if isinstance(item, dict)]
    for item in items:
        item_type = item.get("type")
        if item_type == "userMessage":
            for part in item.get("content", []):
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    questions.append(part["text"])
                elif part.get("type") in {"image", "localImage"}:
                    questions.append("[图片]")
        elif item_type == "agentMessage":
            text = public_item_text(item)
            if not text:
                continue
            phase = item.get("phase")
            if phase in {"partial_answer", "final_answer"}:
                published_answers.append(text)
            elif phase is None:
                legacy_answer = text
        elif item_type in TOOL_ITEMS:
            tool_count += 1

    question = "\n\n".join(questions)
    answer = "\n\n".join(published_answers) or legacy_answer
    status = turn.get("status")
    artifacts = turn_artifacts(items, published_answers or [legacy_answer], cwd)
    partial = turn.get("itemsView") in ("notLoaded", "summary")
    return {
        "id": turn["id"],
        "title": short_title(question, f"第 {turn_number} 个显示轮次"),
        "question": trim(question, question_limit),
        "answer": trim(answer, answer_limit),
        "bodyOmitted": len(question.strip()) > question_limit or len(answer.strip()) > answer_limit,
        "toolCount": tool_count,
        "hasTools": tool_count > 0,
        "activity": turn_activity(items, artifacts, cwd, partial),
        "status": status if status in TURN_STATUSES else "unknown",
        "startedAtMs": timestamp(turn.get("startedAt"), scale=1000),
        "completedAtMs": timestamp(turn.get("completedAt"), scale=1000),
        "artifacts": artifacts[:40],
        "artifactsOmitted": len(artifacts) > 40 or partial,
    }


def read_thread_metadata(server, thread_id):
    response = server.request("thread/read", {"threadId": thread_id})
    thread = response.get("thread")
    if not isinstance(thread, dict) or thread.get("id") != thread_id:
        raise ExportError("App Server 返回的对话 ID 与请求不一致。")
    return thread


def read_thread(server, thread_id, limit, *, metadata=None, cursor=None, include_cursor=False):
    thread = metadata if metadata is not None else read_thread_metadata(server, thread_id)
    turns, older_cursor = read_turn_page(server, thread_id, limit, cursor=cursor)
    title = thread.get("name") or thread.get("preview") or ""
    parent_id = thread.get("forkedFromId")
    node = {
        "id": thread_id,
        "title": short_title(title, "未命名对话"),
        "parentId": parent_id if isinstance(parent_id, str) and parent_id else None,
        "olderOmitted": older_cursor is not None,
        "turns": [turn_node(turn, index, cwd=thread.get("cwd")) for index, turn in enumerate(turns, start=1)],
    }
    if include_cursor and older_cursor is not None:
        node["olderCursor"] = older_cursor
    return node


def collect_threads(server, thread_ids, limit, with_parents):
    threads = {}
    for thread_id in thread_ids:
        threads[thread_id] = read_thread(server, thread_id, limit)

    if with_parents:
        pending = [thread["parentId"] for thread in threads.values()]
        visited = set(threads)
        while pending:
            parent_id = pending.pop()
            if not parent_id or parent_id in visited:
                continue
            visited.add(parent_id)
            try:
                parent = read_thread(server, parent_id, limit)
            except RpcError as error:
                print(f"父对话 {parent_id} 无法读取（JSON-RPC {error.code}），保留现有对话。", file=sys.stderr)
                continue
            threads[parent_id] = parent
            pending.append(parent["parentId"])

    return list(threads.values())


def write_html(output, threads):
    template = TEMPLATE.read_text(encoding="utf-8")
    before, marker, data_and_rest = template.partition(DATA_TAG)
    _, end_marker, after = data_and_rest.partition(END_TAG)
    if not marker or not end_marker:
        raise ExportError("地图模板缺少嵌入数据的位置。")

    data = {"title": "Yap", "demo": False, "threads": threads}
    # JSON 位于 script 元素中，先转义 HTML 特殊字符，防止对话文字闭合元素。
    embedded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).translate(JSON_ESCAPES)
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_path = tempfile.mkstemp(prefix=".conversation-map-", dir=output.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(before + DATA_TAG + "\n" + embedded + "\n" + END_TAG + after)
        # 同目录硬链接让完整文件一次可见，也避免并发导出覆盖已有文件。
        os.link(temporary_path, output)
    except FileExistsError as error:
        raise ExportError("输出文件已存在。请用 --output 指定新的文件名。") from error
    finally:
        os.unlink(temporary_path)


def normalize_thread_id(value):
    value = value.strip()
    if not value:
        raise argparse.ArgumentTypeError("缺少对话 ID。请在 Codex 对话中运行，或使用 --thread 指定本地对话 ID。")
    if value.startswith("codex://"):
        prefix = "codex://threads/"
        thread_id = value[len(prefix):]
        if not value.startswith(prefix) or not thread_id or any(char in thread_id for char in "/?#"):
            raise argparse.ArgumentTypeError("对话链接应为 codex://threads/<对话ID>。")
        return thread_id
    return value


def main():
    parser = argparse.ArgumentParser(description="将指定的 Codex 本地对话导出为一张可交互的 HTML 地图。")
    parser.add_argument("--thread", action="append", help="本地 Codex 对话 ID 或链接，可重复指定。默认使用 CODEX_THREAD_ID。")
    parser.add_argument("--with-parents", action="store_true", help="沿已记录的分叉关系读取父对话。")
    parser.add_argument("--limit", type=int, default=40, help="每个对话最多显示的最近轮次，默认 40。")
    parser.add_argument("--codex", default=os.environ.get("CONVERSATION_MAP_CODEX"), help="Codex CLI 的名称或绝对路径。")
    parser.add_argument("--output", type=Path, required=True, help="新建的 HTML 文件路径。")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit 必须是正整数。")
    if args.output.suffix.lower() not in {".html", ".htm"}:
        parser.error("--output 必须指向 .html 或 .htm 文件。")
    requested = args.thread if args.thread is not None else [os.environ.get("CODEX_THREAD_ID", "")]
    try:
        thread_ids = list(dict.fromkeys(normalize_thread_id(value) for value in requested))
    except argparse.ArgumentTypeError as error:
        parser.error(str(error))

    output = args.output.expanduser().absolute()
    try:
        if os.path.lexists(output):
            raise ExportError("输出文件已存在。请用 --output 指定新的文件名。")
        with AppServer(resolve_codex(args.codex)) as server:
            server.initialize()
            threads = collect_threads(server, thread_ids, args.limit, args.with_parents)
        write_html(output, threads)
    except (ExportError, OSError, ValueError) as error:
        print(f"导出失败：{error}", file=sys.stderr)
        return 1

    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
