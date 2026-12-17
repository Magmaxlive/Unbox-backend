from django.contrib import admin

from .models import ReviewReasonTemplate


@admin.register(ReviewReasonTemplate)
class ReviewReasonTemplateAdmin(admin.ModelAdmin):
    list_display = ('title', 'is_active', 'order', 'updated_at')
    list_filter = ('is_active',)
