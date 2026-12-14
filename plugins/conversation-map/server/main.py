#!/usr/bin/env python3
"""Yap 的本地 MCP Apps 服务。"""

import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
from queue import Empty
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
from time import monotonic, time
from uuid import UUID, uuid4
from artifact_groups import group_paths
from studio import SECTIONS as STUDIO_SECTIONS, studio_records


# 安装目录可能是只读的，导入同包脚本时无需写入 Python 缓存。
sys.dont_write_bytecode = True
SKILL_ROOT = Path(__file__).resolve().parent.parent / "skills" / "conversation-map"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))
from render import (
    AppServer, ExportError, PRIVATE_ARTIFACT_PATH, RpcError, TEMPLATE, TOOL_ITEMS, normalize_thread_id, read_thread,
    artifact_path, is_public_message, public_note, read_thread_metadata, read_turn_page, short_title, timestamp, turn_node,
)


SERVER_VERSION = "1.0.0"
# 不同版本使用独立的页面地址，仍可响应老页签使用的固定地址。
LEGACY_RESOURCE_URI = "ui://conversation-map/sidebar.html"
RESOURCE_URI = f"ui://conversation-map/{SERVER_VERSION}/sidebar.html"
MIME_TYPE = "text/html;profile=mcp-app"
READ_LIMIT = 40
THREAD_PAGE_SIZE = 30
DETAIL_ITEM_LIMIT = 300
DETAIL_TOOL_LIMIT = 40
TOOL_PREVIEW_LIMIT = 1400
TURN_PREVIEW_LIMIT = 9000
TOOL_DETAIL_CHUNK = 16000
NOTE_PREVIEW_LIMIT = 1600
PROMPT_LIMIT = 32000
MERGE_SOURCE_LIMIT = 32
BRANCH_IDLE_LIMIT = 600
BRANCH_LEGACY_STALE_AFTER = 630
BRANCH_WORKER_LIMIT = 2
BRANCH_RECENT_LIMIT = 30
BRANCH_RECENT_AGE = 24 * 60 * 60
CANVAS_PREVIEW_LIMIT = 6000
BRANCH_RECORD_LIMIT = 85000
WORKER_PACKET_LIMIT = 1000000
MESSAGE_WORKER_TOOLS = {"conversation_map_fork_and_send", "conversation_map_start", "conversation_map_continue"}
PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"}
DEFAULT_PROTOCOL = "2025-11-25"
# 此公开版本的协议说明已包含 lastTurnId，旧服务可能忽略不认识的字段。
MIN_FORK_VERSION = (0, 149, 1)
# 这一版的本地存储在归档和恢复前都会取得跨进程线程写锁。
MIN_LOCKED_ARCHIVE_VERSION = (0, 171, 0)
MIN_LOCKED_ARCHIVE_ALPHA = (13, 2)

STRING = {"type": "string"}
BOOLEAN = {"type": "boolean"}
NULLABLE_STRING = {"type": ["string", "null"]}
NULLABLE_TIMESTAMP = {"type": ["integer", "null"]}


