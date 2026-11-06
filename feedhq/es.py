"""
Facade over the cell entry store.

Keeps the historical Elasticsearch-shaped API (es.bulk, es.entry,
es.manager, es.client, ...) so the rest of the application is
unchanged. The ES client library is only imported for its exception
types; all traffic goes to the cells over gRPC.
"""
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone

from django.conf import settings
from django.http import Http404
from elasticsearch.exceptions import NotFoundError
from elasticsearch.helpers import BulkIndexError

from . import cellclient


def user_alias(user_id):
    assert isinstance(user_id, int), repr(user_id)
    return settings.ES_ALIAS_TEMPLATE.format(user_id)


def _alias_prefix():
    return settings.ES_ALIAS_TEMPLATE.split('{0}')[0]


def users_from_index(index):
    """
    Map an index name (a user alias, a comma-joined list of aliases,
    or the main index name) to the list of user ids it covers. An
    empty result means "every cell" (the main index).
    """
    prefix = _alias_prefix()
    users = []
    for part in index.split(','):
        part = part.strip()
        if part.startswith(prefix) and part[len(prefix):].isdigit():
            users.append(int(part[len(prefix):]))
    return users


def wait_for_yellow():
    return client.cluster.health(wait_for_status='yellow')


def _to_epoch_ms(value):
    if value is None:
        return 0
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return int(value.timestamp() * 1000)
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return int(value)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return int(value.timestamp() * 1000)
    if isinstance(value, float):
        return int(value * 1000)
    return int(value)


def _to_datetime(ms):
    seconds, millis = divmod(int(ms), 1000)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc)
    return '{0}.{1:03d}Z'.format(dt.strftime('%Y-%m-%dT%H:%M:%S'), millis)


def entry_to_pb(entry):
    from feedhq.cellclient import cell_pb2
    e = cell_pb2.Entry(
        id=int(entry.get('_id', 0) or 0),
        user=int(entry.get('user', 0) or 0),
        feed=int(entry.get('feed', 0) or 0),
        guid=entry.get('guid') or '',
        raw_title=entry.get('raw_title') or '',
        title=entry.get('title') or '',
        link=entry.get('link') or '',
        author=entry.get('author') or '',
        content=entry.get('content') or '',
        timestamp=_to_epoch_ms(entry.get('timestamp')),
        read=bool(entry.get('read')),
        starred=bool(entry.get('starred')),
        broadcast=bool(entry.get('broadcast')),
        read_later_url=entry.get('read_later_url') or '',
        tags=list(entry.get('tags') or []),
    )
    # Absent category key stays unset; an explicit null is 0.
    if 'category' in entry:
        e.category = 0 if entry['category'] is None else int(entry['category'])
    return e


def _source_from_pb(entry):
    source = {
        'id': entry.id,
        'user': entry.user,
        'feed': entry.feed,
        'guid': entry.guid,
        'raw_title': entry.raw_title,
        'title': entry.title,
        'link': entry.link,
        'author': entry.author,
        'content': entry.content,
        'timestamp': _to_datetime(entry.timestamp),
        'read': entry.read,
        'read_later_url': entry.read_later_url,
        'starred': entry.starred,
        'broadcast': entry.broadcast,
        'tags': list(entry.tags),
    }
    if entry.HasField('category'):
        source['category'] = None if entry.category == 0 else entry.category
    return source


def _strip_source(source, include=None, exclude=None):
    if include is not None:
        source = {k: v for k, v in source.items() if k in include}
    elif exclude is not None:
        source = {k: v for k, v in source.items() if k not in exclude}
    return source


