from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from .models import *
from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone

class LoginSerializer(TokenObtainPairSerializer):
    username_field = User.USERNAME_FIELD


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id','email','name','role']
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