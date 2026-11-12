"""Credential references used by desktop connections and the shared LLM adapter."""

import os
import sys
from uuid import uuid4


SERVICE = "AI News Desktop"
OWNED_PREFIX = f"keyring:{SERVICE}:byok-"
LEGACY_REFERENCE = f"keyring:{SERVICE}:llm"


def _keyring():
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring
        return WinVaultKeyring()
    import keyring
    return keyring


def _read_entry(reference: str) -> tuple[str, str]:
    _, service, user = reference.split(":", 2)
    if not service or not user:
        raise ValueError
    return service, user


def resolve_key(reference: str) -> str:
    try:
        if reference.startswith("env:"):
            key = os.environ.get(reference[4:], "")
        elif reference.startswith("keyring:"):
            key = _keyring().get_password(*_read_entry(reference)) or ""
        else:
            raise ValueError
    except Exception:
        raise ValueError("无法读取 API Key。请检查系统凭据或重新输入密钥。") from None
    if not key.strip():
        raise ValueError("未找到 API Key。请重新输入密钥。")
    return key.strip()


def save_key(key: str, reference: str | None = None) -> str:
    reference = reference or f"{OWNED_PREFIX}{uuid4().hex}"
    try:
        _keyring().set_password(*_read_entry(reference), key)
    except Exception:
        raise ValueError("无法写入系统凭据管理器。") from None
    return reference


def delete_owned_key(reference: str) -> None:
    if not (reference.startswith(OWNED_PREFIX) or reference == LEGACY_REFERENCE):
        return
    try:
        backend = _keyring()
        entry = _read_entry(reference)
        if backend.get_password(*entry) is not None:
            backend.delete_password(*entry)
    except Exception:
        raise ValueError("无法从系统凭据管理器删除密钥。") from None
