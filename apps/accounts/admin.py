
from django import forms
from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin

from .guards import (
    LAST_SUPER_ADMIN_MESSAGE,
    is_active_super_admin,
    other_active_super_admins_exist,
)
from .models import User


class UserAdminForm(forms.ModelForm):
    class Meta:
        model = User
        fields = "__all__"

    def clean(self):
        cleaned_data = super().clean()
        user = self.instance

        if not user.pk:
            return cleaned_data

        was_super_admin = is_active_super_admin(
            is_superuser=user.is_superuser,
            is_staff=user.is_staff,
            is_active=user.is_active,
            role=user.role,
        )

        still_super_admin = is_active_super_admin(
            is_superuser=cleaned_data.get("is_superuser", user.is_superuser),
            is_staff=cleaned_data.get("is_staff", user.is_staff),
            is_active=cleaned_data.get("is_active", user.is_active),
            role=cleaned_data.get("role", user.role),
        )

        if (
            was_super_admin
            and not still_super_admin
            and not other_active_super_admins_exist(user)
        ):
            raise forms.ValidationError(LAST_SUPER_ADMIN_MESSAGE)

        return cleaned_data


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    ordering = ("email",)

    list_display = (
        "email",
        "name",
        "role",
        "is_staff",
        "is_active",
        "approval_status",
        "email_verified",
    )

    search_fields = ("email", "name")

    list_filter = (
        "role",
        "approval_status",
        "email_verified",
        "is_active",
    )

    form = UserAdminForm

    fieldsets = (
        ('Account', {'fields': ('email', 'name', 'role',)}),
        ('Super admin', {
            'fields': ('is_superuser',),
            'description': 'Ticking Superuser gives Django admin access and the Admin role. '
                           'Only active, approved accounts can be made super admins.',
        }),
        ('Status', {'fields': (
            'is_active', 'approval_status', 'approved_by', 'approved_at',
            'email_verified', 'agreed_to_guidelines_at',
        )}),
        # ('Email settings', {'fields': ('email_notifications', 'admin_digest_emails')}),
        ('Dates', {'fields': ('last_login', 'date_joined')}),
    )

    readonly_fields = (
        'email','name',
        'approved_by', 'approved_at',
        'email_verified', 'agreed_to_guidelines_at',
        'last_login', 'date_joined',
    )

    def has_add_permission(self, request):
        # users are added from the dashboard (Invite user), which emails a set-password link
        return False

    def _is_last_super_admin(self, user):
        return (
            is_active_super_admin(
                is_superuser=user.is_superuser,
                is_staff=user.is_staff,
                is_active=user.is_active,
                role=user.role,
            )
            and not other_active_super_admins_exist(user)
        )

    def has_delete_permission(self, request, obj=None):
        if obj is not None and self._is_last_super_admin(obj):
            return False

        return super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        remaining = User.objects.filter(
            is_superuser=True,
            is_staff=True,
            is_active=True,
            role=User.Role.ADMIN,
        ).exclude(pk__in=queryset.values("pk"))

        if queryset.filter(is_superuser=True).exists() and not remaining.exists():
            self.message_user(
                request,
                LAST_SUPER_ADMIN_MESSAGE,
                level=messages.ERROR,
            )
            return

        super().delete_queryset(request, queryset)
