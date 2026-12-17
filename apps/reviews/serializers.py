from django.db.models import Max
from rest_framework import serializers

from .models import ReviewReasonTemplate


class ReviewReasonTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReviewReasonTemplate
        fields = ['id', 'title', 'text', 'is_active', 'order', 'created_at', 'updated_at']
        # the order changes through the reorder endpoint, so the whole list stays consistent
        read_only_fields = ['id', 'order', 'created_at', 'updated_at']

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Add a short title.')
        return value

    def validate_text(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Add the reason text.')
        return value

    def create(self, validated_data):
        # new ones go to the end of the list
        last = ReviewReasonTemplate.objects.aggregate(last=Max('order'))['last']
        validated_data['order'] = 0 if last is None else last + 1
        return super().create(validated_data)


class ReorderSerializer(serializers.Serializer):
    ids = serializers.ListField(child=serializers.UUIDField(), allow_empty=False)

    def validate_ids(self, value):
        if len(set(value)) != len(value):
            raise serializers.ValidationError('Each template can only appear once.')
        existing = set(ReviewReasonTemplate.objects.values_list('id', flat=True))
        if set(value) != existing:
            raise serializers.ValidationError('The list has changed. Reload the page and try again.')
        return value
