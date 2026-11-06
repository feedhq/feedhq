from django.urls import include, re_path

from . import views

urlpatterns = [
    re_path(r'^stats/$', views.stats, name='stats'),
    re_path(r'^profile/$', views.profile, name='profile'),
    re_path(r'^sharing/$', views.sharing, name='sharing'),
    re_path(r'^bookmarklet/$', views.bookmarklet, name='bookmarklet'),
    re_path(r'^password/$', views.password, name='password'),
    re_path(r'^export/$', views.export, name='export'),
    re_path(r'^readlater/(?P<service>readitlater|instapaper|'
        r'pocket|wallabag|none)/$',
        views.services, name='services'),
    re_path(r'^readlater/pocket/return/$', views.pocket, name='pocket_return'),
    re_path(r'^readlater/$', views.read_later, name='read_later'),
    re_path(r'^destroy/$', views.destroy, name='destroy_account'),
    re_path(r'^destroy/sent/$', views.destroy_sent, name='destroy_sent'),
    re_path(r'^destroy/confirm/(?P<token>[^\/]+)/$',
        views.destroy_confirm, name='destroy_confirm'),
    re_path(r'^destroy/done/$', views.destroy_done, name='destroy_done'),
    re_path(r'^recover/$', views.recover, name='password_reset_recover'),
    re_path(r'^', include('password_reset.urls')),
]
