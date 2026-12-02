import os

from django.core.wsgi import get_wsgi_application

application = get_wsgi_application()
if 'SENTRY_DSN' in os.environ:
    from sentry_sdk.integrations.wsgi import SentryWsgiMiddleware

    application = SentryWsgiMiddleware(application)
