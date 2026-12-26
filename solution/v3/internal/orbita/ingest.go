package orbita

import (
	"bufio"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"math/big"
	"os"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

func newRat(s string) (*big.Rat, bool) {
	r, ok := new(big.Rat).SetString(strings.TrimSpace(s))
	if !ok || r.Sign() <= 0 {
		return nil, false
	}
	return r, true
}

type Instruction struct {
	InstructionID      string `json:"instruction_id"`
	Jurisdiction       string `json:"jurisdiction"`
	PayerBank          string `json:"payer_bank"`
	PayeeBank          string `json:"payee_bank"`
	SourceCurrency     string `json:"source_currency"`
	SourceAmountMinor  int64  `json:"source_amount_minor"`
	SettlementCurrency string `json:"settlement_currency"`
	SettlementDate     string `json:"settlement_date"`
	CreatedAt          string `json:"created_at"`
	PvpGroup           string `json:"pvp_group"`
}

type Prepared struct {
	In             Instruction
	RejectCode     string
	Requested      time.Time
	CreatedAt      time.Time
	ShadowDate     time.Time
	CycleDate      time.Time
	CycleID        string
	FX             *Quote
	SettleMinor    int64
	ResidualMicros int64
}

// PrepareInstruction performs deterministic validation and date/FX derivation.
// Business rejections are returned as Prepared.RejectCode; malformed input is an error.
func (s *Store) PrepareInstruction(ctx context.Context, in Instruction) (*Prepared, error) {
	in.InstructionID = strings.TrimSpace(in.InstructionID)
	in.Jurisdiction = strings.ToUpper(strings.TrimSpace(in.Jurisdiction))
	in.PayerBank = strings.TrimSpace(in.PayerBank)
	in.PayeeBank = strings.TrimSpace(in.PayeeBank)
	in.SourceCurrency = strings.ToUpper(strings.TrimSpace(in.SourceCurrency))
	in.SettlementCurrency = strings.ToUpper(strings.TrimSpace(in.SettlementCurrency))
	in.SettlementDate = strings.TrimSpace(in.SettlementDate)
	in.CreatedAt = strings.TrimSpace(in.CreatedAt)
	in.PvpGroup = strings.TrimSpace(in.PvpGroup)
	p := &Prepared{In: in}
	if in.InstructionID == "" {
		return nil, Err("INVALID_INSTRUCTION", "instruction_id is required")
	}
	req, err := ParseDate(in.SettlementDate)
	if err != nil {
		return nil, Err("INVALID_INSTRUCTION", "bad settlement_date: "+in.SettlementDate)
	}
	created, err := time.Parse(time.RFC3339, in.CreatedAt)
	if err != nil {
		return nil, Err("INVALID_INSTRUCTION", "bad created_at: "+in.CreatedAt)
	}
	p.Requested = req
	p.CreatedAt = created.UTC()
	p.ShadowDate = req
	if _, ok := s.Cal.Jurisdictions[in.Jurisdiction]; !ok {
		p.RejectCode = "UNKNOWN_JURISDICTION"
		return p, nil
	}
	if _, ok := s.Cal.Exponent(in.SourceCurrency); !ok {
		p.RejectCode = "UNKNOWN_CURRENCY"
		return p, nil
	}
	if _, ok := s.Cal.Exponent(in.SettlementCurrency); !ok {
		p.RejectCode = "UNKNOWN_CURRENCY"
		return p, nil
	}
	shadow, err := s.Cal.NormalizeCycleDate(in.Jurisdiction, req, p.CreatedAt)
	if err != nil {
		return nil, err
	}
	p.ShadowDate = shadow
	if in.PayerBank == "" || in.PayeeBank == "" {
		p.RejectCode = "INVALID_BANK"
		return p, nil
	}
	if in.PayerBank == in.PayeeBank {
		p.RejectCode = "SELF_PAYMENT"
		return p, nil
	}
	if in.SourceAmountMinor <= 0 {
		p.RejectCode = "INVALID_AMOUNT"
		return p, nil
	}
	if in.SourceCurrency == in.SettlementCurrency {
		p.SettleMinor = in.SourceAmountMinor
	} else {
		q, err := s.SelectQuote(ctx, in.SourceCurrency, in.SettlementCurrency, p.CreatedAt)
		if err != nil {
			return nil, err
		}
		if q == nil {
			p.RejectCode = "NO_QUOTE"
			return p, nil
		}
		se, _ := s.Cal.Exponent(in.SourceCurrency)
		de, _ := s.Cal.Exponent(in.SettlementCurrency)
		settled, residual, err := ConvertMinor(in.SourceAmountMinor, q.Rate, se, de)
		if err != nil {
			return nil, err
		}
		p.FX = q
		p.SettleMinor = settled
		p.ResidualMicros = residual
	}
	// Late-arriving instructions roll to the next business day while their target
	// cycle is already sealed (SETTLED or REVERSED). A suspended/pending cycle is not sealed.
	d := shadow
	for i := 0; i < 500; i++ {
		cid := fmt.Sprintf("%s:%s:%s", FmtDate(d), in.Jurisdiction, in.SettlementCurrency)
		var status string
		err := s.PG.QueryRow(ctx, "SELECT status FROM cycles WHERE cycle_id=$1", cid).Scan(&status)
		if errors.Is(err, pgx.ErrNoRows) {
			break
		}
		if err != nil {
			return nil, Err("DB", err.Error())
		}
		if status == "SETTLED" || status == "REVERSED" {
			d = s.Cal.NextBusinessDay(in.Jurisdiction, d)
			continue
		}
		break
	}
	p.CycleDate = d
	p.CycleID = fmt.Sprintf("%s:%s:%s", FmtDate(d), in.Jurisdiction, in.SettlementCurrency)
	return p, nil
}

func (s *Store) DecideRoute(ctx context.Context, shadowDate time.Time, jurisdiction string) (string, error) {
	var mode string
	var eff time.Time
	err := s.PG.QueryRow(ctx, "SELECT mode, effective_date FROM routing_state WHERE jurisdiction=$1", jurisdiction).Scan(&mode, &eff)
	if errors.Is(err, pgx.ErrNoRows) {
		return "DUAL", nil
	}
	if err != nil {
		return "", Err("DB", err.Error())
	}
	if shadowDate.Before(eff) {
		return "DUAL", nil
	}
	if mode != "V3" && mode != "LEGACY" {
		return "DUAL", nil
	}
	return mode, nil
}

type ProcessOutcome struct {
	Result     string `json:"result"`
	RejectCode string `json:"reject_code,omitempty"`
}

func (s *Store) legacyExists(ctx context.Context, id string) (bool, error) {
	var one int
	err := s.MY.QueryRowContext(ctx, "SELECT 1 FROM legacy_instructions WHERE instruction_id=?", id).Scan(&one)
	if errors.Is(err, sql.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	return true, nil
}

func (s *Store) insertLegacyIgnore(ctx context.Context, p *Prepared) error {
	_, err := s.MY.ExecContext(ctx, `INSERT INTO legacy_instructions
		(instruction_id, jurisdiction, payer_bank, payee_bank, source_currency, source_amount_minor,
		 settlement_currency, settlement_date, created_at, pvp_group)
		VALUES (?,?,?,?,?,?,?,?,?,?)
		ON DUPLICATE KEY UPDATE instruction_id=instruction_id`,
		p.In.InstructionID, p.In.Jurisdiction, p.In.PayerBank, p.In.PayeeBank,
		p.In.SourceCurrency, p.In.SourceAmountMinor, p.In.SettlementCurrency,
		FmtDate(p.Requested), p.CreatedAt.UTC(), p.In.PvpGroup)
	if err != nil {
		return Err("LEGACY_WRITE", err.Error())
	}
	return nil
}

// ProcessPrepared writes one instruction according to route. writeLegacy is true
// only for live DUAL/V3/LEGACY ingestion; backfill preserves existing legacy rows.
func (s *Store) ProcessPrepared(ctx context.Context, p *Prepared, route string, writeLegacy bool) (ProcessOutcome, error) {
	if route == "LEGACY" {
		exists, err := s.legacyExists(ctx, p.In.InstructionID)
		if err != nil {
			return ProcessOutcome{}, Err("LEGACY_READ", err.Error())
		}
		if exists {
			return ProcessOutcome{Result: "duplicate"}, nil
		}
		if writeLegacy && p.RejectCode == "" {
			if err := s.insertLegacyIgnore(ctx, p); err != nil {
				return ProcessOutcome{}, err
			}
		}
		if p.RejectCode != "" {
			return ProcessOutcome{Result: "rejected", RejectCode: p.RejectCode}, nil
		}
		return ProcessOutcome{Result: "legacy"}, nil
	}
	var existingStatus string
	err := s.PG.QueryRow(ctx, "SELECT status FROM instructions WHERE instruction_id=$1", p.In.InstructionID).Scan(&existingStatus)
	if err == nil {
		if writeLegacy && route == "DUAL" && existingStatus == "ACCEPTED" {
			if err := s.insertLegacyIgnore(ctx, p); err != nil {
				return ProcessOutcome{}, err
			}
		}
		return ProcessOutcome{Result: "duplicate"}, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return ProcessOutcome{}, Err("DB", err.Error())
	}
	status := "ACCEPTED"
	rejectCode := ""
	if p.RejectCode != "" {
		status = "REJECTED"
		rejectCode = p.RejectCode
	}
	var fxSource, fxRate string
	var fxEff *time.Time
	var settleAmt, residual int64
	cycleID := ""
	settleDate := p.Requested
	if status == "ACCEPTED" {
		settleDate = p.CycleDate
		cycleID = p.CycleID
		settleAmt = p.SettleMinor
		residual = p.ResidualMicros
		if p.FX != nil {
			fxSource = p.FX.Source
			fxRate = p.FX.Rate
			eff := p.FX.EffectiveAt.UTC()
			fxEff = &eff
		}
	}
	tag, err := s.PG.Exec(ctx, `INSERT INTO instructions
		(instruction_id, jurisdiction, payer_bank, payee_bank, source_currency, source_amount_minor,
		 settlement_currency, requested_date, settlement_date, created_at, pvp_group, status, reject_code,
		 fx_source, fx_rate, fx_effective_at, settle_amount_minor, residual_micros, cycle_id, routed_mode)
		VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20)
		ON CONFLICT (instruction_id) DO NOTHING`,
		p.In.InstructionID, p.In.Jurisdiction, p.In.PayerBank, p.In.PayeeBank, p.In.SourceCurrency,
		p.In.SourceAmountMinor, p.In.SettlementCurrency, p.Requested, settleDate, p.CreatedAt,
		p.In.PvpGroup, status, rejectCode, fxSource, fxRate, fxEff, settleAmt, residual, cycleID, route)
	if err != nil {
		return ProcessOutcome{}, Err("DB", err.Error())
	}
	if tag.RowsAffected() == 0 {
		return ProcessOutcome{Result: "duplicate"}, nil
	}
	if writeLegacy && route == "DUAL" && status == "ACCEPTED" {
		if err := s.insertLegacyIgnore(ctx, p); err != nil {
			return ProcessOutcome{}, err
		}
	}
	if status == "REJECTED" {
		return ProcessOutcome{Result: "rejected", RejectCode: rejectCode}, nil
	}
	return ProcessOutcome{Result: "accepted"}, nil
}

func (s *Store) IngestFile(ctx context.Context, path string) (map[string]any, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, Err("INGEST_FILE", "cannot open "+path+": "+err.Error())
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 1<<20), 16<<20)
	codes := map[string]int{}
	routed := map[string]int{}
	processed, accepted, rejected, duplicates := 0, 0, 0, 0
	lineNo := 0
	for sc.Scan() {
		lineNo++
		line := strings.TrimSpace(sc.Text())
		if line == "" {
			continue
		}
		var in Instruction
		if err := json.Unmarshal([]byte(line), &in); err != nil {
			return nil, Err("BAD_INSTRUCTION_LINE", fmt.Sprintf("line %d: %v", lineNo, err))
		}
		p, err := s.PrepareInstruction(ctx, in)
		if err != nil {
			return nil, err
		}
		processed++
		route, err := s.DecideRoute(ctx, p.ShadowDate, p.In.Jurisdiction)
		if err != nil {
			return nil, err
		}
		writeLegacy := p.RejectCode == ""
		out, err := s.ProcessPrepared(ctx, p, route, writeLegacy)
		if err != nil {
			return nil, err
		}
		switch out.Result {
		case "accepted", "legacy":
			accepted++
			routed[route]++
		case "rejected":
			rejected++
			codes[out.RejectCode]++
			routed[route]++
		case "duplicate":
			duplicates++
		}
	}
	if err := sc.Err(); err != nil {
		return nil, Err("INGEST_FILE", err.Error())
	}
	return map[string]any{
		"processed": processed, "accepted": accepted, "rejected": rejected, "duplicates": duplicates,
		"rejected_codes": codes, "routed": routed,
	}, nil
}

