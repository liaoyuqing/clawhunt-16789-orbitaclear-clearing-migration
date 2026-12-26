package orbita

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/jackc/pgx/v5"
)

func (s *Store) ReverseCycle(ctx context.Context, args Args) (map[string]any, error) {
	cid := args.Str("cycle_id")
	key := args.Str("key")
	if cid == "" || key == "" {
		return nil, Err("INVALID_ARGUMENT", "cycle_id and key are required")
	}
	tx, err := s.PG.Begin(ctx)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	defer func() { _ = tx.Rollback(ctx) }()
	c, err := scanCycle(tx.QueryRow(ctx, "SELECT "+cycleCols+" FROM cycles WHERE cycle_id=$1 FOR UPDATE", cid))
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, Err("CYCLE_NOT_FOUND", "unknown cycle "+cid)
	}
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	var prior int
	err = tx.QueryRow(ctx, "SELECT entries_reversed FROM reversals WHERE cycle_id=$1 AND key=$2", cid, key).Scan(&prior)
	if err == nil {
		if err := tx.Commit(ctx); err != nil {
			return nil, Err("DB", err.Error())
		}
		return map[string]any{"cycle_id": cid, "key": key, "status": "REVERSED", "entries_reversed": prior, "replay": true}, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return nil, Err("DB", err.Error())
	}
	if c.Status == "REVERSED" {
		return nil, Err("ALREADY_REVERSED", "cycle "+cid+" was already reversed")
	}
	if c.Status != "SETTLED" {
		return nil, Err("CYCLE_NOT_SETTLED", "cycle "+cid+" is not settled (status "+c.Status+")")
	}
	rows, err := tx.Query(ctx, `SELECT bank, amount_minor, entry_id FROM ledger_entries
		WHERE cycle_id=$1 AND kind='SETTLEMENT' ORDER BY bank`, cid)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	type orig struct {
		bank  string
		amt   int64
		entry string
	}
	var list []orig
	for rows.Next() {
		var o orig
		if err := rows.Scan(&o.bank, &o.amt, &o.entry); err != nil {
			rows.Close()
			return nil, Err("DB", err.Error())
		}
		list = append(list, o)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, Err("DB", err.Error())
	}
	rows.Close()
	if len(list) == 0 {
		return nil, Err("NO_LEDGER_ENTRIES", "cycle "+cid+" has no settlement entries")
	}
	var totalDebit int64
	for _, o := range list {
		entryID := fmt.Sprintf("REV:%s:%s:%s", cid, key, o.bank)
		if _, err := tx.Exec(ctx, `INSERT INTO ledger_entries
			(entry_id, cycle_id, jurisdiction, currency, settlement_date, bank, amount_minor, kind, reverses_entry_id, posting_key)
			VALUES ($1,$2,$3,$4,$5,$6,$7,'REVERSAL',$8,$1)`,
			entryID, cid, c.Jurisdiction, c.Currency, c.SettlementDate, o.bank, -o.amt, o.entry); err != nil {
			return nil, Err("LEDGER", err.Error())
		}
		if o.amt < 0 {
			totalDebit += -o.amt
			if _, err := tx.Exec(ctx, "UPDATE pools SET used_minor = used_minor + $3 WHERE bank=$1 AND currency=$2", o.bank, c.Currency, o.amt); err != nil {
				return nil, Err("POOL", err.Error())
			}
		}
	}
	payload, _ := json.Marshal(map[string]any{
		"kind": "reversal", "cycle_id": cid, "key": key, "jurisdiction": c.Jurisdiction,
		"currency": c.Currency, "settlement_date": FmtDate(c.SettlementDate), "amount_minor": -totalDebit,
	})
	eventID := fmt.Sprintf("evt:reverse:%s:%s", cid, key)
	if _, err := tx.Exec(ctx, `INSERT INTO outbox (event_id, cycle_id, subject, payload) VALUES ($1,$2,$3,$4)
		ON CONFLICT (event_id) DO NOTHING`, eventID, cid, "orbita.cycle.reversed", payload); err != nil {
		return nil, Err("OUTBOX", err.Error())
	}
	if _, err := tx.Exec(ctx, "UPDATE cycles SET status='REVERSED', updated_at=now() WHERE cycle_id=$1", cid); err != nil {
		return nil, Err("DB", err.Error())
	}
	if _, err := tx.Exec(ctx, "INSERT INTO reversals (cycle_id, key, entries_reversed) VALUES ($1,$2,$3)", cid, key, len(list)); err != nil {
		return nil, Err("DB", err.Error())
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, Err("DB", err.Error())
	}
	return map[string]any{"cycle_id": cid, "key": key, "status": "REVERSED", "entries_reversed": len(list), "replay": false}, nil
}

