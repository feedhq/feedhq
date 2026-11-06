import os

import sentry_sdk
from django.conf import settings
from django.core.management.base import BaseCommand


class SentryCommand(BaseCommand):
    def handle(self, *args, **kwargs):
        try:
            self.handle_sentry(*args, **kwargs)
        except Exception:
            if settings.DEBUG or 'SENTRY_DSN' not in os.environ:
                raise
            sentry_sdk.capture_exception()
