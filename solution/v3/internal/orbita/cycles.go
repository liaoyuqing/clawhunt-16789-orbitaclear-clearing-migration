package orbita

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

type rowScanner interface {
	Scan(dest ...any) error
}

type cycleRow struct {
	CycleID          string
	Jurisdiction     string
	Currency         string
	SettlementDate   time.Time
	Status           string
	PvpGroup         string
	InstructionCount int
	Net              map[string]int64
	NetSum           int64
	ResidualMicros   int64
	Insuff           []insuff
}

const cycleCols = "cycle_id, jurisdiction, currency, settlement_date, status, pvp_group, instruction_count, net, net_sum, residual_micros"

func scanCycle(row rowScanner) (*cycleRow, error) {
	var c cycleRow
	var netRaw []byte
	err := row.Scan(&c.CycleID, &c.Jurisdiction, &c.Currency, &c.SettlementDate, &c.Status, &c.PvpGroup,
		&c.InstructionCount, &netRaw, &c.NetSum, &c.ResidualMicros)
	if err != nil {
		return nil, err
	}
	c.Net = map[string]int64{}
	if len(netRaw) > 0 {
		if err := json.Unmarshal(netRaw, &c.Net); err != nil {
			return nil, err
		}
	}
	return &c, nil
}

type insuff struct {
	Bank           string `json:"bank"`
	NeedMinor      int64  `json:"need_minor"`
	AvailableMinor int64  `json:"available_minor"`
}

func cycleMap(c *cycleRow, insufficient []insuff) map[string]any {
	net := c.Net
	if net == nil {
		net = map[string]int64{}
	}
	m := map[string]any{
		"cycle_id": c.CycleID, "jurisdiction": c.Jurisdiction, "currency": c.Currency,
		"settlement_date": FmtDate(c.SettlementDate), "status": c.Status, "pvp_group": c.PvpGroup,
		"instruction_count": c.InstructionCount, "net": net, "net_sum": c.NetSum,
		"residual_micros": c.ResidualMicros,
	}
	if len(insufficient) > 0 {
		m["insufficient"] = insufficient
	}
	return m
}

type poolRow struct {
	Bank       string
	Currency   string
	Opening    int64
	Deposits   int64
	Reserves   int64
	Encumb     int64
	Used       int64
}

func (p poolRow) Available() int64 {
	return p.Opening + p.Deposits - p.Reserves - p.Encumb - p.Used
}

func loadPoolLocked(ctx context.Context, tx pgx.Tx, bank, currency string) (*poolRow, error) {
	if _, err := tx.Exec(ctx, "INSERT INTO pools (bank, currency) VALUES ($1,$2) ON CONFLICT (bank, currency) DO NOTHING", bank, currency); err != nil {
		return nil, Err("POOL", err.Error())
	}
	var p poolRow
	err := tx.QueryRow(ctx, `SELECT bank, currency, opening_minor, deposits_confirmed_minor, reserves_minor,
		encumbrances_minor, used_minor FROM pools WHERE bank=$1 AND currency=$2 FOR UPDATE`, bank, currency).
		Scan(&p.Bank, &p.Currency, &p.Opening, &p.Deposits, &p.Reserves, &p.Encumb, &p.Used)
	if err != nil {
		return nil, Err("POOL", err.Error())
	}
	return &p, nil
}

