package orbita

import (
	"context"
	"encoding/json"
)

var ServiceNames = []string{"pricer", "ingest", "netting", "ledger", "gate"}

var ServiceOps = map[string][]string{
	"pricer":  {"pricer.fx_import"},
	"ingest":  {"ingest.instructions", "ingest.inbox", "ingest.backfill", "ingest.legacy_summary"},
	"netting": {"netting.cycle_run", "netting.pvp_settle", "netting.pool_set", "netting.pool_show"},
	"ledger":  {"ledger.reverse", "ledger.list", "ledger.outbox_run", "ledger.outbox_status", "ledger.mirror_sync"},
	"gate":    {"gate.shadow_compare", "gate.cutover_promote", "gate.cutover_status", "gate.rollback"},
}

func ServiceForOp(op string) string {
	for svc, ops := range ServiceOps {
		for _, o := range ops {
			if o == op {
				return svc
			}
		}
	}
	return ""
}

// HandleRequest validates op ownership and dispatches a service request.
func HandleRequest(ctx context.Context, s *Store, service, op string, args Args) (any, error) {
	if op == "ping" {
		return map[string]any{"service": service, "status": "ok"}, nil
	}
	allowed := false
	for _, o := range ServiceOps[service] {
		if o == op {
			allowed = true
			break
		}
	}
	if !allowed {
		return nil, Err("UNKNOWN_OP", "service "+service+" does not handle "+op)
	}
	return Dispatch(ctx, s, op, args)
}

func Dispatch(ctx context.Context, s *Store, op string, args Args) (any, error) {
	if args == nil {
		args = Args{}
	}
	switch op {
	case "pricer.fx_import":
		return s.ImportFX(ctx, args.Str("file"))
	case "ingest.instructions":
		return s.IngestFile(ctx, args.Str("file"))
	case "ingest.inbox":
		return s.InboxList(ctx, args)
	case "ingest.backfill":
		return s.Backfill(ctx, int(args.Int64("batch_size", 500)))
	case "ingest.legacy_summary":
		return s.LegacySummary(ctx)
	case "netting.cycle_run":
		return s.RunCycles(ctx, args)
	case "netting.pvp_settle":
		return s.PvPSettle(ctx, args)
	case "netting.pool_set":
		return s.PoolSet(ctx, args)
	case "netting.pool_show":
		return s.PoolShow(ctx, args)
	case "ledger.reverse":
		return s.ReverseCycle(ctx, args)
	case "ledger.list":
		return s.LedgerList(ctx, args)
	case "ledger.outbox_run":
		return s.OutboxRun(ctx, args)
	case "ledger.outbox_status":
		return s.OutboxStatus(ctx, args)
	case "ledger.mirror_sync":
		return s.MirrorSync(ctx)
	case "gate.shadow_compare":
		return s.ShadowCompare(ctx, args)
	case "gate.cutover_promote":
		return s.CutoverPromote(ctx, args)
	case "gate.cutover_status":
		return s.CutoverStatus(ctx, args)
	case "gate.rollback":
		return s.Rollback(ctx, args)
	default:
		return nil, Err("UNKNOWN_OP", "unknown op "+op)
	}
}

// EncodeResponse builds the uniform {"ok":...} JSON envelope used on the wire and CLI.
func EncodeResponse(data any, err error) []byte {
	if err != nil {
		ae := AsAppError(err)
		b, _ := json.Marshal(map[string]any{"ok": false, "error": ae})
		return b
	}
	b, _ := json.Marshal(map[string]any{"ok": true, "data": data})
	return b
}