func (s *Store) LedgerList(ctx context.Context, args Args) (map[string]any, error) {
	jur := strings.ToUpper(args.Str("jurisdiction"))
	cid := args.Str("cycle_id")
	cur := strings.ToUpper(args.Str("currency"))
	bank := args.Str("bank")
	rows, err := s.PG.Query(ctx, `SELECT seq, entry_id, cycle_id, jurisdiction, currency, settlement_date, bank,
		amount_minor, kind, reverses_entry_id, posting_key, created_at FROM ledger_entries
		WHERE ($1='' OR jurisdiction=$1) AND ($2='' OR cycle_id=$2) AND ($3='' OR currency=$3) AND ($4='' OR bank=$4)
		ORDER BY seq`, jur, cid, cur, bank)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	defer rows.Close()
	out := []map[string]any{}
	for rows.Next() {
		var seq int64
		var entryID, cycleID, j, currency, bankName, kind, reverses, postingKey string
		var amount int64
		var sd, createdAt time.Time
		if err := rows.Scan(&seq, &entryID, &cycleID, &j, &currency, &sd, &bankName, &amount, &kind, &reverses, &postingKey, &createdAt); err != nil {
			return nil, Err("DB", err.Error())
		}
		out = append(out, map[string]any{
			"seq": seq, "entry_id": entryID, "cycle_id": cycleID, "jurisdiction": j, "currency": currency,
			"settlement_date": FmtDate(sd), "bank": bankName, "amount_minor": amount, "kind": kind,
			"reverses_entry_id": reverses, "posting_key": postingKey,
			"created_at": createdAt.UTC().Format(time.RFC3339Nano),
		})
	}
	if err := rows.Err(); err != nil {
		return nil, Err("DB", err.Error())
	}
	return map[string]any{"count": len(out), "entries": out}, nil
}

type outboxEvent struct {
	EventID   string
	CycleID   string
	AmountMin int64
}

func (s *Store) OutboxRun(ctx context.Context, args Args) (map[string]any, error) {
	consumer := args.Str("consumer")
	if consumer == "" {
		return nil, Err("INVALID_ARGUMENT", "consumer is required")
	}
	duplicates := int(args.Int64("duplicates", 1))
	if duplicates < 1 {
		duplicates = 1
	}
	workers := int(args.Int64("workers", 1))
	if workers < 1 {
		workers = 1
	}
	delayMS := args.Int64("delay_ms", 0)
	if delayMS < 0 {
		delayMS = 0
	}
	rows, err := s.PG.Query(ctx, "SELECT event_id, cycle_id, (payload->>'amount_minor')::bigint FROM outbox ORDER BY event_id")
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	var events []outboxEvent
	for rows.Next() {
		var e outboxEvent
		if err := rows.Scan(&e.EventID, &e.CycleID, &e.AmountMin); err != nil {
			rows.Close()
			return nil, Err("DB", err.Error())
		}
		events = append(events, e)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, Err("DB", err.Error())
	}
	rows.Close()
	tasks := make(chan outboxEvent, len(events)*duplicates)
	for d := 0; d < duplicates; d++ {
		for _, e := range events {
			tasks <- e
		}
	}
	close(tasks)
	var applied, skipped int64
	runCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	var wg sync.WaitGroup
	var once sync.Once
	var firstErr error
	for w := 0; w < workers; w++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				select {
				case <-runCtx.Done():
					return
				case ev, ok := <-tasks:
					if !ok {
						return
					}
					if delayMS > 0 {
						t := time.NewTimer(time.Duration(delayMS) * time.Millisecond)
						select {
						case <-runCtx.Done():
							t.Stop()
							return
						case <-t.C:
						}
					}
					if runCtx.Err() != nil {
						return
					}
					tx, err := s.PG.Begin(runCtx)
					if err != nil {
						once.Do(func() { firstErr = err; cancel() })
						return
					}
					tag, err := tx.Exec(runCtx, `INSERT INTO consumer_applied (consumer, event_id, cycle_id, amount_minor)
						VALUES ($1,$2,$3,$4) ON CONFLICT (consumer, event_id) DO NOTHING`, consumer, ev.EventID, ev.CycleID, ev.AmountMin)
					if err == nil {
						err = tx.Commit(runCtx)
					} else {
						_ = tx.Rollback(runCtx)
					}
					if err != nil {
						if runCtx.Err() == nil {
							once.Do(func() { firstErr = err; cancel() })
						}
						return
					}
					if tag.RowsAffected() == 1 {
						atomic.AddInt64(&applied, 1)
					} else {
						atomic.AddInt64(&skipped, 1)
					}
				}
			}
		}()
	}
	wg.Wait()
	if firstErr != nil && ctx.Err() == nil {
		return nil, Err("OUTBOX_RUN", firstErr.Error())
	}
	return map[string]any{
		"consumer": consumer, "events": len(events), "duplicates": duplicates, "workers": workers,
		"attempts": len(events) * duplicates, "applied": applied, "duplicates_skipped": skipped,
	}, nil
}

