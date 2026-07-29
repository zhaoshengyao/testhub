import os
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()

import logging
logging.basicConfig(level=logging.DEBUG)

from django.test import Client
from django.contrib.auth import get_user_model
import json

User = get_user_model()
user = User.objects.get(username='admin')

client = Client()
client.force_login(user)

url = '/api/api-testing/requests/152/execute/'
response = client.post(url, content_type='application/json')
print('Status:', response.status_code)
print(json.dumps(json.loads(response.content), indent=2, ensure_ascii=False))