// settleCycleLocked posts ledger entries and outbox events for a cycle whose
// liquidity has been verified in the caller's transaction.
func settleCycleLocked(ctx context.Context, tx pgx.Tx, c *cycleRow) error {
	banks := make([]string, 0, len(c.Net))
	for b := range c.Net {
		banks = append(banks, b)
	}
	sort.Strings(banks)
	var totalDebit int64
	for _, b := range banks {
		amt := c.Net[b]
		if amt == 0 {
			continue
		}
		entryID := fmt.Sprintf("STL:%s:%s", c.CycleID, b)
		if _, err := tx.Exec(ctx, `INSERT INTO ledger_entries
			(entry_id, cycle_id, jurisdiction, currency, settlement_date, bank, amount_minor, kind, reverses_entry_id, posting_key)
			VALUES ($1,$2,$3,$4,$5,$6,$7,'SETTLEMENT','',$8)
			ON CONFLICT (entry_id) DO NOTHING`,
			entryID, c.CycleID, c.Jurisdiction, c.Currency, c.SettlementDate, b, amt, entryID); err != nil {
			return Err("LEDGER", err.Error())
		}
		if amt < 0 {
			totalDebit += -amt
			if _, err := tx.Exec(ctx, "UPDATE pools SET used_minor = used_minor + $3 WHERE bank=$1 AND currency=$2", b, c.Currency, -amt); err != nil {
				return Err("POOL", err.Error())
			}
		}
	}
	payload, _ := json.Marshal(map[string]any{
		"kind": "settle", "cycle_id": c.CycleID, "jurisdiction": c.Jurisdiction, "currency": c.Currency,
		"settlement_date": FmtDate(c.SettlementDate), "amount_minor": totalDebit, "net_sum": c.NetSum,
	})
	eventID := "evt:settle:" + c.CycleID
	if _, err := tx.Exec(ctx, `INSERT INTO outbox (event_id, cycle_id, subject, payload) VALUES ($1,$2,$3,$4)
		ON CONFLICT (event_id) DO NOTHING`, eventID, c.CycleID, "orbita.cycle.settled", payload); err != nil {
		return Err("OUTBOX", err.Error())
	}
	if _, err := tx.Exec(ctx, "UPDATE cycles SET status='SETTLED', updated_at=now() WHERE cycle_id=$1", c.CycleID); err != nil {
		return Err("DB", err.Error())
	}
	c.Status = "SETTLED"
	return nil
}

