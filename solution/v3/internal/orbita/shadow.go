package orbita

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"reflect"
	"sort"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

type shadowGroup struct {
	Jurisdiction   string           `json:"jurisdiction"`
	Currency       string           `json:"currency"`
	Date           string           `json:"date"`
	Count          int              `json:"count"`
	DebitTotal     int64            `json:"debit_total"`
	CreditTotal    int64            `json:"credit_total"`
	NetByBank      map[string]int64 `json:"net_by_bank"`
	ResidualMicros int64            `json:"residual_micros"`
}

type shadowReport struct {
	Date         string        `json:"date"`
	Jurisdiction string        `json:"jurisdiction"`
	Groups       []shadowGroup `json:"groups"`
}

type shadowMismatch struct {
	Key    string `json:"key"`
	Field  string `json:"field"`
	V3     any    `json:"v3"`
	Legacy any    `json:"legacy"`
}

func groupKey(j, cur, d string) string { return j + "|" + cur + "|" + d }

// runLegacyShadow invokes the independent Python monolith shadow report over MariaDB.
func (s *Store) runLegacyShadow(ctx context.Context, dateStr, jur string) (*shadowReport, error) {
	argv := []string{"-m", "legacy", "shadow-report", "--date", dateStr}
	if jur != "" {
		argv = append(argv, "--jurisdiction", jur)
	}
	cmd := exec.CommandContext(ctx, s.Cfg.LegacyPython, argv...)
	cmd.Dir = s.Cfg.Workspace
	cmd.Env = append(os.Environ(), "PYTHONPATH="+s.Cfg.Workspace, "ORBITA_CALENDAR="+s.Cfg.CalendarPath)
	var stderr strings.Builder
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		return nil, Err("LEGACY_SHADOW_FAILED", "legacy shadow-report failed: "+err.Error()+" stderr="+stderr.String())
	}
	var rep shadowReport
	if err := json.Unmarshal(out, &rep); err != nil {
		return nil, Err("LEGACY_SHADOW_FAILED", "legacy output is not JSON: "+err.Error())
	}
	if rep.Groups == nil {
		rep.Groups = []shadowGroup{}
	}
	return &rep, nil
}

func (s *Store) shadowProjection(ctx context.Context, dateStr, jurFilter string) ([]shadowGroup, error) {
	rows, err := s.PG.Query(ctx, `SELECT jurisdiction, source_currency, payer_bank, payee_bank, source_amount_minor,
		residual_micros, requested_date, created_at FROM instructions WHERE status='ACCEPTED' ORDER BY instruction_id`)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	defer rows.Close()
	buckets := map[string]*shadowGroup{}
	for rows.Next() {
		var jur, cur, payer, payee string
		var amount, residual int64
		var reqDate, createdAt time.Time
		if err := rows.Scan(&jur, &cur, &payer, &payee, &amount, &residual, &reqDate, &createdAt); err != nil {
			return nil, Err("DB", err.Error())
		}
		if jurFilter != "" && jur != jurFilter {
			continue
		}
		shadowDate, err := s.Cal.NormalizeCycleDate(jur, reqDate, createdAt)
		if err != nil {
			return nil, err
		}
		if FmtDate(shadowDate) != dateStr {
			continue
		}
		k := groupKey(jur, cur, dateStr)
		g := buckets[k]
		if g == nil {
			g = &shadowGroup{Jurisdiction: jur, Currency: cur, Date: dateStr, NetByBank: map[string]int64{}}
			buckets[k] = g
		}
		g.Count++
		g.DebitTotal += amount
		g.CreditTotal += amount
		g.NetByBank[payer] -= amount
		g.NetByBank[payee] += amount
		g.ResidualMicros += residual
	}
	if err := rows.Err(); err != nil {
		return nil, Err("DB", err.Error())
	}
	out := make([]shadowGroup, 0, len(buckets))
	for _, g := range buckets {
		out = append(out, *g)
	}
	sort.Slice(out, func(i, j int) bool { return groupKey(out[i].Jurisdiction, out[i].Currency, out[i].Date) < groupKey(out[j].Jurisdiction, out[j].Currency, out[j].Date) })
	return out, nil
}

