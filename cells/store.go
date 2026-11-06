package main

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	_ "github.com/mattn/go-sqlite3"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"feedhq/cells/pb"
)

const schema = `
CREATE TABLE IF NOT EXISTS entries (
  id INTEGER PRIMARY KEY,
  user INTEGER NOT NULL,
  feed INTEGER NOT NULL DEFAULT 0,
  category INTEGER,
  guid TEXT NOT NULL DEFAULT '',
  raw_title TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  link TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL DEFAULT '',
  timestamp INTEGER NOT NULL DEFAULT 0,
  read INTEGER NOT NULL DEFAULT 0,
  starred INTEGER NOT NULL DEFAULT 0,
  broadcast INTEGER NOT NULL DEFAULT 0,
  read_later_url TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS entries_user ON entries(user);
CREATE INDEX IF NOT EXISTS entries_user_ts ON entries(user, timestamp DESC, id DESC);
CREATE INDEX IF NOT EXISTS entries_user_feed ON entries(user, feed);
CREATE INDEX IF NOT EXISTS entries_user_category ON entries(user, category);
CREATE INDEX IF NOT EXISTS entries_user_guid ON entries(user, guid);
CREATE INDEX IF NOT EXISTS entries_user_raw_title ON entries(user, raw_title);
CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
  title, content,
  content='entries', content_rowid='id',
  tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
  INSERT INTO entries_fts(rowid, title, content)
  VALUES (new.id, new.title, new.content);
END;
CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
  INSERT INTO entries_fts(entries_fts, rowid, title, content)
  VALUES ('delete', old.id, old.title, old.content);
END;
CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE ON entries BEGIN
  INSERT INTO entries_fts(entries_fts, rowid, title, content)
  VALUES ('delete', old.id, old.title, old.content);
  INSERT INTO entries_fts(rowid, title, content)
  VALUES (new.id, new.title, new.content);
END;
`

type Store struct {
	db    *sql.DB
	flake *flake
}

func openStore(dataDir string, node int64) (*Store, error) {
	if err := os.MkdirAll(dataDir, 0o755); err != nil {
		return nil, err
	}
	db, err := sql.Open("sqlite3", filepath.Join(dataDir, "cell.db")+"?_journalmode=WAL&_busy_timeout=5000")
	if err != nil {
		return nil, err
	}
	if _, err := db.Exec(schema); err != nil {
		db.Close()
		return nil, err
	}
	return &Store{db: db, flake: newFlake(node)}, nil
}

func (s *Store) close() error {
	return s.db.Close()
}

func (s *Store) reset() error {
	_, err := s.db.Exec(`
		DROP TABLE IF EXISTS entries;
		DROP TABLE IF EXISTS entries_fts;
	`)
	if err != nil {
		return err
	}
	_, err = s.db.Exec(schema)
	return err
}

const upsertSQL = `
	INSERT INTO entries (id, user, feed, category, guid, raw_title,
		title, link, author, content, timestamp, read, starred,
		broadcast, read_later_url, tags)
	VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
	ON CONFLICT(id) DO UPDATE SET
		feed=excluded.feed,
		category=excluded.category,
		guid=excluded.guid,
		raw_title=excluded.raw_title,
		title=excluded.title,
		link=excluded.link,
		author=excluded.author,
		content=excluded.content,
		timestamp=excluded.timestamp,
		read=excluded.read,
		starred=excluded.starred,
		broadcast=excluded.broadcast,
		read_later_url=excluded.read_later_url,
		tags=excluded.tags
`

// storeStream stores the entries of a Store RPC, streamed one at a
// time. Entries are committed in batches of commitEvery so a long
// stream (a migration of a whole user history) does not become one
// transaction; a failure rolls back only the batch in flight. All
// entries must belong to the same user.
func (s *Store) storeStream(stream pb.Cell_StoreServer) (*pb.StoreResponse, error) {
	const commitEvery = 1000
	user := int32(0)
	haveUser := false
	pending := 0
	ids := []int64{}
	var tx *sql.Tx
	var stmt *sql.Stmt

	flush := func() error {
		if tx == nil {
			return nil
		}
		err := tx.Commit()
		tx, stmt = nil, nil
		return err
	}
	fail := func(err error) (*pb.StoreResponse, error) {
		if tx != nil {
			tx.Rollback()
			tx, stmt = nil, nil
		}
		return nil, err
	}

	for {
		e, err := stream.Recv()
		if err == io.EOF {
			break
		}
		if err != nil {
			return fail(err)
		}
		if !haveUser {
			user = e.GetUser()
			haveUser = true
		} else if e.GetUser() != user {
			return fail(status.Errorf(codes.InvalidArgument,
				"all entries of a Store stream must belong to the same user"))
		}
		if tx == nil {
			if tx, err = s.db.Begin(); err != nil {
				return fail(err)
			}
			if stmt, err = tx.Prepare(upsertSQL); err != nil {
				return fail(err)
			}
		}
		id := e.GetId()
		if id == 0 {
			id = s.flake.id()
		}
		ids = append(ids, id)
		tags, err := json.Marshal(e.GetTags())
		if err != nil {
			return fail(err)
		}
		// nil category is stored as SQL NULL (no category key in
		// the source); 0 is an explicit null.
		var cat any
		if e.Category != nil {
			cat = int64(*e.Category)
		}
		if _, err := stmt.Exec(
			id, int64(user), int64(e.GetFeed()), cat,
			e.GetGuid(), e.GetRawTitle(), e.GetTitle(), e.GetLink(),
			e.GetAuthor(), e.GetContent(), e.GetTimestamp(),
			boolToInt(e.GetRead()), boolToInt(e.GetStarred()),
			boolToInt(e.GetBroadcast()), e.GetReadLaterUrl(), string(tags),
		); err != nil {
			return fail(err)
		}
		pending++
		if pending == commitEvery {
			if err := flush(); err != nil {
				return fail(err)
			}
			pending = 0
		}
	}
	if err := flush(); err != nil {
		return fail(err)
	}
	return &pb.StoreResponse{Ids: ids}, nil
}

