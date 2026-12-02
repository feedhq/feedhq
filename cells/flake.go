package main

import (
	"sync"
	"time"
)

// Flake layout (64-bit):
//
//	bits 63-22: 41-bit millisecond timestamp, from the 2020-01-01 epoch
//	bits 21-12: 10-bit cell node id
//	bits  11-0: 12-bit per-millisecond sequence
//
// Legacy entry ids are small positive integers from the old Postgres
// sequence; flake ids are much larger, so ordering by id desc puts
// newer entries above legacy ones, which is chronologically correct.

const (
	flakeEpoch = 1577836800000 // 2020-01-01T00:00:00Z in milliseconds
	nodeBits   = 10
	seqBits    = 12
	maxSeq     = int64((1 << seqBits) - 1)
)

type flake struct {
	node int64
	mu   sync.Mutex
	last int64 // last timestamp in flake ms
	seq  int64
}

func newFlake(node int64) *flake {
	if node < 0 || node >= 1<<nodeBits {
		panic("node id out of range")
	}
	return &flake{node: node}
}

func nowFlake() int64 {
	return time.Now().UnixMilli() - flakeEpoch
}

// id mints a new flake id, unique and monotonically increasing
// within this cell node.
func (f *flake) id() int64 {
	f.mu.Lock()
	defer f.mu.Unlock()
	ts := nowFlake()
	switch {
	case ts < f.last:
		// Clock went backwards; wait until it catches up.
		for ts < f.last {
			ts = nowFlake()
		}
		f.seq = 0
	case ts == f.last:
		f.seq = (f.seq + 1) & maxSeq
		if f.seq == 0 {
			// Sequence exhausted for this millisecond;
			// spin until the next one.
			for ts == f.last {
				ts = nowFlake()
			}
		}
	default:
		f.seq = 0
	}
	f.last = ts
	return (ts << (nodeBits + seqBits)) | (f.node << seqBits) | f.seq
}
