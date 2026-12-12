"""读取产物所在的 Git 仓库和应用边界。"""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit


def git_value(directory, *arguments):
    try:
        result = subprocess.run(["git", "-C", str(directory), *arguments], capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=2,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def remote_identity(remote):
    # 本地盘符不是 SSH 主机名。
    if os.name == "nt" and re.match(r"^[A-Za-z]:[\\/]", remote):
        return None
    if "://" in remote:
        try:
            url = urlsplit(remote)
            host, path = url.hostname, url.path
            if url.port and url.port not in (22, 80, 443):
                host = f"{host}:{url.port}"
        except ValueError:
            return None
    else:
        match = re.fullmatch(r"(?:[^/@]+@)?([^/:]+):(.+)", remote)
        if not match:
            return None
        host, path = match.groups()
    path = path.strip("/").removesuffix(".git")
    if not host or not path or not re.fullmatch(r"[\w./@-]+", path):
        return None
    return host.lower() + "/" + path, path


def application_name(directory):
    manifest = directory / "package.json"
    try:
        if manifest.is_file():
            if manifest.stat().st_size <= 262144:
                try:
                    data = json.loads(manifest.read_text(encoding="utf-8-sig"))
                    name = data.get("name") if isinstance(data, dict) else None
                    if isinstance(name, str) and re.fullmatch(r"[@\w./-]{1,160}", name):
                        return name
                except ValueError:
                    pass
            return directory.name
        if any((directory / name).is_file() for name in ("go.mod", "pom.xml", "Cargo.toml", "pyproject.toml")):
            return directory.name
    except OSError:
        pass
    return None


def resolve_local(path):
    # 在触碰文件系统之前排除 UNC、设备路径和缺少盘符的路径。
    if os.name == "nt" and (not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:", path.drive)):
        return None
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if os.name == "nt" and resolved.drive.startswith("\\"):
        return None
    return resolved


def group_paths(paths):
    repositories = {}
    applications = {}
    groups = []
    for target in paths:
        path = resolve_local(Path(target))
        if path is None:
            continue
        try:
            start = path if path.is_dir() else path.parent
        except (OSError, RuntimeError):
            continue
        app = None
        for directory in (start, *start.parents):
            if directory not in applications:
                applications[directory] = application_name(directory)
            if not app and applications[directory]:
                app = (directory, applications[directory])
            if not (directory / ".git").exists():
                continue
            if directory not in repositories:
                common = git_value(directory, "rev-parse", "--git-common-dir")
                if not common:
                    repositories[directory] = None
                else:
                    remote = remote_identity(git_value(directory, "config", "--local", "--get", "remote.origin.url"))
                    common_path = resolve_local(directory / common) if not remote else None
                    identity, name = remote or (os.path.normcase(common_path or directory), directory.name)
                    repositories[directory] = {"key": sha256(identity.encode()).hexdigest(), "name": name}
            repo = repositories[directory]
            if not repo:
                continue
            group = {"target": target, "repository": repo, "relativePath": path.relative_to(directory).as_posix()}
            if app:
                app_dir, name = app
                relative_app = app_dir.relative_to(directory).as_posix()
                group["application"] = {"key": relative_app.lower() if os.name == "nt" else relative_app, "name": name}
            groups.append(group)
            break
        else:
            if app:
                app_dir, name = app
                groups.append({"target": target, "application": {"key": os.path.normcase(app_dir), "name": name}})
    return groups
