from django.core.management.base import BaseCommand

from apps.media_assets.models import Media_asset
from apps.media_assets.services import refresh_video_processing, swap_in_replacements


class Command(BaseCommand):
    help = (
        'Check all processing videos with MediaConvert and apply finished results, '
        'and retry replacement files that are ready but could not be swapped in.'
    )

    def handle(self, *args, **options):
        # ready replacements still waiting: an earlier swap failed (e.g. S3 error).
        # Run first, so a swap that fails again below isn't attempted twice in one run.
        waiting = Media_asset.objects.filter(
            media_type=Media_asset.MediaType.VIDEO,
            status=Media_asset.Status.READY,
            pending_videos__isnull=False,
        ).distinct()
        swapped = sum(swap_in_replacements(asset) for asset in waiting)

        assets = Media_asset.objects.filter(
            media_type=Media_asset.MediaType.VIDEO,
            status=Media_asset.Status.PROCESSING,
        )

        counts = {'ready': 0, 'failed': 0, 'processing': 0}
        for asset in assets:
            refresh_video_processing(asset, force=True)
            counts[asset.status] = counts.get(asset.status, 0) + 1

        self.stdout.write(
            f"Checked {sum(counts.values())} video(s): "
            f"{counts['ready']} ready, {counts['failed']} failed, {counts['processing']} still processing. "
            f"{swapped} waiting replacement(s) swapped in."
        )


