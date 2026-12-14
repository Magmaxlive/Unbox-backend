from django.db import models
from django.contrib.auth.models import AbstractUser,BaseUserManager
import uuid
from django.db.models.functions import Lower

class UserManager(BaseUserManager):
    def normalize_email(cls, email):
        return super().normalize_email(email).lower()

    
    def create_user(self,email,password=None,**extra_fields):
        if not email:
            raise ValueError('Email is required')

        email = self.normalize_email(email)

        user = self.model(email=email,**extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self,email,password=None,**extra_fields):
        extra_fields.setdefault('is_staff',True)
        extra_fields.setdefault('is_superuser',True)
        extra_fields.setdefault('role',User.Role.ADMIN)
        extra_fields.setdefault('email_verified',True)
        

        if extra_fields.get('is_staff') is not True:
            raise ValueError('Superuser must have is_staff=True')

        if extra_fields.get('is_superuser') is not True:
            raise ValueError('Superuser must have is_superuser=True')

        return self.create_user(email,password,**extra_fields)

    def get_by_natural_key(self, username):
        # log in reagrdless of the case typed
        return self.get(**{f'{self.model.USERNAME_FIELD}__iexact':username})


class User(AbstractUser):
    class Role(models.TextChoices):
        ADMIN = 'admin','Admin'
        CONTRIBUTOR = 'contributor','Contributor'

    class ApprovalStatus(models.TextChoices):
        PENDING = 'pending','Pending approval',
        APPROVED = 'approved','Approved' 

    ABOUT_MAX_LENGTH = 500

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    username = None

    email = models.EmailField(unique=True)
    name = models.CharField(max_length=150)
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.CONTRIBUTOR
    )

    # sign up and approval
    # admin created and exisiting are appproved . self registered start pending.
    approval_status = models.CharField(
        max_length=20,
        choices=ApprovalStatus.choices,
        default=ApprovalStatus.APPROVED,
    )
    email_verified = models.BooleanField(default=False)
    about = models.TextField(max_length=ABOUT_MAX_LENGTH,blank=True)
    agreed_to_guidelines_at = models.DateTimeField(null=True,blank=True)
    approved_by = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_users',
    )
    approved_at = models.DateTimeField(null=True,blank=True)
    email_notifications = models.BooleanField(default=True)
    admin_digest_emails = models.BooleanField(default=True)
    tour_version_seen = models.PositiveSmallIntegerField(default=0)

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['name']

    objects = UserManager()

    class Meta:
        constraints = [
            # one account per addres whatever the case
            models.UniqueConstraint(Lower('email'),name='unique_user_email_ci'),
        ]

    SUPERUSER_REQUIRES_ACTIVE_MESSAGE = (
        'Only active, approved accounts can be made super admins. '
        'Activate or approve this account first.'
    )

    def _grants_superuser(self):
        """True when this save would turn Superuser on (it wasn't on before)."""
        if not self.is_superuser:
            return False
        if not self.pk:
            return True
        was = type(self).objects.filter(pk=self.pk).values_list('is_superuser', flat=True).first()
        return not was   # also True for a new user whose pk is set but isn't saved yet

    def clean(self):
        from django.core.exceptions import ValidationError
        super().clean()
        if self._grants_superuser() and not (self.is_active and self.is_approved):
            raise ValidationError({'is_superuser': self.SUPERUSER_REQUIRES_ACTIVE_MESSAGE})

    def save(self, *args, **kwargs):
        from django.core.exceptions import ValidationError
        from .guards import LAST_SUPER_ADMIN_MESSAGE, is_active_super_admin, other_active_super_admins_exist

        # backstop for code that skips clean() (shell, scripts)
        if self._grants_superuser() and not (self.is_active and self.is_approved):
            raise ValidationError(self.SUPERUSER_REQUIRES_ACTIVE_MESSAGE)

        # Superuser is the single switch: it grants Django admin access and the Admin role.
        # Unticking it removes Django admin access but keeps the role (they stay a content admin).
        self.is_staff = self.is_superuser
        if self.is_superuser:
            self.role = self.Role.ADMIN

        update_fields = kwargs.get('update_fields')
        if update_fields is not None and 'is_superuser' in update_fields:
            kwargs['update_fields'] = {*update_fields, 'is_staff', 'role'}

        if self.pk:
            before = (
                type(self).objects.filter(pk=self.pk)
                .values('is_superuser', 'is_staff', 'is_active', 'role')
                .first()
            )
            was_super_admin = before and is_active_super_admin(**before)
            still_super_admin = is_active_super_admin(
                is_superuser=self.is_superuser, is_staff=self.is_staff,
                is_active=self.is_active, role=self.role,
            )
            if was_super_admin and not still_super_admin and not other_active_super_admins_exist(self):
                raise ValidationError(LAST_SUPER_ADMIN_MESSAGE)

        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from django.db.models import ProtectedError
        from .guards import LAST_SUPER_ADMIN_MESSAGE, is_active_super_admin, other_active_super_admins_exist

        if is_active_super_admin(
            is_superuser=self.is_superuser, is_staff=self.is_staff,
            is_active=self.is_active, role=self.role,
        ) and not other_active_super_admins_exist(self):
            raise ProtectedError(LAST_SUPER_ADMIN_MESSAGE, {self})

        return super().delete(*args, **kwargs)

    def __str__(self):
        return self.email

    @property
    def is_approved(self):
        return self.approval_status == self.ApprovalStatus.APPROVED

