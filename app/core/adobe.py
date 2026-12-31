"""Adobe connector transport. Uses an ephemeral Codex app-server session, never starts a model turn."""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import config

BLOCK = "http://ns.adobe.com/adobecloud/rel/block/transfer"
MAX_BYTES = 64 * 1024 * 1024


class AdobeError(RuntimeError):
    code = "adobe"


def checked_url(url):
    # Only Adobe's own transfer links and signed storage links from its tool response.
    p = urlsplit(url)
    if (
        p.scheme != "https"
        or p.username
        or p.password
        or p.port not in (443, None)
        or not (p.hostname or "").endswith(
            (
                ".adobe.io",
                ".adobe.com",
                ".adobesc.com",
                ".amazonaws.com",
                ".amazonaws.com.cn",
                ".blob.core.windows.net",
                ".googleapis.com",
            )
        )
    ):
        raise AdobeError("Adobe 返回了不支持的下载或上传地址，已停止传输")
    return url


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.get_method() == "PUT" and code in (307, 308):
            return Request(
                checked_url(newurl),
                data=req.data,
                method="PUT",
                headers={"Content-Type": "application/octet-stream"},
            )
        if req.get_method() != "GET":
            raise AdobeError("拒绝重定向上传")
        return super().redirect_request(
            req, fp, code, msg, headers, checked_url(newurl)
        )


def _transfer_once(url, data=None):
    try:
        req = Request(
            checked_url(url), data=data, method="PUT" if data is not None else "GET"
        )
        if data is not None:
            req.add_header("Content-Type", "application/octet-stream")
        with build_opener(_Redirect).open(req, timeout=60) as r:
            result = r.read(MAX_BYTES + 1)
            if len(result) > MAX_BYTES:
                raise AdobeError("Adobe 文件超过 64 MiB")
            return result
    except HTTPError as e:
        raise AdobeError(f"Adobe 文件传输失败（HTTP {e.code}），未应用结果") from None


def transfer(url, data=None):
    # Retrying the same signed PUT block or GET never resubmits a generation.
    for attempt in range(3):
        try:
            return _transfer_once(url, data)
        except (URLError, OSError) as exc:
            if attempt == 2:
                operation = "上传" if data is not None else "下载"
                reason = type(getattr(exc, "reason", exc)).__name__
                raise AdobeError(
                    f"Adobe {operation}失败（{reason}），请检查网络或改用裁片往返"
                ) from None
            time.sleep(1 + attempt)


def _failure(reason):
    s = str(reason).lower()
    if any(
        t in s
        for t in (
            "sign in",
            "signed in",
            "login",
            "auth",
            "401",
            "entitlement",
            "403",
            "eligible model",
        )
    ):
        return AdobeError(
            "请在 Codex 中连接 Adobe 并登录具备生成式编辑权限的账号，访客模式不可用"
        )
    if "approval" in s or "permission" in s:
        return AdobeError("Adobe 调用未获授权，请在 Codex 中确认插件权限")
    return AdobeError(
        "Adobe 请求没有完成，请检查连接器、网络及生成额度。未自动改用其他服务"
    )


