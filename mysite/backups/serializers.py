"""Request shapes for the circle backups API."""

from rest_framework import serializers


class StrictSerializer(serializers.Serializer):
    def validate(self, attrs):
        # Refuse rather than ignore anything else.
        unknown = sorted(set(self.initial_data) - set(self.fields))
        if unknown:
            raise serializers.ValidationError({field: "Not an accepted field." for field in unknown})
        return attrs


class DriveConnectSerializer(StrictSerializer):
    redirect_uri = serializers.URLField()


class DriveCallbackSerializer(StrictSerializer):
    code = serializers.CharField(max_length=2048)
    state = serializers.CharField(max_length=128)


class DriveFolderSerializer(StrictSerializer):
    folder_id = serializers.CharField(max_length=200, required=False, allow_blank=False)
    create_name = serializers.CharField(max_length=100, required=False, allow_blank=False)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if bool(attrs.get("folder_id")) == bool(attrs.get("create_name")):
            raise serializers.ValidationError("Give either folder_id or create_name.")
        return attrs


class DriveFolderRenameSerializer(StrictSerializer):
    name = serializers.CharField(max_length=100, allow_blank=False, trim_whitespace=True)


class DriveUpdateSerializer(StrictSerializer):
    paused = serializers.BooleanField()
