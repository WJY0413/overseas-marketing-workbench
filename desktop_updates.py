"""桌面端仅暂存同一运行环境可用的核心更新。激活和回退由启动器负责。"""
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile


_REPO = "WJY0413/overseas-marketing-workbench"
_RELEASES = f"https://api.github.com/repos/{_REPO}/releases?per_page=100"
_VERSION = re.compile(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?")
_DOWNLOAD_HOSTS = {
    "github.com", "api.github.com", "release-assets.githubusercontent.com",
    "objects.githubusercontent.com", "github-releases.githubusercontent.com",
}
_MIB = 1024 * 1024


class _GitHubRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # GitHub 的下载链接通常会跳转到限时资产地址。
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in _DOWNLOAD_HOSTS:
            raise ValueError("更新地址跳转至未授权的站点。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url: str, limit: int) -> bytes:
    request = Request(url, headers={"User-Agent": "BD-Workbench-Desktop"})
    with build_opener(_GitHubRedirects()).open(request, timeout=20) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("更新文件超过大小限制。")
    return data


def version_key(value: str) -> tuple[int, int, int]:
    if not _VERSION.fullmatch(value):
        raise ValueError("核心版本号无效。")
    major, minor, *patch = value.split(".")
    return int(major), int(minor), int(patch[0]) if patch else 0


@dataclass(frozen=True)
class Release:
    version: str
    sha256: str

    @property
    def url(self) -> str:
        return f"https://github.com/{_REPO}/releases/download/v{self.version}/Workbench-Core-{self.version}.zip"


def check(current: str) -> Release | None:
    installed = version_key(current)
    releases = json.loads(_fetch(_RELEASES, 8 * _MIB))
    if not isinstance(releases, list):
        raise ValueError("GitHub 版本列表无效。")
    # 标签和桌面资产名须同时匹配，跳过源码包、测试发布和 Linux 专用包。
    candidates = []
    for item in releases:
        tag = item["tag_name"]
        if item["draft"] or item["prerelease"] or not tag.startswith("v") or not _VERSION.fullmatch(tag[1:]):
            continue
        version = tag[1:]
        key = version_key(version)
        if key[0] != installed[0] or key <= installed:
            continue
        for asset in item["assets"]:
            if asset["name"] == f"Workbench-Core-{version}.zip" and asset["state"] == "uploaded":
                candidates.append((key, version, asset))
    if not candidates:
        return None
    _, version, asset = max(candidates, key=lambda record: record[0])
    digest = re.fullmatch(r"sha256:([0-9a-f]{64})", asset.get("digest") or "")
    if not digest:
        raise ValueError("GitHub 未提供有效的核心更新 SHA-256 摘要。")
    release = Release(version, digest[1])
    if asset["browser_download_url"] != release.url:
        raise ValueError("下载地址与版本不一致。")
    return release


# 限定核心文件路径，更新包无权替换启动器、解释器、用户配置或数据库。
_FILE = re.compile(
    r"VERSION|requirements\.txt|app/(?:services/)?\w+\.py|(?:app/)?templates/[\w-]+\.html|"
    r"app/static/[\w-]+\.(?:css|js|svg|png|ico)", re.ASCII
)
_DIRS = {"app/", "app/services/", "app/templates/", "app/static/", "templates/"}


def _unpack(data: bytes, root: Path) -> list[str]:
    manifest = []
    with ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 512 or sum(e.file_size for e in entries) > 64 * _MIB:
            raise ValueError("核心更新解压大小或文件数量超限。")
        seen = set()
        for entry in entries:
            name = entry.filename
            mode = stat.S_IFMT(entry.external_attr >> 16)
            expected = stat.S_IFDIR if entry.is_dir() else stat.S_IFREG
            if (name != entry.orig_filename or mode not in (0, expected) or name.lower() in seen
                    or re.search(r"/(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])\.", name, re.I)
                    or not (name in _DIRS or _FILE.fullmatch(name))):
                raise ValueError("核心更新含重复文件、非法路径或不支持的文件。")
            seen.add(name.lower())
            if entry.is_dir():
                continue
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            content = archive.read(entry)
            if path.suffix == ".py":
                compile(content, name, "exec")  # 只检查语法，不执行下载的代码。
            path.write_bytes(content)
            # 从已通过 GitHub 摘要校验的原始内容建立清单，不采信之后的本地改动。
            manifest.append(f"{hashlib.sha256(content).hexdigest()}  {name}\n")
    return manifest


def stage(release: Release, versions: Path, bundled: Path) -> Path:
    """核验后同盘提交新目录。即使版本名相同，也不信任或覆盖已有缓存。"""
    base = version_key((bundled / "VERSION").read_text(encoding="utf-8").strip())
    target = version_key(release.version)
    if target[0] != base[0] or target <= base:
        raise ValueError("此版本不适用于当前桌面程序。")
    dest = versions / release.version
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(f"更新目录已存在，请先检查该目录：{dest}")
    data = _fetch(release.url, 16 * _MIB)
    if hashlib.sha256(data).hexdigest() != release.sha256:
        raise ValueError("更新文件 SHA-256 校验失败。")
    versions.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=versions) as temp:
        root = Path(temp) / "core"
        manifest = _unpack(data, root)
        if (bundled / "app.sha256").is_file():
            (root / "app.sha256").write_text("".join(manifest), encoding="utf-8")
        # 缺少 __init__.py 会让 Python 回退到内置的旧包，导致版本与代码混用。
        for name in ("app/__init__.py", "app/main.py", "app/config.py", "app/services/__init__.py",
                     "app/templates/index.html", "app/templates/_nav.html", "app/static/styles.css"):
            if not (root / name).is_file():
                raise ValueError(f"核心更新缺少 {name}。")
        if (root / "requirements.txt").read_bytes() != (bundled / "requirements.txt").read_bytes():
            raise ValueError("新版依赖已改变，请下载安装完整桌面版。")
        marker = (root / "VERSION").read_text(encoding="utf-8").strip()
        declared = (root / "app/version.py").read_text(encoding="utf-8").strip()
        expected = f'APP_VERSION = "{release.version}"'
        if marker != release.version or declared != expected:
            raise ValueError("更新包版本与发布标签不一致。")
        root.rename(dest)
    return dest
