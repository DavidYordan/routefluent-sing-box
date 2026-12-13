package rfconnection

import (
	"context"
	"errors"
	"net"
	"sort"
	"time"

	"github.com/sagernet/sing-box/adapter"
	M "github.com/sagernet/sing/common/metadata"
	"github.com/sagernet/sing/service"
)

type EntryDialOutcome struct {
	PeerIPv4    string    `json:"peer_ipv4"`
	PeerPort    uint16    `json:"peer_port"`
	CompletedAt time.Time `json:"completed_at"`
	Connected   bool      `json:"connected"`
	DurationMS  float64   `json:"duration_ms"`
}

type EntryDials struct {
	OutboundTag string           `json:"outbound_tag"`
	Completed   uint64           `json:"completed"`
	Connected   uint64           `json:"connected"`
	Latest      EntryDialOutcome `json:"latest"`
}

type DetourDials struct {
	EntryDials
	TransitTag string `json:"transit_tag"`
}

type EntryDialSnapshot struct {
	Schema  string        `json:"schema"`
	Entries []EntryDials  `json:"entries"`
	Detours []DetourDials `json:"detours,omitempty"`
}

func (entry *EntryDials) add(outbound string, result EntryDialOutcome) {
	entry.OutboundTag = outbound
	entry.Completed++
	if result.Connected {
		entry.Connected++
	}
	entry.Latest = result
}

// ObserveEntryDial sees the actual physical TCP dial, below protocol layers
// such as SOCKS, TLS and a detour's target handoff.
func (o *Observer) ObserveEntryDial(ctx context.Context, started time.Time, conn net.Conn, err error) {
	metadata := adapter.ContextFrom(ctx)
	if metadata == nil || metadata.Outbound == "" || ctx.Err() != nil {
		return
	}
	if _, dns := adapter.DNSTransportTagFromContext(ctx); dns {
		return
	}
	var peer *net.TCPAddr
	if err == nil && conn != nil {
		peer, _ = conn.RemoteAddr().(*net.TCPAddr)
	} else {
		var failure *net.OpError
		if !errors.As(err, &failure) || failure.Op != "dial" {
			return
		}
		peer, _ = failure.Addr.(*net.TCPAddr)
	}
	if peer == nil || peer.IP.To4() == nil || peer.Port < 1 || peer.Port > 65535 {
		return
	}
	completed := time.Now()
	result := EntryDialOutcome{PeerIPv4: peer.IP.To4().String(), PeerPort: uint16(peer.Port), CompletedAt: completed.UTC(),
		Connected: err == nil, DurationMS: float64(completed.Sub(started)) / float64(time.Millisecond)}
	o.mu.Lock()
	defer o.mu.Unlock()
	entry := o.entryDials[metadata.Outbound]
	entry.add(metadata.Outbound, result)
	o.entryDials[metadata.Outbound] = entry
}

type detourDialKey struct{}

type detourDial struct {
	observer    *Observer
	outboundTag string
	transitTag  string
	target      M.Socksaddr
}

// A detour supplies the exact requested next endpoint. Only a protocol with
// a native acknowledgment of that target can complete this observation.
func WithDetourDial(ctx context.Context, transitTag string, target M.Socksaddr) context.Context {
	observer, metadata := service.FromContext[*Observer](ctx), adapter.ContextFrom(ctx)
	if observer == nil || metadata == nil || metadata.Outbound == "" || transitTag == "" || !target.IsIPv4() || target.Port == 0 {
		return ctx
	}
	if _, dns := adapter.DNSTransportTagFromContext(ctx); dns {
		return ctx
	}
	return context.WithValue(ctx, detourDialKey{}, detourDial{observer, metadata.Outbound, transitTag, target})
}

func DetourDialReport(ctx context.Context, transitTag string, target M.Socksaddr) func(bool, time.Time) {
	dial, ok := ctx.Value(detourDialKey{}).(detourDial)
	if !ok || dial.transitTag != transitTag || dial.target != target {
		return nil
	}
	started := time.Now()
	return func(connected bool, completed time.Time) {
		result := EntryDialOutcome{PeerIPv4: target.Addr.String(), PeerPort: target.Port, CompletedAt: completed.UTC(),
			Connected: connected, DurationMS: float64(completed.Sub(started)) / float64(time.Millisecond)}
		o := dial.observer
		o.mu.Lock()
		defer o.mu.Unlock()
		entry := o.detourDials[dial.outboundTag]
		entry.TransitTag = dial.transitTag
		entry.add(dial.outboundTag, result)
		o.detourDials[dial.outboundTag] = entry
	}
}

func (o *Observer) EntryDialSnapshot() EntryDialSnapshot {
	result := EntryDialSnapshot{Schema: "rf.native_entry_dials.v1", Entries: []EntryDials{}}
	o.mu.Lock()
	for _, entry := range o.entryDials {
		result.Entries = append(result.Entries, entry)
	}
	for _, entry := range o.detourDials {
		result.Detours = append(result.Detours, entry)
	}
	o.mu.Unlock()
	sort.Slice(result.Entries, func(i, j int) bool { return result.Entries[i].OutboundTag < result.Entries[j].OutboundTag })
	sort.Slice(result.Detours, func(i, j int) bool { return result.Detours[i].OutboundTag < result.Detours[j].OutboundTag })
	return result
}