def aggregation_to_dict(agg):
    """Convert a typed cell Aggregation to its ES-shaped dict.

    doc_count is only present for filter/global aggregations; terms
    aggregations always carry a buckets list (possibly empty).
    """
    result = {}
    if agg.has_doc_count:
        result['doc_count'] = agg.doc_count
    for name, sub in agg.sub_aggs.items():
        result[name] = aggregation_to_dict(sub)
    if not agg.has_doc_count:
        result['buckets'] = []
        for bucket in agg.buckets:
            if bucket.WhichOneof('key') == 'int_key':
                key = bucket.int_key
            else:
                key = bucket.str_key
            item = {'key': key, 'doc_count': bucket.doc_count}
            for name, sub in bucket.sub_aggs.items():
                item[name] = aggregation_to_dict(sub)
            result['buckets'].append(item)
    return result


def _extract_filter(body):
    """
    Pull the filter clause out of a search body. Handles the filtered
    query wrapper and bare filter clauses.
    """
    query = (body or {}).get('query')
    if not query:
        return None
    if 'filtered' in query:
        return query['filtered'].get('filter')
    return query


def _merge_aggregations(left, right):
    """
    Merge ES-shaped aggregation results from several cells: doc_counts
    add up, terms buckets are merged by key.
    """
    merged = {}
    for key, value in left.items():
        if key not in right:
            merged[key] = value
    for key, value in right.items():
        if key not in left:
            merged[key] = value
        elif isinstance(value, dict) and isinstance(left[key], dict):
            if key == 'doc_count':
                merged[key] = left[key] + value
            else:
                merged[key] = _merge_aggregations(left[key], value)
        elif key == 'buckets':
            by_key = {}
            for bucket in left[key]:
                by_key[bucket['key']] = deepcopy(bucket)
            for bucket in value:
                if bucket['key'] in by_key:
                    by_key[bucket['key']] = _merge_aggregations(
                        by_key[bucket['key']], bucket)
                else:
                    by_key[bucket['key']] = deepcopy(bucket)
            merged[key] = sorted(
                by_key.values(),
                key=lambda bucket: -bucket.get('doc_count', 0))
    return merged


class _Indices:
    def refresh(self, index, **kwargs):
        # Cells are synchronously durable; nothing to refresh.
        return {'acknowledged': True}

    def create(self, index, **kwargs):
        return {'acknowledged': True}

    def delete(self, index, **kwargs):
        users = users_from_index(index)
        if users:
            for user in users:
                stub = cellclient.stub_for_user(user)
                filter_ = cellclient.dict_to_struct({'match_all': {}})
                stub.DeleteByQuery(
                    _dbq_request(user, filter_), timeout=60)
        else:
            for stub in cellclient.all_stubs():
                stub.Reset(_reset_request(), timeout=60)
        return {}

    def put_alias(self, *args, **kwargs):
        # The cell store is per-user; aliases are implicit.
        return {}

    def get_field_mapping(self, index, doc_type, field, **kwargs):
        fields = field.split(',')
        mappings = {f: {'mapping': {f: {'index': 'not_analyzed'}}}
                    for f in fields}
        return {
            part.strip(): {'mappings': {doc_type: mappings}}
            for part in index.split(',')
        }


class _Cluster:
    def health(self, **kwargs):
        from feedhq.cellclient import cell_pb2
        result = {'status': 'yellow'}
        for stub in cellclient.all_stubs():
            health = stub.Health(cell_pb2.HealthRequest(), timeout=10)
            if not health.ok:
                result['status'] = 'red'
        return result


