FROM golang:1.27-bookworm AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
# sqlite_fts5: the entry store is a SQLite FTS5 virtual table.
RUN go build -tags sqlite_fts5 -o /out/cell .

# mattn/go-sqlite3 is cgo, so the binary needs glibc: no alpine.
FROM debian:stable-slim
RUN useradd -m feedhq \
    && mkdir /data \
    && chown feedhq:feedhq /data
COPY --from=build /out/cell /usr/local/bin/cell
USER feedhq
VOLUME /data
EXPOSE 50051
ENTRYPOINT ["cell"]
CMD ["--listen", "0.0.0.0:50051", "--data", "/data", "--node-id", "0"]
