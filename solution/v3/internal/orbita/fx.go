package orbita

import (
	"context"
	"encoding/csv"
	"os"
	"strconv"
	"strings"
	"time"
)

type Quote struct {
	Source      string
	Base        string
	Quote       string
	Rate        string
	Version     string
	EffectiveAt time.Time
}

// ImportFX loads effective-dated quotes into both the v3 store (exact text rate)
// and the legacy MariaDB shadow mirror (text + float columns).
func (s *Store) ImportFX(ctx context.Context, path string) (map[string]any, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, Err("FX_FILE", "cannot open "+path+": "+err.Error())
	}
	defer f.Close()
	rd := csv.NewReader(f)
	rd.FieldsPerRecord = -1
	rd.TrimLeadingSpace = true
	header, err := rd.Read()
	if err != nil {
		return nil, Err("FX_FILE", "empty csv: "+err.Error())
	}
	col := map[string]int{}
	for i, h := range header {
		col[strings.ToLower(strings.TrimSpace(h))] = i
	}
	for _, need := range []string{"source", "base", "quote", "rate", "effective_at"} {
		if _, ok := col[need]; !ok {
			return nil, Err("FX_FILE", "missing csv column "+need)
		}
	}
	get := func(rec []string, name string) string {
		i, ok := col[name]
		if !ok || i >= len(rec) {
			return ""
		}
		return strings.TrimSpace(rec[i])
	}
	imported := 0
	for {
		rec, err := rd.Read()
		if err != nil {
			break
		}
		if len(rec) == 0 || strings.TrimSpace(rec[0]) == "" {
			continue
		}
		source := strings.ToUpper(get(rec, "source"))
		base := strings.ToUpper(get(rec, "base"))
		quote := strings.ToUpper(get(rec, "quote"))
		rateStr := get(rec, "rate")
		effStr := get(rec, "effective_at")
		version := get(rec, "version")
		if _, ok := s.Cal.Exponent(base); !ok {
			return nil, Err("FX_FILE", "unknown base currency "+base)
		}
		if _, ok := s.Cal.Exponent(quote); !ok {
			return nil, Err("FX_FILE", "unknown quote currency "+quote)
		}
		if base == quote {
			return nil, Err("FX_FILE", "base equals quote for "+base)
		}
		if _, ok := newRat(rateStr); !ok {
			return nil, Err("FX_FILE", "invalid rate "+rateStr)
		}
		rateParsed, err := strconv.ParseFloat(rateStr, 64)
		if err != nil || rateParsed <= 0 {
			return nil, Err("FX_FILE", "invalid rate "+rateStr)
		}
		eff, err := time.Parse(time.RFC3339, effStr)
		if err != nil {
			return nil, Err("FX_FILE", "invalid effective_at "+effStr)
		}
		if _, err := s.PG.Exec(ctx, `INSERT INTO fx_quotes (source, base, quote, rate, effective_at, version)
			VALUES ($1,$2,$3,$4,$5,$6)
			ON CONFLICT (source, base, quote, effective_at) DO UPDATE SET rate=EXCLUDED.rate, version=EXCLUDED.version`,
			source, base, quote, rateStr, eff, version); err != nil {
			return nil, Err("FX_IMPORT", err.Error())
		}
		if _, err := s.MY.ExecContext(ctx, `INSERT INTO legacy_fx_quotes (source, base, quote, rate, rate_text, effective_at, version)
			VALUES (?,?,?,?,?,?,?)
			ON DUPLICATE KEY UPDATE rate=VALUES(rate), rate_text=VALUES(rate_text), version=VALUES(version)`,
			source, base, quote, rateParsed, rateStr, eff.UTC(), version); err != nil {
			return nil, Err("FX_IMPORT", err.Error())
		}
		imported++
	}
	return map[string]any{"imported": imported, "total": imported}, nil
}

// SelectQuote chooses the effective-dated quote for base->quote at instant at:
// greatest effective_at <= at; ties broken by configured source priority.
func (s *Store) SelectQuote(ctx context.Context, base, quote string, at time.Time) (*Quote, error) {
	rows, err := s.PG.Query(ctx, `SELECT source, base, quote, rate, version, effective_at
		FROM fx_quotes WHERE base=$1 AND quote=$2 AND effective_at <= $3
		ORDER BY effective_at DESC`, base, quote, at)
	if err != nil {
		return nil, Err("FX_QUERY", err.Error())
	}
	defer rows.Close()
	var best *Quote
	bestRank := 1 << 30
	for rows.Next() {
		var q Quote
		if err := rows.Scan(&q.Source, &q.Base, &q.Quote, &q.Rate, &q.Version, &q.EffectiveAt); err != nil {
			return nil, Err("FX_QUERY", err.Error())
		}
		if best == nil || q.EffectiveAt.After(best.EffectiveAt) {
			best = &q
			bestRank = s.Cal.SourceRank(q.Source)
			continue
		}
		if q.EffectiveAt.Equal(best.EffectiveAt) {
			r := s.Cal.SourceRank(q.Source)
			if r < bestRank {
				best = &q
				bestRank = r
			}
		}
	}
	if err := rows.Err(); err != nil {
		return nil, Err("FX_QUERY", err.Error())
	}
	return best, nil
}
