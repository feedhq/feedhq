"""
Migrate entries from the Elasticsearch index to the cell store.

One-shot cutover tool: reads each user's entries from the ES index
(via the user alias) with a scroll, and stores them in the cells
keeping their legacy ids. Safe to re-run: the cells upsert by id.
"""
from django.conf import settings
from django.core.management.base import BaseCommand
from elasticsearch import Elasticsearch

from .... import es
from ....profiles.models import User


class Command(BaseCommand):
    help = 'Migrate entries from the Elasticsearch index to the cells.'

    # Scroll page size: entries are streamed to the cell, so this only
    # bounds ES scroll pagination and in-process memory.
    SCROLL_SIZE = 500

    def handle(self, *args, **kwargs):
        client = Elasticsearch(settings.ES_NODES)
        total = 0
        for user in User.objects.order_by('pk'):
            migrated = self.migrate_user(client, user)
            self.stdout.write('{0}: {1} entries'.format(user.pk, migrated))
            total += migrated
        self.stdout.write(
            self.style.SUCCESS('{0} entries migrated'.format(total)))

    def migrate_user(self, client, user):
        index = es.user_alias(user.pk)
        response = client.search(index=index, body={
            'query': {'match_all': {}},
            'size': self.SCROLL_SIZE,
        }, scroll='5m')
        scroll_id = response.get('_scroll_id')
        migrated = 0
        try:
            hits = response['hits']['hits']
            while hits:
                ops = []
                for hit in hits:
                    op = dict(hit['_source'])
                    op['_id'] = int(hit['_id'])
                    ops.append(op)
                migrated += es.bulk(ops, index=index,
                                    raise_on_error=True)[0]
                response = client.scroll(
                    scroll_id=scroll_id, scroll='5m')
                hits = response['hits']['hits']
        finally:
            if scroll_id:
                try:
                    client.clear_scroll(scroll_id=scroll_id)
                except Exception:
                    pass
        return migrated
