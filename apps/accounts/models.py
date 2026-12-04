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
        extra_fields.setdefault('is_super_admin', True)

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
    # Granted only in Django admin. Content rules are unaffected: they are admins.
    is_super_admin = models.BooleanField(default=False)
    admin_digest_emails = models.BooleanField(default=True)

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['name']

    objects = UserManager()

    class Meta:
        constraints = [
            # one account per addres whatever the case
            models.UniqueConstraint(Lower('email'),name='unique_user_email_ci'),
        ]

    def __str__(self):
        return self.email

    @property
    def is_approved(self):
        return self.approval_status == self.ApprovalStatus.APPROVED

    def save(self, *args, **kwargs):
        # a dashboard super admin is always an admin
        if self.is_super_admin:
            self.role = self.Role.ADMIN
        super().save(*args, **kwargs)
