package main

import (
	"flag"
	"fmt"
	"log"
	"net"

	"google.golang.org/grpc"

	"feedhq/cells/pb"
)

func main() {
	listen := flag.String("listen", "127.0.0.1:50051", "gRPC address to listen on")
	dataDir := flag.String("data", "", "directory for the SQLite volume")
	nodeID := flag.Int64("node-id", 0, "flake node id (0-1023)")
	check := flag.Bool("check", false,
		"open the volume, report its entry count, and exit")
	flag.Parse()

	if *dataDir == "" {
		log.Fatal("--data is required")
	}

	store, err := openStore(*dataDir, *nodeID)
	if err != nil {
		log.Fatal(err)
	}

	if *check {
		entries, err := store.countAll()
		if err != nil {
			log.Fatal(err)
		}
		fmt.Printf("ok: %d entries\n", entries)
		store.close()
		return
	}

	lis, err := net.Listen("tcp", *listen)
	if err != nil {
		log.Fatal(err)
	}

	server := grpc.NewServer(
		// An entry is a feed item: full HTML content can be large, and
		// Search responses carry many of them.
		grpc.MaxRecvMsgSize(64<<20),
	)
	pb.RegisterCellServer(server, &CellService{store: store})
	log.Printf("cell listening on %s (node %d, data %s)", *listen, *nodeID, *dataDir)
	if err := server.Serve(lis); err != nil {
		log.Fatal(err)
	}
}
