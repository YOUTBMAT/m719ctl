# SPDX-License-Identifier: GPL-3.0-or-later
"""Persistência simples de configuração do usuário em ~/.config/m719ctl/config.json."""
from __future__ import annotations

import json
import os
from typing import Optional

DEFAULT_CONFIG = {
    "show_in_top_bar": True,
}


def config_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    return os.path.join(base, "m719ctl", "config.json")


def load_config(path: Optional[str] = None) -> dict:
    p = path or config_path()
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update(data)
    except (OSError, json.JSONDecodeError):
        pass
    return cfg


def save_config(cfg: dict, path: Optional[str] = None) -> None:
    p = path or config_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, p)
