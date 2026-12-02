# -*- coding: utf-8 -*-
import logging.config

from django.conf import settings
from django.urls import include, re_path
from django.conf.urls.static import static
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from ratelimitbackend import admin
from ratelimitbackend.views import login

from . import monkey
monkey.patch_html5lib()
monkey.patch_feedparser()

from . import views  # noqa
from .logging import configure_logging  # noqa
from .profiles.forms import AuthForm  # noqa

admin.autodiscover()

urlpatterns = [
    re_path(r'^admin/rq/', include('django_rq_dashboard.urls')),
    re_path(r'^admin/', admin.site.urls),
    re_path(r'^subscriber/', include('django_push.subscriber.urls')),
    re_path(r'^health/$', views.health, name='health'),
    re_path(r'^robots.txt$', views.robots),
    re_path(r'^humans.txt$', views.humans),
    re_path(r'^favicon.ico$', views.favicon),
    re_path(r'^apple-touch-icon-precomposed.png$', views.touch_icon),
    re_path(r'^apple-touch-icon.png$', views.touch_icon),
    re_path(r'^', include(('feedhq.reader.urls', 'reader'), namespace='reader')),
    re_path(r'^accounts/', include('feedhq.profiles.urls')),
    re_path(r'^', include(('feedhq.feeds.urls', 'feeds'), namespace='feeds')),
    re_path(r'^login/$', login, {'authentication_form': AuthForm}, name='login'),
    re_path(r'^logout/$', views.Logout.as_view(), name='logout'),
]

urlpatterns += staticfiles_urlpatterns()
urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# We need logging to be configured late -- in the settings it's too soon for
# logging_tree to properly detect loggers.
logging.config.dictConfig(configure_logging(
    debug=settings.DEBUG,
    syslog=settings.LOG_SYSLOG,
    silenced_loggers=settings.SILENCED_LOGGERS,
    level_overrides=settings.LOG_LEVEL_OVERRIDES,
))
