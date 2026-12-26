package orbita

import (
	"context"
	"encoding/json"
	"fmt"
	"math/big"
	"os"
	"strconv"
	"strings"
	"time"
	_ "time/tzdata"
)

// Config holds runtime settings. Every value has a compose-network default.
type Config struct {
	PGDSN        string
	MySQLDSN     string
	NATSURL      string
	CalendarPath string
	Workspace    string
	LegacyPython string
}

func envOr(key, def string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return def
}

func LoadConfig() Config {
	return Config{
		PGDSN:        envOr("ORBITA_PG_DSN", "postgres://orbita:test@postgres:5432/orbita?sslmode=disable"),
		MySQLDSN:     envOr("ORBITA_MYSQL_DSN", "orbita:test@tcp(mariadb:3306)/orbita?parseTime=true&charset=utf8mb4&loc=UTC"),
		NATSURL:      envOr("ORBITA_NATS_URL", "nats://nats:4222"),
		CalendarPath: envOr("ORBITA_CALENDAR", "/app/orbita/contract/calendars.json"),
		Workspace:    envOr("ORBITA_WORKSPACE", "/app/orbita"),
		LegacyPython: envOr("ORBITA_LEGACY_PYTHON", "python3"),
	}
}

// AppError is the uniform error envelope returned by every RPC and CLI command.
type AppError struct {
	Code    string `json:"code"`
	Message string `json:"message"`
	Details any    `json:"details,omitempty"`
}

func (e *AppError) Error() string { return e.Code + ": " + e.Message }

func Err(code, msg string, details ...any) *AppError {
	if len(details) > 0 {
		return &AppError{Code: code, Message: msg, Details: details[0]}
	}
	return &AppError{Code: code, Message: msg}
}

func AsAppError(err error) *AppError {
	if err == nil {
		return nil
	}
	if ae, ok := err.(*AppError); ok {
		return ae
	}
	return &AppError{Code: "INTERNAL", Message: err.Error()}
}

type Jurisdiction struct {
	Name     string   `json:"name"`
	Timezone string   `json:"timezone"`
	Cutoff   string   `json:"cutoff"`
	Holidays []string `json:"holidays"`
}

type Calendar struct {
	Schema               string                  `json:"schema"`
	Currencies           map[string]int          `json:"currencies"`
	QuoteSourcePriority  []string                `json:"quote_source_priority"`
	Jurisdictions        map[string]Jurisdiction `json:"jurisdictions"`
	holidaySet           map[string]map[string]bool
	cutoffMin            map[string]int
}

func LoadCalendar(path string) (*Calendar, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, Err("CALENDAR_MISSING", "cannot read calendar: "+err.Error())
	}
	var c Calendar
	if err := json.Unmarshal(b, &c); err != nil {
		return nil, Err("CALENDAR_INVALID", err.Error())
	}
	c.holidaySet = map[string]map[string]bool{}
	c.cutoffMin = map[string]int{}
	for j, cfg := range c.Jurisdictions {
		set := map[string]bool{}
		for _, h := range cfg.Holidays {
			set[h] = true
		}
		c.holidaySet[j] = set
		parts := strings.Split(cfg.Cutoff, ":")
		if len(parts) != 2 {
			return nil, Err("CALENDAR_INVALID", "bad cutoff for "+j)
		}
		hh, e1 := strconv.Atoi(parts[0])
		mm, e2 := strconv.Atoi(parts[1])
		if e1 != nil || e2 != nil {
			return nil, Err("CALENDAR_INVALID", "bad cutoff for "+j)
		}
		c.cutoffMin[j] = hh*60 + mm
	}
	return &c, nil
}

func ParseDate(s string) (time.Time, error) {
	return time.Parse("2006-01-02", strings.TrimSpace(s))
}

func FmtDate(t time.Time) string { return t.UTC().Format("2006-01-02") }

// dateOnly converts a civil date in whatever location t carries into UTC midnight
// representing the same year-month-day (a pure date value).
func dateOnly(t time.Time) time.Time {
	y, m, d := t.Date()
	return time.Date(y, m, d, 0, 0, 0, 0, time.UTC)
}

func (c *Calendar) IsBusinessDay(j string, d time.Time) bool {
	dd := dateOnly(d)
	wd := dd.Weekday()
	if wd == time.Saturday || wd == time.Sunday {
		return false
	}
	return !c.holidaySet[j][FmtDate(dd)]
}

// NextBusinessDay returns the first business day strictly after d.
func (c *Calendar) NextBusinessDay(j string, d time.Time) time.Time {
	cur := dateOnly(d).AddDate(0, 0, 1)
	for i := 0; i < 400; i++ {
		if c.IsBusinessDay(j, cur) {
			return cur
		}
		cur = cur.AddDate(0, 0, 1)
	}
	return cur
}

// RollToBusinessDay returns d itself if it is a business day, else the next one.
func (c *Calendar) RollToBusinessDay(j string, d time.Time) time.Time {
	cur := dateOnly(d)
	for i := 0; i < 400; i++ {
		if c.IsBusinessDay(j, cur) {
			return cur
		}
		cur = cur.AddDate(0, 0, 1)
	}
	return cur
}