class _CellClient:
    def __init__(self):
        self.indices = _Indices()
        self.cluster = _Cluster()

    def search(self, index, doc_type='entries', body=None, params=None,
               **kwargs):
        from feedhq.cellclient import cell_pb2
        params = params or {}
        body = body or {}
        users = users_from_index(index) or [0]
        source_filter = body.get('_source') or {}
        include = source_filter.get('include')
        exclude = source_filter.get('exclude')
        query = body.get('query') or {}
        if 'filtered' in query:
            filter_ = query['filtered'].get('filter')
            match = query['filtered'].get('query')
        else:
            filter_ = query
            match = None
        aggs = body.get('aggs')

        total = 0
        hits = []
        aggregations = None
        for user in users:
            stub = cellclient.stub_for_user(user)
            request = cell_pb2.SearchRequest(
                user=user,
                filter=cellclient.dict_to_struct(filter_ or {}),
                query=cellclient.dict_to_struct(match or {}),
                aggs=cellclient.dict_to_struct(aggs or {}),
                sort=[crit for crit in
                      (params.get('sort') or '').split(',') if crit],
                start=int(params.get('from') or 0),
                size=int(params.get('size', 10)),
            )
            response = stub.Search(request, timeout=30)
            total += response.total
            for entry in response.entries:
                hits.append({
                    '_id': entry.id,
                    '_source': _strip_source(
                        _source_from_pb(entry), include, exclude),
                })
            user_aggs = {
                name: aggregation_to_dict(agg)
                for name, agg in response.aggregations.items()
            }
            if user_aggs:
                aggregations = _merge_aggregations(
                    aggregations, user_aggs) if aggregations is not None \
                    else user_aggs

        results = {'hits': {'total': total, 'hits': hits}}
        if aggs:
            results['aggregations'] = aggregations or {}
        return results

    def get(self, index, doc_id, doc_type='entries', **kwargs):
        from feedhq.cellclient import cell_pb2
        user = users_from_index(index)[0]
        response = cellclient.stub_for_user(user).Get(
            cell_pb2.GetRequest(user=user, id=int(doc_id)), timeout=10)
        if not response.found:
            raise NotFoundError('entry {0} not found'.format(doc_id))
        return {
            'found': True,
            '_id': int(doc_id),
            '_source': _source_from_pb(response.entry),
        }

    def mget(self, body, index, doc_type='entries', **kwargs):
        from feedhq.cellclient import cell_pb2
        user = users_from_index(index)[0]
        ids = [int(doc_id) for doc_id in body['ids']]
        response = cellclient.stub_for_user(user).MGet(
            cell_pb2.MGetRequest(user=user, ids=ids), timeout=10)
        docs = []
        for result in response.results:
            doc = {'found': result.found, '_id': str(result.id)}
            if result.found:
                doc['_source'] = _source_from_pb(result.entry)
            docs.append(doc)
        return {'docs': docs}

    def count(self, index, doc_type='entries', body=None, **kwargs):
        from feedhq.cellclient import cell_pb2
        filter_ = _extract_filter(body)
        total = 0
        for user in users_from_index(index) or [0]:
            total += cellclient.stub_for_user(user).Count(
                cell_pb2.CountRequest(
                    user=user,
                    filter=cellclient.dict_to_struct(filter_ or {}),
                ), timeout=10).count
        return {'count': total}

    def index(self, index, doc_type='entries', body=None, id=None,
              params=None, **kwargs):
        user = users_from_index(index)[0]
        body = dict(body or {})
        body['_id'] = id
        body['user'] = user
        entry = entry_to_pb(body)
        response = cellclient.stub_for_user(user).Store(
            iter([entry]), timeout=30)
        return {'_id': response.ids[0], 'result': 'created'}

    def update(self, index, doc_type='entries', id=None, body=None,
               params=None, **kwargs):
        user = users_from_index(index)[0]
        status = self._bulk_update_single(user, int(id),
                                          (body or {}).get('doc') or {})
        if status == 404:
            raise NotFoundError('entry {0} not found'.format(id))
        return {'result': 'updated'}

    def _bulk_update_single(self, user, doc_id, doc):
        from feedhq.cellclient import cell_pb2
        request = cell_pb2.BulkUpdateRequest(
            user=user,
            ops=[cell_pb2.BulkUpdateOp(
                id=doc_id,
                doc=cellclient.dict_to_struct(_normalize_doc(doc))),
            ],
        )
        [status] = cellclient.stub_for_user(user).BulkUpdate(
            request, timeout=30).statuses
        return status.status

    def delete(self, index, doc_type='entries', id=None, **kwargs):
        from feedhq.cellclient import cell_pb2
        user = users_from_index(index)[0]
        response = cellclient.stub_for_user(user).Delete(
            cell_pb2.DeleteRequest(user=user, id=int(id)), timeout=10)
        return {'deleted': response.deleted}

    def delete_by_query(self, index, doc_type='entries', body=None,
                        **kwargs):
        from feedhq.cellclient import cell_pb2
        filter_ = _extract_filter(body)
        deleted = 0
        for user in users_from_index(index) or [0]:
            deleted += cellclient.stub_for_user(user).DeleteByQuery(
                _dbq_request(user, cellclient.dict_to_struct(
                    filter_ or {})), timeout=60).deleted
        return {'deleted': deleted}


