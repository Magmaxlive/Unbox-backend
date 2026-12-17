from django.contrib import admin

from .models import ReviewComment


@admin.register(ReviewComment)
class ReviewCommentAdmin(admin.ModelAdmin):
    list_display = ('body', 'author', 'internal', 'created_at')
    list_filter = ('internal',)