// NormalizeCycleDate implements the public day-cut rule:
//  1. local date = created_at in jurisdiction timezone;
//  2. if local time is at/after cutoff, the baseline is the next business day
//     strictly after the local date; otherwise the local date itself;
//  3. cycle date = max(requested settlement date, baseline), then rolled forward
//     to the next business day if it is a weekend or jurisdiction holiday.
func (c *Calendar) NormalizeCycleDate(j string, requested time.Time, createdAt time.Time) (time.Time, error) {
	cfg, ok := c.Jurisdictions[j]
	if !ok {
		return time.Time{}, Err("UNKNOWN_JURISDICTION", "unknown jurisdiction "+j)
	}
	loc, err := time.LoadLocation(cfg.Timezone)
	if err != nil {
		return time.Time{}, Err("CALENDAR_INVALID", "bad timezone "+cfg.Timezone)
	}
	local := createdAt.In(loc)
	localDate := dateOnly(local)
	cut := c.cutoffMin[j]
	cutoffAt := time.Date(local.Year(), local.Month(), local.Day(), cut/60, cut%60, 0, 0, loc)
	base := localDate
	if !local.Before(cutoffAt) {
		base = c.NextBusinessDay(j, localDate)
	}
	d := dateOnly(requested)
	if base.After(d) {
		d = base
	}
	return c.RollToBusinessDay(j, d), nil
}

func (c *Calendar) Exponent(cur string) (int, bool) {
	e, ok := c.Currencies[cur]
	return e, ok
}

// SourceRank returns the configured priority rank of a quote source (lower wins).
func (c *Calendar) SourceRank(source string) int {
	for i, s := range c.QuoteSourcePriority {
		if s == source {
			return i
		}
	}
	return len(c.QuoteSourcePriority) + 10
}

// RoundHalfEven rounds an exact rational to an integer using banker's rounding.
func RoundHalfEven(r *big.Rat) *big.Int {
	neg := r.Sign() < 0
	ar := new(big.Rat).Abs(r)
	num, den := new(big.Int).Set(ar.Num()), ar.Denom()
	q, rem := new(big.Int).QuoRem(num, den, new(big.Int))
	twice := new(big.Int).Lsh(rem, 1)
	cmp := twice.Cmp(den)
	if cmp > 0 || (cmp == 0 && q.Bit(0) == 1) {
		q.Add(q, big.NewInt(1))
	}
	if neg {
		q.Neg(q)
	}
	return q
}

// ConvertMinor converts an integer minor-unit amount using an exact decimal rate.
// rate is units of quote (destination) currency per one unit of base currency.
// It returns the rounded destination minor units and the exact residual expressed
// in micro-minor-units (1e-6 of one destination minor unit), also rounded half-even.
func ConvertMinor(amountMinor int64, rateStr string, srcExp, dstExp int) (int64, int64, error) {
	rate, ok := new(big.Rat).SetString(strings.TrimSpace(rateStr))
	if !ok || rate.Sign() <= 0 {
		return 0, 0, Err("INVALID_RATE", "rate is not a positive decimal: "+rateStr)
	}
	raw := new(big.Rat).Mul(new(big.Rat).SetInt64(amountMinor), rate)
	diffExp := dstExp - srcExp
	ten := big.NewInt(10)
	pow := new(big.Rat).SetInt(new(big.Int).Exp(ten, big.NewInt(int64(absInt(diffExp))), nil))
	if diffExp >= 0 {
		raw.Mul(raw, pow)
	} else {
		raw.Quo(raw, pow)
	}
	rounded := RoundHalfEven(raw)
	diff := new(big.Rat).Sub(raw, new(big.Rat).SetInt(rounded))
	micros := new(big.Rat).Mul(diff, new(big.Rat).SetInt64(1_000_000))
	return rounded.Int64(), RoundHalfEven(micros).Int64(), nil
}

func absInt(x int) int {
	if x < 0 {
		return -x
	}
	return x
}

func dateRangeInclusive(from, to time.Time) []time.Time {
	var out []time.Time
	for d := rangeDate(from, to); !d.After(to); d = d.AddDate(0, 0, 1) {
		out = append(out, d)
	}
	return out
}

func rangeDate(d time.Time, _ ...any) time.Time { return d }

func datesInWindow(endExclusive time.Time, days int) []string {
	out := make([]string, 0, days)
	for i := days; i >= 1; i-- {
		out = append(out, FmtDate(endExclusive.AddDate(0, 0, -i)))
	}
	return out
}

func closedCtx(parent context.Context, seconds int) (context.Context, context.CancelFunc) {
	return context.WithTimeout(parent, time.Duration(seconds)*time.Second)
}

func toJSON(v any) string {
	b, _ := json.Marshal(v)
	return string(b)
}

func fmtAny(v any) string { return fmt.Sprintf("%v", v) }
