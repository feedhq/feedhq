"""Smoke test for the cell gRPC service. Run manually, not in the suite:
    envdir tests/envdir .venv/bin/python cells/smoke_test.py
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'tests.settings')

import grpc
from google.protobuf import json_format, struct_pb2

from feedhq.cellclient import cell_pb2 as pb2
from feedhq.cellclient import cell_pb2_grpc as pb2_grpc


def s(d):
    m = struct_pb2.Struct()
    if d:
        json_format.Parse(json.dumps(d), m)
    return m


def rpc(stub, method, req):
    return getattr(stub, method)(req, timeout=5)


def main():
    data = tempfile.mkdtemp(prefix='cell-smoke-')
    proc = subprocess.Popen(
        [os.path.join(ROOT, 'cells', 'cell'),
         '--listen', '127.0.0.1:50052', '--data', data, '--node-id', '3'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    atexit.register(shutil.rmtree, data, ignore_errors=True)
    atexit.register(proc.terminate)
    time.sleep(1)
    channel = grpc.insecure_channel('127.0.0.1:50052')
    stub = pb2_grpc.CellStub(channel)

    assert rpc(stub, 'Health', pb2.HealthRequest()).ok

    # Store: one minted (id=0), one legacy (id=7)
    entries = [
        pb2.Entry(user=1, feed=10, category=0, guid='g1',
                  raw_title='apple pie', title='apple pie',
                  link='http://x/1', author='A', content='apple pie content',
                  timestamp=1700000000, read=False, starred=False,
                  broadcast=False, read_later_url='', tags=[]),
        pb2.Entry(id=7, user=1, feed=10, category=2, guid='g2',
                  raw_title='banana bread', title='banana bread',
                  link='http://x/2', author='B', content='banana bread',
                  timestamp=1700000100, read=True, starred=True,
                  broadcast=False, read_later_url='http://rl', tags=['x']),
    ]
    resp = rpc(stub, 'Store', iter(entries))
    print('stored ids:', list(resp.ids))
    assert resp.ids[0] > 10**12, 'flake id expected'
    assert resp.ids[1] == 7

    # Other user is isolated (the user comes from the entries)
    other = pb2.Entry()
    other.CopyFrom(entries[0])
    other.user = 2
    assert rpc(stub, 'Store', iter([other])).ids[0] > 10**12

    # Get
    got = rpc(stub, 'Get', pb2.GetRequest(user=1, id=7))
    assert got.found and got.entry.read and got.entry.category == 2
    assert not rpc(stub, 'Get', pb2.GetRequest(user=1, id=999)).found
    assert not rpc(stub, 'Get', pb2.GetRequest(user=2, id=7)).found, \
        'user isolation'

    # MGet
    m = rpc(stub, 'MGet', pb2.MGetRequest(user=1, ids=[7, resp.ids[0], 999]))
    assert [r.found for r in m.results] == [True, True, False]

    # Search: filter + query + aggs
    minted = resp.ids[0]
    r = rpc(stub, 'Search', pb2.SearchRequest(
        user=1,
        filter=s({'and': [
            {'or': [{'term': {'feed': 10}}]},
            {'range': {'timestamp': {'gt': 1699999999}}},
        ]}),
        query=s({'match': {'_all': 'apple'}}),
        aggs=s({
            'entries': {'global': {}, 'aggs': {
                'query': {'filter': {'term': {'read': False}},
                          'aggs': {'id': {'terms': {'field': 'id',
                                                    'size': 0}}}},
            }},
        }),
        sort=['timestamp:desc', 'id:desc'],
        start=0, size=10,
    ))
    print('total:', r.total, 'entries:', [e.id for e in r.entries])
    assert r.total == 1
    agg = r.aggregations['entries'].sub_aggs['query'].sub_aggs['id'].buckets
    print('id buckets:', [b.int_key for b in agg])
    assert [b.int_key for b in agg] == [minted]

    # query+filter agg semantics: doc_count of a filter agg under a
    # text query should reflect the query (ES 1.x behavior)
    r2 = rpc(stub, 'Search', pb2.SearchRequest(
        user=1,
        filter=s({'term': {'read': False}}),
        query=s({'match': {'_all': 'banana'}}),
        aggs=s({'c': {'filter': {'term': {'read': False}}}}),
    ))
    assert r2.total == 0
    assert r2.aggregations['c'].doc_count == 0, \
        'aggs must respect the search query'

    # Count
    assert rpc(stub, 'Count', pb2.CountRequest(
        user=1, filter=s({'term': {'read': True}}))).count == 1

    # BulkUpdate: hit + miss
    st = rpc(stub, 'BulkUpdate', pb2.BulkUpdateRequest(user=1, ops=[
        pb2.BulkUpdateOp(id=minted, doc=s({'read': True})),
        pb2.BulkUpdateOp(id=999, doc=s({'read': True})),
    ])).statuses
    print('update statuses:', [(x.id, x.status) for x in st])
    assert [x.status for x in st] == [200, 404]

    # Delete / DeleteByQuery
    assert rpc(stub, 'Delete', pb2.DeleteRequest(user=1, id=minted)).deleted
    assert not rpc(stub, 'Delete', pb2.DeleteRequest(user=1, id=minted)).deleted
    assert rpc(stub, 'DeleteByQuery', pb2.DeleteByQueryRequest(
        user=1, filter=s({'term': {'feed': 10}}))).deleted == 1
    assert rpc(stub, 'Health', pb2.HealthRequest()).entries == 1

    # Reset
    rpc(stub, 'Reset', pb2.ResetRequest())
    assert rpc(stub, 'Health', pb2.HealthRequest()).entries == 0

    proc.terminate()
    proc.wait()
    print('SMOKE OK')


if __name__ == '__main__':
    main()
