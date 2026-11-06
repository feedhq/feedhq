from django.urls import include, re_path

from . import views


urlpatterns = [
    re_path(r'^accounts/ClientLogin$', views.login, name='login'),
    re_path(r'^reader/api/0/', include('feedhq.reader.api_urls')),
    re_path(r'^reader/atom/(?P<content_id>.+)?$', views.stream_contents,
        {'output': 'atom'}, name='atom_contents'),
]