func (s *Store) InboxList(ctx context.Context, args Args) (map[string]any, error) {
	status := "ACCEPTED"
	if args.Bool("all", false) {
		status = ""
	} else if v := strings.ToUpper(args.Str("status")); v != "" {
		status = v
	}
	q := `SELECT instruction_id, jurisdiction, payer_bank, payee_bank, source_currency, source_amount_minor,
		settlement_currency, requested_date, settlement_date, created_at, pvp_group, status, reject_code,
		fx_source, fx_rate, fx_effective_at, settle_amount_minor, residual_micros, cycle_id, routed_mode
		FROM instructions WHERE 1=1`
	argsList := []any{}
	add := func(cond string, v any) {
		argsList = append(argsList, v)
		q += fmt.Sprintf(cond, len(argsList))
	}
	if status != "" {
		add(" AND status=$%d", status)
	}
	if v := strings.ToUpper(args.Str("jurisdiction")); v != "" {
		add(" AND jurisdiction=$%d", v)
	}
	if v := args.Str("date"); v != "" {
		add(" AND settlement_date=$%d", v)
	}
	if v := args.Str("cycle_id"); v != "" {
		add(" AND cycle_id=$%d", v)
	}
	if v := strings.ToUpper(args.Str("settlement_currency")); v != "" {
		add(" AND settlement_currency=$%d", v)
	}
	q += " ORDER BY instruction_id"
	rows, err := s.PG.Query(ctx, q, argsList...)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	defer rows.Close()
	out := []map[string]any{}
	for rows.Next() {
		var id, jur, payer, payee, srcCur, settleCur, group, st, rej, fxSource, fxRate, cycleID, routedMode string
		var srcAmt, settleAmt, residual int64
		var reqDate, settleDate, createdAt time.Time
		var fxEff *time.Time
		if err := rows.Scan(&id, &jur, &payer, &payee, &srcCur, &srcAmt, &settleCur, &reqDate, &settleDate,
			&createdAt, &group, &st, &rej, &fxSource, &fxRate, &fxEff, &settleAmt, &residual, &cycleID, &routedMode); err != nil {
			return nil, Err("DB", err.Error())
		}
		rec := map[string]any{
			"instruction_id": id, "jurisdiction": jur, "payer_bank": payer, "payee_bank": payee,
			"source_currency": srcCur, "source_amount_minor": srcAmt, "settlement_currency": settleCur,
			"requested_date": FmtDate(reqDate), "settlement_date": FmtDate(settleDate),
			"created_at": createdAt.UTC().Format(time.RFC3339Nano), "pvp_group": group,
			"status": st, "reject_code": rej, "fx_source": fxSource, "fx_rate": fxRate,
			"settle_amount_minor": settleAmt, "residual_micros": residual, "cycle_id": cycleID,
			"routed_mode": routedMode,
		}
		if fxEff != nil {
			rec["fx_effective_at"] = fxEff.UTC().Format(time.RFC3339)
		}
		out = append(out, rec)
	}
	if err := rows.Err(); err != nil {
		return nil, Err("DB", err.Error())
	}
	return map[string]any{"count": len(out), "instructions": out}, nil
}

