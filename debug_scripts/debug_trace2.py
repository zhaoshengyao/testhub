import os
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()

import logging
import traceback
logging.basicConfig(level=logging.ERROR)

# Monkey patch TestExecution.objects.create to trace the call
from apps.api_testing import models

original_create = models.TestExecution.objects.create

def traced_create(*args, **kwargs):
    print(f"TRACE: TestExecution.objects.create called!")
    print(f"  args: {args}")
    print(f"  kwargs: {kwargs}")
    for line in traceback.format_stack():
        print(f"  {line.strip()}")
    return original_create(*args, **kwargs)

models.TestExecution.objects.create = staticmethod(traced_create)

# Also patch the manager's create
models.TestExecution.objects = models.TestExecution.objects.db_manager(None)
original_manager_create = models.TestExecution.objects.create

def manager_traced_create(self, *args, **kwargs):
    print(f"TRACE (manager): TestExecution.objects.create called!")
    print(f"  self: {self}")
    print(f"  args: {args}")
    print(f"  kwargs: {kwargs}")
    for line in traceback.format_stack():
        print(f"  {line.strip()}")
    return original_manager_create(*args, **kwargs)

# Apply patch
from django.db import models as django_models
class PatchedManager(django_models.Manager):
    def create(self, *args, **kwargs):
        print(f"TRACE (patched manager): TestExecution.objects.create called!")
        print(f"  self: {self}")
        print(f"  args: {args}")
        print(f"  kwargs: {kwargs}")
        for line in traceback.format_stack()[-10:]:
            print(f"  {line.strip()}")
        return original_manager_create(*args, **kwargs)

# Actually, let's just patch directly
from apps.api_testing.models import TestExecution
original_test_execution_create = TestExecution.objects.create

def test_execution_traced_create(self, *args, **kwargs):
    print(f"TRACE: >>> TestExecution.objects.create called! <<<")
    print(f"  self: {self}")
    print(f"  args: {args}")
    print(f"  kwargs keys: {kwargs.keys()}")
    if 'test_suite' in kwargs:
        print(f"  test_suite: {kwargs['test_suite']} (type: {type(kwargs['test_suite'])})")
    print("  Stack trace:")
    for line in traceback.format_stack()[-15:]:
        print(f"    {line.strip()}")
    return original_test_execution_create(*args, **kwargs)

TestExecution.objects.create = test_execution_traced_create

# Now make the request
from django.test import Client
from django.contrib.auth import get_user_model
import json

User = get_user_model()
user = User.objects.get(username='admin')

client = Client()
client.force_login(user)

url = '/api/api-testing/requests/152/execute/'
print(f"\n\n=== Making request to {url} ===\n")
response = client.post(url, content_type='application/json')
print(f"\n=== Response: {response.status_code} ===")
print(response.content.decode())
