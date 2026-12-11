from django.contrib import admin
from unfold.admin import ModelAdmin   # was: from django.contrib.admin import ModelAdmin
from .models import Video

# Register your models here.
@admin.register(Video)
class VideoAdmin(ModelAdmin):
    list_display = ['id', 'title', 'status', 'contributor']
    ordering = ['-created_at']