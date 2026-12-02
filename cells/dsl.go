package main

import (
	"fmt"
	"strings"

	"google.golang.org/protobuf/types/known/structpb"
)

// clause is a compiled ES filter clause as a SQL WHERE fragment.
// sql == "" means "matches everything" (match_all). fts reports
// whether the clause references the full-text index.
type clause struct {
	sql  string
	args []any
	fts  bool
}

func (c *clause) empty() bool { return c.sql == "" }

func (c *clause) merge(other *clause) *clause {
	if other == nil || other.empty() {
		return c
	}
	if c == nil || c.empty() {
		return other
	}
	return &clause{
		sql:  c.sql + " AND " + other.sql,
		args: append(append([]any{}, c.args...), other.args...),
		fts:  c.fts || other.fts,
	}
}

func soleField(fields map[string]*structpb.Value) (string, *structpb.Value, error) {
	if len(fields) != 1 {
		return "", nil, fmt.Errorf("expected exactly one key, got %d", len(fields))
	}
	for k, val := range fields {
		return k, val, nil
	}
	return "", nil, nil
}

// compileFilter compiles an ES DSL filter clause into SQL.
// Supported: match_all, term, range, and, or, not.
func compileFilter(v *structpb.Value) (*clause, error) {
	s, ok := v.GetKind().(*structpb.Value_StructValue)
	if !ok {
		return nil, fmt.Errorf("filter clause must be an object")
	}
	name, val, err := soleField(s.StructValue.GetFields())
	if err != nil {
		return nil, err
	}
	switch name {
	case "match_all":
		return &clause{}, nil
	case "term":
		return compileTerm(val)
	case "range":
		return compileRange(val)
	case "and":
		children, err := compileAll(val)
		if err != nil {
			return nil, err
		}
		parts := make([]string, 0, len(children))
		args := []any{}
		for _, c := range children {
			if !c.empty() {
				parts = append(parts, c.sql)
				args = append(args, c.args...)
			}
		}
		if len(parts) == 0 {
			return &clause{}, nil
		}
		return &clause{sql: "(" + strings.Join(parts, " AND ") + ")", args: args}, nil
	case "or":
		children, err := compileAll(val)
		if err != nil {
			return nil, err
		}
		for _, c := range children {
			if c.empty() {
				// OR with match-all matches everything.
				return &clause{}, nil
			}
		}
		parts := make([]string, 0, len(children))
		args := []any{}
		for _, c := range children {
			parts = append(parts, c.sql)
			args = append(args, c.args...)
		}
		return &clause{sql: "(" + strings.Join(parts, " OR ") + ")", args: args}, nil
	case "not":
		c, err := compileFilter(val)
		if err != nil {
			return nil, err
		}
		if c.empty() {
			// NOT match-all matches nothing.
			return &clause{sql: "1=0"}, nil
		}
		return &clause{sql: "NOT (" + c.sql + ")", args: c.args, fts: c.fts}, nil
	default:
		return nil, fmt.Errorf("unsupported filter clause %q", name)
	}
}

func compileAll(v *structpb.Value) ([]*clause, error) {
	l, ok := v.GetKind().(*structpb.Value_ListValue)
	if !ok {
		return nil, fmt.Errorf("expected a list of clauses")
	}
	items := l.ListValue.GetValues()
	out := make([]*clause, len(items))
	for i, item := range items {
		c, err := compileFilter(item)
		if err != nil {
			return nil, err
		}
		out[i] = c
	}
	return out, nil
}

func compileTerm(v *structpb.Value) (*clause, error) {
	s, ok := v.GetKind().(*structpb.Value_StructValue)
	if !ok {
		return nil, fmt.Errorf("term must be {field: value}")
	}
	field, value, err := soleField(s.StructValue.GetFields())
	if err != nil {
		return nil, err
	}
	col, err := columnFor(field)
	if err != nil {
		return nil, err
	}
	switch t := value.GetKind().(type) {
	case *structpb.Value_NullValue:
		return &clause{sql: col + " IS NULL"}, nil
	case *structpb.Value_BoolValue:
		return &clause{sql: col + " = ?", args: []any{boolToInt(t.BoolValue)}}, nil
	case *structpb.Value_NumberValue:
		return &clause{sql: col + " = ?", args: []any{int64(t.NumberValue)}}, nil
	case *structpb.Value_StringValue:
		if field == "tags" {
			return &clause{
				sql:  "EXISTS (SELECT 1 FROM json_each(" + col + ") WHERE json_each.value = ?)",
				args: []any{t.StringValue},
			}, nil
		}
		return &clause{sql: col + " = ?", args: []any{t.StringValue}}, nil
	default:
		return nil, fmt.Errorf("unsupported term value for %q", field)
	}
}

