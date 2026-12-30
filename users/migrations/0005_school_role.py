from django.db import migrations, models


def school_accounts(apps, schema_editor):
    """The sign-up page used to save schools as ADMIN. Accounts without staff access are those schools."""
    User = apps.get_model('users', 'User')
    User.objects.filter(role='ADMIN', is_staff=False, is_superuser=False).update(role='SCHOOL')


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0004_engagement'),
    ]

    operations = [
        migrations.AlterField(
            model_name='user',
            name='role',
            field=models.CharField(choices=[('STUDENT', 'Student'), ('TEACHER', 'Teacher'), ('PARENT', 'Parent'), ('SCHOOL', 'School'), ('ADMIN', 'Admin')], default='STUDENT', max_length=10),
        ),
        migrations.RunPython(school_accounts, migrations.RunPython.noop),
    ]
