from django.urls import re_path

from . import views

urlpatterns = [
    re_path(r'^$', views.entries_list, name='entries'),
    re_path(r'^(?P<page>\d+)/$', views.entries_list, name='entries'),
    re_path(r'^(?P<mode>unread|stars)/$', views.entries_list, name='entries'),
    re_path(r'^(?P<mode>unread|stars)/(?P<page>\d+)/$',
        views.entries_list, name='entries'),

    re_path(r'^dashboard/$', views.dashboard, name='dashboard'),
    re_path(r'^dashboard/(?P<mode>unread|stars)/$', views.dashboard,
        name='dashboard'),

    re_path(r'^manage/$', views.manage, name='manage'),

    re_path(r'^import/$', views.import_feeds, name='import_feeds'),
    re_path(r'^subscribe/$', views.subscribe, name='subscribe'),
    re_path(r'^keyboard/$', views.keyboard, name='keyboard'),

    # Categories
    re_path(r'^category/add/$', views.add_category, name='add_category'),
    re_path(r'^category/(?P<slug>[\w_-]+)/edit/$', views.edit_category,
        name='edit_category'),
    re_path(r'^category/(?P<slug>[\w_-]+)/delete/$', views.delete_category,
        name='delete_category'),

    re_path(r'^category/(?P<category>[\w_-]+)/$',
        views.entries_list, name='category'),
    re_path(r'^category/(?P<category>[\w_-]+)/(?P<page>\d+)/$',
        views.entries_list, name='category'),
    re_path(r'^category/(?P<category>[\w_-]+)/(?P<mode>unread|stars)/$',
        views.entries_list, name='category'),
    re_path(r'^category/(?P<category>[\w_-]+)/(?P<mode>unread|stars)/'
        r'(?P<page>\d+)/$', views.entries_list, name='category'),

    # Feeds
    re_path(r'^feed/add/$', views.add_feed, name='add_feed'),
    re_path(r'^feed/(?P<feed>\d+)/edit/$', views.edit_feed, name='edit_feed'),
    re_path(r'^feed/(?P<feed>\d+)/delete/$', views.delete_feed,
        name='delete_feed'),

    re_path(r'^feed/(?P<feed>\d+)/$', views.entries_list, name='feed'),
    re_path(r'^feed/(?P<feed>\d+)/(?P<page>\d+)/$',
        views.entries_list, name='feed'),
    re_path(r'^feed/(?P<feed>\d+)/(?P<mode>unread|stars)/$',
        views.entries_list, name='feed'),
    re_path(r'^feed/(?P<feed>\d+)/(?P<mode>unread|stars)/(?P<page>\d+)/$',
        views.entries_list, name='feed'),

    # Entries
    re_path(r'^entries/(?P<entry_id>\d+)/$', views.item, name='item'),
]