func (s *Store) Backfill(ctx context.Context, batch int) (map[string]any, error) {
	if batch <= 0 {
		batch = 500
	}
	if batch > 5000 {
		batch = 5000
	}
	var last string
	var done bool
	err := s.PG.QueryRow(ctx, "SELECT last_legacy_id, done FROM backfill_state WHERE id=1").Scan(&last, &done)
	if errors.Is(err, pgx.ErrNoRows) {
		if _, e := s.PG.Exec(ctx, "INSERT INTO backfill_state (id, last_legacy_id, done) VALUES (1,'',false) ON CONFLICT (id) DO NOTHING"); e != nil {
			return nil, Err("DB", e.Error())
		}
		last, done = "", false
	} else if err != nil {
		return nil, Err("DB", err.Error())
	}
	if done {
		return map[string]any{"scanned": 0, "inserted": 0, "duplicates": 0, "rejected": 0, "last_id": last, "done": true, "more": false}, nil
	}
	rows, err := s.MY.QueryContext(ctx, `SELECT instruction_id, jurisdiction, payer_bank, payee_bank,
		source_currency, source_amount_minor, settlement_currency, DATE_FORMAT(settlement_date,'%Y-%m-%d'),
		created_at, pvp_group FROM legacy_instructions WHERE instruction_id > ? ORDER BY instruction_id LIMIT ?`, last, batch)
	if err != nil {
		return nil, Err("BACKFILL_READ", err.Error())
	}
	type legacyRow struct {
		id, jur, payer, payee, srcCur, settleCur, settleDate, group string
		amount                                                      int64
		created                                                     time.Time
	}
	var list []legacyRow
	for rows.Next() {
		var r legacyRow
		if err := rows.Scan(&r.id, &r.jur, &r.payer, &r.payee, &r.srcCur, &r.amount, &r.settleCur, &r.settleDate, &r.created, &r.group); err != nil {
			rows.Close()
			return nil, Err("BACKFILL_READ", err.Error())
		}
		list = append(list, r)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, Err("BACKFILL_READ", err.Error())
	}
	rows.Close()
	scanned, inserted, duplicates, rejected := 0, 0, 0, 0
	lastKey := last
	for _, r := range list {
		scanned++
		in := Instruction{
			InstructionID: r.id, Jurisdiction: r.jur, PayerBank: r.payer, PayeeBank: r.payee,
			SourceCurrency: r.srcCur, SourceAmountMinor: r.amount, SettlementCurrency: r.settleCur,
			SettlementDate: r.settleDate, CreatedAt: r.created.UTC().Format(time.RFC3339Nano), PvpGroup: r.group,
		}
		p, err := s.PrepareInstruction(ctx, in)
		if err != nil {
			if ae := AsAppError(err); ae.Code == "INVALID_INSTRUCTION" {
				rejected++
				lastKey = r.id
				continue
			}
			return nil, err
		}
		if p.RejectCode != "" {
			rejected++
			lastKey = r.id
			continue
		}
		out, err := s.ProcessPrepared(ctx, p, "DUAL", false)
		if err != nil {
			return nil, err
		}
		switch out.Result {
		case "accepted":
			inserted++
		case "duplicate":
			duplicates++
		case "rejected":
			rejected++
		}
		lastKey = r.id
	}
	more := len(list) == batch
	done = !more
	if _, err := s.PG.Exec(ctx, "UPDATE backfill_state SET last_legacy_id=$1, done=$2 WHERE id=1", lastKey, done); err != nil {
		return nil, Err("DB", err.Error())
	}
	return map[string]any{
		"scanned": scanned, "inserted": inserted, "duplicates": duplicates, "rejected": rejected,
		"last_id": lastKey, "done": done, "more": more,
	}, nil
}