def object_schema(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


ACTIVITY_COUNTS = ("commands", "readFiles", "changedFiles", "pluginCalls", "otherTools", "notes")
TURN_SCHEMA = object_schema({
    "id": STRING,
    "title": STRING,
    "question": STRING,
    "answer": STRING,
    "bodyOmitted": BOOLEAN,
    "toolCount": {"type": "integer", "minimum": 0},
    "hasTools": BOOLEAN,
    "activity": object_schema({
        **{key: {"type": "integer", "minimum": 0} for key in ACTIVITY_COUNTS},
        "partial": BOOLEAN,
    }, (*ACTIVITY_COUNTS, "partial")),
    "status": STRING,
    "startedAtMs": NULLABLE_TIMESTAMP,
    "completedAtMs": NULLABLE_TIMESTAMP,
    "canFork": BOOLEAN,
    "artifacts": {"type": "array", "items": object_schema({
        "kind": STRING, "target": STRING, "operation": STRING, "title": STRING,
        "lines": {"type": "array", "items": {"type": "integer"}},
    }, ("kind", "target", "operation"))},
    "artifactsOmitted": BOOLEAN,
}, ("id", "title", "question", "answer", "toolCount", "status", "canFork"))

MERGE_SOURCES_SCHEMA = {
    "type": "array", "minItems": 1, "maxItems": MERGE_SOURCE_LIMIT, "uniqueItems": True,
    "items": object_schema({"threadId": STRING, "turnId": STRING}, ("threadId", "turnId")),
}
THREAD_SCHEMA = object_schema({
    "id": STRING,
    "title": STRING,
    "parentId": NULLABLE_STRING,
    "olderOmitted": BOOLEAN,
    "olderCursor": STRING,
    "forkAfterTurnId": STRING,
    "mergeSources": MERGE_SOURCES_SCHEMA,
    "turns": {"type": "array", "items": TURN_SCHEMA},
}, ("id", "title", "parentId", "olderOmitted", "turns"))

MAP_SCHEMA = object_schema({
    "title": STRING,
    "demo": BOOLEAN,
    "threads": {"type": "array", "items": THREAD_SCHEMA},
    "workspaceKey": STRING,
}, ("title", "demo", "threads"))

STATUS_LIST = {"idle", "active", "notLoaded", "systemError"}
WORKSPACE_THREAD_SCHEMA = object_schema({
    "id": STRING,
    "title": STRING,
    "parentId": NULLABLE_STRING,
    "mergeSources": MERGE_SOURCES_SCHEMA,
    "createdAt": NULLABLE_TIMESTAMP,
    "updatedAt": NULLABLE_TIMESTAMP,
    "archived": BOOLEAN,
    "status": STRING,
}, ("id", "title", "parentId", "createdAt", "updatedAt", "archived", "status"))

TOOL_RECORD_SCHEMA = object_schema({
    "id": STRING,
    "type": STRING,
    "name": STRING,
    "status": STRING,
    "startedAtMs": NULLABLE_TIMESTAMP,
    "completedAtMs": NULLABLE_TIMESTAMP,
    "durationMs": NULLABLE_TIMESTAMP,
    "readPaths": {"type": "array", "items": STRING},
    "changedPaths": {"type": "array", "items": STRING},
    "exitCode": {"type": "integer"},
    "repeatKey": STRING,
    "output": STRING,
}, ("id", "type", "name", "status", "startedAtMs", "completedAtMs", "readPaths", "changedPaths"))

ACTIVITY_EVENT_SCHEMA = {"oneOf": [
    object_schema({"kind": {"const": "tool"}, "toolIndex": {"type": "integer", "minimum": 0}},
                  ("kind", "toolIndex")),
    object_schema({
        "kind": {"enum": ["commentary", "plan"]}, "id": STRING, "text": STRING,
        "startedAtMs": NULLABLE_TIMESTAMP, "truncated": BOOLEAN,
    }, ("kind", "text", "startedAtMs", "truncated")),
]}

RUN_STATE_PROPERTIES = {
    "requestId": STRING, "status": STRING, "threadId": STRING, "turnId": STRING, "message": STRING,
    "createdAt": {"type": "number"}, "updatedAt": {"type": "number"}, "mode": STRING,
    "sourceThreadId": STRING, "sourceTurnId": STRING,
    "mergeSources": MERGE_SOURCES_SCHEMA,
}

DETAIL_TURN_SCHEMA = object_schema({
    **TURN_SCHEMA["properties"],
    "tools": {"type": "array", "items": TOOL_RECORD_SCHEMA},
    "toolsOmitted": BOOLEAN,
}, ("id", "title", "question", "answer", "toolCount", "status", "tools"))

APP_ONLY = {
    "ui": {"visibility": ["app"]},
    "openai/visibility": "private",
    "openai/widgetAccessible": True,
}
READ_ONLY = {"readOnlyHint": True, "openWorldHint": False}
WRITE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
PREFERENCE_LIMITS = {
    "cardWidth": (160, 440), "cardHeight": (96, 300),
    "sessionWidth": (118, 320), "sessionHeight": (46, 210),
    "inspectorWidth": (184, 440), "inspectorHeight": (108, 415),
}
PREFERENCE_SCHEMA = object_schema({
    key: {"type": "integer", "minimum": low, "maximum": high}
    for key, (low, high) in PREFERENCE_LIMITS.items()
})
OPTIONS_SCHEMA = object_schema({
    "wheel": {"type": "string", "enum": ["pan", "zoom"]},
    "speed": {"type": "number", "minimum": 0.002, "maximum": 0.02},
    "enter": BOOLEAN,
    "reading": {"type": "number", "minimum": 12, "maximum": 24},
    "theme": {"type": "string", "enum": ["host", "light", "dark", "mint", "rose", "blue"]},
    "prompts": {"type": "string", "maxLength": 408},
})
WORKSPACE_LAYOUT_LIMIT = 1500
WORKSPACE_LAYOUT_FIELDS = ("positions", "collapsed", "anchors")
STAGE_LIMIT = 200
STAGE_NAME_LIMIT = 60
STAGE_SCHEMA = object_schema({
    "threadId": STRING, "firstId": STRING, "lastId": STRING,
    "name": {"type": "string", "minLength": 1, "maxLength": STAGE_NAME_LIMIT},
    "folded": BOOLEAN,
}, ("threadId", "firstId", "lastId", "name", "folded"))
WORKSPACE_LAYOUT_SCHEMA = object_schema({
    **{key: {"type": "array", "maxItems": WORKSPACE_LAYOUT_LIMIT} for key in WORKSPACE_LAYOUT_FIELDS},
    "stages": {"type": "array", "maxItems": STAGE_LIMIT, "items": STAGE_SCHEMA},
}, WORKSPACE_LAYOUT_FIELDS)
STUDIO_FIELDS = {
    "revision": {"type": "integer", "minimum": 0},
    "data": object_schema({
        key: {"type": "array", "items": {"type": "object"}} for key in STUDIO_SECTIONS
    }, STUDIO_SECTIONS),
}

TOOLS = [
    {
        "name": "open_conversation_map",
        "title": "Yap",
        "description": "在 Codex 会话侧边打开 Yap 地图。可传入用户指定的本地对话 ID 或链接。",
        "inputSchema": object_schema({"threadId": STRING}),
        "outputSchema": object_schema({"initialThreadId": STRING, "hostThreadId": STRING, "autoLoad": BOOLEAN}),
        "annotations": READ_ONLY,
        "_meta": {
            "ui": {"resourceUri": RESOURCE_URI},
            "openai/outputTemplate": RESOURCE_URI,
            "openai/ui": {"entrypoints": [{"type": "thread"}]},
        },
    },
    {
        "name": "conversation_map_open_native",
        "title": "在 Codex 主窗口打开会话",
        "description": "用户点击地图中的打开按钮时，将已有本地会话链接交给 Codex 桌面应用。",
        "inputSchema": object_schema({"threadId": STRING}, ("threadId",)),
        "outputSchema": object_schema({"threadId": STRING, "accepted": BOOLEAN}, ("threadId", "accepted")),
        "annotations": WRITE_ANNOTATIONS,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_load",
        "title": "加载对话地图",
        "description": "读取指定本地 Codex 对话中的最近 40 轮。可按需读取已有分叉的父对话。",
        "inputSchema": object_schema({"threadId": STRING, "withParents": BOOLEAN, "cursor": STRING}, ("threadId",)),
        "outputSchema": MAP_SCHEMA,
        "annotations": READ_ONLY,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_fork",
        "title": "从此轮创建分叉",
        "description": "根据用户在地图上的明确操作，从指定的已完成历史轮次创建一条新的 Codex 对话。",
        "inputSchema": object_schema({"threadId": STRING, "turnId": STRING}, ("threadId", "turnId")),
        "outputSchema": object_schema({"threadId": STRING, "title": STRING, "thread": THREAD_SCHEMA},
                                      ("threadId", "title", "thread")),
        "annotations": WRITE_ANNOTATIONS,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_fork_and_send",
        "title": "从历史轮次开启分支并发送",
        "description": "用户明确点击发送后，从所选历史轮次建立一条新分支，并向该分支提交第一条消息。",
        "inputSchema": object_schema({
            "threadId": STRING, "turnId": STRING, "prompt": STRING, "requestId": STRING, "workspaceThreadId": STRING,
        }, ("threadId", "turnId", "prompt", "requestId")),
        "outputSchema": object_schema({
            "threadId": STRING, "title": STRING, "thread": THREAD_SCHEMA,
            "delivery": {"type": "string", "enum": ["started", "queued", "draft", "uncertain"]},
            "turnId": STRING, "queueItemId": STRING, "message": STRING,
        }, ("threadId", "title", "thread", "delivery")),
        "annotations": WRITE_ANNOTATIONS,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_branch_run_state",
        "title": "查询画布消息状态",
        "description": "查询本地图提交的一条消息及其运行状态。",
        "inputSchema": object_schema({"requestId": STRING}, ("requestId",)),
        "outputSchema": object_schema({
            **RUN_STATE_PROPERTIES,
            "answerPreview": STRING,
        }, ("requestId", "status")),
        "annotations": READ_ONLY,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_recent_runs",
        "title": "恢复地图的近期发送状态",
        "description": "在重开地图时恢复当前会话和工作区内的近期消息运行状态。",
        "inputSchema": object_schema({"workspaceKey": STRING}, ("workspaceKey",)),
        "outputSchema": object_schema({"runs": {"type": "array", "items": object_schema({
            **RUN_STATE_PROPERTIES,
        }, ("requestId", "status", "updatedAt", "mode"))}}, ("runs",)),
        "annotations": READ_ONLY,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_start",
        "title": "在工作区新建对话并发送",
        "description": "用户确认后在当前工作区新建独立对话并发送首问。汇合时仅记录来源关系，首问使用用户预览的消息。",
        "inputSchema": object_schema({
            "workspaceThreadId": STRING, "prompt": STRING, "requestId": STRING,
            "mergeSources": MERGE_SOURCES_SCHEMA,
        }, ("workspaceThreadId", "prompt", "requestId")),
        "outputSchema": object_schema({
            "threadId": STRING, "title": STRING, "thread": THREAD_SCHEMA,
            "delivery": {"type": "string", "enum": ["started", "queued", "draft", "uncertain"]},
            "turnId": STRING, "queueItemId": STRING, "message": STRING,
        }, ("threadId", "title", "thread", "delivery")),
        "annotations": WRITE_ANNOTATIONS,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_list",
        "title": "查找对话和分支",
        "description": "按工作目录列出本地对话。指定 descendantsOnly 时，只返回目标对话及它的分支树。",
        "inputSchema": object_schema({
            "threadId": STRING, "archived": BOOLEAN, "cursor": STRING, "descendantsOnly": BOOLEAN,
        }, ("threadId",)),
        "outputSchema": object_schema({
            "threads": {"type": "array", "items": WORKSPACE_THREAD_SCHEMA},
            "nextCursor": NULLABLE_STRING, "archived": BOOLEAN, "workspaceKey": STRING,
        }, ("threads", "nextCursor", "archived", "workspaceKey")),
        "annotations": READ_ONLY,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_workspaces",
        "title": "查找近期本地工作区",
        "description": "按本地会话的工作目录列出近期工作区和各自最近的会话入口。",
        "inputSchema": object_schema({}),
        "outputSchema": object_schema({"workspaces": {"type": "array", "items": object_schema({
            "name": STRING, "path": STRING, "threadId": STRING, "workspaceKey": STRING,
        }, ("name", "path", "threadId", "workspaceKey"))}}, ("workspaces",)),
        "annotations": READ_ONLY,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_detail",
        "title": "查看轮次详情",
        "description": "读取指定对话中所选轮次的问答、时间和工具摘要。",
        "inputSchema": object_schema({"threadId": STRING, "turnId": STRING, "includeTools": BOOLEAN},
                                     ("threadId", "turnId")),
        "outputSchema": object_schema({"threadId": STRING, "turn": DETAIL_TURN_SCHEMA}, ("threadId", "turn")),
        "annotations": READ_ONLY,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_tool_page",
        "title": "读取轮次过程",
        "description": "按保存顺序分页列出所选轮次的公开进度、计划和工具调用。",
        "inputSchema": object_schema({"threadId": STRING, "turnId": STRING, "cursor": STRING},
                                     ("threadId", "turnId")),
        "outputSchema": object_schema({
            "threadId": STRING, "turnId": STRING, "tools": {"type": "array", "items": TOOL_RECORD_SCHEMA},
            "events": {"type": "array", "items": ACTIVITY_EVENT_SCHEMA},
            "nextCursor": NULLABLE_STRING,
        }, ("threadId", "turnId", "tools", "nextCursor")),
        "annotations": READ_ONLY,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_tool_detail",
        "title": "查看单条工具过程",
        "description": "在指定会话和轮次中按记录 ID 读取公开说明、命令、输出、参数或文件差异。长文本支持续读。",
        "inputSchema": object_schema({
            "threadId": STRING, "turnId": STRING, "itemId": STRING, "offset": {"type": "integer", "minimum": 0},
        }, ("threadId", "turnId", "itemId")),
        "outputSchema": object_schema({
            "threadId": STRING, "turnId": STRING, "itemId": STRING, "text": STRING,
            "nextOffset": {"type": ["integer", "null"], "minimum": 0},
        }, ("threadId", "turnId", "itemId", "text", "nextOffset")),
        "annotations": READ_ONLY,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_artifact_groups",
        "title": "识别产物所在的仓库和应用",
        "description": "从地图已读取的文件路径查找本地仓库和应用归属。",
        "inputSchema": object_schema({"paths": {"type": "array", "items": STRING, "maxItems": 200}}, ("paths",)),
        "outputSchema": object_schema({"groups": {"type": "array", "items": object_schema({
            "target": STRING, "relativePath": STRING,
            "repository": object_schema({"key": STRING, "name": STRING}, ("key", "name")),
            "application": object_schema({"key": STRING, "name": STRING}, ("key", "name")),
        }, ("target",))}}, ("groups",)),
        "annotations": READ_ONLY,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_set_archived",
        "title": "归档或恢复对话",
        "description": "根据用户明确操作，归档同一工作区的对话，或从归档恢复。",
        "inputSchema": object_schema({"threadId": STRING, "workspaceThreadId": STRING, "archived": BOOLEAN},
                                     ("threadId", "workspaceThreadId", "archived")),
        "outputSchema": object_schema({"threadId": STRING, "archived": BOOLEAN}, ("threadId", "archived")),
        "annotations": WRITE_ANNOTATIONS,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_continue",
        "title": "向所选对话发送追问",
        "description": "用户点击发送时，在目标会话启动该轮，或交给正在使用该会话的 Codex 队列。",
        "inputSchema": object_schema({
            "threadId": STRING, "prompt": STRING, "workspaceThreadId": STRING, "requestId": STRING,
        }, ("threadId", "prompt")),
        "outputSchema": object_schema({
            "threadId": STRING, "queued": BOOLEAN, "queueItemId": STRING, "turnId": STRING, "message": STRING,
            "delivery": {"type": "string", "enum": ["started", "queued", "draft", "uncertain"]},
        }, ("threadId", "queued", "delivery")),
        "annotations": WRITE_ANNOTATIONS,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_studio",
        "title": "Yap 工作台记录",
        "description": "按当前地图读取本机工作台记录，同时提供 revision 和 data 时保存。不会发送会话消息。",
        "inputSchema": object_schema({
            "threadId": STRING, "workspaceKey": STRING, **STUDIO_FIELDS,
        }, ("threadId", "workspaceKey")),
        "outputSchema": object_schema(STUDIO_FIELDS, ("revision", "data")),
        "annotations": WRITE_ANNOTATIONS,
        "_meta": APP_ONLY,
    },
    {
        "name": "conversation_map_preferences",
        "title": "会话地图设置",
        "description": "读取和保存地图尺寸、滚轮操作等偏好，以及工作区布局和会话阶段。",
        "inputSchema": object_schema({
            "value": PREFERENCE_SCHEMA, "options": OPTIONS_SCHEMA,
            "workspaceKey": STRING, "workspace": WORKSPACE_LAYOUT_SCHEMA,
        }),
        "outputSchema": object_schema({
            "value": PREFERENCE_SCHEMA, "available": BOOLEAN,
            "options": OPTIONS_SCHEMA, "workspace": WORKSPACE_LAYOUT_SCHEMA,
        }, ("value", "available")),
        "annotations": WRITE_ANNOTATIONS,
        "_meta": APP_ONLY,
    },
]

RESOURCE = {"uri": RESOURCE_URI, "name": "Yap", "mimeType": MIME_TYPE}


class ProtocolError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class NativeArchiveRequired(ExportError):
    pass


def resolve_codex(configured):
    if configured:
        return os.path.expanduser(configured)
    if sys.platform == "darwin":
        bundled = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
        if os.access(bundled, os.X_OK):
            return str(bundled)
    from_path = shutil.which("codex")
    if from_path:
        return from_path
    local_cli = Path.home() / ".local" / "bin" / "codex"
    return str(local_cli) if os.access(local_cli, os.X_OK) else "codex"


def normalize_local_thread(value):
    if not isinstance(value, str):
        raise ExportError("请输入本地 Codex 对话链接或 ID。")
    try:
        return str(UUID(normalize_thread_id(value)))
    except (argparse.ArgumentTypeError, ValueError) as error:
        raise ExportError("请输入有效的 Codex 对话 ID，或粘贴 codex://threads/ 开头的对话链接。") from error


def can_fork(init):
    if not isinstance(init, dict):
        return False
    user_agent = init.get("userAgent", "")
    if not isinstance(user_agent, str):
        return False
    version = re.match(r"^[^/]+/(\d+)\.(\d+)\.(\d+)([-+\s]|$)", user_agent)
    if not version:
        return False
    release = tuple(int(part) for part in version.groups()[:3])
    if release == MIN_FORK_VERSION:
        return version.group(4) != "-"
    return release > MIN_FORK_VERSION


def mark_forkable(thread, fork_supported):
    for turn in thread["turns"]:
        turn["canFork"] = fork_supported and turn["status"] == "completed"


def workspace_directory(thread):
    cwd = thread.get("cwd")
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        raise ExportError("这条对话没有可用于限定范围的本地工作目录。")
    return cwd


def workspace_key(cwd):
    return sha256(os.fsencode(cwd)).hexdigest()[:24]


def runtime_status(thread):
    status = thread.get("status")
    value = status.get("type") if isinstance(status, dict) else None
    return value if isinstance(value, str) and value in STATUS_LIST else "unknown"


def host_thread(params):
    metadata = params.get("_meta")
    if not isinstance(metadata, dict) or not isinstance(metadata.get("threadId"), str):
        return None
    try:
        return normalize_local_thread(metadata["threadId"])
    except ExportError:
        return None


def open_native_chat(executable, thread_id, current_host_thread):
    if sys.platform != "darwin" or not current_host_thread:
        raise ExportError("此面板无法直接打开本机 Codex 会话。")
    # 两个桌面版本可能同时注册 codex://，优先交给自带当前 CLI 的应用。
    bundle = next((parent for parent in Path(executable).resolve().parents
                   if parent.name in {"ChatGPT.app", "Codex.app"} and parent.is_dir()), None)
    command = ["/usr/bin/open"]
    if bundle is not None:
        command.extend(["-a", str(bundle)])
    command.append(f"codex://threads/{thread_id}")
    try:
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6, check=True)
    except (subprocess.SubprocessError, OSError) as error:
        raise ExportError("系统未能把会话链接交给 Codex。") from error
    return {"threadId": thread_id, "accepted": True}


def load_map(executable, thread_id, with_parents, cursor):
    with AppServer(executable) as server:
        fork_supported = can_fork(server.initialize())
        metadata = read_thread_metadata(server, thread_id)
        source = read_thread(server, thread_id, READ_LIMIT, metadata=metadata, cursor=cursor, include_cursor=True)
        threads = [source]
        parent_id = source["parentId"]
        if cursor is None and with_parents and parent_id and parent_id != thread_id:
            try:
                parent = read_thread(server, parent_id, READ_LIMIT, include_cursor=True)
                threads.append(parent)
                parent_turns = {turn["id"] for turn in parent["turns"]}
                shared_turn = next((turn for turn in reversed(source["turns"]) if turn["id"] in parent_turns), None)
                if shared_turn is not None:
                    source["forkAfterTurnId"] = shared_turn["id"]
            except RpcError:
                # 已删除或当前存储中不可读的父对话仍保留关系来源。
                pass
    for thread in threads:
        mark_forkable(thread, fork_supported)
    data = {"title": "Yap", "demo": False, "threads": threads}
    cwd = metadata.get("cwd")
    if isinstance(cwd, str) and os.path.isabs(cwd):
        data["workspaceKey"] = workspace_key(cwd)
    return data


def list_thread_entries(server, params, *, all_pages):
    params = dict(params)
    entries = []
    seen_cursors = {params.get("cursor")}
    while True:
        response = server.request("thread/list", params)
        page = response.get("data")
        next_cursor = response.get("nextCursor")
        if not isinstance(page, list) or (next_cursor is not None and not isinstance(next_cursor, str)):
            raise ExportError("Codex 没有返回有效的工作区对话列表。")
        entries.extend(page)
        if not all_pages or not next_cursor:
            return entries, next_cursor
        if next_cursor in seen_cursors:
            raise ExportError("Codex 返回了重复的分支列表续页。")
        seen_cursors.add(next_cursor)
        params["cursor"] = next_cursor


def thread_summary(entry, parent_id, archived):
    title = entry.get("name") or entry.get("preview") or ""
    return {
        "id": entry["id"],
        "title": short_title(title, "未命名对话"),
        "parentId": parent_id if isinstance(parent_id, str) and parent_id else None,
        "createdAt": timestamp(entry.get("createdAt")),
        "updatedAt": timestamp(entry.get("updatedAt")),
        "archived": archived,
        "status": runtime_status(entry),
    }


