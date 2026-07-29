import os
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()

import logging
logging.basicConfig(level=logging.ERROR)

from django.test import Client
from django.contrib.auth import get_user_model

User = get_user_model()
user = User.objects.get(username='admin')

client = Client()
client.force_login(user)

# Use the correct URL
url = '/api/api-testing/requests/152/execute/'
print(f"Testing URL: {url}")

# Make the request
response = client.post(url, content_type='application/json')
print(f"Status code: {response.status_code}")
print(f"Response: {response.content.decode()}")