func (s *Store) LegacySummary(ctx context.Context) (map[string]any, error) {
	total := 0
	if err := s.MY.QueryRowContext(ctx, "SELECT COUNT(*) FROM legacy_instructions").Scan(&total); err != nil {
		return nil, Err("LEGACY_READ", err.Error())
	}
	byJur := map[string]int{}
	rows, err := s.MY.QueryContext(ctx, "SELECT jurisdiction, COUNT(*) FROM legacy_instructions GROUP BY jurisdiction")
	if err != nil {
		return nil, Err("LEGACY_READ", err.Error())
	}
	for rows.Next() {
		var j string
		var n int
		if err := rows.Scan(&j, &n); err != nil {
			rows.Close()
			return nil, Err("LEGACY_READ", err.Error())
		}
		byJur[j] = n
	}
	rows.Close()
	fxQuotes := 0
	_ = s.MY.QueryRowContext(ctx, "SELECT COUNT(*) FROM legacy_fx_quotes").Scan(&fxQuotes)
	settlements := 0
	_ = s.MY.QueryRowContext(ctx, "SELECT COUNT(*) FROM legacy_settlements").Scan(&settlements)
	mirrorEntries := 0
	_ = s.MY.QueryRowContext(ctx, "SELECT COUNT(*) FROM legacy_mirror_entries").Scan(&mirrorEntries)
	mirrorNet := map[string]int64{}
	mirrorKinds := map[string]int{}
	mrows, err := s.MY.QueryContext(ctx, "SELECT jurisdiction, kind, COUNT(*), COALESCE(SUM(amount_minor),0) FROM legacy_mirror_entries GROUP BY jurisdiction, kind")
	if err != nil {
		return nil, Err("LEGACY_READ", err.Error())
	}
	for mrows.Next() {
		var j, kind string
		var cnt int
		var sum int64
		if err := mrows.Scan(&j, &kind, &cnt, &sum); err != nil {
			mrows.Close()
			return nil, Err("LEGACY_READ", err.Error())
		}
		mirrorNet[j] += sum
		mirrorKinds[kind] += cnt
	}
	mrows.Close()
	return map[string]any{
		"legacy_instructions": total, "by_jurisdiction": byJur, "legacy_fx_quotes": fxQuotes,
		"legacy_settlements": settlements, "mirror_entries": mirrorEntries,
		"mirror_net_by_jurisdiction": mirrorNet, "mirror_kinds": mirrorKinds,
	}, nil
}
