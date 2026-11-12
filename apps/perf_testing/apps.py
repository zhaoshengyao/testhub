# -*- coding: utf-8 -*-
from django.apps import AppConfig


class PerfTestingConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.perf_testing'
    verbose_name = '性能测试'

    def ready(self):
        try:
            import apps.perf_testing.tasks  # noqa
        except ImportError:
            pass
