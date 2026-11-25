"""User-local API token storage and environment helpers for the GUI."""
from __future__ import annotations
import json
import os
import pathlib
from modules.provider_selection import PROVIDERS, get_provider_config
DEFAULT_TOKEN_STORE_PATH = pathlib.Path.home() / ".shai" / "tokens.json"

def get_token_env_specs() -> list[tuple[str, list[str]]]:
    """Return ordered (env_var, [providers]) pairs for all configured providers."""
    grouped: dict[str, list[str]] = {}
    for provider in PROVIDERS:
        env_name = get_provider_config(provider).get("key_env")
        if not env_name:
            continue
        grouped.setdefault(env_name, []).append(provider)
    return list(grouped.items())


def apply_token_env_vars(tokens: dict[str, str]) -> list[str]:
    """Apply token values to os.environ; empty values clear the variable.

    Returns the list of environment variable names that are currently set.
    """
    updated: list[str] = []
    for env_name, raw_value in tokens.items():
        value = (raw_value or "").strip()
        if value:
            os.environ[env_name] = value
            updated.append(env_name)
        else:
            os.environ.pop(env_name, None)
    return updated


def persist_windows_user_env_vars(tokens: dict[str, str]) -> None:
    """Persist non-empty token values to HKCU\\Environment on Windows."""
    if os.name != "nt":
        return
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_SET_VALUE
    ) as key:
        for env_name, raw_value in tokens.items():
            value = (raw_value or "").strip()
            if value:
                winreg.SetValueEx(key, env_name, 0, winreg.REG_SZ, value)
            else:
                try:
                    winreg.DeleteValue(key, env_name)
                except FileNotFoundError:
                    pass


def save_token_store(
    tokens: dict[str, str], path: pathlib.Path | None = None
) -> pathlib.Path:
    """Persist non-empty API tokens to user-local ~/.shai/tokens.json."""
    target = path or DEFAULT_TOKEN_STORE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    cleaned = {
        str(k): str(v).strip()
        for k, v in tokens.items()
        if str(v or "").strip()
    }
    target.write_text(json.dumps(cleaned, indent=2), encoding="utf-8")
    return target


def load_windows_user_env_vars(env_names: list[str] | None = None) -> list[str]:
    """Load configured provider token env vars from HKCU\\Environment if unset."""
    if os.name != "nt":
        return []
    import winreg

    targets = env_names if env_names is not None else [name for name, _ in get_token_env_specs()]
    loaded: list[str] = []
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_READ
        ) as key:
            for env_name in targets:
                if os.environ.get(env_name):
                    continue
                try:
                    value, _ = winreg.QueryValueEx(key, env_name)
                except FileNotFoundError:
                    continue
                cleaned = str(value or "").strip()
                if cleaned:
                    os.environ[env_name] = cleaned
                    loaded.append(env_name)
    except OSError:
        return loaded
    return loaded


def load_saved_tokens_into_env(path: pathlib.Path | None = None) -> list[str]:
    """Load saved tokens from ~/.shai/tokens.json and Windows user env into os.environ."""
    loaded: list[str] = []
    target = path or DEFAULT_TOKEN_STORE_PATH
    if target.is_file():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            for env_name, raw_value in data.items():
                value = str(raw_value or "").strip()
                if value and not os.environ.get(env_name):
                    os.environ[env_name] = value
                    loaded.append(env_name)

    for env_name in load_windows_user_env_vars():
        if env_name not in loaded:
            loaded.append(env_name)
    return loaded
