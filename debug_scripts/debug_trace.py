import os
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()

import logging
logging.basicConfig(level=logging.DEBUG)

# Patch before anything else
import sys
import traceback

original_execute_method = None

def debug_execute(self, request, pk=None):
    import logging
    logger = logging.getLogger(__name__)
    logger.error(f"!!! VIEW METHOD EXECUTED !!! pk={pk}")
    logger.error(f"!!! self={type(self)}")
    logger.error(f"!!! request.path={request.path}")
    
    # Print stack trace
    for line in traceback.format_stack():
        logger.error(line.strip())
    
    return original_execute_method(self, request, pk)

# Apply patch
from apps.api_testing import views as api_testing_views
original_execute_method = api_testing_views.ApiRequestViewSet.execute
api_testing_views.ApiRequestViewSet.execute = debug_execute

from django.test import Client
from django.contrib.auth import get_user_model
import json

User = get_user_model()
user = User.objects.get(username='admin')

client = Client()
client.force_login(user)

url = '/api/api-testing/requests/152/execute/'
print("Making request to:", url)
response = client.post(url, content_type='application/json')
print('Status:', response.status_code)
print(response.content.decode()[:1000])
