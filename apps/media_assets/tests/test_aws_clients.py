from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from apps.media_assets import storage, transcoding


@override_settings(
    AWS_ACCESS_KEY_ID='',
    AWS_SECRET_ACCESS_KEY='',
    AWS_S3_REGION='ap-southeast-2',
    CLOUDFRONT_DISTRIBUTION_ID='DIST123',
)
class AwsClientsUseInstanceRoleTests(SimpleTestCase):
    """With no keys configured (the server), no keys may be passed to boto3."""

    @patch('apps.media_assets.transcoding.boto3.client')
    def test_mediaconvert_passes_no_keys(self, client):
        transcoding.get_mediaconvert_client()
        kwargs = client.call_args.kwargs
        self.assertNotIn('aws_access_key_id', kwargs)
        self.assertNotIn('aws_secret_access_key', kwargs)
        self.assertEqual(kwargs['region_name'], 'ap-southeast-2')

    @patch('apps.media_assets.storage.boto3.client')
    def test_cloudfront_invalidation_passes_no_keys(self, client):
        storage.invalidate_cdn(['public/images/a.webp'])
        self.assertEqual(client.call_args.args[0], 'cloudfront')
        self.assertNotIn('aws_access_key_id', client.call_args.kwargs)
        self.assertNotIn('aws_secret_access_key', client.call_args.kwargs)
        batch = client.return_value.create_invalidation.call_args.kwargs['InvalidationBatch']
        self.assertEqual(batch['Paths']['Items'], ['/images/a.webp'])


@override_settings(
    AWS_ACCESS_KEY_ID='AKIAEXAMPLE',
    AWS_SECRET_ACCESS_KEY='secret-example',
    AWS_S3_REGION='ap-southeast-2',
)
class AwsClientsUseLocalKeysTests(SimpleTestCase):
    """With keys configured (local dev), they are still passed through."""

    @patch('apps.media_assets.transcoding.boto3.client')
    def test_mediaconvert_passes_keys(self, client):
        transcoding.get_mediaconvert_client()
        kwargs = client.call_args.kwargs
        self.assertEqual(kwargs['aws_access_key_id'], 'AKIAEXAMPLE')
        self.assertEqual(kwargs['aws_secret_access_key'], 'secret-example')