# -*- coding: utf-8 -*-
import datetime
import random

from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.text import slugify
from factory import lazy_attribute, Sequence, SubFactory
from factory.django import DjangoModelFactory as Factory
from feedhq.feeds.models import Category, Entry, Feed
from feedhq.profiles.models import User


class UserFactory(Factory):
    username = Sequence(lambda n: u'ùser{0}'.format(n))
    password = 'test'

    class Meta:
        model = User

    @lazy_attribute
    def email(self):
        return u"{0}@example.com".format(slugify(force_str(self.username)))

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        kwargs.setdefault('is_active', True)
        return model_class.objects.create_user(*args, **kwargs)


class CategoryFactory(Factory):
    name = Sequence(lambda n: u'Categorỳ {0}'.format(n))
    user = SubFactory(UserFactory)

    class Meta:
        model = Category

    @lazy_attribute
    def slug(self):
        return slugify(self.name)


class FeedFactory(Factory):
    name = Sequence(lambda n: u'Feèd {0}'.format(n))
    url = Sequence(lambda n: u'http://example.com/feèds/{0}'.format(n))
    category = SubFactory(CategoryFactory)
    user = SubFactory(UserFactory)

    class Meta:
        model = Feed


class EntryFactory(Factory):
    feed = SubFactory(FeedFactory)
    title = Sequence(lambda n: u'Entrỳ {0}'.format(n))
    subtitle = 'dùmmy content'
    link = Sequence(lambda n: u'https://example.com/entrỳ/{0}'.format(n))
    user = SubFactory(UserFactory)

    class Meta:
        model = Entry

    @lazy_attribute
    def date(self):
        minutes = random.randint(0, 60*24*2)  # 2 days
        return timezone.now() - datetime.timedelta(minutes=minutes)

    @classmethod
    def create(cls, **kwargs):
        entry = super().create(**kwargs)
        new_entry = entry.index()
        new_entry.user = entry.user
        entry.delete()
        entry = new_entry
        return entry