def list_workspace_threads(executable, thread_id, archived, cursor, *, descendants_only=False, server=None):
    with ExitStack() as stack:
        if server is None:
            server = stack.enter_context(AppServer(executable))
            server.initialize()
        root = read_thread_metadata(server, thread_id)
        cwd = workspace_directory(root)
        params = {
            "cwd": cwd,
            "archived": archived,
            "limit": THREAD_PAGE_SIZE,
            "sortKey": "updated_at",
            "sortDirection": "desc",
            "sourceKinds": ["cli", "vscode", "appServer", "unknown"],
            "modelProviders": [],
        }
        if cursor is not None:
            params["cursor"] = cursor
        entries, next_cursor = list_thread_entries(server, params, all_pages=descendants_only)

        # 汇合在 Codex 中是独立会话。仅在地图的可达分支树中补上来源，不改原生父子关系。
        links = saved_merge_links(workspace_key(cwd)) if descendants_only else {}
        threads = []
        for entry in entries:
            # 旧服务可能忽略请求里的 cwd 过滤，返回界面前始终核对工作目录。
            if not isinstance(entry, dict) or entry.get("cwd") != cwd or not isinstance(entry.get("id"), str):
                continue
            entry_id = entry["id"]
            parent_id = entry.get("forkedFromId")
            if descendants_only and not parent_id:
                # 桌面端的列表可能把分支的父会话 ID 返回为空，逐条读取元数据来确认。
                try:
                    metadata = root if entry_id == thread_id else read_thread_metadata(server, entry_id)
                except RpcError:
                    # 查询期间会话可能被归档或删除，继续收集其他分支。
                    continue
                parent_id = metadata.get("forkedFromId")
            summary = thread_summary(entry, parent_id, archived)
            if not parent_id and entry_id != thread_id and entry_id in links:
                summary["parentId"], summary["mergeSources"] = links[entry_id]
            threads.append(summary)
        if descendants_only:
            children = {}
            for thread in threads:
                children.setdefault(thread["parentId"], []).append(thread)
            scoped = [thread for thread in threads if thread["id"] == thread_id]
            seen = {thread_id}
            pending = [thread_id]
            attached_listing = "attachedToThreadId" in root
            while pending:
                parent_id = pending.pop()
                branches = list(children.get(parent_id, ()))
                if attached_listing:
                    # 普通会话列表会隐藏“附属于父会话”的原生分支。
                    try:
                        attached, _ = list_thread_entries(server, {**params, "attachedToThreadId": parent_id},
                                                          all_pages=True)
                    except RpcError as error:
                        if error.code != -32602:
                            raise
                        attached = []
                        attached_listing = False
                    for entry in attached:
                        if (not isinstance(entry, dict) or entry.get("cwd") != cwd
                                or entry.get("attachedToThreadId") != parent_id
                                or not isinstance(entry.get("id"), str) or entry["id"] in seen):
                            continue
                        try:
                            metadata = read_thread_metadata(server, entry["id"])
                        except RpcError:
                            continue
                        if metadata.get("forkedFromId") == parent_id:
                            branches.append(thread_summary(entry, parent_id, archived))
                for branch in branches:
                    branch_id = branch["id"]
                    if branch_id not in seen:
                        seen.add(branch_id)
                        pending.append(branch_id)
                        scoped.append(branch)
            threads = scoped
    return {"threads": threads, "nextCursor": next_cursor, "archived": archived, "workspaceKey": workspace_key(cwd)}


def list_recent_workspaces(executable):
    with AppServer(executable) as server:
        server.initialize()
        response = server.request("thread/list", {
            "archived": False, "limit": 100, "sortKey": "updated_at", "sortDirection": "desc",
            "sourceKinds": ["cli", "vscode", "appServer", "unknown"], "modelProviders": [],
        })
    entries = response.get("data")
    if not isinstance(entries, list):
        raise ExportError("Codex 未返回可读取的本地会话。")
    workspaces = {}
    for thread in entries:
        if not isinstance(thread, dict):
            continue
        cwd, thread_id = thread.get("cwd"), thread.get("id")
        if not isinstance(cwd, str) or not os.path.isabs(cwd) or not isinstance(thread_id, str) or cwd in workspaces:
            continue
        workspaces[cwd] = {"name": Path(cwd).name or cwd, "path": cwd,
                           "threadId": thread_id, "workspaceKey": workspace_key(cwd)}
        if len(workspaces) == 30:
            break
    return {"workspaces": list(workspaces.values())}


TOOL_LABELS = {
    "commandExecution": "终端命令",
    "fileChange": "文件变更",
    "mcpToolCall": "插件工具",
    "dynamicToolCall": "应用工具",
    "collabToolCall": "协作代理",
    "collabAgentToolCall": "协作代理",
    "webSearch": "网页搜索",
    "imageView": "查看图片",
    "imageGeneration": "生成图片",
    "sleep": "等待",
}
TOOL_STATUSES = {"completed", "failed", "declined", "interrupted", "inProgress", "pending", "cancelled", "canceled"}
SENSITIVE_COMMAND = re.compile(
    r"(?i)(?:\bprintenv\b|(?:^|[\s;/])env(?:\s|$)|\bauth\s+token\b|\bsecurity\b.{0,50}\bpassword\b|"
    r"\bget-secret-value\b|(?:^|[\s/])(?:\.env(?:\b|\.)|\.ssh/|\.aws/credentials\b|auth\.json\b))"
)
SENSITIVE_OUTPUT_LINE = re.compile(
    r"(?i)^.*(?:\b|_)(?:authorization|cookie|password|passwd|secret|token|api[_ -]?key|private[_ -]?key)\b\s*[\"']?\s*[:=].*$",
    re.MULTILINE,
)
SENSITIVE_VALUE = re.compile(
    r"\b(?:sk-[\w-]{12,}|gh[pousr]_[\w-]{12,}|github_pat_[\w-]{12,}|xox[baprs]-[\w-]{12,}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})\b|"
    r"(?i:\b(?:bearer|basic)\s+[\w.+/=-]{8,})|[A-Za-z0-9+/=_-]{100,}"
)
ESCAPE_SEQUENCE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
PRIVATE_INPUT = re.compile(
    r"(?i)authorization|cookie|password|passwd|secret|token|api[_ -]?key|private[_ -]?key|credential|"
    r"\.ssh[/\\]|\.aws[/\\]|\.env\b|auth\.json|\.netrc\b|\.npmrc\b|\.pem\b|\.p12\b|://[^/\s]+:[^/\s]+@"
)
PRIVATE_FILE = re.compile(
    r"(?i)(?:^|[/\\])(?:\.aws|\.netrc|\.npmrc|\.pgpass|\.git-credentials|id_rsa|id_ed25519)(?:[/\\]|$)|"
    r"\.(?:pem|p12|pfx|key)$|://"
)


def scoped_item_page(server, thread_id, turn_id, *, cursor=None, descending=False, defer_output=False):
    params = {"threadId": thread_id, "turnId": turn_id, "limit": 50,
              "sortDirection": "desc" if descending else "asc"}
    if cursor is not None:
        params["cursor"] = cursor
    if defer_output:
        params["deferOutput"] = {"commandExecution": True, "mcpToolCall": True}
    page = server.request("thread/items/list", params)
    rows = page.get("data")
    next_cursor = page.get("nextCursor")
    if not isinstance(rows, list) or (next_cursor is not None and not isinstance(next_cursor, str)):
        raise ExportError("Codex 没有返回有效的轮次记录。")
    items = []
    for row in rows:
        if not isinstance(row, dict) or row.get("turnId") != turn_id or not isinstance(row.get("item"), dict):
            raise ExportError("Codex 返回了其他轮次的记录，已停止加载。")
        item = row["item"]
        items.append({
            **item,
            "startedAtMs": timestamp(item.get("startedAtMs")) or timestamp(row.get("startedAtMs")),
            "completedAtMs": timestamp(item.get("completedAtMs")) or timestamp(row.get("completedAtMs")),
        })
    return items, next_cursor


def read_detail_items(server, thread_id, turn_id, *, defer_output=False):
    items = []
    cursor = None
    while len(items) < DETAIL_ITEM_LIMIT:
        page, next_cursor = scoped_item_page(server, thread_id, turn_id, cursor=cursor,
                                             defer_output=defer_output)
        items.extend(page)
        if not next_cursor:
            return items, False
        if next_cursor == cursor or not page:
            raise ExportError("Codex 没有返回有效的轮次记录续页。")
        cursor = next_cursor

    # 长轮次保留开头和结尾，使最初的问题和最后的答复仍可查看。
    recent, _ = scoped_item_page(server, thread_id, turn_id, descending=True, defer_output=defer_output)
    seen_ids = {item.get("id") for item in items}
    items.extend(item for item in reversed(recent) if item.get("id") not in seen_ids)
    return items, True


def find_turns(server, thread_id, turn_ids, *, items_view="notLoaded"):
    # 多选时同一会话的每个分页只读取一次。
    found = {}
    cursor = None
    seen_cursors = set()
    while True:
        limit = 100 if items_view == "notLoaded" else READ_LIMIT
        page, cursor = read_turn_page(server, thread_id, limit, cursor=cursor, items_view=items_view)
        for position, turn in enumerate(page, start=1):
            turn_id = turn.get("id")
            if isinstance(turn_id, str) and turn_id in turn_ids:
                found[turn_id] = (position, turn)
                if len(found) == len(turn_ids):
                    return found
        if cursor is None or cursor in seen_cursors:
            raise ExportError("Codex 找不到所选轮次，请刷新对话。")
        seen_cursors.add(cursor)


def find_turn(server, thread_id, turn_id, *, items_view="notLoaded"):
    return find_turns(server, thread_id, {turn_id}, items_view=items_view)[turn_id]


def visible_output(item):
    if item["type"] == "commandExecution":
        command = terminal_command(item)
        if not command or SENSITIVE_COMMAND.search(command):
            return ""
        output = item.get("aggregatedOutput")
        return output if isinstance(output, str) else ""
    if item["type"] == "mcpToolCall" and isinstance(item.get("result"), dict):
        contents = item["result"].get("content")
        texts = []
        for block in contents[:10] if isinstance(contents, list) else []:
            if user_visible_block(block) and block.get("type") == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"][:8000])
        return "\n\n".join(texts)
    return ""


def output_preview(item, limit):
    text = safe_detail_text(visible_output(item))[:8000]
    return text if len(text) <= limit else text[:limit - 1] + "…"