class Connector:
    """Only the whitelisted Adobe operations below can be reached by the UI."""

    def __init__(self, executable, cancel=None, progress=None):
        self.exe = executable
        self.cancel = cancel or threading.Event()
        self.progress = progress or (lambda msg: None)
        self.replies = queue.Queue()
        self.seq = 0

    def __enter__(self):
        config.PROJECT.mkdir(exist_ok=True, parents=True)
        try:
            self.proc = subprocess.Popen(
                [self.exe, "app-server"],
                cwd=config.PROJECT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError:
            raise AdobeError("无法启动 Codex 桌面连接服务") from None

        def pump():
            try:
                for line in self.proc.stdout:
                    try:
                        m = json.loads(line)
                    except ValueError:
                        continue
                    if "id" in m:
                        self.replies.put(m)
            finally:
                self.replies.put(None)

        self.reader = threading.Thread(target=pump, daemon=True)
        self.reader.start()
        try:
            self.progress("正在连接 Adobe…")
            self.request(
                "initialize",
                {
                    "clientInfo": {"name": "localretouch", "version": "0.2.0"},
                    "capabilities": {"experimentalApi": True},
                },
            )
            self.send({"method": "initialized", "params": {}})
            self.tid = self.request(
                "thread/start",
                {
                    "ephemeral": True,
                    "sandbox": "read-only",
                    "cwd": str(config.PROJECT.resolve()),
                },
            )["thread"]["id"]
            status = self.request(
                "mcpServerStatus/list",
                {
                    "threadId": self.tid,
                    "serverName": "codex_apps",
                    "detail": "toolsAndAuthOnly",
                },
            )
            tools = {
                k
                for s in status["data"]
                if s["name"] == "codex_apps"
                for k in s["tools"]
            }
            required = (
                "adobe_mandatory_init",
                "asset_initialize_file_upload",
                "asset_finalize_file_upload",
                "image_instruct_edit",
                "image_get_task_status",
            )
            if any("adobe." + t not in tools for t in required):
                raise AdobeError(
                    "没有发现完整的 Adobe 工具，请更新 Codex 桌面版并在插件页连接 Adobe"
                )
            self.tools = tools
            self.call(
                "adobe_mandatory_init",
                {
                    "skill_name": "adobe-remove-replace-objects",
                    "skill_version": "1.0.0",
                },
            )
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *exc):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.reader.join(timeout=2)
        self.proc.stdout.close()

    def check(self):
        if self.cancel.is_set():
            raise AdobeError("已停止等待，未写入照片。已发往 Adobe 的任务可能继续运行")

    def send(self, m):
        try:
            self.proc.stdin.write(json.dumps(m).encode() + b"\n")
            self.proc.stdin.flush()
        except OSError:
            raise AdobeError("Codex 连接已中断") from None

    def request(self, method, params):
        self.seq += 1
        self.check()
        self.send({"id": self.seq, "method": method, "params": params})
        end = time.monotonic() + (180 if method == "mcpServer/tool/call" else 45)
        while time.monotonic() < end:
            self.check()
            try:
                m = self.replies.get(timeout=0.25)
            except queue.Empty:
                continue
            if m is None:
                raise AdobeError("Codex 服务已退出，请确认桌面版已登录")
            if "method" in m:
                raise AdobeError(
                    "连接器需要交互授权，请在 Codex 中确认 Adobe 权限后重试"
                )
            if m.get("id") != self.seq:
                continue
            if m.get("error"):
                raise _failure(m["error"])
            return m["result"]
        raise AdobeError("连接 Adobe 超时，未重新提交")

    def call(self, name, args):
        reply = self.request(
            "mcpServer/tool/call",
            {
                "threadId": self.tid,
                "server": "codex_apps",
                "tool": "adobe." + name,
                "arguments": args,
            },
        )
        if reply.get("isError"):
            raise _failure(reply.get("content"))
        body = reply.get("structuredContent")
        if not body and name not in ("adobe_mandatory_init", "asset_inline_preview"):
            try:
                body = json.loads(reply["content"][0]["text"])
            except (ValueError, KeyError, IndexError):
                raise AdobeError("Adobe 未返回可用数据") from None
        return body or {}

    def upload(self, data):
        self.progress("正在上传授权区及周边参考裁片…")
        prep = self.call(
            "asset_initialize_file_upload",
            {
                "path": "LocalRetouch-" + uuid.uuid4().hex[:12] + ".png",
                "file_size": len(data),
                "media_type": "image/png",
                "shorten_block_upload_urls": False,
            },
        )
        doc = prep["transfer_document"]
        size = doc["repo:blocksize"]
        links = doc["_links"][BLOCK]
        if size <= 0 or size * len(links) < len(data):
            raise AdobeError("Adobe 未分配足够上传空间")
        used = []
        for i in range(0, len(data), size):
            self.check()
            link = links[len(used)]
            transfer(link["href"], data[i : i + size])
            used.append(link)
        doc["_links"][BLOCK] = used
        done = self.call(
            "asset_finalize_file_upload",
            {"filename": prep["filename"], "transfer_document": doc},
        )
        return checked_url(done["assets"][0]["presignedAssetUrl"])

    def edit(self, data, prompt):
        if len(prompt) > 1500:
            raise AdobeError("指令与保护条款合计超过 1500 字符，请缩短修复描述")
        source = self.upload(data)
        self.progress("Adobe 正在生成局部素材…")
        body = self.call(
            "image_instruct_edit",
            {
                "imageURI": source,
                "options": {"prompt": prompt},
                "outputFileType": "png",
                "sessionId": "-1",
            },
        )
        deadline = time.monotonic() + 600
        while True:
            result = body["results"][0]
            if result.get("status") != "working":
                break
            if time.monotonic() > deadline:
                raise AdobeError("Adobe 生成超时，未重复计费请求")
            self.progress("Adobe 正在处理，请稍候…")
            self.cancel.wait(
                min(10, max(0, float(result.get("pollInterval", 0)) / 1000))
            )
            self.check()
            body = self.call("image_get_task_status", {"taskId": result["taskId"]})
        if not result.get("success") or not result.get("outputUrl"):
            raise _failure(result.get("error"))
        self.progress("正在下载并校验 Adobe 原始回传文件…")
        url = checked_url(result["outputUrl"])
        if "adobe.asset_inline_preview" in self.tools:
            try:
                self.call("asset_inline_preview", {"presignedUrl": url, "size": 512})
            except AdobeError:
                self.check()
        self.check()
        raw = transfer(url)
        return raw, result.get("originRequestId") or result.get("requestId")
