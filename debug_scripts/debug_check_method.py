import os
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()

import apps.api_testing.views as views_module

# Get the methods
api_execute = views_module.ApiRequestViewSet.execute
suite_execute = views_module.TestSuiteViewSet.execute

print(f"ApiRequestViewSet.execute: {api_execute}")
print(f"TestSuiteViewSet.execute: {suite_execute}")
print(f"Are they the same? {api_execute == suite_execute}")

# Let's also check their source code locations
import inspect
print(f"\nApiRequestViewSet.execute source file: {inspect.getfile(api_execute)}")
print(f"TestSuiteViewSet.execute source file: {inspect.getfile(suite_execute)}")
