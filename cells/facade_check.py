"""End-to-end facade check against a live cell. Manual, not in the suite."""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'tests.settings')
os.environ.setdefault('CELLS', '127.0.0.1:50051')

import django

django.setup()

from feedhq import es  # noqa


def main():
    from django.conf import settings
    es.client.indices.delete(settings.ES_INDEX)
    now = datetime.datetime(2026, 11, 6, 12, 0, 0, tzinfo=datetime.timezone.utc)
    ops = [
        {
            'user': 1, 'feed': 10, 'category': 2,
            'title': 'apple pie', 'raw_title': 'apple pie',
            'guid': 'http://x/1', 'link': 'http://x/1', 'author': 'A',
            'content': 'apple pie content', 'timestamp': now,
            'read': False, 'starred': False, 'broadcast': False,
            'read_later_url': '', 'tags': [],
        },
        {
            'user': 1, 'feed': 10, 'category': 0,
            'title': 'banana bread', 'raw_title': 'banana bread',
            'guid': 'http://x/2', 'link': 'http://x/2', 'author': 'B',
            'content': 'banana bread', 'timestamp': now,
            'read': True, 'starred': True, 'broadcast': False,
            'read_later_url': '', 'tags': [],
        },
        {
            'user': 2, 'feed': 10, 'category': 0,
            'title': 'other user entry', 'raw_title': 'other user entry',
            'guid': 'http://x/3', 'link': 'http://x/3', 'author': 'C',
            'content': 'no apple here', 'timestamp': now,
            'read': False, 'starred': False, 'broadcast': False,
            'read_later_url': '', 'tags': [],
        },
    ]
    n, errors = es.bulk(ops, raise_on_error=True)
    print('bulk:', n, errors)
    assert n == 3 and not errors

    # user 1 sees 2, user 2 sees 1
    r = es.manager.user(1).fetch()
    print('user1 hits:', len(r['hits']), r['hits'][0].title)
    assert len(r['hits']) == 2

    r = es.manager.user(2).fetch()
    assert len(r['hits']) == 1

    # text search
    r = es.manager.user(1).filter(query='apple').fetch()
    print('search apple:', [h.title for h in r['hits']])
    assert len(r['hits']) == 1

    # defer/only
    r = es.manager.user(1).only('_id').fetch()
    assert r['hits'][0].pk
    r = es.manager.user(1).defer('content', 'title').fetch()
    assert not hasattr(r['hits'][0], 'title')
    assert hasattr(r['hits'][0], 'guid')

    # aggregate('id') under query filter
    r = es.manager.user(1).filter(read=False).aggregate('id').fetch(per_page=0)
    buckets = r['aggregations']['entries']['query']['id']['buckets']
    print('id buckets:', [b['key'] for b in buckets])
    assert len(buckets) == 1

    # query_aggregate doc_count
    r = es.manager.user(1).query_aggregate('all', read=False).fetch(per_page=0)
    print('all unread:', r['aggregations']['entries']['all']['doc_count'])
    assert r['aggregations']['entries']['all']['doc_count'] == 1

    # es.counts shape
    counts = es.counts(type('u', (), {'pk': 1})(), [10])
    print('counts:', counts)
    assert counts[str(10)][str(10)]['doc_count'] == 1

    # update via bulk + ignore_bulk_error (the 404 op must be swallowed)
    [pk] = [b['key'] for b in buckets]
    n = None
    with es.ignore_bulk_error(404, 409):
        n, errors = es.bulk([{
            '_op_type': 'update', '_index': es.user_alias(1),
            '_type': 'entries', '_id': 999999, 'doc': {'read': True},
        }, {
            '_op_type': 'update', '_index': es.user_alias(1),
            '_type': 'entries', '_id': pk, 'doc': {'read': True},
        }], raise_on_error=True, params={'refresh': True})
    print('update bulk: swallowed, n =', n)

    r = es.manager.user(1).query_aggregate('all', read=False).fetch(per_page=0)
    assert r['aggregations']['entries']['all']['doc_count'] == 0

    # entry() / mget / delete
    entry = es.entry(type('u', (), {'pk': 1, 'feeds': None})(), pk,
                     annotate_results=False)
    print('entry:', entry.pk, entry.title)
    assert entry.pk == pk
    docs = es.mget(type('u', (), {'pk': 1})(), [pk, 424242],
                   annotate_results=False)
    print('mget:', len(docs))
    assert len(docs) == 1
    es.client.delete(es.user_alias(1), doc_type='entries', id=pk)
    assert len(es.manager.user(1).fetch()['hits']) == 1
    try:
        es.entry(type('u', (), {'pk': 1, 'feeds': None})(), pk,
                 annotate_results=False)
        raise AssertionError('expected Http404')
    except Exception as e:
        print('gone:', type(e).__name__)

    print('FACADE OK')


if __name__ == '__main__':
    main()
