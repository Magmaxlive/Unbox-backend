from django.contrib import admin
from .models import Blog
from unfold.admin import ModelAdmin   # was: from django.contrib.admin import ModelAdmin

# Register your models here.
@admin.register(Blog)
class BlogAdmin(ModelAdmin):
    list_display = ['id', 'title', 'status', 'contributor']
    search_fields = ['content_title', 'note']
    ordering = ['-created_at']