func compareShadowGroup(v3, legacy shadowGroup) (bool, []shadowMismatch) {
	k := groupKey(v3.Jurisdiction, v3.Currency, v3.Date)
	var mm []shadowMismatch
	add := func(field string, a, b any) {
		mm = append(mm, shadowMismatch{Key: k, Field: field, V3: a, Legacy: b})
	}
	if v3.Count != legacy.Count {
		add("count", v3.Count, legacy.Count)
	}
	if v3.DebitTotal != legacy.DebitTotal {
		add("debit_total", v3.DebitTotal, legacy.DebitTotal)
	}
	if v3.CreditTotal != legacy.CreditTotal {
		add("credit_total", v3.CreditTotal, legacy.CreditTotal)
	}
	if v3.ResidualMicros != legacy.ResidualMicros {
		add("residual_micros", v3.ResidualMicros, legacy.ResidualMicros)
	}
	if !reflect.DeepEqual(v3.NetByBank, legacy.NetByBank) {
		add("net_by_bank", v3.NetByBank, legacy.NetByBank)
	}
	return len(mm) == 0, mm
}

func (s *Store) ShadowCompare(ctx context.Context, args Args) (map[string]any, error) {
	dateStr := args.Str("date")
	if _, err := ParseDate(dateStr); err != nil {
		return nil, Err("INVALID_DATE", "bad date "+dateStr)
	}
	jur := strings.ToUpper(args.Str("jurisdiction"))
	legacy, err := s.runLegacyShadow(ctx, dateStr, jur)
	if err != nil {
		return nil, err
	}
	v3Groups, err := s.shadowProjection(ctx, dateStr, jur)
	if err != nil {
		return nil, err
	}
	v3Map := map[string]shadowGroup{}
	legacyMap := map[string]shadowGroup{}
	for _, g := range v3Groups {
		v3Map[groupKey(g.Jurisdiction, g.Currency, g.Date)] = g
	}
	for _, g := range legacy.Groups {
		if jur != "" && g.Jurisdiction != jur {
			continue
		}
		if g.Date == "" {
			g.Date = dateStr
		}
		legacyMap[groupKey(g.Jurisdiction, g.Currency, g.Date)] = g
	}
	allKeys := map[string]bool{}
	for k := range v3Map {
		allKeys[k] = true
	}
	for k := range legacyMap {
		allKeys[k] = true
	}
	keys := make([]string, 0, len(allKeys))
	for k := range allKeys {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	var allMismatches []shadowMismatch
	perJur := map[string]map[string]any{}
	ensureJur := func(j string) map[string]any {
		if _, ok := perJur[j]; !ok {
			perJur[j] = map[string]any{"pass": true, "groups_compared": 0, "mismatches": []shadowMismatch{}}
		}
		return perJur[j]
	}
	jurSet := map[string]bool{}
	if jur != "" {
		jurSet[jur] = true
	}
	for _, k := range keys {
		parts := strings.SplitN(k, "|", 3)
		j := parts[0]
		jurSet[j] = true
		v3g, hasV3 := v3Map[k]
		lg, hasLg := legacyMap[k]
		pj := ensureJur(j)
		pj["groups_compared"] = pj["groups_compared"].(int) + 1
		if !hasV3 || !hasLg {
			field := "missing_in_v3"
			if !hasV3 {
				field = "missing_in_v3"
			}
			if !hasLg {
				field = "missing_in_legacy"
			}
			mm := shadowMismatch{Key: k, Field: field, V3: hasV3, Legacy: hasLg}
			allMismatches = append(allMismatches, mm)
			pj["pass"] = false
			pj["mismatches"] = append(pj["mismatches"].([]shadowMismatch), mm)
			continue
		}
		ok, mm := compareShadowGroup(v3g, lg)
		if !ok {
			allMismatches = append(allMismatches, mm...)
			pj["pass"] = false
			pj["mismatches"] = append(pj["mismatches"].([]shadowMismatch), mm...)
		}
	}
	jurs := make([]string, 0, len(jurSet))
	for j := range jurSet {
		jurs = append(jurs, j)
	}
	sort.Strings(jurs)
	for _, j := range jurs {
		pj := ensureJur(j)
		mm, _ := json.Marshal(pj["mismatches"])
		pj["mismatches"] = pj["mismatches"]
		_, err := s.PG.Exec(ctx, `INSERT INTO shadow_results (jurisdiction, date, pass, groups_compared, mismatches, checked_at)
			VALUES ($1,$2,$3,$4,$5,now())
			ON CONFLICT (jurisdiction, date) DO UPDATE SET pass=EXCLUDED.pass, groups_compared=EXCLUDED.groups_compared,
				mismatches=EXCLUDED.mismatches, checked_at=now()`,
			j, dateStr, pj["pass"].(bool), pj["groups_compared"].(int), mm)
		if err != nil {
			return nil, Err("DB", err.Error())
		}
	}
	if allMismatches == nil {
		allMismatches = []shadowMismatch{}
	}
	overall := len(allMismatches) == 0
	return map[string]any{
		"date": dateStr, "jurisdiction": jur, "pass": overall,
		"groups_v3": len(v3Map), "groups_legacy": len(legacyMap), "groups_compared": len(keys),
		"mismatches": allMismatches, "per_jurisdiction": perJur,
	}, nil
}

func (s *Store) CutoverPromote(ctx context.Context, args Args) (map[string]any, error) {
	jur := strings.ToUpper(args.Str("jurisdiction"))
	dateStr := args.Str("date")
	sd, err := ParseDate(dateStr)
	if err != nil {
		return nil, Err("INVALID_DATE", "bad date "+dateStr)
	}
	window := datesInWindow(sd, 10)
	rows, err := s.PG.Query(ctx, `SELECT date, pass, groups_compared, mismatches FROM shadow_results
		WHERE jurisdiction=$1 AND date >= $2 AND date <= $3 ORDER BY date`, jur, window[0], window[len(window)-1])
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	found := map[string]bool{}
	var failed []string
	totalGroups := 0
	for rows.Next() {
		var d time.Time
		var pass bool
		var groups int
		var mm []byte
		if err := rows.Scan(&d, &pass, &groups, &mm); err != nil {
			rows.Close()
			return nil, Err("DB", err.Error())
		}
		ds := FmtDate(d)
		found[ds] = true
		if !pass {
			failed = append(failed, ds)
		}
		totalGroups += groups
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, Err("DB", err.Error())
	}
	rows.Close()
	var missing []string
	for _, d := range window {
		if !found[d] {
			missing = append(missing, d)
		}
	}
	sort.Strings(failed)
	if len(missing) > 0 || len(failed) > 0 || totalGroups < 10 {
		return nil, Err("SHADOW_GATE_FAILED", "shadow gate requires 10 consecutive passing days and at least 10 compared groups", map[string]any{
			"jurisdiction": jur, "date": dateStr, "required_window": window, "missing_dates": missing,
			"failed_dates": failed, "total_groups": totalGroups,
		})
	}
	if _, err := s.PG.Exec(ctx, `INSERT INTO routing_state (jurisdiction, mode, effective_date, updated_at)
		VALUES ($1,'V3',$2,now()) ON CONFLICT (jurisdiction) DO UPDATE SET mode='V3', effective_date=EXCLUDED.effective_date, updated_at=now()`,
		jur, sd); err != nil {
		return nil, Err("DB", err.Error())
	}
	return map[string]any{"jurisdiction": jur, "mode": "V3", "effective_date": dateStr, "window": window, "total_groups": totalGroups}, nil
}

func (s *Store) CutoverStatus(ctx context.Context, args Args) (map[string]any, error) {
	jur := strings.ToUpper(args.Str("jurisdiction"))
	rows, err := s.PG.Query(ctx, `SELECT jurisdiction, mode, effective_date FROM routing_state
		WHERE ($1='' OR jurisdiction=$1) ORDER BY jurisdiction`, jur)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	defer rows.Close()
	out := []map[string]any{}
	for rows.Next() {
		var j, mode string
		var eff time.Time
		if err := rows.Scan(&j, &mode, &eff); err != nil {
			return nil, Err("DB", err.Error())
		}
		out = append(out, map[string]any{"jurisdiction": j, "mode": mode, "effective_date": FmtDate(eff)})
	}
	if err := rows.Err(); err != nil {
		return nil, Err("DB", err.Error())
	}
	return map[string]any{"states": out, "default_mode": "DUAL"}, nil
}

func (s *Store) Rollback(ctx context.Context, args Args) (map[string]any, error) {
	jur := strings.ToUpper(args.Str("jurisdiction"))
	dateStr := args.Str("date")
	key := args.Str("key")
	sd, err := ParseDate(dateStr)
	if err != nil {
		return nil, Err("INVALID_DATE", "bad date "+dateStr)
	}
	if jur == "" || key == "" {
		return nil, Err("INVALID_ARGUMENT", "jurisdiction, date and key are required")
	}
	tx, err := s.PG.Begin(ctx)
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	defer func() { _ = tx.Rollback(ctx) }()
	var prior int
	var priorStatus string
	err = tx.QueryRow(ctx, "SELECT entries_reversed, status FROM rollbacks WHERE jurisdiction=$1 AND effective_date=$2 AND key=$3", jur, sd, key).Scan(&prior, &priorStatus)
	if err == nil {
		if err := tx.Commit(ctx); err != nil {
			return nil, Err("DB", err.Error())
		}
		return map[string]any{"jurisdiction": jur, "date": dateStr, "key": key, "mode": "LEGACY", "entries_reversed": prior, "replay": true}, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return nil, Err("DB", err.Error())
	}
	var mode string
	var eff time.Time
	err = tx.QueryRow(ctx, "SELECT mode, effective_date FROM routing_state WHERE jurisdiction=$1 FOR UPDATE", jur).Scan(&mode, &eff)
	if errors.Is(err, pgx.ErrNoRows) || (err == nil && mode != "V3") {
		return nil, Err("NOT_CUTOVER", "jurisdiction "+jur+" is not in V3 mode")
	}
	if err != nil {
		return nil, Err("DB", err.Error())
	}
	if sd.Before(eff) {
		return nil, Err("NOT_CUTOVER", "rollback date precedes cutover effective date")
	}
	missing, err := s.mirrorMissing(ctx, jur, sd)
	if err != nil {
		return nil, err
	}
	if len(missing) > 0 {
		sample := missing
		if len(sample) > 10 {
			sample = sample[:10]
		}
		return nil, Err("ROLLBACK_UNSAFE", "reverse-sync precheck failed: v3 ledger entries are missing from legacy mirror", map[string]any{
			"jurisdiction": jur, "pending_entries": len(missing), "sample": sample,
		})
	}
	// Reverse-sync: every mirrored v3 entry on/after the rollback date gets an
	// equal-and-opposite row in the legacy mirror. INSERT IGNORE makes retries safe.
	mrows, err := s.MY.QueryContext(ctx, `SELECT entry_id, cycle_id, bank, currency, settlement_date, amount_minor
		FROM legacy_mirror_entries WHERE jurisdiction=? AND settlement_date >= ? AND kind IN ('SETTLEMENT','REVERSAL')
		ORDER BY entry_id`, jur, dateStr)
	if err != nil {
		return nil, Err("MIRROR_READ", err.Error())
	}
	type mirrorRow struct {
		entryID, cycleID, bank, cur, sd string
		amount                          int64
	}
	var targets []mirrorRow
	for mrows.Next() {
		var m mirrorRow
		var sdv time.Time
		if err := mrows.Scan(&m.entryID, &m.cycleID, &m.bank, &m.cur, &sdv, &m.amount); err != nil {
			mrows.Close()
			return nil, Err("MIRROR_READ", err.Error())
		}
		m.sd = FmtDate(sdv)
		targets = append(targets, m)
	}
	if err := mrows.Err(); err != nil {
		mrows.Close()
		return nil, Err("MIRROR_READ", err.Error())
	}
	mrows.Close()
	for _, m := range targets {
		revID := fmt.Sprintf("RBR:%s:%s", key, m.entryID)
		if len(revID) > 200 {
			revID = revID[:200]
		}
		if _, err := s.MY.ExecContext(ctx, `INSERT IGNORE INTO legacy_mirror_entries
			(entry_id, cycle_id, jurisdiction, bank, currency, settlement_date, amount_minor, kind, reverses_entry_id, created_at)
			VALUES (?,?,?,?,?,?,?,'MIRROR_REVERSAL',?,?)`,
			revID, m.cycleID, jur, m.bank, m.cur, m.sd, -m.amount, m.entryID, time.Now().UTC()); err != nil {
			return nil, Err("MIRROR_WRITE", err.Error())
		}
	}
	if _, err := tx.Exec(ctx, `INSERT INTO routing_state (jurisdiction, mode, effective_date, updated_at)
		VALUES ($1,'LEGACY',$2,now()) ON CONFLICT (jurisdiction) DO UPDATE SET mode='LEGACY', effective_date=EXCLUDED.effective_date, updated_at=now()`,
		jur, sd); err != nil {
		return nil, Err("DB", err.Error())
	}
	if _, err := tx.Exec(ctx, `INSERT INTO rollbacks (jurisdiction, effective_date, key, status, entries_reversed)
		VALUES ($1,$2,$3,'DONE',$4)`, jur, sd, key, len(targets)); err != nil {
		return nil, Err("DB", err.Error())
	}
	if err := tx.Commit(ctx); err != nil {
		return nil, Err("DB", err.Error())
	}
	return map[string]any{
		"jurisdiction": jur, "date": dateStr, "key": key, "mode": "LEGACY",
		"entries_reversed": len(targets), "replay": false,
	}, nil
}
