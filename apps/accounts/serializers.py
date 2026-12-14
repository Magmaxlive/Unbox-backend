from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from .models import *
from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed


class LoginSerializer(TokenObtainPairSerializer):
    """
    Email + password login with clear messages for accounts that can't log in yet.
    Account-specific messages are only shown AFTER the password is correct, so the
    form can't be used to discover which emails have accounts.
    """
    username_field = User.USERNAME_FIELD

    @staticmethod
    def _blocked(message, code):
        # the dashboard reads `code` to offer the right next step (e.g. resend link)
        return AuthenticationFailed({'detail': message, 'code': code})

    def validate(self, attrs):
        email = User.objects.normalize_email(attrs.get(self.username_field, '') or '')
        password = attrs.get('password', '')

        user = User.objects.filter(email__iexact=email).first()

        if user is None:
            # run the password hasher anyway, so "no such email" takes as long as
            # "wrong password" (no timing clue about which emails exist)
            User().set_password(password)
            raise self._blocked('Incorrect email or password.', 'invalid_credentials')

        if not user.check_password(password):
            raise self._blocked('Incorrect email or password.', 'invalid_credentials')

        if not user.is_active:
            raise self._blocked(
                'This account has been deactivated. Contact the Unbox team if you think this is a mistake.',
                'account_deactivated',
            )

        if not user.is_approved:
            if not user.email_verified:
                raise self._blocked(
                    "Please confirm your email address first. We've sent you a link.",
                    'email_unverified',
                )
            raise self._blocked(
                "Your application is waiting for approval. We'll email you when it's approved.",
                'pending_approval',
            )

        refresh = self.get_token(user)
        return {'refresh': str(refresh), 'access': str(refresh.access_token)}


class UserSerializer(serializers.ModelSerializer):
    is_super_admin = serializers.BooleanField(source='is_superuser',read_only=True)
    class Meta:
        model = User
        fields = ['id','email','name','role','is_super_admin','email_notifications','admin_digest_emails','tour_version_seen']
        read_only_fields = fields


class RegisterSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True,trim_whitespace=False)
    about = serializers.CharField(max_length=User.ABOUT_MAX_LENGTH,allow_blank=True,required=False,default='')
    agree_to_guidelines = serializers.BooleanField()
    # honeypot : hidden in the form ; people leave it empty , bots fill it in
    website = serializers.CharField(allow_blank=True,required=False,default='')

    def validate_name(self,value):
        value = value.strip()
        if not value :
            raise serializers.ValidationError('Please Enter your name.')
        return value

    def validate_email(self,value):
        email = User.objects.normalize_email(value)
        existing = User.objects.filter(email__iexact=email).first()

        # an unconfirmed application can simpley signup again ( new link )
        if existing and (existing.email_verified or existing.is_approved):
            raise serializers.ValidationError(
                'An account with this email is already exists. Try loggin in , or reset your password.'
            )
        self.context['existing_user'] = existing
        return email

    def validate_agree_to_guidelines(self,value):
        if not value:
            raise serializers.ValidationError('Please agree to the contibutor guidelines to continue.')
        return value

    def validate(self, attrs):
        # Django's password rules, including "not too similar to your name or email"
        candidate = User(email=attrs['email'],name=attrs['name'])
        try:
            password_validation.validate_password(attrs['password'],user=candidate)
        except DjangoValidationError as error:
            raise serializers.ValidationError({'password': list(error.messages)})
        return attrs

    def save(self):
        data = self.validated_data
        user = self.context.get('existing_user') or User(email=data['email'])

        user.name = data['name']
        user.about = data['about'].strip()
        user.role = User.Role.CONTRIBUTOR
        user.approval_status = User.ApprovalStatus.PENDING
        user.agreed_to_guidelines_at = timezone.now()
        user.set_password(data['password'])
        user.save()
        return user


# admin serializers

class AdminUserSerializer(serializers.ModelSerializer):
    approved_by_name = serializers.CharField(source='approved_by.name',read_only=True,default=None)
    blog_count = serializers.IntegerField(read_only=True,default=0)
    video_count = serializers.IntegerField(read_only=True,default=0)
    upload_count = serializers.IntegerField(read_only=True,default=0)
    has_password = serializers.SerializerMethodField()
    is_super_admin = serializers.BooleanField(source='is_superuser',read_only=True)

    class Meta:
        model = User
        fields = [
            'id','email','name','role','is_super_admin',
            'approval_status','email_verified','is_active','has_password',
            'about','agreed_to_guidelines_at',
            'approved_by_name','approved_at',
            'date_joined','last_login','blog_count','video_count','upload_count'
        ]
        read_only_fields = fields

    def get_has_password(self,obj):
        # false invited but hasn't set a password yet
        return obj.has_usable_password()

class InviteuserSerializer(serializers.Serializer):
    role = serializers.ChoiceField(
        choices=[User.Role.CONTRIBUTOR,User.Role.ADMIN],
        default=User.Role.CONTRIBUTOR
    )
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField()

    def validate_name(self,value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Please enter a name.')
        return value

    def validate_email(self,value):
        email = User.objects.normalize_email(value)
        if User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError('An account with this email already exits.')
        return email


class DeclineSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000,allow_blank=True,required=False,default='')

# password

class NewPasswordMixin:
    """Validates `new_password` with Django's password rules for this user."""
    def check_new_password(self,password,user):
        try:
            password_validation.validate_password(password,user=user)
        except DjangoValidationError as error:
            raise serializers.ValidationError({'new_password':list(error.messages)})

class PasswordResetConfirmSerializer(NewPasswordMixin,serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True,trim_whitespace=False)

class ChangePasswordSerializer(NewPasswordMixin, serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        user = self.context['request'].user

        if not user.check_password(attrs['current_password']):
            raise serializers.ValidationError({'current_password': 'Your current password is incorrect.'})

        if attrs['current_password'] == attrs['new_password']:
            raise serializers.ValidationError({'new_password': 'Choose a password different from your current one.'})

        self.check_new_password(attrs['new_password'], user)
        return attrs

class EmailRequestSerializer(serializers.Serializer):
    """Just a valid email address (forgot password, resend confirmation)."""
    email = serializers.EmailField()

class ProfileSerializer(serializers.ModelSerializer):
    """The signed-in user's own profile: only the name is editable here."""
    class Meta:
        model = User
        fields = ['id','email','name','role','email_notifications','admin_digest_emails','tour_version_seen']
        read_only_fields = ['id','email','role']

    def validate_name(self,value):
        value = value.strip()
        if not value :
            raise serializers.ValidationError('Please enter you name.')
        return value

    def validate_tour_version_seen(self, value):
        if value > 100:
            raise serializers.ValidationError('Invalid tour version.')
        return value



class ChangeEmailSerializer(serializers.Serializer):
    new_email = serializers.EmailField()
    current_password = serializers.CharField(write_only=True,trim_whitespace=False)

    def validate(self, attrs):
        user = self.context['request'].user

        if not user.check_password(attrs['current_password']):
            raise serializers.ValidationError({'current_password':'Your current password is incorrect.'})

        new_email = User.objects.normalize_email(attrs['new_email'])
        if new_email == user.email:
            raise serializers.ValidationError({'new_email':"That's already your email."})
        if User.objects.filter(email__iexact=new_email).exists():
            raise serializers.ValidationError({'new_email':'An account with this email already exists.'})

        attrs['new_email'] = new_email
        return attrs