func (s *Store) get(user int32, id int64) (*pb.Entry, error) {
	var e pb.Entry
	var tags []byte
	var read, starred, broadcast int
	var cat sql.NullInt64
	err := s.db.QueryRow(`
		SELECT id, user, feed, category, guid, raw_title, title, link,
			author, content, timestamp, read, starred, broadcast,
			read_later_url, tags
		FROM entries WHERE user = ? AND id = ?`,
		user, id).Scan(
		&e.Id, &e.User, &e.Feed, &cat, &e.Guid, &e.RawTitle,
		&e.Title, &e.Link, &e.Author, &e.Content, &e.Timestamp,
		&read, &starred, &broadcast, &e.ReadLaterUrl, &tags,
	)
	if err == sql.ErrNoRows {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	e.Category = categoryFromNull(cat)
	e.Read = read == 1
	e.Starred = starred == 1
	e.Broadcast = broadcast == 1
	if err := json.Unmarshal(tags, &e.Tags); err != nil {
		return nil, err
	}
	return &e, nil
}

func (s *Store) mget(user int32, ids []int64) (map[int64]*pb.Entry, error) {
	out := make(map[int64]*pb.Entry, len(ids))
	if len(ids) == 0 {
		return out, nil
	}
	placeholders := make([]string, len(ids))
	args := make([]any, 0, len(ids)+1)
	args = append(args, int64(user))
	for i, id := range ids {
		placeholders[i] = "?"
		args = append(args, id)
	}
	rows, err := s.db.Query(`
		SELECT id, user, feed, category, guid, raw_title, title, link,
			author, content, timestamp, read, starred, broadcast,
			read_later_url, tags
		FROM entries WHERE user = ? AND id IN (`+strings.Join(placeholders, ",")+`)`,
		args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		var e pb.Entry
		var tags []byte
		var read, starred, broadcast int
		var cat sql.NullInt64
		if err := rows.Scan(
			&e.Id, &e.User, &e.Feed, &cat, &e.Guid, &e.RawTitle,
			&e.Title, &e.Link, &e.Author, &e.Content, &e.Timestamp,
			&read, &starred, &broadcast, &e.ReadLaterUrl, &tags,
		); err != nil {
			return nil, err
		}
		e.Category = categoryFromNull(cat)
		e.Read = read == 1
		e.Starred = starred == 1
		e.Broadcast = broadcast == 1
		if err := json.Unmarshal(tags, &e.Tags); err != nil {
			return nil, err
		}
		out[e.Id] = &e
	}
	return out, rows.Err()
}

func (s *Store) delete(user int32, id int64) (bool, error) {
	res, err := s.db.Exec(`DELETE FROM entries WHERE user = ? AND id = ?`,
		user, id)
	if err != nil {
		return false, err
	}
	n, err := res.RowsAffected()
	return n > 0, err
}

func (s *Store) deleteByQuery(user int32, c *clause) (int64, error) {
	// Filters used with delete_by_query never touch the full-text
	// index, so no JOIN is needed (SQLite DELETE has no JOIN).
	where, args := whereFor(int64(user), c)
	res, err := s.db.Exec("DELETE FROM entries WHERE "+where, args...)
	if err != nil {
		return 0, err
	}
	return res.RowsAffected()
}

func (s *Store) countAll() (int64, error) {
	var n int64
	err := s.db.QueryRow(`SELECT COUNT(*) FROM entries`).Scan(&n)
	return n, err
}

func boolToInt(b bool) int {
	if b {
		return 1
	}
	return 0
}

// categoryFromNull converts a nullable category column to the
// Entry's optional category field (nil = no category key).
func categoryFromNull(n sql.NullInt64) *int32 {
	if !n.Valid {
		return nil
	}
	v := int32(n.Int64)
	return &v
}

func scanTags(tags []byte, out *[]string) error {
	if len(tags) == 0 {
		*out = nil
		return nil
	}
	return json.Unmarshal(tags, out)
}

// entryColumns is the set of fields addressable by name in filters,
// sorts and terms aggregations.
var entryColumns = map[string]string{
	"id":             "id",
	"timestamp":      "timestamp",
	"user":           "user",
	"feed":           "feed",
	"category":       "category",
	"guid":           "guid",
	"raw_title":      "raw_title",
	"title":          "title",
	"link":           "link",
	"author":         "author",
	"content":        "content",
	"read":           "read",
	"starred":        "starred",
	"broadcast":      "broadcast",
	"read_later_url": "read_later_url",
	"tags":           "tags",
}

func columnFor(field string) (string, error) {
	col, ok := entryColumns[field]
	if !ok {
		return "", fmt.Errorf("unknown field %q", field)
	}
	return "entries." + col, nil
}

// selectColumns is the qualified entries column list, used in SELECT
// statements that may join the FTS table (whose title/content columns
// would otherwise be ambiguous).
const selectColumns = `entries.id, entries.user, entries.feed, entries.category,
	entries.guid, entries.raw_title, entries.title, entries.link,
	entries.author, entries.content, entries.timestamp, entries.read,
	entries.starred, entries.broadcast, entries.read_later_url, entries.tags`
