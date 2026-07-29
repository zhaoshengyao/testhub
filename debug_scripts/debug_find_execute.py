import os
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
django.setup()

import logging
logging.basicConfig(level=logging.ERROR)

# Trace all execute methods in views
import apps.api_testing.views as views_module

# Get all classes in the module
for name in dir(views_module):
    obj = getattr(views_module, name)
    if isinstance(obj, type) and hasattr(obj, 'execute'):
        print(f"Found class: {name}")
        print(f"  execute method: {obj.execute}")
