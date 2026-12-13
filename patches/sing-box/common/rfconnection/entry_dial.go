package rfconnection

import (
	"context"
	"errors"
	"net"
	"sort"
	"time"

	"github.com/sagernet/sing-box/adapter"
)

type EntryDialOutcome struct {
	PeerIPv4    string    `json:"peer_ipv4"`
	PeerPort    uint16    `json:"peer_port"`
	CompletedAt time.Time `json:"completed_at"`
	Connected   bool      `json:"connected"`
}

type EntryDials struct {
	OutboundTag string           `json:"outbound_tag"`
	Completed   uint64           `json:"completed"`
	Connected   uint64           `json:"connected"`
	Latest      EntryDialOutcome `json:"latest"`
}

// ObserveEntryDial sees the actual physical TCP dial, below protocol layers
// such as SOCKS, TLS and a detour's target handoff.
func (o *Observer) ObserveEntryDial(ctx context.Context, conn net.Conn, err error) {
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
	result := EntryDialOutcome{PeerIPv4: peer.IP.To4().String(), PeerPort: uint16(peer.Port), CompletedAt: time.Now().UTC(), Connected: err == nil}
	o.mu.Lock()
	defer o.mu.Unlock()
	entry := o.entryDials[metadata.Outbound]
	entry.OutboundTag = metadata.Outbound
	entry.Completed++
	if result.Connected {
		entry.Connected++
	}
	entry.Latest = result
	o.entryDials[metadata.Outbound] = entry
}

func (o *Observer) EntryDialSnapshot() []EntryDials {
	o.mu.Lock()
	result := make([]EntryDials, 0, len(o.entryDials))
	for _, entry := range o.entryDials {
		result = append(result, entry)
	}
	o.mu.Unlock()
	sort.Slice(result, func(i, j int) bool { return result[i].OutboundTag < result[j].OutboundTag })
	return result
}
