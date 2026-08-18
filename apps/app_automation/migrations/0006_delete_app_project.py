from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('app_automation', '0005_merge_app_data'),
    ]

    operations = [
        migrations.DeleteModel(
            name='AppProject',
        ),
    ]
