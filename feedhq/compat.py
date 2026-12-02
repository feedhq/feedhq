"""
Compatibility shims for third-party packages (django-push,
django-password-reset, django-ratelimit-backend, django-floppyforms)
that predate the Django 4.0 API removals.

Imported from settings.py, before the app registry loads models.
"""
import inspect
import sys

import django.conf.urls
import django.db.models
import django.dispatch
import django.forms
import django.forms.fields
import django.urls
import django.utils.encoding
import django.utils.text
import django.utils.translation

if 'providing_args' not in inspect.signature(
        django.dispatch.Signal.__init__).parameters:
    _orig_signal_init = django.dispatch.Signal.__init__

    def _signal_init(self, *args, **kwargs):
        kwargs.pop('providing_args', None)
        _orig_signal_init(self, *args, **kwargs)

    django.dispatch.Signal.__init__ = _signal_init

if not hasattr(django.conf.urls, 'url'):
    django.conf.urls.url = django.urls.re_path

for _module in (django.utils.translation, django.utils.encoding,
                django.utils.text):
    for _old, _new in (
        ('ugettext', 'gettext'),
        ('ugettext_lazy', 'gettext_lazy'),
        ('ungettext', 'ngettext'),
        ('ungettext_lazy', 'ngettext_lazy'),
        ('force_text', 'force_str'),
        ('smart_text', 'smart_str'),
    ):
        if not hasattr(_module, _old) and hasattr(_module, _new):
            setattr(_module, _old, getattr(_module, _new))

if not hasattr(django.db.models, 'NullBooleanField'):
    class _NullBooleanField(django.db.models.BooleanField):
        def __init__(self, verbose_name=None, name=None, **kwargs):
            kwargs['null'] = True
            super().__init__(verbose_name, name, **kwargs)

    django.db.models.NullBooleanField = _NullBooleanField

if not hasattr(django.forms.fields, 'NullBooleanField'):
    class _NullBooleanField(django.forms.fields.BooleanField):
        def __init__(self, *args, **kwargs):
            kwargs['required'] = False
            super().__init__(*args, **kwargs)

    django.forms.fields.NullBooleanField = _NullBooleanField
    django.forms.NullBooleanField = _NullBooleanField

if 'django.utils.six.moves' not in sys.modules:
    try:
        import django.utils.six  # noqa: F401
    except ModuleNotFoundError:
        import types
        import urllib.parse

        six_module = types.ModuleType('django.utils.six')
        moves = types.ModuleType('django.utils.six.moves')
        moves_urllib = types.ModuleType('django.utils.six.moves.urllib')
        six_module.moves = moves
        moves.urllib = moves_urllib
        moves_urllib.parse = urllib.parse
        sys.modules['django.utils.six'] = six_module
        sys.modules['django.utils.six.moves'] = moves
        sys.modules['django.utils.six.moves.urllib'] = moves_urllib
        sys.modules['django.utils.six.moves.urllib.parse'] = urllib.parse

if 'django.core.urlresolvers' not in sys.modules:
    try:
        import django.core.urlresolvers  # noqa: F401
    except ModuleNotFoundError:
        import types

        import django.urls
        urlresolvers = types.ModuleType('django.core.urlresolvers')
        urlresolvers.reverse = django.urls.reverse
        urlresolvers.reverse_lazy = django.urls.reverse_lazy
        sys.modules['django.core.urlresolvers'] = urlresolvers

import rq

if not hasattr(rq, 'get_failed_queue'):
    # rq 1.x API, used by django-rq-dashboard
    def get_failed_queue(connection=None, ttl=None, name='failed'):
        return rq.Queue(name, connection=connection)

    rq.get_failed_queue = get_failed_queue

if not hasattr(rq, 'push_connection'):
    # rq 1.x API (thread-local connection); rq 3 passes connections
    # explicitly, so a no-op context manager is equivalent
    from contextlib import contextmanager

    @contextmanager
    def push_connection(connection=None):
        yield

    rq.push_connection = push_connection

import redis.commands.core as _redis_cmds

# redis-py 5 removed the variadic zadd(name, member, score, ...) form;
# rache (and tests of its era) still use it.
_orig_zadd = _redis_cmds.SortedSetCommands.zadd


def _zadd(self, name, *args, **kwargs):
    if args and not isinstance(args[0], dict):
        if len(args) % 2:
            raise TypeError("zadd() takes pairs of member, score")
        mapping = {args[i]: args[i + 1] for i in range(0, len(args), 2)}
        return _orig_zadd(self, name, mapping, **kwargs)
    return _orig_zadd(self, name, *args, **kwargs)


_redis_cmds.SortedSetCommands.zadd = _zadd
