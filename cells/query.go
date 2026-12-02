package main

import (
	"database/sql"
	"fmt"

	"feedhq/cells/pb"
	"google.golang.org/protobuf/types/known/structpb"
)

func (s *Store) search(req *pb.SearchRequest) (*pb.SearchResponse, error) {
	// ES computes root-level aggregations over the docs matching the
	// whole search query (filter AND query for a filtered query).
	var base *clause
	if f := req.GetFilter(); f != nil && len(f.GetFields()) > 0 {
		c, err := compileFilter(structValue(f))
		if err != nil {
			return nil, err
		}
		base = c
	}
	var queryClause *clause
	if q := req.GetQuery(); q != nil && len(q.GetFields()) > 0 {
		c, err := compileQuery(structValue(q))
		if err != nil {
			return nil, err
		}
		queryClause = c
	}
	base = base.merge(queryClause)

	where, args := "entries.user = ?", []any{int64(req.GetUser())}
	var join string
	if base != nil && !base.empty() {
		where += " AND " + base.sql
		args = append(args, base.args...)
		join = ftsJoin(base)
	}

	var total int64
	if err := s.db.QueryRow(
		"SELECT COUNT(*) FROM entries"+join+" WHERE "+where, args...,
	).Scan(&total); err != nil {
		return nil, err
	}

	entries := []*pb.Entry{}
	if req.GetSize() > 0 {
		sortSQL, err := compileSort(req.GetSort())
		if err != nil {
			return nil, err
		}
		rows, err := s.db.Query(
			"SELECT "+selectColumns+" FROM entries"+join+
			" WHERE "+where+
			" ORDER BY "+sortSQL+
			" LIMIT ? OFFSET ?",
			append(args, int64(req.GetSize()), int64(req.GetStart()))...)
		if err != nil {
			return nil, err
		}
		defer rows.Close()
		for rows.Next() {
			e, err := scanEntry(rows)
			if err != nil {
				return nil, err
			}
			entries = append(entries, e)
		}
		if err := rows.Err(); err != nil {
			return nil, err
		}
	}

	aggregations := map[string]*pb.Aggregation{}
	if a := req.GetAggs(); a != nil {
		for name, spec := range a.GetFields() {
			res, err := s.evalAgg(spec, req.GetUser(), base)
			if err != nil {
				return nil, err
			}
			aggregations[name] = res
		}
	}
	return &pb.SearchResponse{
		Total:        total,
		Entries:      entries,
		Aggregations: aggregations,
	}, nil
}

// evalAgg evaluates one aggregation (terms, filter or global) over
// the user's entries, under the base clause. ES allows an "aggs" key
// alongside the aggregation type, so it is pulled off first.
func (s *Store) evalAgg(spec *structpb.Value, user int32, base *clause) (*pb.Aggregation, error) {
	sv, ok := spec.GetKind().(*structpb.Value_StructValue)
	if !ok {
		return nil, fmt.Errorf("aggregation must be an object")
	}
	fields := sv.StructValue.GetFields()
	var subAggs *structpb.Value
	if a, ok := fields["aggs"]; ok {
		subAggs = a
		fields = make(map[string]*structpb.Value, len(fields)-1)
		for name, val := range sv.StructValue.GetFields() {
			if name == "aggs" {
				continue
			}
			fields[name] = val
		}
	}
	name, val, err := soleField(fields)
	if err != nil {
		return nil, err
	}
	switch name {
	case "terms":
		return s.termsAgg(val, user, base, subAggs)
	case "filter":
		return s.filterAgg(val, subAggs, user, base)
	case "global":
		docCount, err := s.userCount(user, base)
		if err != nil {
			return nil, err
		}
		res := &pb.Aggregation{DocCount: docCount, HasDocCount: true}
		if res.SubAggs, err = s.subAggMap(subAggs, user, base); err != nil {
			return nil, err
		}
		return res, nil
	default:
		return nil, fmt.Errorf("unsupported aggregation %q", name)
	}
}

