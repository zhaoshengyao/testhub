from django.apps import AppConfig


class MockServerConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.mock_server'
    verbose_name = 'Mock服务'
