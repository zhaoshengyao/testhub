import os
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()

import apps.api_testing.views as views_module

api_execute = views_module.ApiRequestViewSet.execute
suite_execute = views_module.TestSuiteViewSet.execute

print("ApiRequestViewSet.execute:", api_execute)
print("TestSuiteViewSet.execute:", suite_execute)
print("Are they the same?", api_execute == suite_execute)

import inspect
print("\nApiRequestViewSet.execute source file:", inspect.getfile(api_execute))
print("TestSuiteViewSet.execute source file:", inspect.getfile(suite_execute))
