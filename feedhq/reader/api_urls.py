from django.urls import re_path

from . import views

urlpatterns = [
    re_path(r'^token$', views.token, name='token'),

    re_path(r'^user-info$', views.user_info, name='user_info'),

    re_path(r'^unread-count$', views.unread_count, name='unread_count'),

    re_path(r'^disable-tag$', views.disable_tag, name='disable_tag'),

    re_path(r'^rename-tag$', views.rename_tag, name='rename_tag'),

    re_path(r'^subscription/list$', views.subscription_list,
        name='subscription_list'),

    re_path(r'^subscription/edit$', views.edit_subscription,
        name='subscription_edit'),

    re_path(r'^subscription/quickadd$', views.quickadd_subscription,
        name='subscription_quickadd'),

    re_path(r'^subscription/export$', views.export_subscriptions,
        name='subscription_export'),

    re_path(r'^subscription/import$', views.import_subscriptions,
        name='subscription_import'),

    re_path(r'^subscribed$', views.subscribed, name='subscribed'),

    re_path(r'^stream/contents/(?P<content_id>.+)?$', views.stream_contents,
        name='stream_contents'),

    re_path(r'^stream/items/ids$', views.stream_items_ids,
        name='stream_items_ids'),

    re_path(r'^stream/items/count$', views.stream_items_count,
        name='stream_items_count'),

    re_path(r'^stream/items/contents$', views.stream_items_contents,
        name='stream_items_contents'),

    re_path(r'^tag/list$', views.tag_list,
        name='tag_list'),

    re_path(r'^edit-tag$', views.edit_tag,
        name='edit_tag'),

    re_path(r'^mark-all-as-read$', views.mark_all_as_read,
        name='mark_all_as_read'),

    re_path(r'^preference/list$', views.preference_list, name='preference_list'),

    re_path(r'^preference/stream/list$', views.stream_preference,
        name='stream_preference'),

    re_path(r'^friend/list$', views.friend_list, name='friend_list'),
]

"""
Missing URLS:

    /related/list

    /stream
        /details

    /item
        /edit
        /delete
        /likers

    /friend
        /groups
        /acl
        /edit
        /feeds

    /people
        /search
        /suggested
        /profile

    /comment/edit
    /conversation/edit
    /shorten-url

    /preference
        /set
        /stream/set

    /search/items/ids

    /recommendation
        /edit
        /list

    /list-user-bundle
    /edit-bundle
    /get-bundle
    /delete-bundle
    /bundles
    /list-friends-bundle
    /list-featured-bundle
"""