// runCycleGroup recomputes or re-evaluates one cycle inside a transaction.
func runCycleGroup(ctx context.Context, tx pgx.Tx, cid string) (*cycleRow, error) {
	parts := strings.SplitN(cid, ":", 3)
	if len(parts) != 3 {
		return nil, Err("CYCLE_ID", "malformed cycle id "+cid)
	}
	date, jur, cur := parts[0], parts[1], parts[2]
	sd, err := ParseDate(date)
	if err != nil {
		return nil, Err("CYCLE_ID", "bad date in cycle id "+cid)
	}
	if _, err := tx.Exec(ctx, `INSERT INTO cycles (cycle_id, jurisdiction, currency, settlement_date, status)
		VALUES ($1,$2,$3,$4,'NEW') ON CONFLICT (cycle_id) DO NOTHING`, cid, jur, cur, sd); err != nil {
		return nil, Err("DB", err.Error())
	}
	existing, err := scanCycle(tx.QueryRow(ctx, "SELECT "+cycleCols+" FROM cycles WHERE cycle_id=$1 FOR UPDATE", cid))
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	if existing.Status == "SETTLED" || existing.Status == "REVERSED" {
		return existing, nil
	}
	rows, err := tx.Query(ctx, `SELECT payer_bank, payee_bank, settle_amount_minor, residual_micros, pvp_group
		FROM instructions WHERE cycle_id=$1 AND status='ACCEPTED' ORDER BY instruction_id`, cid)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	net := map[string]int64{}
	count := 0
	var residual int64
	groups := map[string]bool{}
	for rows.Next() {
		var payer, payee, pvp string
		var amount, res int64
		if err := rows.Scan(&payer, &payee, &amount, &res, &pvp); err != nil {
			rows.Close()
			return nil, Err("DB", err.Error())
		}
		net[payer] -= amount
		net[payee] += amount
		count++
		residual += res
		if strings.TrimSpace(pvp) != "" {
			groups[pvp] = true
		}
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, Err("DB", err.Error())
	}
	rows.Close()
	var netSum int64
	for _, v := range net {
		netSum += v
	}
	if netSum != 0 {
		return nil, Err("CONSERVATION_BREACH", fmt.Sprintf("cycle %s net sum is %d", cid, netSum), map[string]any{"cycle_id": cid, "net_sum": netSum})
	}
	if len(groups) > 1 {
		return nil, Err("MIXED_PVP", "cycle "+cid+" mixes multiple pvp groups")
	}
	pvpGroup := ""
	for g := range groups {
		pvpGroup = g
	}
	netJSON, _ := json.Marshal(net)
	c := &cycleRow{
		CycleID: cid, Jurisdiction: jur, Currency: cur, SettlementDate: sd,
		PvpGroup: pvpGroup, InstructionCount: count, Net: net, NetSum: netSum, ResidualMicros: residual,
	}
	if pvpGroup != "" {
		status := "PENDING_PVP"
		if existing.Status == "SUSPENDED_LIQUIDITY" {
			status = "SUSPENDED_LIQUIDITY"
		}
		if _, err := tx.Exec(ctx, `UPDATE cycles SET status=$2, pvp_group=$3, instruction_count=$4, net=$5,
			net_sum=$6, residual_micros=$7, updated_at=now() WHERE cycle_id=$1`,
			cid, status, pvpGroup, count, netJSON, netSum, residual); err != nil {
			return nil, Err("DB", err.Error())
		}
		c.Status = status
		return c, nil
	}
	// Same-currency multilateral netting: every debit bank must have enough available pool.
	banks := make([]string, 0, len(net))
	for b := range net {
		banks = append(banks, b)
	}
	sort.Strings(banks)
	var insufficient []insuff
	for _, b := range banks {
		need := -net[b]
		if need <= 0 {
			continue
		}
		p, err := loadPoolLocked(ctx, tx, b, cur)
		if err != nil {
			return nil, err
		}
		if p.Available() < need {
			insufficient = append(insufficient, insuff{Bank: b, NeedMinor: need, AvailableMinor: p.Available()})
		}
	}
	if len(insufficient) > 0 {
		if _, err := tx.Exec(ctx, `UPDATE cycles SET status='SUSPENDED_LIQUIDITY', pvp_group='', instruction_count=$2, net=$3,
			net_sum=$4, residual_micros=$5, updated_at=now() WHERE cycle_id=$1`,
			cid, count, netJSON, netSum, residual); err != nil {
			return nil, Err("DB", err.Error())
		}
		c.Status = "SUSPENDED_LIQUIDITY"
		c.Insuff = insufficient
		return c, nil
	}
	if _, err := tx.Exec(ctx, `UPDATE cycles SET status='SETTLING', pvp_group='', instruction_count=$2, net=$3,
		net_sum=$4, residual_micros=$5, updated_at=now() WHERE cycle_id=$1`,
		cid, count, netJSON, netSum, residual); err != nil {
		return nil, Err("DB", err.Error())
	}
	if err := settleCycleLocked(ctx, tx, c); err != nil {
		return nil, err
	}
	return c, nil
}

func (s *Store) RunCycles(ctx context.Context, args Args) (map[string]any, error) {
	dateStr := args.Str("date")
	sd, err := ParseDate(dateStr)
	if err != nil {
		return nil, Err("INVALID_DATE", "bad date "+dateStr)
	}
	jur := strings.ToUpper(args.Str("jurisdiction"))
	cur := strings.ToUpper(args.Str("currency"))
	idSet := map[string]bool{}
	rows, err := s.PG.Query(ctx, `SELECT cycle_id FROM instructions WHERE status='ACCEPTED' AND settlement_date=$1
		AND ($2='' OR jurisdiction=$2) AND ($3='' OR settlement_currency=$3)`, sd, jur, cur)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return nil, Err("DB", err.Error())
		}
		idSet[id] = true
	}
	rows.Close()
	rows, err = s.PG.Query(ctx, `SELECT cycle_id FROM cycles WHERE settlement_date=$1
		AND ($2='' OR jurisdiction=$2) AND ($3='' OR currency=$3)`, sd, jur, cur)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return nil, Err("DB", err.Error())
		}
		idSet[id] = true
	}
	rows.Close()
	ids := make([]string, 0, len(idSet))
	for id := range idSet {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	out := []map[string]any{}
	for _, id := range ids {
		tx, err := s.PG.Begin(ctx)
		if err != nil {
			return nil, Err("DB", err.Error())
		}
		c, err := runCycleGroup(ctx, tx, id)
		if err != nil {
			_ = tx.Rollback(ctx)
			if ae, ok := err.(*AppError); ok {
				return nil, ae
			}
			return nil, Err("DB", err.Error())
		}
		if err := tx.Commit(ctx); err != nil {
			return nil, Err("DB", err.Error())
		}
		out = append(out, cycleMap(c, c.Insuff))
	}
	return map[string]any{"date": FmtDate(sd), "cycles": out}, nil
}