def safe_detail_text(text):
    if not isinstance(text, str) or not text:
        return ""
    if re.search(r"(?i)-----BEGIN [^\n]{0,60}PRIVATE KEY-----|data:[^\n]{0,100};base64,", text):
        return "[已隐藏敏感内容]"
    text = ESCAPE_SEQUENCE.sub("", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    text = SENSITIVE_OUTPUT_LINE.sub("[已隐藏敏感信息]", text)
    return SENSITIVE_VALUE.sub("[已隐藏敏感值]", text).strip()


def terminal_command(item):
    command = item.get("command")
    if isinstance(command, list):
        return " ".join(part for part in command if isinstance(part, str))
    return command if isinstance(command, str) else ""


def public_path(value):
    # 逐段检查，避免完整项目路径过长时被误认成一串密钥。
    return (bool(value) and not re.search(r"[\x00-\x1f\x7f]", value)
            and not PRIVATE_ARTIFACT_PATH.search(value) and not PRIVATE_FILE.search(value)
            and all(safe_detail_text(part) == part.strip() for part in re.split(r"[/\\]", value)))


def repeat_key(item, cwd):
    # 仅比较输入相同的公开操作。名称相同而参数不同的工具不能跳过。
    kind = item["type"]
    if kind == "commandExecution":
        command = terminal_command(item)
        if not command or SENSITIVE_COMMAND.search(command):
            return None
        parts = [kind, item.get("cwd") or cwd, item["command"]]
    elif kind in ("mcpToolCall", "dynamicToolCall"):
        if not item.get("tool") or item.get("arguments") is None:
            return None
        parts = [kind, item.get("server"), item.get("namespace"), item.get("pluginId"),
                 item["tool"], item["arguments"]]
    elif kind == "webSearch" and item.get("query"):
        parts = [kind, item["query"]]
    else:
        return None
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if len(raw) > 16000 or PRIVATE_INPUT.search(raw) or SENSITIVE_COMMAND.search(raw) or safe_detail_text(raw) != raw:
        return None
    return sha256(raw.encode("utf-8")).hexdigest()[:24]


def public_tool_paths(item, cwd):
    reads, changes = [], []
    if item.get("status") != "completed":
        return reads, changes
    if item["type"] == "commandExecution":
        command = terminal_command(item)
        if item.get("exitCode") not in (0, None) or SENSITIVE_COMMAND.search(command) or PRIVATE_INPUT.search(command):
            return reads, changes
        actions = item.get("commandActions")
        for action in actions if isinstance(actions, list) else ():
            if isinstance(action, dict) and action.get("type") == "read":
                path = artifact_path(action.get("path"), item.get("cwd") or cwd)
                if public_path(path):
                    reads.append(path)
    elif item["type"] == "fileChange":
        entries = item.get("changes")
        for change in entries if isinstance(entries, list) else ():
            if not isinstance(change, dict):
                continue
            action = change.get("kind")
            move = (action.get("movePath") or action.get("move_path")) if isinstance(action, dict) else None
            source = artifact_path(change.get("path"), cwd)
            path = artifact_path(move, cwd) if move else source
            if public_path(source) and public_path(path):
                changes.append(path)
    return reads, changes


def safe_tool_record(item, ordinal, preview_limit, cwd=None):
    item_type = item["type"]
    label = TOOL_LABELS[item_type]
    names = (item.get("server") or item.get("namespace"), item.get("tool"))
    public_names = [value for value in names if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", value)]
    if public_names:
        label += " · " + " / ".join(public_names)
    if item_type == "commandExecution":
        command = terminal_command(item)
        if command and not SENSITIVE_COMMAND.search(command) and not PRIVATE_INPUT.search(command):
            title = " ".join(safe_detail_text(command).split())
            if title:
                label += " · " + (title[:95] + "…" if len(title) > 96 else title)
    if item_type == "fileChange" and isinstance(item.get("changes"), list) and item["changes"]:
        label += f" · {len(item['changes'])} 个文件"
    started = timestamp(item.get("startedAtMs"))
    completed = timestamp(item.get("completedAtMs"))
    duration = item.get("durationMs")
    status = item.get("status")
    if not isinstance(status, str) or status not in TOOL_STATUSES:
        status = "completed" if completed else "unknown"
    item_id = item.get("id")
    record = {
        "id": item_id if isinstance(item_id, str) and 0 < len(item_id) <= 200 else f"tool-{ordinal}",
        "type": item_type,
        "name": label,
        "status": status,
        "startedAtMs": started,
        "completedAtMs": completed,
        "durationMs": duration if type(duration) is int and duration >= 0 else None,
    }
    record["readPaths"], record["changedPaths"] = public_tool_paths(item, cwd)
    if item_type == "commandExecution" and type(item.get("exitCode")) is int:
        record["exitCode"] = item["exitCode"]
    if key := repeat_key(item, cwd):
        record["repeatKey"] = key
    if preview_limit:
        preview = output_preview(item, min(TOOL_PREVIEW_LIMIT, preview_limit))
        if preview:
            record["output"] = preview
    return record


def read_turn_detail(executable, thread_id, turn_id, *, include_tools=True):
    with AppServer(executable) as server:
        fork_supported = can_fork(server.initialize())
        metadata = read_thread_metadata(server, thread_id)
        position, selected = find_turn(server, thread_id, turn_id)
        items = selected.get("items", [])
        omitted = False
        # 旧存储的分页兼容回退已经返回完整 items，无需再读取。
        if selected.get("itemsView") in ("notLoaded", "summary"):
            try:
                items, omitted = read_detail_items(server, thread_id, turn_id, defer_output=not include_tools)
            except RpcError as error:
                if error.code != -32601:
                    raise
                position, selected = find_turn(server, thread_id, turn_id, items_view="full")
                items = selected.get("items", [])

    node = turn_node({**selected, "items": items, "itemsView": "full"}, position,
                     question_limit=32000, answer_limit=64000, cwd=metadata.get("cwd"))
    node["bodyOmitted"] = node["bodyOmitted"] or omitted
    node["artifactsOmitted"] = node["artifactsOmitted"] or omitted
    node["activity"]["partial"] = omitted
    node["canFork"] = fork_supported and node["status"] == "completed"
    if not include_tools:
        node["tools"] = []
        return {"threadId": thread_id, "turn": node}
    tool_items = [item for item in items if item.get("type") in TOOL_ITEMS and is_public_message(item)]
    if len(tool_items) > DETAIL_TOOL_LIMIT:
        first = DETAIL_TOOL_LIMIT // 2
        tool_items = tool_items[:first] + tool_items[-(DETAIL_TOOL_LIMIT - first):]
        omitted = True
    records = []
    preview_budget = TURN_PREVIEW_LIMIT
    for index, item in enumerate(tool_items, start=1):
        record = safe_tool_record(item, index, preview_budget, metadata.get("cwd"))
        preview_budget -= len(record.get("output", ""))
        records.append(record)
    node["tools"] = records
    node["toolsOmitted"] = omitted
    return {"threadId": thread_id, "turn": node}


def read_tool_page(executable, thread_id, turn_id, cursor):
    with AppServer(executable) as server:
        server.initialize()
        try:
            items, next_cursor = scoped_item_page(server, thread_id, turn_id, cursor=cursor, defer_output=True)
        except RpcError as error:
            if error.code != -32601:
                raise
            if cursor is not None and not re.fullmatch(r"legacy:[0-9]{1,9}", cursor):
                raise ExportError("工具列表续页无效，请重新打开工具过程。") from error
            _, turn = find_turn(server, thread_id, turn_id, items_view="full")
            all_items = turn.get("items") or []
            start = int(cursor.partition(":")[2]) if cursor else 0
            end = start + 50
            items = all_items[start:end]
            next_cursor = f"legacy:{end}" if end < len(all_items) else None
        # 文件变更可能只给出相对路径，使用会话的工作目录，避免误归到插件目录。
        cwd = None
        if any(isinstance(item, dict) and (item.get("type") == "fileChange" or
               (item.get("type") == "commandExecution" and not item.get("cwd"))) for item in items):
            try:
                cwd = read_thread_metadata(server, thread_id).get("cwd")
            except ExportError:
                pass  # 部分历史会话没有可读取的元信息，仍展示有记录的公开过程。
    if next_cursor is not None and (next_cursor == cursor or not items):
        raise ExportError("Codex 没有返回有效的工具续页。")
    records = []
    events = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        if item.get("type") in TOOL_ITEMS and is_public_message(item):
            events.append({"kind": "tool", "toolIndex": len(records)})
            records.append(safe_tool_record(item, index, 0, cwd))
        elif note := public_note(item):
            kind, message = note
            text = safe_detail_text(message)
            if not text:
                continue
            event = {"kind": kind, "text": text[:NOTE_PREVIEW_LIMIT], "truncated": len(text) > NOTE_PREVIEW_LIMIT,
                     "startedAtMs": timestamp(item.get("startedAtMs"))}
            if isinstance(item.get("id"), str) and 0 < len(item["id"]) <= 200:
                event["id"] = item["id"]
            events.append(event)
    return {"threadId": thread_id, "turnId": turn_id, "tools": records, "events": events, "nextCursor": next_cursor}


def find_tool_item(server, thread_id, turn_id, item_id):
    try:
        result = server.request("thread/items/read", {"threadId": thread_id, "turnId": turn_id, "itemIds": [item_id]})
        rows = result.get("data")
        if not isinstance(rows, list):
            raise ExportError("Codex 没有返回工具详情。")
        for row in rows:
            if isinstance(row, dict) and row.get("turnId") == turn_id and isinstance(row.get("item"), dict):
                if row["item"].get("id") == item_id:
                    return row["item"]
    except RpcError as error:
        if error.code != -32601:
            raise
        cursor = None
        seen_cursors = set()
        while True:
            try:
                items, cursor = scoped_item_page(server, thread_id, turn_id, cursor=cursor)
            except RpcError as list_error:
                if list_error.code != -32601:
                    raise
                _, turn = find_turn(server, thread_id, turn_id, items_view="full")
                items, cursor = turn.get("items") or [], None
            for item in items:
                if isinstance(item, dict) and item.get("id") == item_id:
                    return item
            if not items or not cursor or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
    raise ExportError("找不到该轮次保存的工具记录。")


def user_visible_block(block):
    if not isinstance(block, dict):
        return False
    annotations = block.get("annotations")
    audience = annotations.get("audience") if isinstance(annotations, dict) else None
    return audience is None or (isinstance(audience, list) and "user" in audience)


def tool_detail_text(item):
    sections = []

    def add(label, value):
        content = safe_detail_text(value)
        if content:
            sections.append(label + "\n" + content)

    kind = item["type"]
    if kind == "commandExecution":
        command = terminal_command(item)
        sensitive = command and SENSITIVE_COMMAND.search(command)
        if sensitive:
            add("命令", "[已隐藏涉及敏感内容的命令及输出]")
        else:
            add("命令", command)
        add("工作目录", item.get("cwd"))
        if type(item.get("exitCode")) is int:
            add("退出码", str(item["exitCode"]))
        if not sensitive:
            add("输出（stdout / stderr）", item.get("aggregatedOutput"))
    elif kind in ("mcpToolCall", "dynamicToolCall"):
        if item.get("arguments") is not None:
            add("调用参数", json.dumps(item["arguments"], ensure_ascii=False, indent=2))
        result = item.get("result")
        if isinstance(result, dict):
            blocks = result.get("content")
            if isinstance(blocks, list):
                for block in blocks:
                    if user_visible_block(block) and block.get("type") == "text":
                        add("返回文本", block.get("text"))
                if result.get("structuredContent") is not None and all(map(user_visible_block, blocks)):
                    add("结构化结果", json.dumps(result["structuredContent"], ensure_ascii=False, indent=2))
        for block in item.get("contentItems") or []:
            if user_visible_block(block) and block.get("type") in ("text", "inputText", "outputText"):
                add("返回文本", block.get("text"))
        error = item.get("error")
        add("错误", error.get("message") if isinstance(error, dict) else error)
    elif kind == "fileChange":
        labels = {"add": "新增", "delete": "删除", "update": "修改"}
        for change in item.get("changes") or []:
            if not isinstance(change, dict):
                continue
            path = change.get("path")
            if not isinstance(path, str) or not path:
                continue
            action = change.get("kind")
            move = (action.get("movePath") or action.get("move_path")) if isinstance(action, dict) else None
            action = action.get("type") if isinstance(action, dict) else action
            label = "移动" if isinstance(move, str) and move else labels.get(action, "变更")
            if not public_path(path) or (isinstance(move, str) and move and not public_path(move)):
                add(label, "[已隐藏敏感文件的路径和差异]")
                continue
            description = path + (" → " + move if isinstance(move, str) and move else "")
            diff = safe_detail_text(change.get("diff"))
            sections.append(label + "\n" + description + ("\n\n" + diff if diff else "\nCodex 未保存此文件的差异。"))
    elif kind == "webSearch":
        add("查询", item.get("query"))
    return "\n\n".join(sections)


def read_tool_detail(executable, thread_id, turn_id, item_id, offset):
    with AppServer(executable) as server:
        server.initialize()
        item = find_tool_item(server, thread_id, turn_id, item_id)
    if item.get("type") in TOOL_ITEMS and is_public_message(item):
        full_text = tool_detail_text(item)
    elif note := public_note(item):
        full_text = safe_detail_text(note[1])
    else:
        raise ExportError("这条记录没有可显示的公开过程。")
    end = offset + TOOL_DETAIL_CHUNK
    return {"threadId": thread_id, "turnId": turn_id, "itemId": item_id,
            "text": full_text[offset:end], "nextOffset": end if end < len(full_text) else None}


def verify_active_host(server, host_thread_id):
    if not host_thread_id:
        raise ExportError("当前 Codex 侧栏没有传入已打开对话的身份。请在目标对话中使用输入框。")
    try:
        server.initialize()
        cursor = None
        seen_cursors = set()
        while True:
            params = {"limit": 100}
            if cursor is not None:
                params["cursor"] = cursor
            response = server.request("thread/loaded/list", params)
            if isinstance(response.get("data"), list) and host_thread_id in response["data"]:
                return
            cursor = response.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
    except (ExportError, OSError) as error:
        raise ExportError("无法连接当前 Codex 的实时会话服务。请在目标对话中进行这项操作。") from error
    raise ExportError("无法确认侧栏与实时会话服务属于同一个 Codex。请在目标对话中进行这项操作。")


def require_inactive(thread):
    status = runtime_status(thread)
    if status == "active":
        raise ExportError("这条对话仍在运行或等待处理，请等待当前轮结束。")
    if status not in {"idle", "notLoaded"}:
        raise ExportError("无法核实目标对话状态。请先在 Codex 打开该对话查看。")


def supports_locked_archive(init):
    agent = init.get("userAgent")
    if not isinstance(agent, str):
        return False
    match = re.match(r"^[^/]+/(\d+)\.(\d+)\.(\d+)(?:-([A-Za-z0-9.-]+))?(?=[\s+]|$)", agent)
    if not match:
        return False
    release = tuple(int(match.group(index)) for index in (1, 2, 3))
    if release != MIN_LOCKED_ARCHIVE_VERSION:
        return release > MIN_LOCKED_ARCHIVE_VERSION
    prerelease = match.group(4)
    if prerelease is None:
        return True
    alpha = re.fullmatch(r"alpha\.(\d+)\.(\d+)", prerelease)
    return alpha is not None and tuple(int(part) for part in alpha.groups()) >= MIN_LOCKED_ARCHIVE_ALPHA


def verify_local_archive_store(server, host_thread_id, *, approval_events=False):
    if not host_thread_id:
        raise NativeArchiveRequired("侧栏没有拿到本地会话身份。请使用 Codex 会话列表的归档或恢复菜单。")
    package = SKILL_ROOT.parents[1]
    if not (len(package.parents) >= 5 and package.parent.name == "conversation-map"
            and package.parents[2].name == "cache" and package.parents[3].name == "plugins"):
        raise NativeArchiveRequired("无法核对插件的 Codex 安装目录。请使用 Codex 会话列表的归档或恢复菜单。")
    try:
        init = server.initialize(approval_events=approval_events)
        home = init.get("codexHome")
        if not isinstance(home, str) or not os.path.isabs(home) or Path(home).resolve() != package.parents[4]:
            raise NativeArchiveRequired("当前 CLI 和桌面插件不在同一个 Codex 数据目录。请使用 Codex 会话列表操作。")
        if not supports_locked_archive(init):
            raise NativeArchiveRequired("当前 CLI 版本的本地归档写锁未确认。请使用 Codex 会话列表操作。")
        return read_thread_metadata(server, host_thread_id)
    except NativeArchiveRequired:
        raise
    except (ExportError, OSError) as error:
        raise NativeArchiveRequired("未能在同一数据目录核对当前桌面会话。请使用 Codex 会话列表操作。") from error


def indexed_archived_thread(server, thread_id, cwd, archived):
    response = server.request("thread/list", {
        "includedThreadIds": [thread_id], "cwd": cwd, "archived": archived,
        "limit": 1, "useStateDbOnly": True,
        "sourceKinds": ["cli", "vscode", "appServer", "exec", "unknown"], "modelProviders": [],
    })
    rows = response.get("data")
    if not isinstance(rows, list):
        raise ExportError("Codex 没有返回可确认的归档状态。")
    if not rows:
        return None
    if len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("id") != thread_id or rows[0].get("cwd") != cwd:
        raise ExportError("Codex 没有返回这个工作区中的目标会话。")
    return rows[0]


def change_archive_state(server, thread_id, wanted):
    method = "thread/archive" if wanted else "thread/unarchive"
    try:
        server.request(method, {"threadId": thread_id})
    except RpcError as error:
        if re.search(r"(?i)writer|write.?lock|another (?:process|runtime)|already owned|currently open", str(error)):
            raise NativeArchiveRequired("该会话仍由其他 Codex 进程打开。请使用桌面会话列表的归档或恢复菜单。") from error
        raise ExportError(f"Codex 未确认归档状态（{error.code}）。请先刷新工作区列表，再决定是否重试。") from error
    except (ExportError, OSError) as error:
        raise ExportError("Codex 尚未确认归档状态。请刷新工作区列表后再操作。") from error


def set_archived(executable, thread_id, workspace_thread_id, archived, host_thread_id):
    with AppServer(executable, live=True) as live:
        try:
            verify_active_host(live, host_thread_id)
        except ExportError:
            # 仅在尚未发出写请求时切换连接。
            pass
        else:
            source = read_thread_metadata(live, workspace_thread_id)
            target = source if workspace_thread_id == thread_id else read_thread_metadata(live, thread_id)
            if workspace_directory(source) != workspace_directory(target):
                raise ExportError("这条对话不在所选工作区内。")
            require_inactive(target)
            change_archive_state(live, thread_id, archived)
            return {"threadId": thread_id, "archived": archived}

    # 归档可由同一 profile 的独立 App Server 处理，Codex 会拒绝活动写锁。
    with AppServer(executable) as server:
        verify_local_archive_store(server, host_thread_id)
        try:
            cwd = workspace_directory(read_thread_metadata(server, workspace_thread_id))
            current = indexed_archived_thread(server, thread_id, cwd, not archived)
            if current is None:
                if indexed_archived_thread(server, thread_id, cwd, archived) is None:
                    raise ExportError("目标会话不在该工作区索引中。")
                return {"threadId": thread_id, "archived": archived}
            require_inactive(current)
        except (ExportError, OSError) as error:
            raise NativeArchiveRequired("无法在所选工作区核实目标会话的归档或运行状态。请在 Codex 会话列表中操作。") from error

        change_archive_state(server, thread_id, archived)
        try:
            confirmed = indexed_archived_thread(server, thread_id, cwd, archived)
        except (ExportError, OSError) as error:
            raise ExportError("Codex 已接受操作，回读尚未确认。请刷新工作区列表后查看状态。") from error
        if confirmed is None:
            raise ExportError("Codex 已接受操作，索引状态尚未更新。请刷新工作区列表后查看状态。")
    return {"threadId": thread_id, "archived": archived}


def valid_preferences(value):
    if not isinstance(value, dict):
        return {}
    return {
        key: value[key] for key, (low, high) in PREFERENCE_LIMITS.items()
        if type(value.get(key)) is int and low <= value[key] <= high
    }


def bounded_number(value, low, high):
    return type(value) in {int, float} and low <= value <= high and isfinite(value)


def valid_options(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    if value.get("wheel") in ("pan", "zoom"):
        result["wheel"] = value["wheel"]
    if bounded_number(value.get("speed"), 0.002, 0.02):
        result["speed"] = value["speed"]
    if isinstance(value.get("enter"), bool):
        result["enter"] = value["enter"]
    if bounded_number(value.get("reading"), 12, 24):
        result["reading"] = value["reading"]
    if value.get("theme") in ("host", "light", "dark", "mint", "rose", "blue"):
        result["theme"] = value["theme"]
    if isinstance(value.get("prompts"), str) and len(value["prompts"]) <= 408:
        result["prompts"] = value["prompts"]
    return result


def is_id_pair(value):
    return (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
            and re.fullmatch(r"[0-9a-fA-F-]{36}", value[0]) is not None and isinstance(value[1], str)
            and re.fullmatch(r"[A-Za-z0-9_.:-]{1,200}", value[1]) is not None)


def is_node_key(value):
    if not isinstance(value, str) or len(value) > 260:
        return False
    try:
        return is_id_pair(json.loads(value))
    except ValueError:
        return False


def valid_stages(stages):
    if not isinstance(stages, list) or len(stages) > STAGE_LIMIT:
        raise ExportError(f"会话阶段列表无效或超过 {STAGE_LIMIT} 条。")
    for stage in stages:
        if (not isinstance(stage, dict) or stage.keys() != STAGE_SCHEMA["properties"].keys()
                or not is_id_pair([stage["threadId"], stage["firstId"]])
                or not is_id_pair([stage["threadId"], stage["lastId"]])
                or not isinstance(stage["name"], str) or not stage["name"].strip()
                or len(stage["name"]) > STAGE_NAME_LIMIT or not isinstance(stage["folded"], bool)):
            raise ExportError("会话阶段的起止轮次、名称或折叠状态无效。")
    return stages


def valid_workspace_layout(data):
    if not isinstance(data, dict) or set(data) - {"stages"} != set(WORKSPACE_LAYOUT_FIELDS):
        raise ExportError("工作区布局格式无效。")
    if "stages" in data:
        valid_stages(data["stages"])
    positions, collapsed, anchors = (data[key] for key in WORKSPACE_LAYOUT_FIELDS)
    for records in (positions, collapsed, anchors):
        if not isinstance(records, list) or len(records) > WORKSPACE_LAYOUT_LIMIT:
            raise ExportError("工作区布局超出可保存的范围。")
    for position in positions:
        if not isinstance(position, list) or len(position) != 2 or not is_node_key(position[0]):
            raise ExportError("地图节点位置无效。")
        point = position[1]
        if (not isinstance(point, dict)
                or set(point) not in ({"x", "y"}, {"x", "y", "absolute"})
                or ("absolute" in point and point["absolute"] is not True)
                or not all(bounded_number(point[axis], -1000000, 1000000) for axis in ("x", "y"))):
            raise ExportError("地图节点坐标无效。")
    if not all(is_node_key(key) for key in collapsed) or not all(is_id_pair(pair) for pair in anchors):
        raise ExportError("地图折叠节点或分叉锚点无效。")
    return data


def read_preference_file(path, validate, limit):
    if path.is_symlink():
        return None
    try:
        with path.open(encoding="utf-8") as file:
            raw = file.read(limit + 1)
            return validate(json.loads(raw)) if len(raw) <= limit else None
    except (FileNotFoundError, ExportError, ValueError, RecursionError):
        return None


def write_preference_file(path, data):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".layout-", delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(data, file, separators=(",", ":"))
            file.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def layout_preferences(arguments):
    data_root = Path(os.environ.get("PLUGIN_DATA", ""))
    if not data_root.is_absolute() or not data_root.is_dir():
        return {"value": {}, "available": False}
    workspace_key = arguments.get("workspaceKey")
    if workspace_key is not None and (not isinstance(workspace_key, str) or not re.fullmatch(r"[a-f0-9]{24}", workspace_key)):
        raise ExportError("工作区标识无效，请重新载入地图。")
    workspace = valid_workspace_layout(arguments["workspace"]) if "workspace" in arguments else None
    if workspace is not None and workspace_key is None:
        raise ExportError("保存工作区布局需要已加载工作区。")
    for key, validate in (("value", valid_preferences), ("options", valid_options)):
        if key in arguments and (not isinstance(arguments[key], dict) or validate(arguments[key]) != arguments[key]):
            raise ExportError("地图设置超出可保存的范围。")

    result = {"value": {}, "available": True}
    for key, filename, validate in (
        ("value", "layout-preferences-v1.json", valid_preferences),
        ("options", "map-options-v1.json", valid_options),
    ):
        path = data_root / filename
        stored = read_preference_file(path, validate, 8192)
        if key in arguments:
            stored = {**(stored or {}), **arguments[key]}
            write_preference_file(path, stored)
        if stored is not None:
            result[key] = stored
    if workspace_key is not None:
        path = data_root / f"workspace-{workspace_key}-v1.json"
        # 旧版只接受原来的三个布局字段。阶段单独存放，旧页签保存位置时也不会清除它们。
        stage_path = data_root / f"stages-{workspace_key}-v1.json"
        if workspace is not None:
            write_preference_file(path, {key: workspace[key] for key in WORKSPACE_LAYOUT_FIELDS})
            if "stages" in workspace:
                write_preference_file(stage_path, workspace["stages"])
        else:
            workspace = read_preference_file(path, valid_workspace_layout, 1650000)
        if workspace is None or "stages" not in workspace:
            stages = read_preference_file(stage_path, valid_stages, 300000)
            if stages is not None:
                workspace = {**(workspace or {key: [] for key in WORKSPACE_LAYOUT_FIELDS}), "stages": stages}
        if workspace is not None:
            result["workspace"] = workspace
    return result


def require_fork_turn(server, thread_id, turn_id):
    if not isinstance(turn_id, str) or not turn_id or len(turn_id) > 200:
        raise ExportError("请选择要分叉的历史轮次。")
    _, selected = find_turn(server, thread_id, turn_id)
    if selected.get("status") != "completed":
        raise ExportError("这个轮次已变化或尚未完成，请重新加载地图后再选择。")


def create_fork(server, thread_id, turn_id):
    response = server.request("thread/fork", {
        "threadId": thread_id, "lastTurnId": turn_id, "ephemeral": False, "excludeTurns": True,
    })
    forked = response.get("thread")
    if not isinstance(forked, dict) or forked.get("ephemeral") is not False:
        raise ExportError("Codex 未返回可持久打开的分叉，请先查看原对话列表。")
    child_id = normalize_local_thread(forked.get("id"))
    if child_id == thread_id:
        raise ExportError("Codex 未返回新的对话 ID，请先查看原对话列表。")
    return child_id


def verified_fork_node(server, child_id, source_thread_id, turn_id, *, check_boundary=True):
    child = read_thread(server, child_id, READ_LIMIT, include_cursor=True)
    turns = child["turns"]
    if child["parentId"] != source_thread_id or (check_boundary and (
            not turns or turns[-1]["id"] != turn_id or turns[-1]["status"] != "completed")):
        raise ExportError(f"新对话 {child_id} 的已保存历史未通过分叉位置核对。请在对话列表核对该 ID。")
    child["forkAfterTurnId"] = turn_id
    mark_forkable(child, fork_supported=True)
    return child


def fork_conversation(executable, thread_id, turn_id):
    with AppServer(executable) as server:
        if not can_fork(server.initialize()):
            raise ExportError("当前 Codex CLI 版本未确认支持从指定轮次分叉，请用 0.149.1 或更新版本。")
        read_thread_metadata(server, thread_id)
        require_fork_turn(server, thread_id, turn_id)
        try:
            child_id = create_fork(server, thread_id, turn_id)
        except (ExportError, OSError) as error:
            raise ExportError(f"分叉状态未确认。请先检查对话列表，再决定是否重试。{error}") from error

    # 新进程从存储读回，验证分叉已经落盘且可见历史截止于选中轮次。
    try:
        with AppServer(executable) as reader:
            reader.initialize()
            child = verified_fork_node(reader, child_id, thread_id, turn_id)
    except (ExportError, OSError) as error:
        raise ExportError(f"新对话 {child_id} 的历史暂未核实，请在 Codex 对话列表核对该 ID。") from error
    return {"threadId": child_id, "title": child["title"], "thread": child}


def branch_job_path(request_id):
    data_root = Path(os.environ.get("PLUGIN_DATA", ""))
    if not data_root.is_absolute() or not data_root.is_dir():
        raise ExportError("地图无法记录本次发送，请先在 Codex 对话中操作。")
    directory = data_root / "canvas-branch-runs-v1"
    if directory.is_symlink():
        raise ExportError("地图发送记录目录无效。")
    return directory / f"{request_id}.json"


def read_branch_job(path, *, owner=None):
    if path.is_symlink():
        raise ExportError("地图发送记录无效。")
    try:
        with path.open(encoding="utf-8") as file:
            record = json.loads(file.read(BRANCH_RECORD_LIMIT))
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise ExportError("地图无法核实已有发送记录，请在 Codex 中先查看该分支。") from error
    if (not isinstance(record, dict) or record.get("requestId") != path.stem
            or not bounded_number(record.get("updatedAt"), 0, 10 ** 12)):
        raise ExportError("地图发送记录无效，请在 Codex 中先查看该分支。")
    if owner and record.get("hostThreadId", owner) != owner:
        raise ExportError("这次发送记录属于另一个地图会话。")
    return record


def checked_merge_sources(value):
    if not isinstance(value, list) or not 1 <= len(value) <= MERGE_SOURCE_LIMIT:
        raise ExportError(f"请选择 1 至 {MERGE_SOURCE_LIMIT} 张已完成的卡片。")
    sources = []
    seen = set()
    for item in value:
        if (not isinstance(item, dict) or set(item) != {"threadId", "turnId"}
                or not is_id_pair([item["threadId"], item["turnId"]])):
            raise ExportError("汇合来源格式无效，请重新选择卡片。")
        pair = normalize_local_thread(item["threadId"]), item["turnId"]
        if pair in seen:
            raise ExportError("同一张卡片只能加入一次。")
        seen.add(pair)
        sources.append({"threadId": pair[0], "turnId": pair[1]})
    return sources


def saved_merge_links(workspace):
    # 来源随创建记录原子写入，不依赖只覆盖最近 24 小时的运行状态查询。
    try:
        paths = list(branch_job_path("merges").parent.glob("*.json"))
    except (ExportError, OSError):
        return {}
    links = {}
    for path in paths:
        try:
            record = read_branch_job(path)
            if (not record or record.get("mode") != "merge" or not record.get("confirmed")
                    or record.get("workspaceKey") != workspace):
                continue
            child_id = normalize_local_thread(record.get("threadId"))
            parent_id = normalize_local_thread(record.get("sourceThreadId"))
            if child_id != parent_id:
                links[child_id] = parent_id, checked_merge_sources(record.get("mergeSources"))
        except (ExportError, OSError):
            continue
    return links


def require_merge_sources(executable, server, root_id, cwd, sources):
    grouped = {}
    for source in sources:
        grouped.setdefault(source["threadId"], set()).add(source["turnId"])
    branches = grouped.keys() - {root_id}
    if branches:
        tree = list_workspace_threads(executable, root_id, False, None, descendants_only=True, server=server)
        visible = {thread["id"] for thread in tree["threads"]}
        if tree["workspaceKey"] != workspace_key(cwd) or not branches.issubset(visible):
            raise ExportError("有来源会话不在当前地图中，请刷新后重新选择卡片。")
    for thread_id, turn_ids in grouped.items():
        turns = find_turns(server, thread_id, turn_ids)
        if any(turn.get("status") != "completed" for _, turn in turns.values()):
            raise ExportError("有来源轮次已变化或尚未完成，请刷新后重新选择卡片。")


def claim_branch_job(path, record):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if path.parent.is_symlink() or not path.parent.is_dir():
        raise ExportError("地图发送记录目录无效。")
    record["createdAt"] = record["updatedAt"] = time()
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".branch-", delete=False) as file:
        staged = Path(file.name)
        try:
            json.dump(record, file, separators=(",", ":"))
            file.close()
            # 同一点击 ID 只能由一个插件实例创建记录，进程重启后也不会重复分叉。
            os.link(staged, path)
        except FileExistsError:
            return False
        finally:
            staged.unlink(missing_ok=True)
    return True


def update_branch_job(path, record, **changes):
    record.update(changes, updatedAt=time())
    write_preference_file(path, record)


def acquire_canvas_slot(path, stack):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if path.parent.is_symlink() or not path.parent.is_dir():
        raise ExportError("地图发送记录目录无效。")
    for index in range(BRANCH_WORKER_LIMIT):
        filename = path.parent / f".worker-{index}.lock"
        if filename.is_symlink():
            raise ExportError("地图发送锁无效。")
        fd = os.open(filename, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            os.close(fd)
            continue
        except BaseException:
            os.close(fd)
            raise
        stack.callback(os.close, fd)
        return True
    return False


def branch_result(record, child):
    result = {"threadId": child["id"], "title": child["title"], "thread": child,
              "delivery": record.get("delivery", "uncertain")}
    for field in ("turnId", "queueItemId", "message"):
        if field in record:
            result[field] = record[field]
    return result


def replay_branch_result(executable, record, fingerprint):
    if record is None:
        raise ExportError("地图无法确认已有的发送记录。请先查看 Codex 会话列表。")
    if record.get("fingerprint") != fingerprint:
        raise ExportError("此次发送凭据已绑定另一条请求，请为新消息重新发送。")
    if not record.get("confirmed") or not isinstance(record.get("threadId"), str):
        raise ExportError(record.get("message") or "同一次分叉正在处理或状态未确认。请先查看 Codex 会话列表。")
    try:
        with AppServer(executable) as reader:
            reader.initialize()
            child = verified_fork_node(reader, record["threadId"], record["sourceThreadId"],
                                       record["sourceTurnId"], check_boundary=False)
    except (ExportError, OSError) as error:
        raise ExportError(f"已有分支 {record['threadId']}，请在 Codex 中打开查看。这次请求不会再次发送。") from error
    return branch_result(record, child)


def public_run_state(record):
    result = {key: record[key] for key in RUN_STATE_PROPERTIES if key in record}
    age = time() - record.get("updatedAt", 0)
    # 旧版的运行记录只在轮次停止时更新。新版运行中每 15 秒写一次状态。
    limit = 45 if record.get("hostThreadId") and result.get("status") == "running" else BRANCH_LEGACY_STALE_AFTER
    if result.get("status") in {"running", "starting"} and age > limit:
        result.update(status="uncertain", message="地图未收到此轮的最终状态。请先在 Codex 中查看会话。")
    return result


def branch_run_state(request_id, host_thread_id):
    record = read_branch_job(branch_job_path(request_id))
    if record is None or record.get("hostThreadId") and record["hostThreadId"] != host_thread_id:
        return {"requestId": request_id, "status": "uncertain",
                "message": "没有找到本次发送记录，请先在 Codex 中核对。"}
    result = public_run_state(record)
    if result.get("status") == "running" and record.get("hostThreadId") and "answerPreview" in record:
        result["answerPreview"] = record["answerPreview"]
    return result


def recent_canvas_runs(executable, workspace, host_thread_id):
    if not isinstance(workspace, str) or not re.fullmatch(r"[a-f0-9]{24}", workspace):
        raise ExportError("工作区标识无效，请重新载入地图。")
    if not host_thread_id:
        return {"runs": []}
    directory = branch_job_path("recent").parent
    earliest = time() - BRANCH_RECENT_AGE
    runs = []
    legacy_scope_matches = None
    for path in directory.glob("*.json"):
        try:
            if path.is_symlink() or path.stat().st_mtime < earliest:
                continue
            record = read_branch_job(path)
        except (ExportError, OSError):
            continue
        if not record or record["updatedAt"] < earliest:
            continue
        if record.get("hostThreadId") == host_thread_id and record.get("workspaceKey") == workspace:
            runs.append(public_run_state(record))
        elif "hostThreadId" not in record and record.get("sourceThreadId") == host_thread_id:
            # 旧版只记录分叉来源。仅当来源是当前打开的会话且工作区一致时恢复。
            if legacy_scope_matches is None:
                try:
                    with AppServer(executable) as server:
                        server.initialize()
                        source = read_thread_metadata(server, host_thread_id)
                        legacy_scope_matches = workspace_key(workspace_directory(source)) == workspace
                except (ExportError, OSError):
                    legacy_scope_matches = False
            if legacy_scope_matches:
                runs.append(public_run_state({**record, "mode": "fork", "createdAt": record["updatedAt"]}))
    runs.sort(key=lambda state: state["updatedAt"], reverse=True)
    return {"runs": runs[:BRANCH_RECENT_LIMIT]}


class OwnedCanvasTurn:
    def __init__(self, server, thread_id):
        self.server = server
        self.thread_id = thread_id
        self.turn_id = None
        self.terminal = None
        self.needs_native = False
        self.last_activity = monotonic()
        self.preview_item_id = None
        self.preview_text = ""

    def observe_answer(self, method, params):
        if not self.turn_id or params.get("threadId") != self.thread_id or params.get("turnId") != self.turn_id:
            return
        if method == "item/agentMessage/delta":
            delta = params.get("delta")
            if self.preview_item_id and params.get("itemId") == self.preview_item_id and isinstance(delta, str):
                room = CANVAS_PREVIEW_LIMIT - len(self.preview_text)
                self.preview_text += delta[:room]
            return
        if method not in {"item/started", "item/completed"}:
            return
        item = params.get("item")
        if not isinstance(item, dict) or item.get("type") != "agentMessage" or not isinstance(item.get("id"), str):
            return
        allowed = item.get("phase") in (None, "partial_answer", "final_answer") and is_public_message(item)
        if not allowed:
            if item["id"] == self.preview_item_id:
                self.preview_item_id = None
                self.preview_text = ""
            return
        text = item.get("text")
        if method == "item/started" and (text or item["id"] != self.preview_item_id):
            self.preview_item_id = item["id"]
            self.preview_text = text[:CANVAS_PREVIEW_LIMIT] if isinstance(text, str) else ""
        elif method == "item/completed" and isinstance(text, str):
            self.preview_item_id = None
            self.preview_text = text[:CANVAS_PREVIEW_LIMIT]

    def receive(self, message):
        method = message.get("method")
        if not isinstance(method, str):
            return
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if method in {"turn/started", "turn/completed"} and params.get("threadId") in (None, self.thread_id):
            turn = params.get("turn")
            if isinstance(turn, dict) and isinstance(turn.get("id"), str) and (not self.turn_id or self.turn_id == turn["id"]):
                self.turn_id = turn["id"]
                self.last_activity = monotonic()
                if method == "turn/completed" and turn.get("status") in {"completed", "interrupted", "failed"}:
                    self.terminal = turn["status"]
        if self.turn_id and params.get("threadId") == self.thread_id and params.get("turnId") == self.turn_id:
            if method.startswith(("item/", "turn/")) or method == "thread/tokenUsage/updated":
                self.last_activity = monotonic()
        self.observe_answer(method, params)
        if "id" not in message:
            return
        # 仅能拒绝。当前客户端不代用户批准命令、提权、登录或回答问题。
        self.needs_native = True
        reply = {"id": message["id"]}
        if method in {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}:
            reply["result"] = {"decision": "cancel"}
        elif method == "item/permissions/requestApproval":
            reply["result"] = {"permissions": {}, "scope": "turn"}
        elif method == "mcpServer/elicitation/request":
            reply["result"] = {"action": "cancel", "content": None}
        else:
            reply["error"] = {"code": -32601, "message": "Continue this request in the native Codex conversation."}
        self.server.send(reply)

    def interrupt(self):
        if self.turn_id and self.terminal is None:
            try:
                self.server.request("turn/interrupt", {"threadId": self.thread_id, "turnId": self.turn_id},
                                    on_message=self.receive, timeout=8)
            except (ExportError, OSError):
                pass

    def wait(self, path, record):
        last_saved = monotonic()
        while not self.terminal and not self.needs_native and monotonic() - self.last_activity < BRANCH_IDLE_LIMIT:
            try:
                message = self.server.responses.get(timeout=1)
            except Empty:
                pass
            else:
                if not isinstance(message, dict):
                    raise ExportError("地图失去了当前轮次的连接。")
                self.receive(message)
            now = monotonic()
            changed = record.get("answerPreview", "") != self.preview_text
            if now - last_saved >= 15 or changed and now - last_saved >= 1:
                try:
                    update_branch_job(path, record, answerPreview=self.preview_text)
                except OSError:
                    pass
                last_saved = now
        if self.needs_native:
            self.interrupt()
            return "needs_native", "这一轮请求了人工确认。请在 Codex 中打开会话，查看已保存内容后继续。"
        if self.terminal:
            labels = {"completed": "回复已完成。", "interrupted": "这一轮已中断。", "failed": "这一轮运行失败。"}
            return self.terminal, labels[self.terminal]
        self.interrupt()
        return "needs_native", "此轮连续 10 分钟没有新的运行活动。地图已请求中断，请在 Codex 中查看会话后继续。"


def finish_owned_turn(owner, observer, path, record):
    try:
        status, message = observer.wait(path, record)
    except (ExportError, OSError):
        observer.interrupt()
        status, message = "uncertain", "地图未核实这一轮的结果。请在 Codex 中查看会话，避免重复发送。"
    finally:
        try:
            owner.close()
        except OSError:
            status, message = "uncertain", "地图未核实这一轮的连接已结束。请在 Codex 中查看会话。"
    record.pop("answerPreview", None)
    update_branch_job(path, record, status=status, message=message)


def queue_canvas_prompt(executable, stack, thread_id, prompt, request_id, path, record):
    try:
        # 释放当前工作进程的写入权，再用独立连接持久化队列。
        stack.close()
        server = stack.enter_context(AppServer(executable))
        server.initialize()
    except (ExportError, OSError):
        update_branch_job(path, record, status="draft", delivery="draft",
                          message="未能建立消息队列连接，可在目标会话中发送草稿。")
        return
    try:
        result = server.request("thread/queue/add", {
            "threadId": thread_id, "clientUserMessageId": request_id,
            "input": [{"type": "text", "text": prompt}],
        })
    except RpcError as error:
        if error.code == -32601:
            update_branch_job(path, record, status="draft", delivery="draft",
                              message="当前 Codex 未启用消息队列，可在目标会话中发送草稿。")
            return
        result = {}
    except (ExportError, OSError):
        result = {}
    item = result.get("queuedSubmission")
    if (isinstance(item, dict) and item.get("clientUserMessageId") == request_id
            and isinstance(item.get("id"), str) and item["id"]):
        update_branch_job(path, record, status="queued", delivery="queued", queueItemId=item["id"],
                          message="消息已加入目标会话的队列。")
    else:
        update_branch_job(path, record, status="uncertain", delivery="uncertain",
                          message="队列结果未确认。请先在 Codex 中查看目标会话或队列，避免重复发送。")


def start_owned_turn(stack, server, thread_id, prompt, request_id, path, record):
    # 调用方已占用一个工作槽。首轮启动后将连接和工作槽交给后台等待。
    observer = OwnedCanvasTurn(server, thread_id)
    try:
        result = server.request("turn/start", {
            "threadId": thread_id, "clientUserMessageId": request_id,
            "input": [{"type": "text", "text": prompt}],
        }, on_message=observer.receive)
        accepted = result.get("turn")
        if (not isinstance(accepted, dict) or not isinstance(accepted.get("id"), str)
                or (observer.turn_id and observer.turn_id != accepted["id"])):
            raise ExportError("Codex 未返回一致的轮次 ID。")
        observer.turn_id = accepted["id"]
        update_branch_job(path, record, status="running", delivery="started", turnId=observer.turn_id,
                          message="Codex 正在生成回复。")
        owner = stack.pop_all()
        worker = Thread(target=finish_owned_turn, args=(owner, observer, path, record),
                        name="codex-map-message")
        try:
            worker.start()
        except RuntimeError:
            observer.interrupt()
            owner.close()
            raise
    except (ExportError, OSError, RuntimeError):
        observer.interrupt()
        update_branch_job(path, record, status="uncertain", delivery="uncertain",
                          message="消息是否发送尚未确认。请在 Codex 中查看目标会话，避免重复发送。")


def fork_and_send(executable, thread_id, turn_id, prompt, request_id, host_thread_id, workspace_thread_id):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > PROMPT_LIMIT:
        raise ExportError(f"请输入 1 到 {PROMPT_LIMIT} 个字符的消息。")
    path = branch_job_path(request_id)
    intent = json.dumps([request_id, thread_id, turn_id, prompt, workspace_thread_id], ensure_ascii=False)
    fingerprint = sha256(intent.encode("utf-8")).hexdigest()
    existing = read_branch_job(path, owner=host_thread_id)
    if existing is not None:
        return replay_branch_result(executable, existing, fingerprint)

    with ExitStack() as stack:
        server = stack.enter_context(AppServer(executable))
        host_metadata = verify_local_archive_store(server, host_thread_id, approval_events=True)
        scope = (read_thread_metadata(server, workspace_thread_id)
                 if workspace_thread_id and workspace_thread_id != host_thread_id else host_metadata)
        cwd = workspace_directory(scope)
        if indexed_archived_thread(server, thread_id, cwd, archived=False) is None:
            raise ExportError("所选轮次不在当前工作区的未归档对话中。")
        require_fork_turn(server, thread_id, turn_id)
        record = {"requestId": request_id, "fingerprint": fingerprint, "sourceThreadId": thread_id,
                  "sourceTurnId": turn_id, "status": "starting", "mode": "fork",
                  "hostThreadId": host_thread_id, "workspaceKey": workspace_key(cwd)}
        if not claim_branch_job(path, record):
            return replay_branch_result(executable, read_branch_job(path, owner=host_thread_id), fingerprint)

        try:
            child_id = create_fork(server, thread_id, turn_id)
            update_branch_job(path, record, threadId=child_id)
            child = verified_fork_node(server, child_id, thread_id, turn_id)
        except (ExportError, OSError) as error:
            received_id = record.get("threadId")
            message = (f"分支 {received_id} 的历史位置尚未核实，请在 Codex 查找该分支。" if received_id
                       else "分叉结果未确认。请先检查 Codex 会话列表，这次请求不会重复分叉。")
            update_branch_job(path, record, status="uncertain", message=message)
            raise ExportError(message) from error
        update_branch_job(path, record, confirmed=True)

        try:
            current = read_thread_metadata(server, child_id)
            if workspace_directory(current) != cwd or current.get("canAcceptDirectInput") is False:
                raise ExportError("新分支的工作区或输入权限需要核对。")
        except (ExportError, OSError):
            update_branch_job(path, record, status="draft", delivery="draft",
                              message="分支已创建。请在 Codex 中核对工作区后发送这条消息。")
            return branch_result(record, child)

        try:
            loaded = server.request("thread/loaded/list", {"limit": 100}).get("data")
            owned = runtime_status(current) == "idle" and isinstance(loaded, list) and child_id in loaded
        except (ExportError, OSError):
            owned = False
        if not owned or not acquire_canvas_slot(path, stack):
            queue_canvas_prompt(executable, stack, child_id, prompt, request_id, path, record)
        else:
            start_owned_turn(stack, server, child_id, prompt, request_id, path, record)
        return branch_result(record, child)


def continue_result(record):
    delivery = record.get("delivery", "uncertain")
    result = {"threadId": record["threadId"], "delivery": delivery, "queued": delivery == "queued"}
    for field in ("turnId", "queueItemId", "message"):
        if field in record:
            result[field] = record[field]
    return result


def continue_conversation(executable, thread_id, prompt, request_id, host_thread_id, workspace_thread_id):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > PROMPT_LIMIT:
        raise ExportError(f"请输入 1 到 {PROMPT_LIMIT} 个字符的消息。")
    path = branch_job_path(request_id)
    intent = json.dumps(["continue", thread_id, prompt, workspace_thread_id], ensure_ascii=False)
    fingerprint = sha256(intent.encode("utf-8")).hexdigest()
    existing = read_branch_job(path, owner=host_thread_id)
    if existing is not None:
        if existing.get("fingerprint") != fingerprint:
            raise ExportError("此次发送凭据已绑定另一条消息。")
        return continue_result(existing)

    with ExitStack() as stack:
        server = stack.enter_context(AppServer(executable))
        try:
            host_metadata = verify_local_archive_store(server, host_thread_id, approval_events=True)
            scope = (read_thread_metadata(server, workspace_thread_id)
                     if workspace_thread_id and workspace_thread_id != host_thread_id else host_metadata)
            cwd = workspace_directory(scope)
            target = indexed_archived_thread(server, thread_id, cwd, archived=False)
        except (ExportError, OSError) as error:
            raise ExportError("无法核实目标会话所在的本地工作区。请在 Codex 中打开该会话后发送。") from error
        if target is None:
            raise ExportError("目标会话须在当前工作区内且处于未归档状态。")

        record = {"requestId": request_id, "fingerprint": fingerprint, "threadId": thread_id,
                  "status": "starting", "mode": "reply",
                  "hostThreadId": host_thread_id, "workspaceKey": workspace_key(cwd)}
        if not claim_branch_job(path, record):
            existing = read_branch_job(path, owner=host_thread_id)
            if existing is None or existing.get("fingerprint") != fingerprint:
                raise ExportError("无法核实先前的发送记录。请先查看目标会话。")
            return continue_result(existing)

        if runtime_status(target) == "active" or not acquire_canvas_slot(path, stack):
            queue_canvas_prompt(executable, stack, thread_id, prompt, request_id, path, record)
            return continue_result(record)

        try:
            # 使用会话原有模型和工作区设置，跨进程写入权由 Codex 协调。
            resumed = server.request("thread/resume", {"threadId": thread_id, "excludeTurns": True}).get("thread")
            if not isinstance(resumed, dict) or resumed.get("id") != thread_id or workspace_directory(resumed) != cwd:
                raise ExportError("Codex 未确认恢复的是目标会话。")
        except RpcError as error:
            if re.search(r"(?i)writer|write.?lock|another (?:process|runtime)|already owned|currently open|being written", str(error)):
                queue_canvas_prompt(executable, stack, thread_id, prompt, request_id, path, record)
            else:
                update_branch_job(path, record, status="draft", delivery="draft",
                                  message="Codex 未能恢复目标会话。可在目标会话中继续发送草稿。")
        except (ExportError, OSError):
            update_branch_job(path, record, status="draft", delivery="draft",
                              message="地图未核实目标会话的恢复结果。可在目标会话中发送草稿。")
        else:
            if resumed.get("canAcceptDirectInput") is False or runtime_status(resumed) != "idle":
                queue_canvas_prompt(executable, stack, thread_id, prompt, request_id, path, record)
            else:
                start_owned_turn(stack, server, thread_id, prompt, request_id, path, record)
        return continue_result(record)


def start_conversation(executable, prompt, request_id, host_thread_id, workspace_thread_id, *, merge_sources=None):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > PROMPT_LIMIT:
        raise ExportError(f"请输入 1 到 {PROMPT_LIMIT} 个字符的消息。")
    path = branch_job_path(request_id)
    payload = (["merge", workspace_thread_id, prompt, merge_sources] if merge_sources
               else ["start", workspace_thread_id, prompt])
    intent = json.dumps(payload, ensure_ascii=False)
    fingerprint = sha256(intent.encode("utf-8")).hexdigest()

    def result_for(record):
        thread = {"id": record["threadId"], "title": "新会话", "parentId": None,
                  "olderOmitted": False, "turns": []}
        if merge_sources:
            thread.update(title="汇合会话", parentId=workspace_thread_id, mergeSources=merge_sources)
        return branch_result(record, thread)

    def replay(record):
        if record is None or record.get("fingerprint") != fingerprint:
            raise ExportError("无法核实先前的新建请求。请先查看 Codex 会话列表。")
        if not record.get("confirmed"):
            raise ExportError(record.get("message", "新建操作仍待确认，请先查看 Codex 会话列表。"))
        return result_for(record)

    existing = read_branch_job(path, owner=host_thread_id)
    if existing is not None:
        return replay(existing)
    with ExitStack() as stack:
        server = stack.enter_context(AppServer(executable))
        try:
            host_metadata = verify_local_archive_store(server, host_thread_id, approval_events=True)
            scope = (host_metadata if workspace_thread_id == host_thread_id
                     else read_thread_metadata(server, workspace_thread_id))
            cwd = workspace_directory(scope)
        except (ExportError, OSError) as error:
            raise ExportError("无法核实新会话所在的本地工作区。请在 Codex 中打开对应工作区。") from error
        if merge_sources:
            require_merge_sources(executable, server, workspace_thread_id, cwd, merge_sources)
        if not acquire_canvas_slot(path, stack):
            raise ExportError("地图正在处理其他消息。请在完成后重试本次新建。")
        record = {"requestId": request_id, "fingerprint": fingerprint, "status": "starting", "mode": "new",
                  "hostThreadId": host_thread_id, "workspaceKey": workspace_key(cwd)}
        if merge_sources:
            record.update(mode="merge", sourceThreadId=workspace_thread_id, mergeSources=merge_sources)
        if not claim_branch_job(path, record):
            return replay(read_branch_job(path, owner=host_thread_id))
        try:
            params = {"cwd": cwd, "ephemeral": False}
            project_id = scope.get("projectId")
            if isinstance(project_id, str) and project_id:
                params["projectId"] = project_id
            metadata = server.request("thread/start", params).get("thread")
            if not isinstance(metadata, dict) or metadata.get("ephemeral") is not False or metadata.get("forkedFromId"):
                raise ExportError("Codex 未返回独立的本地会话。")
            thread_id = normalize_local_thread(metadata.get("id"))
            if (thread_id in {host_thread_id, workspace_thread_id} or workspace_directory(metadata) != cwd
                    or any(thread_id == item["threadId"] for item in merge_sources or ())
                    or "projectId" in params and metadata.get("projectId") != project_id):
                raise ExportError("Codex 未核实新会话所在的工作区。")
            update_branch_job(path, record, threadId=thread_id, confirmed=True)
        except (ExportError, OSError) as error:
            message = "新会话的创建结果待确认。请先在 Codex 中检查会话列表。"
            update_branch_job(path, record, status="uncertain", message=message)
            raise ExportError(message) from error
        start_owned_turn(stack, server, thread_id, prompt, request_id, path, record)
        return result_for(record)


def normalize_branch_request(value):
    try:
        return str(UUID(value))
    except (AttributeError, TypeError, ValueError) as error:
        raise ExportError("发送请求 ID 无效。请从地图重新发起。") from error


def submit_to_message_worker(executable, name, arguments, host_thread_id):
    if not host_thread_id:
        raise ExportError("侧栏没有拿到本地会话身份。请在目标 Codex 会话中发送消息。")
    packet = json.dumps({"name": name, "arguments": arguments, "_meta": {"threadId": host_thread_id}})
    if len(packet) >= WORKER_PACKET_LIMIT:
        raise ExportError("地图发送内容超出大小限制。")
    worker_script = Path(__file__).resolve()
    # 更新本地插件会替换缓存目录，旧页签的服务进程可能仍拿着已移除的脚本路径。
    if not worker_script.is_file() and worker_script.parents[2].name == "conversation-map":
        worker_script = worker_script.parents[2] / "local" / "server" / "main.py"
    if not worker_script.is_file():
        raise ExportError("地图更新后，旧页签的后台进程已失效。请复制草稿，再重新打开地图。")
    command = [sys.executable, "-B", str(worker_script), "--codex", executable, "--message-worker"]
    if os.name == "nt":
        detached = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        detached = {"start_new_session": True}
    try:
        worker = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  cwd=worker_script.parents[1], encoding="utf-8", **detached)
    except OSError as error:
        raise ExportError("无法启动负责本次消息的 Codex 进程。") from error
    try:
        # 请求从管道传入。确认后关闭 RPC 管道，工作进程继续持有自己的 App Server。
        with worker.stdout as output:
            with worker.stdin as input_stream:
                input_stream.write(packet + "\n")
            result = json.loads(output.readline(WORKER_PACKET_LIMIT))
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (OSError, ValueError) as error:
        raise ExportError("后台发送状态暂未确认。请重新打开地图查看，避免重复发送。") from error
    finally:
        worker.poll()


def run_message_worker(executable):
    try:
        line = sys.stdin.buffer.readline(WORKER_PACKET_LIMIT)
        request = json.loads(line)
        if not isinstance(request, dict) or request.get("name") not in MESSAGE_WORKER_TOOLS:
            raise ValueError
        response = call_tool(executable, request, in_message_worker=True)
        print(json.dumps(response), flush=True)
    except (ValueError, ProtocolError):
        try:
            print(json.dumps({"isError": True, "content": [
                {"type": "text", "text": "地图发送请求无效。"}
            ]}), flush=True)
        except OSError:
            pass
    except OSError:
        # 关闭地图可能在确认返回前断开管道。轮次日志和工作进程无需这个管道。
        pass
    finally:
        try:
            sys.stdout.close()
        except OSError:
            pass


def call_tool(executable, params, *, in_message_worker=False):
    name = params.get("name")
    descriptor = next((tool for tool in TOOLS if tool["name"] == name), None)
    if not descriptor:
        raise ProtocolError(-32602, "未知的对话地图工具。")
    arguments = params.get("arguments", {})
    if not isinstance(arguments, dict):
        raise ProtocolError(-32602, "工具参数必须是对象。")
    schema = descriptor["inputSchema"]
    if set(arguments).difference(schema["properties"]) or set(schema["required"]).difference(arguments):
        raise ProtocolError(-32602, "工具参数缺失或含未知字段。")

    try:
        if name in MESSAGE_WORKER_TOOLS and not in_message_worker:
            return submit_to_message_worker(executable, name, arguments, host_thread(params))
        if name == "open_conversation_map":
            data = {}
            current_host_thread = host_thread(params)
            if current_host_thread:
                data["hostThreadId"] = current_host_thread
            if "threadId" in arguments:
                data["initialThreadId"] = normalize_local_thread(arguments["threadId"])
                data["autoLoad"] = True
            elif current_host_thread:
                data["initialThreadId"] = current_host_thread
                data["autoLoad"] = True
            message = "已打开 Yap。"
        elif name == "conversation_map_open_native":
            thread_id = normalize_local_thread(arguments["threadId"])
            data = open_native_chat(executable, thread_id, host_thread(params))
            message = "会话打开请求已交给系统。"
        elif name == "conversation_map_load":
            thread_id = normalize_local_thread(arguments["threadId"])
            with_parents = arguments.get("withParents", False)
            cursor = arguments.get("cursor")
            if not isinstance(with_parents, bool) or (cursor is not None and (not isinstance(cursor, str) or len(cursor) > 4096)):
                raise ExportError("父对话开关或历史续页参数无效。")
            data = load_map(executable, thread_id, with_parents, cursor)
            message = "已加载本地对话地图。"
        elif name == "conversation_map_fork":
            thread_id = normalize_local_thread(arguments["threadId"])
            data = fork_conversation(executable, thread_id, arguments["turnId"])
            message = "已从所选轮次创建新对话。"
        elif name == "conversation_map_fork_and_send":
            thread_id = normalize_local_thread(arguments["threadId"])
            workspace_thread_id = (normalize_local_thread(arguments["workspaceThreadId"])
                                   if "workspaceThreadId" in arguments else None)
            request_id = normalize_branch_request(arguments["requestId"])
            data = fork_and_send(executable, thread_id, arguments["turnId"], arguments["prompt"],
                                 request_id, host_thread(params), workspace_thread_id)
            message = data.get("message", "已创建分支。")
        elif name == "conversation_map_branch_run_state":
            data = branch_run_state(normalize_branch_request(arguments["requestId"]), host_thread(params))
            message = "已读取画布消息状态。"
        elif name == "conversation_map_recent_runs":
            data = recent_canvas_runs(executable, arguments["workspaceKey"], host_thread(params))
            message = "已读取地图的近期发送状态。"
        elif name == "conversation_map_start":
            workspace_thread_id = normalize_local_thread(arguments["workspaceThreadId"])
            request_id = normalize_branch_request(arguments["requestId"])
            sources = checked_merge_sources(arguments["mergeSources"]) if "mergeSources" in arguments else None
            data = start_conversation(executable, arguments["prompt"], request_id, host_thread(params),
                                      workspace_thread_id, merge_sources=sources)
            message = data.get("message", "已创建会话。")
        elif name == "conversation_map_list":
            thread_id = normalize_local_thread(arguments["threadId"])
            archived = arguments.get("archived", False)
            cursor = arguments.get("cursor")
            descendants_only = arguments.get("descendantsOnly", False)
            if (not isinstance(archived, bool) or not isinstance(descendants_only, bool)
                    or (cursor is not None and (descendants_only or not isinstance(cursor, str) or len(cursor) > 4096))):
                raise ExportError("工作区列表的归档状态或续页参数无效。")
            data = list_workspace_threads(executable, thread_id, archived, cursor, descendants_only=descendants_only)
            message = "已读取当前对话的分支树。" if descendants_only else "已读取工作区对话。"
        elif name == "conversation_map_workspaces":
            data = list_recent_workspaces(executable)
            message = "已读取近期工作区。"
        elif name in ("conversation_map_detail", "conversation_map_tool_page", "conversation_map_tool_detail"):
            thread_id = normalize_local_thread(arguments["threadId"])
            turn_id = arguments["turnId"]
            if not isinstance(turn_id, str) or not turn_id or len(turn_id) > 200:
                raise ExportError("请选择要查看的轮次。")
            if name == "conversation_map_detail":
                include_tools = arguments.get("includeTools", True)
                if not isinstance(include_tools, bool):
                    raise ExportError("轮次工具显示参数无效。")
                data = read_turn_detail(executable, thread_id, turn_id, include_tools=include_tools)
                message = "已读取所选轮次详情。"
            elif name == "conversation_map_tool_page":
                cursor = arguments.get("cursor")
                if cursor is not None and (not isinstance(cursor, str) or not cursor or len(cursor) > 4096):
                    raise ExportError("轮次工具续页无效。")
                data = read_tool_page(executable, thread_id, turn_id, cursor)
                message = "已读取轮次工具列表。"
            else:
                item_id = arguments["itemId"]
                offset = arguments.get("offset", 0)
                if not isinstance(item_id, str) or not 0 < len(item_id) <= 200 or type(offset) is not int or offset < 0:
                    raise ExportError("轮次工具标识或续读位置无效。")
                data = read_tool_detail(executable, thread_id, turn_id, item_id, offset)
                message = "已读取所选工具详情。"
        elif name == "conversation_map_artifact_groups":
            paths = arguments["paths"]
            if not isinstance(paths, list) or len(paths) > 200 or any(
                    not isinstance(path, str) or not os.path.isabs(path) or artifact_path(path, None) is None
                    for path in paths):
                raise ExportError("产物路径无效。")
            data = {"groups": group_paths(dict.fromkeys(paths))}
            message = "已读取产物归属。"
        elif name == "conversation_map_set_archived":
            thread_id = normalize_local_thread(arguments["threadId"])
            workspace_thread_id = normalize_local_thread(arguments["workspaceThreadId"])
            archived = arguments["archived"]
            if not isinstance(archived, bool):
                raise ExportError("归档状态必须为布尔值。")
            data = set_archived(executable, thread_id, workspace_thread_id, archived, host_thread(params))
            message = "已归档对话。" if archived else "已恢复对话。"
        elif name == "conversation_map_continue":
            thread_id = normalize_local_thread(arguments["threadId"])
            workspace_thread_id = (normalize_local_thread(arguments["workspaceThreadId"])
                                   if "workspaceThreadId" in arguments else None)
            request_id = normalize_branch_request(arguments["requestId"]) if "requestId" in arguments else str(uuid4())
            data = continue_conversation(executable, thread_id, arguments["prompt"], request_id,
                                         host_thread(params), workspace_thread_id)
            message = data.get("message", "已提交追问。")
        elif name == "conversation_map_studio":
            data = studio_records(arguments)
            message = "已保存本地工作台记录。" if "data" in arguments else "已读取本地工作台记录。"
        else:
            data = layout_preferences(arguments)
            changed = any(key in arguments for key in ("value", "options", "workspace"))
            message = "已保存地图设置。" if changed and data["available"] else "已读取地图设置。"
    except NativeArchiveRequired as error:
        return {
            "content": [{"type": "text", "text": str(error)}],
            "isError": True,
            "_meta": {"nativeRequired": True},
        }
    except (ExportError, OSError, ValueError) as error:
        return {"content": [{"type": "text", "text": str(error)}], "isError": True}

    return {"content": [{"type": "text", "text": message}], "structuredContent": data}


def dispatch(executable, method, params, resource_html):
    if method == "initialize":
        requested_protocol = params.get("protocolVersion")
        if not isinstance(requested_protocol, str):
            raise ProtocolError(-32602, "缺少 MCP 协议版本。")
        protocol_version = requested_protocol if requested_protocol in PROTOCOL_VERSIONS else DEFAULT_PROTOCOL
        return {
            "protocolVersion": protocol_version,
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "conversation-map", "version": SERVER_VERSION},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return call_tool(executable, params)
    if method == "resources/list":
        return {"resources": [RESOURCE]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        uri = params.get("uri")
        if uri not in (RESOURCE_URI, LEGACY_RESOURCE_URI):
            raise ProtocolError(-32002, "找不到请求的地图界面。")
        return {"contents": [{
            "uri": uri,
            "mimeType": MIME_TYPE,
            "text": resource_html,
            "_meta": {"ui": {"prefersBorder": False, "csp": {"connectDomains": [], "resourceDomains": []}}},
        }]}
    raise ProtocolError(-32601, "未知的 MCP 方法。")


def respond(executable, line, resource_html):
    request_id = None
    try:
        try:
            request = json.loads(line)
        except (UnicodeError, ValueError, RecursionError) as error:
            raise ProtocolError(-32700, "无法解析 MCP 请求。") from error
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
            raise ProtocolError(-32600, "MCP 请求格式无效。")
        if "id" not in request:
            return None
        request_id = request["id"]
        params = request.get("params", {})
        if not isinstance(params, dict):
            raise ProtocolError(-32602, "MCP 请求参数必须是对象。")
        result = dispatch(executable, request["method"], params, resource_html)
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    except ProtocolError as error:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": error.code, "message": str(error)}}
    except (OSError, ValueError):
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32603, "message": "本地图服务无法读取所需资源。"}}


def main():
    parser = argparse.ArgumentParser(description="Yap 会话地图 MCP 服务。")
    parser.add_argument("--codex", default=os.environ.get("CONVERSATION_MAP_CODEX"))
    parser.add_argument("--message-worker", action="store_true", help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    executable = resolve_codex(arguments.codex)
    if arguments.message_worker:
        run_message_worker(executable)
        return
    # 插件更新可能清理旧版本目录。服务启动时保留同版本的界面供当前页签使用。
    resource_html = TEMPLATE.read_text(encoding="utf-8")
    for suffix in ("css", "js"):
        modules = (TEMPLATE.with_name(f"{name}.{suffix}") for name in ("studio", "learning", "trust"))
        contents = "\n".join(module.read_text(encoding="utf-8") for module in modules)
        resource_html = resource_html.replace(f"/* YAP_STUDIO_{suffix.upper()} */", contents, 1)
    for line in sys.stdin.buffer:
        response = respond(executable, line, resource_html)
        if response is not None:
            print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main()
