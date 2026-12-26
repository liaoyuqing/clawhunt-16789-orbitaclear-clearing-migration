CREATE TABLE IF NOT EXISTS legacy_instructions (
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
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS legacy_fx_quotes (
    source varchar(16) NOT NULL,
    base varchar(8) NOT NULL,
    quote varchar(8) NOT NULL,
    rate double NOT NULL,
    rate_text varchar(80) NOT NULL,
    effective_at datetime(6) NOT NULL,
    version varchar(64) NOT NULL DEFAULT '',
    PRIMARY KEY (source, base, quote, effective_at)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS legacy_settlements (
    id bigint NOT NULL AUTO_INCREMENT PRIMARY KEY,
    instruction_id varchar(96) NOT NULL,
    payer_bank varchar(48) NOT NULL,
    payee_bank varchar(48) NOT NULL,
    currency varchar(8) NOT NULL,
    amount_minor bigint NOT NULL,
    rate double NOT NULL DEFAULT 0,
    settlement_date date NOT NULL,
    batch_date date NOT NULL,
    kind varchar(16) NOT NULL DEFAULT 'SETTLEMENT',
    created_at datetime(6) NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS legacy_mirror_entries (
    entry_id varchar(200) PRIMARY KEY,
    cycle_id varchar(128) NOT NULL,
    jurisdiction varchar(8) NOT NULL,
    bank varchar(48) NOT NULL,
    currency varchar(8) NOT NULL,
    settlement_date date NOT NULL,
    amount_minor bigint NOT NULL,
    kind varchar(24) NOT NULL,
    reverses_entry_id varchar(200) NOT NULL DEFAULT '',
    created_at datetime(6) NOT NULL
) ENGINE=InnoDB;
