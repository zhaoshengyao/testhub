import os
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()

# Set up logging first
import logging
logging.basicConfig(level=logging.DEBUG, format='%(name)s - %(levelname)s - %(message)s')

from django.test import Client
from django.contrib.auth import get_user_model
import json
import sys

# Patch the viewset's execute method
from apps.api_testing.views import ApiRequestViewSet

original_execute = ApiRequestViewSet.execute

def patched_execute(self, request, pk=None):
    import logging
    logger = logging.getLogger(__name__)
    logger.error(f"PATCHED execute called! pk={pk}")
    return original_execute(self, request, pk)

ApiRequestViewSet.execute = patched_execute

# Now try the request
User = get_user_model()
user = User.objects.get(username='admin')

client = Client()
client.force_login(user)

url = '/api/api-testing/requests/152/execute/'
print("Making request to:", url)
response = client.post(url, content_type='application/json')
print('Status:', response.status_code)
print(json.dumps(json.loads(response.content), indent=2, ensure_ascii=False))
