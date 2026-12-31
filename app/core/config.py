"""本地配置读写。

优先级：
- API Key：环境变量 LOCALRETOUCH_API_KEY（或 OPENAI_API_KEY）> 配置文件；
  只要环境变量里有 Key，软件不会再把它落盘到 config.json。
- 中转站地址 / 模型名：环境变量 LOCALRETOUCH_BASE_URL / LOCALRETOUCH_CHAT_MODEL /
  LOCALRETOUCH_IMAGE_MODEL > 配置文件 > 默认值。

配置目录优先级：显式传入的 config_dir > 环境变量 LOCALRETOUCH_HOME > 项目运行目录。
配置文件为 UTF-8 编码的 config.json。写盘时不打印日志，避免密钥泄漏到控制台。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

CONFIG_FILENAME = "config.json"

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_CHAT_MODEL = "gpt-4o"
DEFAULT_IMAGE_MODEL = "gpt-image-1"

# 环境变量名
ENV_API_KEY = "LOCALRETOUCH_API_KEY"
ENV_API_KEY_FALLBACK = "OPENAI_API_KEY"
ENV_BASE_URL = "LOCALRETOUCH_BASE_URL"
ENV_CHAT_MODEL = "LOCALRETOUCH_CHAT_MODEL"
ENV_IMAGE_MODEL = "LOCALRETOUCH_IMAGE_MODEL"

DEFAULTS: dict[str, Any] = {
    "base_url": DEFAULT_BASE_URL,
    "api_key": "",
    "chat_model": DEFAULT_CHAT_MODEL,
    "image_model": DEFAULT_IMAGE_MODEL,
}

_STR_FIELDS = ("base_url", "api_key", "chat_model", "image_model")


def _env(name: str) -> str:
    value = os.environ.get(name)
    return value.strip() if isinstance(value, str) and value.strip() else ""


def env_api_key() -> tuple[str, str]:
    """返回 (Key, 来源环境变量名)；都没设置时返回 ("", "")。"""
    for name in (ENV_API_KEY, ENV_API_KEY_FALLBACK):
        value = _env(name)
        if value:
            return value, name
    return "", ""


def get_config_dir(config_dir: Optional[str | os.PathLike] = None) -> Path:
    """返回配置目录（不保证目录已存在）。"""
    if config_dir:
        return Path(config_dir)
    env_home = _env("LOCALRETOUCH_HOME")
    if env_home:
        return Path(env_home)
    if os.name == "nt":
        import sys
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).resolve().parent
            if base.parent.name == "dist" and (base.parent.parent / "run_app.py").is_file():
                base = base.parent.parent
            else:
                base = Path("D:/LocalRetouch")
        else:
            base = Path(__file__).resolve().parents[2]
        return (base if base.drive.upper()=="D:" else Path("D:/LocalRetouch")) / "runtime"
    return Path.home() / ".localretouch"


def config_path(config_dir: Optional[str | os.PathLike] = None) -> Path:
    """返回 config.json 的完整路径。"""
    return get_config_dir(config_dir) / CONFIG_FILENAME


def _normalize_url(value: str) -> str:
    return value.strip().rstrip("/")


def _merge_into(cfg: dict, data: Any) -> None:
    """把磁盘里的已知字段合并到 cfg 上，非法字段忽略（旧版本遗留的 mode 字段会被丢弃）。"""
    if not isinstance(data, dict):
        return
    for field in _STR_FIELDS:
        if field in data and isinstance(data[field], str):
            value = data[field]
            if field == "base_url":
                value = _normalize_url(value)
                if not value:
                    continue
            cfg[field] = value


def load_file_config(config_dir: Optional[str | os.PathLike] = None) -> dict:
    """只读取磁盘上的 config.json（不含环境变量覆盖），用于保存时避免把环境变量里的 Key 写盘。"""
    cfg = dict(DEFAULTS)
    path = config_path(config_dir)
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        _merge_into(cfg, data)
    except (OSError, ValueError, TypeError):
        pass
    cfg["base_url"] = _normalize_url(cfg.get("base_url") or "") or DEFAULT_BASE_URL
    return cfg


def load_config(config_dir: Optional[str | os.PathLike] = None) -> dict:
    """读取完整运行配置（含 api_key，仅供后端内部使用）：磁盘配置 + 环境变量覆盖。"""
    cfg = load_file_config(config_dir)

    key, key_env = env_api_key()
    if key:
        cfg["api_key"] = key
        cfg["_key_source"] = "env"
        cfg["_env_key"] = key_env
    elif str(cfg.get("api_key") or "").strip():
        cfg["_key_source"] = "config"
        cfg["_env_key"] = ""
    else:
        cfg["_key_source"] = "none"
        cfg["_env_key"] = ""

    base_url = _env(ENV_BASE_URL)
    if base_url:
        cfg["base_url"] = _normalize_url(base_url) or DEFAULT_BASE_URL
    chat_model = _env(ENV_CHAT_MODEL)
    if chat_model:
        cfg["chat_model"] = chat_model
    image_model = _env(ENV_IMAGE_MODEL)
    if image_model:
        cfg["image_model"] = image_model
    return cfg


def safe_config(cfg: dict) -> dict:
    """返回给前端的配置视图，绝不包含 api_key；key_source/env_key 告诉前端 Key 来自环境变量还是本地配置。"""
    has_key = bool(str(cfg.get("api_key") or "").strip())
    source = cfg.get("_key_source") or ("config" if has_key else "none")
    return {
        "base_url": cfg.get("base_url") or DEFAULT_BASE_URL,
        "chat_model": cfg.get("chat_model") or DEFAULT_CHAT_MODEL,
        "image_model": cfg.get("image_model") or DEFAULT_IMAGE_MODEL,
        "has_key": has_key,
        "key_source": source,
        "env_key": cfg.get("_env_key") or "",
    }


def save_config(patch: dict, config_dir: Optional[str | os.PathLike] = None) -> dict:
    """合并保存配置补丁到磁盘并返回 safe_config（含环境变量视图）。

    约定：
    - api_key 为空串或 None 表示保持原值；
    - 若当前 Key 由环境变量提供，忽略补丁里的 api_key，且不会把环境变量里的 Key 写入磁盘；
    - base_url 去掉尾部斜杠；空串视为未修改；
    - 其余空字符串字段同样视为未修改；
    - 写入过程不打印任何日志。
    """
    cfg = load_file_config(config_dir)
    env_key, _ = env_api_key()
    if isinstance(patch, dict):
        for field in _STR_FIELDS:
            if field not in patch:
                continue
            value = patch[field]
            if value is None or not isinstance(value, str):
                continue
            if field == "base_url":
                value = _normalize_url(value)
            if field == "api_key":
                if value == "" or env_key:
                    continue
            elif value == "":
                continue
            cfg[field] = value
    cfg["base_url"] = _normalize_url(cfg.get("base_url") or "") or DEFAULT_BASE_URL
    path = config_path(config_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass
    return safe_config(load_config(config_dir))
