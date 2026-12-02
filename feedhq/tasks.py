"""
Generic helpers for RQ task execution
"""
from __future__ import absolute_import

import rq

from django.conf import settings

from .utils import get_redis_connection


def enqueue(function, args=None, kwargs=None, timeout=None, queue="default"):
    if args is None:
        args = ()
    if kwargs is None:
        kwargs = {}

    if not settings.RQ_EAGER:
        conn = get_redis_connection()
        queue = rq.Queue(queue, connection=conn)
        return queue.enqueue_call(
            func=function, args=tuple(args), kwargs=kwargs, timeout=timeout
        )

    # Eager mode: run in-process so exceptions propagate to the caller,
    # as rq < 1 did with is_async=False.
    return function(*args, **kwargs)