func (s *Store) PvPSettle(ctx context.Context, args Args) (map[string]any, error) {
	group := args.Str("group")
	if group == "" {
		return nil, Err("INVALID_ARGUMENT", "group is required")
	}
	tx, err := s.PG.Begin(ctx)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	defer func() { _ = tx.Rollback(ctx) }()
	rows, err := tx.Query(ctx, "SELECT "+cycleCols+" FROM cycles WHERE pvp_group=$1 AND status IN ('PENDING_PVP','SUSPENDED_LIQUIDITY') ORDER BY cycle_id FOR UPDATE", group)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	var cycles []*cycleRow
	for rows.Next() {
		c, err := scanCycle(rows)
		if err != nil {
			rows.Close()
			return nil, Err("DB", err.Error())
		}
		cycles = append(cycles, c)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, Err("DB", err.Error())
	}
	rows.Close()
	if len(cycles) == 0 {
		// Idempotent replay when the whole group already settled.
		all, err := tx.Query(ctx, "SELECT "+cycleCols+" FROM cycles WHERE pvp_group=$1 ORDER BY cycle_id", group)
		if err != nil {
			return nil, Err("DB", err.Error())
		}
		var settled []*cycleRow
		for all.Next() {
			c, err := scanCycle(all)
			if err != nil {
				all.Close()
				return nil, Err("DB", err.Error())
			}
			settled = append(settled, c)
		}
		all.Close()
		if len(settled) == 0 {
			return nil, Err("NO_PENDING_PVP", "no cycles for pvp group "+group)
		}
		out := []map[string]any{}
		for _, c := range settled {
			if c.Status != "SETTLED" {
				return nil, Err("NO_PENDING_PVP", "pvp group "+group+" has no pending cycles")
			}
			out = append(out, cycleMap(c, nil))
		}
		if err := tx.Commit(ctx); err != nil {
			return nil, Err("DB", err.Error())
		}
		return map[string]any{"group": group, "cycles": out, "replay": true}, nil
	}
	// Aggregate debit requirements across every leg: all-or-nothing.
	type key struct{ bank, cur string }
	need := map[key]int64{}
	for _, c := range cycles {
		for b, v := range c.Net {
			if v < 0 {
				need[key{b, c.Currency}] += -v
			}
		}
	}
	keys := make([]key, 0, len(need))
	for k := range need {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(i, j int) bool {
		if keys[i].cur != keys[j].cur {
			return keys[i].cur < keys[j].cur
		}
		return keys[i].bank < keys[j].bank
	})
	var insufficient []insuff
	for _, k := range keys {
		p, err := loadPoolLocked(ctx, tx, k.bank, k.cur)
		if err != nil {
			return nil, err
		}
		if p.Available() < need[k] {
			insufficient = append(insufficient, insuff{Bank: k.bank, NeedMinor: need[k], AvailableMinor: p.Available()})
		}
	}
	if len(insufficient) > 0 {
		for _, c := range cycles {
			if _, err := tx.Exec(ctx, "UPDATE cycles SET status='SUSPENDED_LIQUIDITY', updated_at=now() WHERE cycle_id=$1", c.CycleID); err != nil {
				return nil, Err("DB", err.Error())
			}
			c.Status = "SUSPENDED_LIQUIDITY"
		}
		if err := tx.Commit(ctx); err != nil {
			return nil, Err("DB", err.Error())
		}
		out := []map[string]any{}
		for _, c := range cycles {
			out = append(out, cycleMap(c, insufficient))
		}
		return map[string]any{"group": group, "cycles": out, "replay": false}, nil
	}
	for _, c := range cycles {
		if err := settleCycleLocked(ctx, tx, c); err != nil {
			return nil, err
		}
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, Err("DB", err.Error())
	}
	out := []map[string]any{}
	for _, c := range cycles {
		out = append(out, cycleMap(c, nil))
	}
	return map[string]any{"group": group, "cycles": out, "replay": false}, nil
}

