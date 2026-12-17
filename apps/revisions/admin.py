from django.contrib import admin

from .models import Revision


@admin.register(Revision)
class RevisionAdmin(admin.ModelAdmin):
    list_display = ('title', 'status', 'author', 'submitted_at', 'reviewed_at')
    list_filter = ('status',)
    raw_id_fields = ('blog', 'video', 'author', 'category', 'image', 'media_asset', 'reviewed_by')
