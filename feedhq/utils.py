# -*- coding: utf-8 -*-
import redis
from django.conf import settings
from django.core.validators import EmailValidator, ValidationError


def get_redis_connection():
    """
    Helper used for obtain a raw redis client.
    """
    return redis.Redis(**settings.REDIS)


def is_email(value):
    try:
        EmailValidator()(value)
    except ValidationError:
        return False
    else:
        return True
