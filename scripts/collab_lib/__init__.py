#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""collab 包的公开 API。"""

from __future__ import annotations

from .common import *
from .model import Collab
from .render import print_task, print_status
from .cli import (
    build_parser,
    default_root,
    _setup_stdio,
    _emit_json,
    _actor_of,
    _needs_auth,
    cmd_dispatch,
    main,
)

__all__ = [
    "Collab",
    "print_task",
    "print_status",
    "build_parser",
    "default_root",
    "cmd_dispatch",
    "main",
]
