from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import User

@admin.register(User)
class CustomUserAdmin(UserAdmin):
    ordering = ('email',)
    list_display = ('email', 'name', 'role', 'is_staff', 'is_active','approval_status','email_verified','is_active')
    search_fields = ('email', 'name')
    list_filter = ('role','approval_status','email_verified','is_active')

    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Personal info', {'fields': ('name', 'role')}),
        ('Permissions', {
            'fields': (
                'is_superuser',
                'is_active',
                'is_staff',
                'email_notifications',
                'approval_status',
                'groups',
                'user_permissions',
               
            )
        }),
        ('Important dates', {'fields': ('last_login', 'date_joined')}),
    )

    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('email', 'name', 'role', 'password1', 'password2'),
        }),
    )

    filter_horizontal = ('groups', 'user_permissions')