"""End-to-end check of the migrate_entries command. Manual, not in the
suite: seeds the ES index with legacy documents, runs the migration,
verifies the cells serve the entries with their legacy ids."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'tests.settings')

import django

django.setup()

from django.conf import settings
from django.core.management import call_command

from elasticsearch import Elasticsearch

from feedhq import es
from feedhq.profiles.models import User

ES = Elasticsearch(settings.ES_NODES)

DOCS = [
    # legacy id, source
    (100, {
        'user': 1, 'feed': 10, 'category': 7,
        'guid': 'http://x/g1', 'raw_title': 'one', 'title': 'one',
        'link': 'http://x/1', 'author': 'A', 'content': 'content one',
        'timestamp': '2010-02-18T14:28:35.000000Z',
        'read': False, 'starred': False, 'broadcast': False,
        'read_later_url': '', 'tags': [],
    }),
    (101, {
        'user': 1, 'feed': 10,
        'guid': 'http://x/g2', 'raw_title': 'two', 'title': 'two',
        'link': 'http://x/2', 'author': 'B', 'content': 'content two',
        'timestamp': '2011-07-04T00:00:00Z',
        'read': True, 'starred': True, 'broadcast': False,
        'read_later_url': '', 'tags': ['a', 'b'],
    }),
    (102, {
        'user': 1, 'feed': 10, 'category': None,
        'guid': 'http://x/g3', 'raw_title': 'three', 'title': 'three',
        'link': 'http://x/3', 'author': 'C', 'content': 'content three',
        'timestamp': '2012-12-31T23:59:59.999000Z',
        'read': False, 'starred': False, 'broadcast': True,
        'read_later_url': 'http://rl/3', 'tags': [],
    }),
]


def main():
    call_command('migrate', interactive=False, verbosity=0)

    user = None
    if User.objects.filter(pk=1).exists():
        user = User.objects.get(pk=1)
    else:
        user = User(pk=1, username='migratecheck', email='m@example.com')
        user.set_unusable_password()
        user.save()
    from unittest import mock
    from feedhq.feeds.models import Category, Feed
    from tests import resolve_url, responses
    if not Category.objects.filter(pk=7).exists():
        Category(pk=7, user=user, name='c7').save()
    if not Feed.objects.filter(pk=10).exists():
        with mock.patch('requests.head', side_effect=resolve_url), \
                mock.patch('requests.get',
                           return_value=responses(304)):
            Feed(pk=10, user=user, name='feed10',
                 url='http://x/feed10', category_id=7).save()

    # Seed the legacy index.
    ES.indices.delete(settings.ES_INDEX, ignore=[404])
    ES.indices.create(settings.ES_INDEX, body={
        'mappings': {'entries': {'_routing': {'required': False},
                                 'properties': {
                                     'timestamp': {
                                         'format': 'dateOptionalTime',
                                         'type': 'date'}}}},
    })
    ES.indices.put_alias(index=settings.ES_INDEX,
                         name=es.user_alias(user.pk))
    for _id, source in DOCS:
        ES.index(index=settings.ES_INDEX, doc_type='entries',
                 body=source, id=_id)
    ES.indices.refresh(settings.ES_INDEX)
    print('seeded:', ES.count(index=settings.ES_INDEX)['count'])

    # Reset the cells, then migrate.
    es.client.indices.delete(settings.ES_INDEX)
    call_command('migrate_entries')

    # Verify against the cells.
    hits = es.manager.user(user).fetch(annotate=user)['hits']
    assert len(hits) == 3, len(hits)
    by_pk = {hit.pk: hit for hit in hits}
    assert set(by_pk) == {100, 101, 102}, set(by_pk)
    assert by_pk[100].category.pk == 7
    assert not hasattr(by_pk[101], 'category'), 'no category key expected'
    assert by_pk[102].category is None, 'explicit null category'
    assert [t for t in by_pk[101].tags] == ['a', 'b']
    assert by_pk[102].read_later_url == 'http://rl/3'
    assert by_pk[100].date.isoformat().startswith(
        '2010-02-18T14:28:35'), by_pk[100].date
    assert by_pk[102].date.isoformat().startswith(
        '2012-12-31T23:59:59'), by_pk[102].date

    # Single-entry fetch through the legacy id.
    entry = es.entry(user, 100, annotate_results=False)
    assert entry.pk == 100 and entry.title == 'one'

    # Idempotent re-run.
    call_command('migrate_entries')
    assert len(es.manager.user(user).fetch(annotate=user)['hits']) == 3

    print('MIGRATE OK')


if __name__ == '__main__':
    main()
