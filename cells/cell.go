package main

import (
	"context"

	"feedhq/cells/pb"
	"google.golang.org/protobuf/types/known/structpb"
)

// structValue wraps a Struct in a Value, since the DSL is carried as
// Struct fields of the request messages.
func structValue(s *structpb.Struct) *structpb.Value {
	return &structpb.Value{Kind: &structpb.Value_StructValue{StructValue: s}}
}

type CellService struct {
	pb.UnimplementedCellServer
	store *Store
}

func (c *CellService) Health(ctx context.Context, req *pb.HealthRequest) (*pb.HealthResponse, error) {
	entries, err := c.store.countAll()
	if err != nil {
		return nil, err
	}
	return &pb.HealthResponse{Ok: true, Entries: entries}, nil
}

func (c *CellService) Store(stream pb.Cell_StoreServer) error {
	response, err := c.store.storeStream(stream)
	if err != nil {
		return err
	}
	return stream.SendAndClose(response)
}

func (c *CellService) Get(ctx context.Context, req *pb.GetRequest) (*pb.GetResponse, error) {
	entry, err := c.store.get(req.GetUser(), req.GetId())
	if err != nil {
		return nil, err
	}
	if entry == nil {
		return &pb.GetResponse{Found: false}, nil
	}
	return &pb.GetResponse{Found: true, Entry: entry}, nil
}

func (c *CellService) MGet(ctx context.Context, req *pb.MGetRequest) (*pb.MGetResponse, error) {
	found, err := c.store.mget(req.GetUser(), req.GetIds())
	if err != nil {
		return nil, err
	}
	res := &pb.MGetResponse{}
	for _, id := range req.GetIds() {
		if e, ok := found[id]; ok {
			res.Results = append(res.Results, &pb.MGetResult{
				Found: true, Id: id, Entry: e,
			})
		} else {
			res.Results = append(res.Results, &pb.MGetResult{
				Found: false, Id: id,
			})
		}
	}
	return res, nil
}

func (c *CellService) Search(ctx context.Context, req *pb.SearchRequest) (*pb.SearchResponse, error) {
	return c.store.search(req)
}

func (c *CellService) BulkUpdate(ctx context.Context, req *pb.BulkUpdateRequest) (*pb.BulkUpdateResponse, error) {
	statuses := c.store.bulkUpdate(req.GetUser(), req.GetOps())
	return &pb.BulkUpdateResponse{Statuses: statuses}, nil
}

func (c *CellService) Delete(ctx context.Context, req *pb.DeleteRequest) (*pb.DeleteResponse, error) {
	deleted, err := c.store.delete(req.GetUser(), req.GetId())
	if err != nil {
		return nil, err
	}
	return &pb.DeleteResponse{Deleted: deleted}, nil
}

func (c *CellService) DeleteByQuery(ctx context.Context, req *pb.DeleteByQueryRequest) (*pb.DeleteByQueryResponse, error) {
	var c0 *clause
	if f := req.GetFilter(); f != nil && len(f.GetFields()) > 0 {
		var err error
		c0, err = compileFilter(structValue(f))
		if err != nil {
			return nil, err
		}
	}
	deleted, err := c.store.deleteByQuery(req.GetUser(), c0)
	if err != nil {
		return nil, err
	}
	return &pb.DeleteByQueryResponse{Deleted: deleted}, nil
}

func (c *CellService) Count(ctx context.Context, req *pb.CountRequest) (*pb.CountResponse, error) {
	var c0 *clause
	if f := req.GetFilter(); f != nil && len(f.GetFields()) > 0 {
		var err error
		c0, err = compileFilter(structValue(f))
		if err != nil {
			return nil, err
		}
	}
	n, err := c.store.userCount(req.GetUser(), c0)
	if err != nil {
		return nil, err
	}
	return &pb.CountResponse{Count: n}, nil
}

func (c *CellService) Reset(ctx context.Context, req *pb.ResetRequest) (*pb.ResetResponse, error) {
	if err := c.store.reset(); err != nil {
		return nil, err
	}
	return &pb.ResetResponse{}, nil
}