def _normalize_doc(doc):
    doc = dict(doc)
    # An explicit null category is stored as 0 in the cell.
    if 'category' in doc and doc['category'] is None:
        doc['category'] = 0
    if 'timestamp' in doc and isinstance(doc['timestamp'], datetime):
        doc['timestamp'] = _to_epoch_ms(doc['timestamp'])
    return doc


def _dbq_request(user, filter_):
    from feedhq.cellclient import cell_pb2
    return cell_pb2.DeleteByQueryRequest(user=user, filter=filter_)


def _reset_request():
    from feedhq.cellclient import cell_pb2
    return cell_pb2.ResetRequest()


client = _CellClient()


def bulk(ops, index=None, raise_on_error=True, **kwargs):
    """
    A wrapper for the old elasticsearch.helpers.bulk() that sends the
    ops to the cells, grouped by user.
    """
    wait_for_yellow()
    from feedhq.cellclient import cell_pb2

    by_user = defaultdict(lambda: {'index': [], 'update': []})
    for op in ops:
        user = op.get('user')
        if user is None:
            name = op.get('_index') or index
            users = users_from_index(name) if name else []
            user = users[0] if users else 0
        if op.get('_op_type') == 'update':
            by_user[user]['update'].append(op)
        else:
            by_user[user]['index'].append(op)

    success = 0
    errors = []
    for user, groups in by_user.items():
        stub = cellclient.stub_for_user(user)
        if groups['index']:
            def entries(ops=groups['index'], user=user):
                for op in ops:
                    entry = entry_to_pb(op)
                    entry.user = user
                    yield entry
            stub.Store(entries(), timeout=60)
            success += len(groups['index'])
        if groups['update']:
            ops_pb = [
                cell_pb2.BulkUpdateOp(
                    id=int(op['_id']),
                    doc=cellclient.dict_to_struct(
                        _normalize_doc(op.get('doc') or {})),
                )
                for op in groups['update']
            ]
            statuses = stub.BulkUpdate(
                cell_pb2.BulkUpdateRequest(user=user, ops=ops_pb),
                timeout=60).statuses
            for op, status in zip(groups['update'], statuses):
                if 200 <= status.status < 300:
                    success += 1
                else:
                    errors.append({
                        'update': {
                            '_index': op.get('_index', index),
                            '_id': int(op['_id']),
                            'status': status.status,
                        },
                    })
    if raise_on_error and errors:
        raise BulkIndexError(
            '%i document(s) failed to index.' % len(errors), errors)
    return success, errors


def counts(user, feed_ids, unread=True, stars=False):
    aggs = {}
    for pk in feed_ids:
        term = {'term': {'feed': pk}}
        if stars:
            term = {'and': [
                {'term': {'starred': True}},
                term,
            ]}
        elif unread:
            term = {'and': [
                {'term': {'read': False}},
                term,
            ]}
        aggs[pk] = {
            'global': {},
            'aggs': {
                pk: {'filter': term},
            },
        }
    query = {
        'aggs': aggs,
    }
    return client.search(index=user_alias(user.pk),
                         doc_type='entries',
                         body=query,
                         params={'size': 0}).get('aggregations', {})


