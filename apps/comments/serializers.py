from rest_framework import serializers

from .models import ReviewComment
from .services import can_delete, can_edit


class CommentInputSerializer(serializers.Serializer):
    body = serializers.CharField(max_length=ReviewComment.BODY_MAX, trim_whitespace=True, allow_blank=False,
                                 error_messages={'blank': 'Write a comment first.', 'required': 'Write a comment first.'})
    internal = serializers.BooleanField(default=False)


class CommentEditSerializer(serializers.Serializer):
    # only the text changes: an internal note never becomes visible to the author, or back
    body = serializers.CharField(max_length=ReviewComment.BODY_MAX, trim_whitespace=True, allow_blank=False,
                                 error_messages={'blank': 'Write a comment first.', 'required': 'Write a comment first.'})


class CommentSerializer(serializers.ModelSerializer):
    author_name = serializers.SerializerMethodField()
    author_role = serializers.SerializerMethodField()
    author_is_super_admin = serializers.SerializerMethodField()
    is_mine = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()
    can_delete = serializers.SerializerMethodField()
    editable_until = serializers.DateTimeField(read_only=True)

    class Meta:
        model = ReviewComment
        fields = [
            'id', 'body', 'internal', 'author', 'author_name', 'author_role', 'author_is_super_admin', 'is_mine',
            'can_edit', 'can_delete', 'editable_until', 'created_at', 'edited_at',
        ]

    def _user(self):
        return self.context['request'].user

    def get_author_name(self, obj):
        return obj.author.name if obj.author else None

    def get_author_role(self, obj):
        return obj.author.role if obj.author else None

    def get_author_is_super_admin(self, obj):
        return bool(obj.author and obj.author.is_superuser)

    def get_is_mine(self, obj):
        return obj.author_id == self._user().id

    def get_can_edit(self, obj):
        return can_edit(self._user(), obj)

    def get_can_delete(self, obj):
        return can_delete(self._user(), obj)