func (s *Store) PoolSet(ctx context.Context, args Args) (map[string]any, error) {
	bank := args.Str("bank")
	cur := strings.ToUpper(args.Str("currency"))
	if bank == "" || cur == "" {
		return nil, Err("INVALID_ARGUMENT", "bank and currency are required")
	}
	if _, ok := s.Cal.Exponent(cur); !ok {
		return nil, Err("UNKNOWN_CURRENCY", cur)
	}
	opening := args.Int64("opening", 0)
	deposits := args.Int64("deposits", 0)
	reserves := args.Int64("reserves", 0)
	encumb := args.Int64("encumbrances", 0)
	if opening < 0 || deposits < 0 || reserves < 0 || encumb < 0 {
		return nil, Err("INVALID_ARGUMENT", "pool components must be non-negative")
	}
	has := func(k string) bool { v, ok := args[k]; return ok && v != nil }
	_, err := s.PG.Exec(ctx, `INSERT INTO pools (bank, currency, opening_minor, deposits_confirmed_minor, reserves_minor, encumbrances_minor)
		VALUES ($1,$2,$3,$4,$5,$6)
		ON CONFLICT (bank, currency) DO UPDATE SET
			opening_minor=CASE WHEN $7 THEN EXCLUDED.opening_minor ELSE pools.opening_minor END,
			deposits_confirmed_minor=CASE WHEN $8 THEN EXCLUDED.deposits_confirmed_minor ELSE pools.deposits_confirmed_minor END,
			reserves_minor=CASE WHEN $9 THEN EXCLUDED.reserves_minor ELSE pools.reserves_minor END,
			encumbrances_minor=CASE WHEN $10 THEN EXCLUDED.encumbrances_minor ELSE pools.encumbrances_minor END`,
		bank, cur, opening, deposits, reserves, encumb,
		has("opening"), has("deposits"), has("reserves"), has("encumbrances"))
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	return s.poolShowOne(ctx, bank, cur)
}

func (s *Store) poolShowOne(ctx context.Context, bank, cur string) (map[string]any, error) {
	var p poolRow
	err := s.PG.QueryRow(ctx, `SELECT bank, currency, opening_minor, deposits_confirmed_minor, reserves_minor,
		encumbrances_minor, used_minor FROM pools WHERE bank=$1 AND currency=$2`, bank, cur).
		Scan(&p.Bank, &p.Currency, &p.Opening, &p.Deposits, &p.Reserves, &p.Encumb, &p.Used)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	return poolMap(p), nil
}

func poolMap(p poolRow) map[string]any {
	return map[string]any{
		"bank": p.Bank, "currency": p.Currency, "opening_minor": p.Opening,
		"deposits_confirmed_minor": p.Deposits, "reserves_minor": p.Reserves,
		"encumbrances_minor": p.Encumb, "used_minor": p.Used, "available_minor": p.Available(),
	}
}

func (s *Store) PoolShow(ctx context.Context, args Args) (map[string]any, error) {
	bank := args.Str("bank")
	cur := strings.ToUpper(args.Str("currency"))
	rows, err := s.PG.Query(ctx, `SELECT bank, currency, opening_minor, deposits_confirmed_minor, reserves_minor,
		encumbrances_minor, used_minor FROM pools WHERE ($1='' OR bank=$1) AND ($2='' OR currency=$2) ORDER BY bank, currency`, bank, cur)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	defer rows.Close()
	out := []map[string]any{}
	for rows.Next() {
		var p poolRow
		if err := rows.Scan(&p.Bank, &p.Currency, &p.Opening, &p.Deposits, &p.Reserves, &p.Encumb, &p.Used); err != nil {
			return nil, Err("DB", err.Error())
		}
		out = append(out, poolMap(p))
	}
	if err := rows.Err(); err != nil {
		return nil, Err("DB", err.Error())
	}
	return map[string]any{"count": len(out), "pools": out}, nil
}