def entry(user, id, annotate_results=True):
    from .feeds.models import EsEntry
    try:
        result = client.get(user_alias(user.pk), id)
    except NotFoundError:
        raise Http404
    entry = EsEntry(result)
    if annotate_results:
        entry.user = user
        entry.feed = user.feeds.select_related('category').get(pk=entry.feed)
        if getattr(entry, 'category', None):
            entry.category = entry.feed.category
    return entry


def mget(user, pks, annotate_results=True):
    from .feeds.models import EsEntry
    docs = client.mget({'ids': pks}, index=user_alias(user.pk),
                       doc_type='entries')['docs']
    results = []
    for doc in docs:
        if not doc['found']:
            continue
        if doc['_source']['user'] != user.pk:
            # XXX elasticsearch doesn't seem to do an mget within an alias
            # scope but rather in the global context.
            # See url-access-control in the ES docs. Requires a server setting,
            # safer to enforce here.
            continue
        doc['_id'] = int(doc['_id'])
        results.append(EsEntry(doc))
    if annotate_results:
        results = _annotate(results, user)
    return results


def _annotate(results, user):
    feed_ids = set([e.feed for e in results])
    if not feed_ids:
        return results
    feeds = user.feeds.filter(pk__in=feed_ids).select_related('category')
    by_pk = {feed.pk: feed for feed in feeds}

    annotated = []
    for entry in results:
        try:
            feed = by_pk[entry.feed]
        except KeyError:
            # FIXME feed deleted -- delete entries for this feed ID
            continue
        if getattr(entry, 'category', None):
            entry.category = feed.category
        entry.feed = feed
        entry.user = user
        annotated.append(entry)
    return annotated


def _and_or_term(values):
    if len(values) == 1:
        return values[0]
    return {'and': values}


def _lookup(name, lk):
    _range = {}
    _or = None
    for key, value in lk.items():
        if key in ['lte', 'gte', 'lt', 'gt']:
            _range[key] = value
        elif key == 'in':
            if len(value) == 1:
                _or = {'term': {name: value[0]}}
            else:
                _or = {'or': [{'term': {name: val}} for val in value]}
    if _range and _or:
        raise ValueError("Will not combine range and __in lookups.")
    if _range:
        return {'range': {name: _range}}
    elif _or:
        return _or
    raise ValueError("Empty lookup")