var rangeOps = map[string]string{
	"gt":  ">",
	"lt":  "<",
	"gte": ">=",
	"lte": "<=",
}

func compileRange(v *structpb.Value) (*clause, error) {
	s, ok := v.GetKind().(*structpb.Value_StructValue)
	if !ok {
		return nil, fmt.Errorf("range must be {field: {op: value}}")
	}
	field, cond, err := soleField(s.StructValue.GetFields())
	if err != nil {
		return nil, err
	}
	col, err := columnFor(field)
	if err != nil {
		return nil, err
	}
	cs, ok := cond.GetKind().(*structpb.Value_StructValue)
	if !ok {
		return nil, fmt.Errorf("range condition must be an object")
	}
	parts := make([]string, 0, len(cs.StructValue.GetFields()))
	args := []any{}
	for op, val := range cs.StructValue.GetFields() {
		sqlOp, ok := rangeOps[op]
		if !ok {
			return nil, fmt.Errorf("unsupported range op %q", op)
		}
		n, ok := val.GetKind().(*structpb.Value_NumberValue)
		if !ok {
			return nil, fmt.Errorf("range value for %q must be a number", field)
		}
		parts = append(parts, col+" "+sqlOp+" ?")
		args = append(args, int64(n.NumberValue))
	}
	if len(parts) == 0 {
		return nil, fmt.Errorf("empty range on %q", field)
	}
	return &clause{sql: "(" + strings.Join(parts, " AND ") + ")", args: args}, nil
}

// compileQuery compiles the query slot of a search. Supported:
// match {_all: string} (full-text, ES default OR semantics).
func compileQuery(v *structpb.Value) (*clause, error) {
	s, ok := v.GetKind().(*structpb.Value_StructValue)
	if !ok {
		return nil, fmt.Errorf("query clause must be an object")
	}
	name, val, err := soleField(s.StructValue.GetFields())
	if err != nil {
		return nil, err
	}
	if name != "match" {
		return nil, fmt.Errorf("unsupported query clause %q", name)
	}
	m, ok := val.GetKind().(*structpb.Value_StructValue)
	if !ok {
		return nil, fmt.Errorf("match must be {field: string}")
	}
	text, ok := m.StructValue.GetFields()["_all"].GetKind().(*structpb.Value_StringValue)
	if !ok {
		return nil, fmt.Errorf("match must be {_all: string}")
	}
	tokens := strings.Fields(text.StringValue)
	if len(tokens) == 0 {
		return &clause{sql: "1=0", fts: true}, nil
	}
	quoted := make([]string, len(tokens))
	for i, tok := range tokens {
		quoted[i] = `"` + strings.ReplaceAll(tok, `"`, `""`) + `"`
	}
	return &clause{
		sql:  "entries_fts MATCH ?",
		args: []any{strings.Join(quoted, " OR ")},
		fts:  true,
	}, nil
}

// whereFor builds the WHERE clause for a user-scoped query with an
// optional extra filter clause.
func whereFor(user int64, c *clause) (string, []any) {
	where := "entries.user = ?"
	args := []any{user}
	if c != nil && !c.empty() {
		where += " AND " + c.sql
		args = append(args, c.args...)
	}
	return where, args
}

func ftsJoin(c *clause) string {
	if c != nil && c.fts {
		return " JOIN entries_fts ON entries_fts.rowid = entries.id"
	}
	return ""
}

var sortColumns = map[string]bool{
	"id": true, "timestamp": true, "title": true, "guid": true,
	"feed": true, "category": true, "author": true,
}

// compileSort compiles "field:asc" / "field:desc" criteria into an
// ORDER BY clause, defaulting to newest first.
func compileSort(crits []string) (string, error) {
	if len(crits) == 0 {
		crits = []string{"timestamp:desc", "id:desc"}
	}
	parts := make([]string, len(crits))
	for i, crit := range crits {
		field, dir := crit, "asc"
		if i := strings.LastIndex(crit, ":"); i >= 0 {
			field, dir = crit[:i], crit[i+1:]
		}
		if !sortColumns[field] {
			return "", fmt.Errorf("unsupported sort field %q", field)
		}
		if dir != "asc" && dir != "desc" {
			return "", fmt.Errorf("unsupported sort direction %q", dir)
		}
		parts[i] = "entries." + field + " " + dir
	}
	return strings.Join(parts, ", "), nil
}

// numericFields report which terms-agg fields come back as numbers
// rather than strings (matching the ES JSON types).
var numericFields = map[string]bool{
	"id": true, "user": true, "feed": true, "category": true,
	"timestamp": true,
}
