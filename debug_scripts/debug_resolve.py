import os
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()

from django.urls import resolve

# Try to resolve the URL
match = resolve('/api/api-testing/requests/152/execute/')
print(f"Resolved to: {match.func}")
print(f"URL name: {match.url_name}")