class EntryQuery(object):
    def __init__(self, **kwargs):
        self.indices = ''
        self.filters = {}
        self.aggs = {}
        self.terms_aggs = {}
        self.query_agg = False
        self.query_aggs = {}
        self.query = None
        self.source = {}
        self.ordering = ['timestamp:desc', 'id:desc']
        self.filter(clone=False, **kwargs)

    def _clone(self):
        q = self.__class__()
        q.indices = self.indices
        q.filters = deepcopy(self.filters)
        q.aggs = deepcopy(self.aggs)
        q.terms_aggs = deepcopy(self.terms_aggs)
        q.query_agg = self.query_agg
        q.query_aggs = deepcopy(self.query_aggs)
        q.query = self.query
        q.source = deepcopy(self.source)
        q.ordering = self.ordering
        return q

    def filter(self, clone=True, or_=False, **kwargs):
        q = self._clone() if clone else self
        q._apply_filters(or_=or_, **kwargs)
        return q

    def exclude(self, **kwargs):
        q = self._clone()
        q._apply_filters(negate=True, **kwargs)
        return q

    def _apply_filters(self, negate=False, or_=False, **kwargs):
        lookups = defaultdict(dict)
        filters = {}
        for key, value in kwargs.items():
            if '__' in key:
                field, lookup = key.split('__')
                lookups[field][lookup] = value
                continue

            if key == 'user':
                if negate:
                    raise ValueError("Can't exclude an index.")
                self.indices = user_alias(value)
                continue

            if key == 'query':
                if negate:
                    value = 'NOT {0}'.format(value)
                self.query = value
                continue

            term = {'term': {key: value}}
            if negate:
                term = {'not': term}

            filters[key] = term

        for key, lookup in lookups.items():
            filter_ = _lookup(key, lookup)
            if negate:
                filter_ = {'not': filter_}
            filters[key] = filter_

        if filters:
            if or_:
                if 'or' not in self.filters:
                    self.filters['or'] = {'or': []}
                self.filters['or']['or'].extend(filters.values())
            else:
                self.filters.update(filters)

    def defer(self, *fields):
        q = self._clone()
        q.source['exclude'] = fields
        return q

    def only(self, *fields):
        q = self._clone()
        q.source['include'] = fields
        return q

    def aggregate(self, name, **kwargs):
        """
        Add an aggregation to the current query.

        kwargs filter the aggregation.

        To generate an aggregation based on the current query, just
        pass '__query__' as aggregation name.
        """
        q = self._clone()

        if name == '__query__':
            q.query_agg = True
            return q

        filters = {}
        lookups = defaultdict(dict)
        for key, value in kwargs.items():
            if '__' in key:
                field, lookup = key.split('__')
                lookups[field][lookup] = value
                continue

            filters[key] = {'term': {key: value}}

        for key, lookup in lookups.items():
            filters[key] = _lookup(key, lookup)

        if filters:
            q.aggs[name] = {'filter': _and_or_term(list(filters.values()))}
        else:
            q.terms_aggs[name] = {'terms': {'field': name, 'size': 0}}
        return q

    def query_aggregate(self, name, **kwargs):
        q = self._clone()
        filters = []
        for key, value in kwargs.items():
            filters.append({'term': {key: value}})
        if filters:
            q.query_aggs[name] = {'filter': _and_or_term(filters)}
        else:
            q.query_aggs[name] = {'filter': {'match_all': {}}}
        return q

    def order_by(self, *criteria):
        if not criteria:
            raise ValueError("Must provide fields to sort on")
        q = self._clone()
        q.ordering = []
        for crit in criteria:
            order = 'asc'
            if crit.startswith('-'):
                order = 'desc'
                crit = crit[1:]
            q.ordering.append('{0}:{1}'.format(crit, order))
        return q

    def fetch(self, page=1, per_page=50, annotate=None):
        from .feeds.models import EsEntry
        filters = {}
        if self.filters:
            filters['filter'] = _and_or_term(list(self.filters.values()))
        else:
            filters['filter'] = {'match_all': {}}

        if self.terms_aggs or self.query_agg:
            self.aggs['query'] = {'filter': filters['filter']}
            if self.terms_aggs:
                self.aggs['query']['aggs'] = self.terms_aggs

        if self.query_aggs:
            self.aggs.update(self.query_aggs)

        if self.query:
            filters['query'] = {'match': {'_all': self.query}}

        query = {}

        if filters:
            query['query'] = {'filtered': filters}

        if self.source:
            query['_source'] = self.source

        if self.aggs:
            query['aggs'] = {
                'entries': {
                    'global': {},
                    'aggs': self.aggs
                },
            }

        results = client.search(
            index=self.indices,
            doc_type='entries',
            body=query,
            params={
                'from': (page - 1) * per_page,
                'sort': ",".join(self.ordering),
                'size': per_page,
            },
        )
        results['hits'] = [EsEntry(hit) for hit in results['hits']['hits']]
        if annotate is not None:
            results['hits'] = _annotate(results['hits'], annotate)
        return results


class EntryManager(object):
    def user(self, user_or_id):
        if not isinstance(user_or_id, int):
            user_or_id = user_or_id.pk
        return EntryQuery(user=user_or_id)


manager = EntryManager()


@contextmanager
def ignore_bulk_error(*statuses):
    try:
        yield
    except BulkIndexError as e:
        for doc in e.args[1]:
            if doc['update']['status'] not in statuses:
                raise