func (s *Store) OutboxStatus(ctx context.Context, args Args) (map[string]any, error) {
	consumer := args.Str("consumer")
	if consumer == "" {
		return nil, Err("INVALID_ARGUMENT", "consumer is required")
	}
	var events, applied, missing int
	var appliedSum, expectedSum int64
	if err := s.PG.QueryRow(ctx, "SELECT COUNT(*) FROM outbox").Scan(&events); err != nil {
		return nil, Err("DB", err.Error())
	}
	if err := s.PG.QueryRow(ctx, `SELECT COUNT(*), COALESCE(SUM(amount_minor),0) FROM consumer_applied WHERE consumer=$1`, consumer).
		Scan(&applied, &appliedSum); err != nil {
		return nil, Err("DB", err.Error())
	}
	if err := s.PG.QueryRow(ctx, `SELECT COUNT(*) FROM outbox o WHERE NOT EXISTS
		(SELECT 1 FROM consumer_applied c WHERE c.consumer=$1 AND c.event_id=o.event_id)`, consumer).Scan(&missing); err != nil {
		return nil, Err("DB", err.Error())
	}
	if err := s.PG.QueryRow(ctx, "SELECT COALESCE(SUM((payload->>'amount_minor')::bigint),0) FROM outbox").Scan(&expectedSum); err != nil {
		return nil, Err("DB", err.Error())
	}
	var extra int
	_ = s.PG.QueryRow(ctx, `SELECT COUNT(*) FROM consumer_applied c WHERE c.consumer=$1 AND NOT EXISTS
		(SELECT 1 FROM outbox o WHERE o.event_id=c.event_id)`, consumer).Scan(&extra)
	pass := missing == 0 && extra == 0 && appliedSum == expectedSum
	return map[string]any{
		"consumer": consumer, "events": events, "applied": applied, "missing": missing, "extra": extra,
		"applied_sum_minor": appliedSum, "expected_sum_minor": expectedSum, "pass": pass,
	}, nil
}

func (s *Store) MirrorSync(ctx context.Context) (map[string]any, error) {
	rows, err := s.PG.Query(ctx, `SELECT entry_id, cycle_id, jurisdiction, currency, settlement_date, bank,
		amount_minor, kind, reverses_entry_id FROM ledger_entries ORDER BY seq`)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	type entry struct {
		entryID, cycleID, jur, cur, kind, reverses string
		bank                                       string
		amount                                     int64
		sd                                         time.Time
	}
	var list []entry
	for rows.Next() {
		var e entry
		if err := rows.Scan(&e.entryID, &e.cycleID, &e.jur, &e.cur, &e.sd, &e.bank, &e.amount, &e.kind, &e.reverses); err != nil {
			rows.Close()
			return nil, Err("DB", err.Error())
		}
		list = append(list, e)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, Err("DB", err.Error())
	}
	rows.Close()
	inserted, existing := 0, 0
	for _, e := range list {
		res, err := s.MY.ExecContext(ctx, `INSERT IGNORE INTO legacy_mirror_entries
			(entry_id, cycle_id, jurisdiction, bank, currency, settlement_date, amount_minor, kind, reverses_entry_id, created_at)
			VALUES (?,?,?,?,?,?,?,?,?,?) `,
			e.entryID, e.cycleID, e.jur, e.bank, e.cur, FmtDate(e.sd), e.amount, e.kind, e.reverses, time.Now().UTC())
		if err != nil {
			return nil, Err("MIRROR_WRITE", err.Error())
		}
		if n, _ := res.RowsAffected(); n > 0 {
			inserted++
		} else {
			existing++
		}
	}
	return map[string]any{"scanned": len(list), "inserted": inserted, "existing": existing}, nil
}

// mirrorPending returns ledger entries of a jurisdiction on/after date that are missing from legacy mirror.
func (s *Store) mirrorMissing(ctx context.Context, jur string, fromDate time.Time) ([]string, error) {
	rows, err := s.PG.Query(ctx, `SELECT entry_id FROM ledger_entries WHERE jurisdiction=$1 AND settlement_date >= $2 ORDER BY seq`, jur, fromDate)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	var ids []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return nil, Err("DB", err.Error())
		}
		ids = append(ids, id)
	}
	rows.Close()
	mirrorSet := map[string]bool{}
	mrows, err := s.MY.QueryContext(ctx, "SELECT entry_id FROM legacy_mirror_entries WHERE jurisdiction=? AND settlement_date >= ?", jur, FmtDate(fromDate))
	if err != nil {
		return nil, Err("MIRROR_READ", err.Error())
	}
	for mrows.Next() {
		var id string
		if err := mrows.Scan(&id); err != nil {
			mrows.Close()
			return nil, Err("MIRROR_READ", err.Error())
		}
		mirrorSet[id] = true
	}
	mrows.Close()
	var missing []string
	for _, id := range ids {
		if !mirrorSet[id] {
			missing = append(missing, id)
		}
	}
	sort.Strings(missing)
	return missing, nil
}

var _ = strconv.Itoa
