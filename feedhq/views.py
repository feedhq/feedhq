# -*- coding: utf-8 -*-
import json

from collections import defaultdict

from django.conf import settings
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.views import LogoutView
from django.core.exceptions import PermissionDenied
from django.http import (HttpResponse, HttpResponseNotAllowed,
                         HttpResponsePermanentRedirect)
from django.utils.crypto import constant_time_compare
from rq import Worker

from .feeds.models import Feed, UniqueFeed
from .profiles.models import User
from .utils import get_redis_connection


def robots(request):
    return HttpResponse('User-agent: *\nDisallow:\n',
                        content_type='text/plain')


def humans(request):
    return HttpResponse(u"""/* TEAM */
    Main developer: Bruno Renié
    Contact: contact [at] feedhq.org
    Twitter: @brutasse, @FeedHQ
    From: Switzerland

/* SITE */
    Language: English
    Backend: Django, PostgreSQL, elasticsearch, Redis
    Frontend: SCSS, Compass, Iconic
""", content_type='text/plain; charset=UTF-8')


def favicon(request):
    return HttpResponsePermanentRedirect(
        '{0}core/img/icon-rss.png'.format(settings.STATIC_URL))


def touch_icon(request):
    return HttpResponsePermanentRedirect(
        '{0}feeds/img/touch-icon-114.png'.format(settings.STATIC_URL))


class Logout(LogoutView):
    def get(self, request, *args, **kwargs):
        return HttpResponseNotAllowed(["POST"], "Logout via POST only")

    def post(self, request, *args, **kwargs):
        auth_logout(request)
        return self.render_to_response(self.get_context_data())


def health(request):
    secret = settings.HEALTH_SECRET
    if secret is not None and not request.user.is_superuser:
        token = request.META.get('HTTP_X_TOKEN', None)
        if token is None or not constant_time_compare(token, secret):
            raise PermissionDenied()
    conn = get_redis_connection()
    workers = Worker.all(connection=conn)

    queues = defaultdict(lambda: defaultdict(int))
    for worker in workers:
        for queue in worker.queues:
            queues[queue.name]['workers'] += 1
            queues[queue.name]['tasks'] = queue.count

    data = {
        'queues': queues,
        'users': {
            'total': User.objects.all().count(),
            'active': User.objects.filter(is_suspended=False).count(),
        },
        'feeds': {
            'total': Feed.objects.all().count(),
            'unique': UniqueFeed.objects.all().count(),
        },
    }
    response = HttpResponse(json.dumps(data))
    response['Content-Type'] = 'application/json'
    return response