func (s *Store) termsAgg(val *structpb.Value, user int32, base *clause, subAggs *structpb.Value) (*pb.Aggregation, error) {
	t, ok := val.GetKind().(*structpb.Value_StructValue)
	if !ok {
		return nil, fmt.Errorf("terms must be {field, size}")
	}
	field := t.StructValue.GetFields()["field"].GetStringValue()
	col, err := columnFor(field)
	if err != nil {
		return nil, err
	}
	size := int64(0)
	if sv, ok := t.StructValue.GetFields()["size"]; ok {
		size = int64(sv.GetNumberValue())
	}
	where, args := whereFor(int64(user), base)
	q := "SELECT " + col + ", COUNT(*) FROM entries" + ftsJoin(base) +
		" WHERE " + where + " GROUP BY " + col
	if size > 0 {
		q += " ORDER BY 2 DESC LIMIT " + fmt.Sprint(size)
	}
	rows, err := s.db.Query(q, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	numeric := numericFields[field]
	res := &pb.Aggregation{}
	for rows.Next() {
		var count int64
		var bucket *pb.Bucket
		if numeric {
			var k sql.NullInt64
			if err := rows.Scan(&k, &count); err != nil {
				return nil, err
			}
			if !k.Valid {
				// ES omits null buckets from terms aggregations.
				continue
			}
			bucket = &pb.Bucket{Key: &pb.Bucket_IntKey{IntKey: k.Int64},
				DocCount: count}
		} else {
			var k string
			if err := rows.Scan(&k, &count); err != nil {
				return nil, err
			}
			bucket = &pb.Bucket{Key: &pb.Bucket_StrKey{StrKey: k},
				DocCount: count}
		}
		// ES computes the sub-aggregations per bucket, under the
		// bucket's own term filter.
		if subAggs != nil {
			keyArg := any(bucket.GetIntKey())
			if !numeric {
				keyArg = bucket.GetStrKey()
			}
			merged := base.merge(&clause{sql: col + " = ?", args: []any{keyArg}})
			if bucket.SubAggs, err = s.subAggMap(subAggs, user, merged); err != nil {
				return nil, err
			}
		}
		res.Buckets = append(res.Buckets, bucket)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return res, nil
}

func (s *Store) filterAgg(val *structpb.Value, subAggs *structpb.Value, user int32, base *clause) (*pb.Aggregation, error) {
	c, err := compileFilter(val)
	if err != nil {
		return nil, err
	}
	merged := base.merge(c)
	docCount, err := s.userCount(user, merged)
	if err != nil {
		return nil, err
	}
	res := &pb.Aggregation{DocCount: docCount, HasDocCount: true}
	if res.SubAggs, err = s.subAggMap(subAggs, user, merged); err != nil {
		return nil, err
	}
	return res, nil
}

// subAggMap evaluates the named sub-aggregations of a Struct value.
func (s *Store) subAggMap(sub *structpb.Value, user int32, base *clause) (map[string]*pb.Aggregation, error) {
	out := map[string]*pb.Aggregation{}
	if sub == nil {
		return out, nil
	}
	l, ok := sub.GetKind().(*structpb.Value_StructValue)
	if !ok {
		return nil, fmt.Errorf("nested aggs must be an object")
	}
	for name, spec := range l.StructValue.GetFields() {
		r, err := s.evalAgg(spec, user, base)
		if err != nil {
			return nil, err
		}
		out[name] = r
	}
	return out, nil
}

func (s *Store) userCount(user int32, c *clause) (int64, error) {
	where, args := whereFor(int64(user), c)
	var n int64
	err := s.db.QueryRow("SELECT COUNT(*) FROM entries"+ftsJoin(c)+" WHERE "+where,
		args...).Scan(&n)
	return n, err
}

// bulkUpdate applies partial doc updates. Status is 200 on success,
// 404 when the entry does not exist.
var updatableColumns = map[string]bool{
	"feed": true, "category": true, "guid": true, "raw_title": true,
	"title": true, "link": true, "author": true, "content": true,
	"timestamp": true, "read": true, "starred": true, "broadcast": true,
	"read_later_url": true, "tags": true,
}

func (s *Store) bulkUpdate(user int32, ops []*pb.BulkUpdateOp) []*pb.BulkUpdateStatus {
	statuses := make([]*pb.BulkUpdateStatus, len(ops))
	for i, op := range ops {
		statuses[i] = s.updateOne(user, op)
	}
	return statuses
}

func (s *Store) updateOne(user int32, op *pb.BulkUpdateOp) *pb.BulkUpdateStatus {
	set, args := []string{}, []any{}
	doc := op.GetDoc()
	for name, val := range doc.GetFields() {
		if !updatableColumns[name] {
			return &pb.BulkUpdateStatus{Id: op.GetId(), Status: 400}
		}
		args = append(args, valueToSQL(val))
		set = append(set, name+" = ?")
	}
	if len(set) == 0 {
		// No fields to update; just check existence.
		var n int
		if err := s.db.QueryRow(
			"SELECT COUNT(*) FROM entries WHERE user = ? AND id = ?",
			user, op.GetId()).Scan(&n); err == nil && n > 0 {
			return &pb.BulkUpdateStatus{Id: op.GetId(), Status: 200}
		}
		return &pb.BulkUpdateStatus{Id: op.GetId(), Status: 404}
	}
	res, err := s.db.Exec(
		"UPDATE entries SET "+join(set, ", ")+" WHERE user = ? AND id = ?",
		append(args, int64(user), op.GetId())...)
	if err != nil {
		return &pb.BulkUpdateStatus{Id: op.GetId(), Status: 500}
	}
	n, _ := res.RowsAffected()
	status := int32(200)
	if n == 0 {
		status = 404
	}
	return &pb.BulkUpdateStatus{Id: op.GetId(), Status: status}
}

func valueToSQL(v *structpb.Value) any {
	switch t := v.GetKind().(type) {
	case *structpb.Value_NullValue:
		return nil
	case *structpb.Value_BoolValue:
		return boolToInt(t.BoolValue)
	case *structpb.Value_NumberValue:
		return int64(t.NumberValue)
	case *structpb.Value_StringValue:
		return t.StringValue
	default:
		return nil
	}
}

func join(parts []string, sep string) string {
	out := ""
	for i, p := range parts {
		if i > 0 {
			out += sep
		}
		out += p
	}
	return out
}

// scanEntry reads one entries row into an Entry message.
func scanEntry(rows *sql.Rows) (*pb.Entry, error) {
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
	if err := scanTags(tags, &e.Tags); err != nil {
		return nil, err
	}
	return &e, nil
}
