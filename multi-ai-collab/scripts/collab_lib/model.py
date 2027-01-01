#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""组装 Collab 类。"""

from __future__ import annotations

from .store import StoreMixin
from .board import BoardMixin
from .tasks import TasksMixin
from .messages import MessagesMixin
from .maintenance import MaintenanceMixin
from .automation import AutomationMixin
from .flow import FlowMixin
from .selftest import SelfTestMixin


class Collab(
    StoreMixin,
    BoardMixin,
    TasksMixin,
    MessagesMixin,
    MaintenanceMixin,
    AutomationMixin,
    FlowMixin,
    SelfTestMixin,
):
    """多 AI 协作的核心服务对象。"""
