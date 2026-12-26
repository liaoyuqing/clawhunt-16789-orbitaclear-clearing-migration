package orbita

import (
	"context"
	"database/sql"
	"fmt"
	"strings"
	"time"

	_ "github.com/go-sql-driver/mysql"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Store bundles the two databases and the calendar used by all services.
type Store struct {
	Cfg Config
	PG  *pgxpool.Pool
	MY  *sql.DB
	Cal *Calendar
}

func Open(ctx context.Context, cfg Config) (*Store, error) {
	cal, err := LoadCalendar(cfg.CalendarPath)
	if err != nil {
		return nil, err
	}
	poolCfg, err := pgxpool.ParseConfig(cfg.PGDSN)
	if err != nil {
		return nil, Err("PG_CONFIG", err.Error())
	}
	poolCfg.MaxConns = 24
	pg, err := pgxpool.NewWithConfig(ctx, poolCfg)
	if err != nil {
		return nil, Err("PG_CONNECT", err.Error())
	}
	if err := pg.Ping(ctx); err != nil {
		return nil, Err("PG_CONNECT", err.Error())
	}
	my, err := sql.Open("mysql", cfg.MySQLDSN)
	if err != nil {
		return nil, Err("MYSQL_CONNECT", err.Error())
	}
	my.SetMaxOpenConns(24)
	my.SetConnMaxLifetime(5 * time.Minute)
	pingCtx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	if err := my.PingContext(pingCtx); err != nil {
		return nil, Err("MYSQL_CONNECT", err.Error())
	}
	return &Store{Cfg: cfg, PG: pg, MY: my, Cal: cal}, nil
}

func (s *Store) Close() {
	if s.PG != nil {
		s.PG.Close()
	}
	if s.MY != nil {
		_ = s.MY.Close()
	}
}

var pgMigrations = []string{
	`CREATE TABLE IF NOT EXISTS fx_quotes (
		source text NOT NULL, base text NOT NULL, quote text NOT NULL,
		rate text NOT NULL, effective_at timestamptz NOT NULL, version text NOT NULL DEFAULT '',
		PRIMARY KEY (source, base, quote, effective_at)
	)`,
	`CREATE TABLE IF NOT EXISTS instructions (
		instruction_id text PRIMARY KEY,
		jurisdiction text NOT NULL,
		payer_bank text NOT NULL,
		payee_bank text NOT NULL,
		source_currency text NOT NULL,
		source_amount_minor bigint NOT NULL,
		settlement_currency text NOT NULL,
		requested_date date NOT NULL,
		settlement_date date NOT NULL,
		created_at timestamptz NOT NULL,
		pvp_group text NOT NULL DEFAULT '',
		status text NOT NULL,
		reject_code text NOT NULL DEFAULT '',
		fx_source text NOT NULL DEFAULT '',
		fx_rate text NOT NULL DEFAULT '',
		fx_effective_at timestamptz,
		settle_amount_minor bigint NOT NULL DEFAULT 0,
		residual_micros bigint NOT NULL DEFAULT 0,
		cycle_id text NOT NULL DEFAULT '',
		routed_mode text NOT NULL DEFAULT ''
	)`,
	`CREATE INDEX IF NOT EXISTS instructions_cycle_idx ON instructions (settlement_date, jurisdiction, settlement_currency)`,
	`CREATE TABLE IF NOT EXISTS cycles (
		cycle_id text PRIMARY KEY,
		jurisdiction text NOT NULL,
		currency text NOT NULL,
		settlement_date date NOT NULL,
		status text NOT NULL,
		pvp_group text NOT NULL DEFAULT '',
		instruction_count int NOT NULL DEFAULT 0,
		net jsonb NOT NULL DEFAULT '{}'::jsonb,
		net_sum bigint NOT NULL DEFAULT 0,
		residual_micros bigint NOT NULL DEFAULT 0,
		updated_at timestamptz NOT NULL DEFAULT now()
	)`,
	`CREATE TABLE IF NOT EXISTS pools (
		bank text NOT NULL, currency text NOT NULL,
		opening_minor bigint NOT NULL DEFAULT 0,
		deposits_confirmed_minor bigint NOT NULL DEFAULT 0,
		reserves_minor bigint NOT NULL DEFAULT 0,
		encumbrances_minor bigint NOT NULL DEFAULT 0,
		used_minor bigint NOT NULL DEFAULT 0,
		PRIMARY KEY (bank, currency)
	)`,
	`CREATE TABLE IF NOT EXISTS ledger_entries (
		seq bigserial,
		entry_id text PRIMARY KEY,
		cycle_id text NOT NULL,
		jurisdiction text NOT NULL,
		currency text NOT NULL,
		settlement_date date NOT NULL,
		bank text NOT NULL,
		amount_minor bigint NOT NULL,
		kind text NOT NULL,
		reverses_entry_id text NOT NULL DEFAULT '',
		posting_key text NOT NULL UNIQUE,
		created_at timestamptz NOT NULL DEFAULT now()
	)`,
	`CREATE TABLE IF NOT EXISTS reversals (
		cycle_id text NOT NULL, key text NOT NULL, entries_reversed int NOT NULL DEFAULT 0,
		created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (cycle_id, key)
	)`,
	`CREATE TABLE IF NOT EXISTS outbox (
		event_id text PRIMARY KEY, cycle_id text NOT NULL, subject text NOT NULL,
		payload jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
	)`,
	`CREATE TABLE IF NOT EXISTS consumer_applied (
		consumer text NOT NULL, event_id text NOT NULL, cycle_id text NOT NULL,
		amount_minor bigint NOT NULL, applied_at timestamptz NOT NULL DEFAULT now(),
		PRIMARY KEY (consumer, event_id)
	)`,
	`CREATE TABLE IF NOT EXISTS shadow_results (
		jurisdiction text NOT NULL, date date NOT NULL, pass boolean NOT NULL,
		groups_compared int NOT NULL DEFAULT 0, mismatches jsonb NOT NULL DEFAULT '[]'::jsonb,
		checked_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (jurisdiction, date)
	)`,
	`CREATE TABLE IF NOT EXISTS routing_state (
		jurisdiction text PRIMARY KEY, mode text NOT NULL, effective_date date NOT NULL DEFAULT '1970-01-01',
		updated_at timestamptz NOT NULL DEFAULT now()
	)`,
	`CREATE TABLE IF NOT EXISTS backfill_state (
		id int PRIMARY KEY, last_legacy_id text NOT NULL DEFAULT '', done boolean NOT NULL DEFAULT false
	)`,
	`CREATE TABLE IF NOT EXISTS rollbacks (
		jurisdiction text NOT NULL, effective_date date NOT NULL, key text NOT NULL,
		status text NOT NULL, entries_reversed int NOT NULL DEFAULT 0, created_at timestamptz NOT NULL DEFAULT now(),
		PRIMARY KEY (jurisdiction, effective_date, key)
	)`,
	`CREATE OR REPLACE FUNCTION orbita_ledger_immutable() RETURNS trigger AS $$
		BEGIN RAISE EXCEPTION 'ledger_entries is append-only'; END; $$ LANGUAGE plpgsql`,
	`DROP TRIGGER IF EXISTS ledger_no_update ON ledger_entries`,
	`CREATE TRIGGER ledger_no_update BEFORE UPDATE OR DELETE ON ledger_entries
		FOR EACH ROW EXECUTE FUNCTION orbita_ledger_immutable()`,
}

var mysqlMigrations = []string{
	`CREATE TABLE IF NOT EXISTS legacy_instructions (
		instruction_id varchar(96) PRIMARY KEY,
		jurisdiction varchar(8) NOT NULL,
		payer_bank varchar(48) NOT NULL,
		payee_bank varchar(48) NOT NULL,
		source_currency varchar(8) NOT NULL,
		source_amount_minor bigint NOT NULL,
		settlement_currency varchar(8) NOT NULL,
		settlement_date date NOT NULL,
		created_at datetime(6) NOT NULL,
		pvp_group varchar(96) NOT NULL DEFAULT ''
	) ENGINE=InnoDB`,
	`CREATE TABLE IF NOT EXISTS legacy_fx_quotes (
		source varchar(16) NOT NULL, base varchar(8) NOT NULL, quote varchar(8) NOT NULL,
		rate double NOT NULL, rate_text varchar(80) NOT NULL, effective_at datetime(6) NOT NULL,
		version varchar(64) NOT NULL DEFAULT '',
		PRIMARY KEY (source, base, quote, effective_at)
	) ENGINE=InnoDB`,
	`CREATE TABLE IF NOT EXISTS legacy_settlements (
		id bigint NOT NULL AUTO_INCREMENT PRIMARY KEY,
		instruction_id varchar(96) NOT NULL,
		payer_bank varchar(48) NOT NULL, payee_bank varchar(48) NOT NULL,
		currency varchar(8) NOT NULL, amount_minor bigint NOT NULL,
		rate double NOT NULL DEFAULT 0, settlement_date date NOT NULL, batch_date date NOT NULL,
		kind varchar(16) NOT NULL DEFAULT 'SETTLEMENT', created_at datetime(6) NOT NULL
	) ENGINE=InnoDB`,
	`CREATE TABLE IF NOT EXISTS legacy_mirror_entries (
		entry_id varchar(200) PRIMARY KEY,
		cycle_id varchar(128) NOT NULL, jurisdiction varchar(8) NOT NULL,
		bank varchar(48) NOT NULL, currency varchar(8) NOT NULL,
		settlement_date date NOT NULL, amount_minor bigint NOT NULL,
		kind varchar(24) NOT NULL, reverses_entry_id varchar(200) NOT NULL DEFAULT '',
		created_at datetime(6) NOT NULL
	) ENGINE=InnoDB`,
}

func (s *Store) Migrate(ctx context.Context) error {
	for _, stmt := range pgMigrations {
		if _, err := s.PG.Exec(ctx, stmt); err != nil {
			return Err("MIGRATE_PG", err.Error())
		}
	}
	for _, stmt := range mysqlMigrations {
		if _, err := s.MY.ExecContext(ctx, stmt); err != nil {
			return Err("MIGRATE_MYSQL", err.Error())
		}
	}
	return nil
}

func (s *Store) Reset(ctx context.Context) error {
	_, err := s.PG.Exec(ctx, `TRUNCATE TABLE instructions, cycles, pools, ledger_entries, reversals, outbox,
		consumer_applied, shadow_results, routing_state, backfill_state, rollbacks, fx_quotes RESTART IDENTITY CASCADE`)
	if err != nil {
		return Err("RESET_PG", err.Error())
	}
	for _, t := range []string{"legacy_instructions", "legacy_fx_quotes", "legacy_settlements", "legacy_mirror_entries"} {
		if _, err := s.MY.ExecContext(ctx, "TRUNCATE TABLE "+t); err != nil {
			return Err("RESET_MYSQL", err.Error())
		}
	}
	return nil
}

func isUniqueViolation(err error) bool {
	if err == nil {
		return false
	}
	msg := strings.ToLower(err.Error())
	return strings.Contains(msg, "duplicate key") || strings.Contains(msg, "unique constraint") || strings.Contains(msg, "23505")
}

func placeholders(n int) string {
	parts := make([]string, n)
	for i := range parts {
		parts[i] = fmt.Sprintf("$%d", i+1)
	}
	return strings.Join(parts, ",")
}
