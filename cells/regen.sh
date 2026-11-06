#!/bin/bash
# Regenerate the gRPC code from proto/cell.proto for both the Go cell
# and the Python client.
#
# Go:       cells/pb/{cell.pb.go,cell_grpc.pb.go}
# Python:   feedhq/cellclient/cell_pb2{,_grpc}.py
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/cells"

export PATH="$PATH:$ROOT/toolchain/go/bin"
rm -rf pb feedhq
protoc -I. -I"$ROOT/toolchain/protoc" \
    --go_out=. --go_opt=Mproto/cell.proto=feedhq/cells/pb \
    --go-grpc_out=. --go-grpc_opt=Mproto/cell.proto=feedhq/cells/pb \
    proto/cell.proto
mkdir -p pb
mv feedhq/cells/pb/*.pb.go pb/
rm -rf feedhq

cd "$ROOT"
rm -f feedhq/cellclient/cell_pb2.py feedhq/cellclient/cell_pb2_grpc.py
.venv/bin/python -m grpc_tools.protoc \
    -I cells/proto -I . \
    --python_out=feedhq/cellclient \
    --grpc_python_out=feedhq/cellclient \
    cells/proto/cell.proto
# The generated grpc stub imports the pb module as a top-level module;
# make it package-relative.
sed -i 's/^import cell_pb2 as cell__pb2$/import feedhq.cellclient.cell_pb2 as cell__pb2/' \
    feedhq/cellclient/cell_pb2_grpc.py
