# -*- coding: utf-8 -*-
"""把 ``projects.ProjectEnvironment`` 适配成 ``api_testing`` 期望的 environment 鸭子类型。

为什么需要：``ExecutionContext.from_environment`` 只读 ``.variables``；
而接口测试模块把 base_url 放在 variables 里，项目模块把它放在独立字段
（``ProjectEnvironment.base_url``）。不补这一步，所有相对路径接口都不会拼 base_url，
会**静默请求到错误地址**。

原先这份适配器只存在于安全模块（``security_testing.services._EnvShim``）；性能模块也要用
同一个适配，故上提到 core 共用 —— 同一语义不要有两份实现。
"""
from __future__ import annotations


class ProjectEnvironmentShim:
    """只依赖鸭子类型：不继承、不注册、不写库。"""

    def __init__(self, env):
        self.variables = {**(getattr(env, 'variables', None) or {}),
                          'base_url': getattr(env, 'base_url', None)}
