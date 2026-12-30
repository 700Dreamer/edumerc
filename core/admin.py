from django.contrib import admin
from django.utils import timezone
from django.utils.html import format_html

from .models import JobRun


@admin.register(JobRun)
class JobRunAdmin(admin.ModelAdmin):
    list_display = ('name', 'state', 'last_finished_at', 'last_result', 'runs', 'failures', 'last_failed_at')
    readonly_fields = [f.name for f in JobRun._meta.fields]
    search_fields = ('name',)

    @admin.display(description='Last run')
    def state(self, obj):
        if not obj.last_finished_at:
            return 'Never finished'
        ago = timezone.now() - obj.last_finished_at
        minutes = int(ago.total_seconds() // 60)
        when = f'{minutes} min ago' if minutes < 120 else f'{minutes // 60} h ago'
        colour = '#15803d' if obj.last_ok else '#b91c1c'
        return format_html('<strong style="color:{}">{}</strong> · {}', colour, 'OK' if obj.last_ok else 'Failed', when)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# The admin home page shows the shop dashboard above the app list.
admin.site.index_template = 'admin/edumerc_index.html'
admin.site.site_header = 'EduMerc admin'
admin.site.site_title = 'EduMerc admin'
admin.site.index_title = 'Dashboard'
