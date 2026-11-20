import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def wipe_legacy_agents(apps, schema_editor):
    # Session-digest credentials no longer authenticate; every legacy agent must re-pair.
    apps.get_model('recharge', 'BrowserAgent').objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ('recharge', '0014_redemption_session_regions'),
    ]

    operations = [
        migrations.RunPython(wipe_legacy_agents, migrations.RunPython.noop),
        migrations.RemoveField(model_name='browseragent', name='session_digest'),
        migrations.AddField(
            model_name='browseragent',
            name='token_hash',
            field=models.CharField(max_length=64, unique=True),
        ),
        migrations.CreateModel(
            name='BrowserPairing',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('code', models.CharField(max_length=6)),
                ('token_encrypted', models.CharField(blank=True, max_length=512)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('expires_at', models.DateTimeField()),
                ('approved_at', models.DateTimeField(blank=True, null=True)),
                ('delivered_at', models.DateTimeField(blank=True, null=True)),
                ('operator', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
