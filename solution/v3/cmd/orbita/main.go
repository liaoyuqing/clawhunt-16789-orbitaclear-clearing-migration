package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/nats-io/nats.go"

	"orbita/internal/orbita"
)

type commandSpec struct {
	service string
	op      string
}

var commands = map[string]commandSpec{
	"ping":            {"ingest", "ping"},
	"fx import":       {"pricer", "pricer.fx_import"},
	"ingest":          {"ingest", "ingest.instructions"},
	"inbox list":      {"ingest", "ingest.inbox"},
	"backfill run":    {"ingest", "ingest.backfill"},
	"legacy summary":  {"ingest", "ingest.legacy_summary"},
	"cycle run":       {"netting", "netting.cycle_run"},
	"pvp settle":      {"netting", "netting.pvp_settle"},
	"pool set":        {"netting", "netting.pool_set"},
	"pool show":       {"netting", "netting.pool_show"},
	"reverse":         {"ledger", "ledger.reverse"},
	"ledger list":     {"ledger", "ledger.list"},
	"outbox run":      {"ledger", "ledger.outbox_run"},
	"outbox status":   {"ledger", "ledger.outbox_status"},
	"mirror sync":     {"ledger", "ledger.mirror_sync"},
	"shadow compare":  {"gate", "gate.shadow_compare"},
	"cutover promote": {"gate", "gate.cutover_promote"},
	"cutover status":  {"gate", "gate.cutover_status"},
	"rollback":        {"gate", "gate.rollback"},
}

var intRe = regexp.MustCompile("^-?[0-9]+$")

func parseCommandLine(argv []string) (string, orbita.Args) {
	var path []string
	args := orbita.Args{}
	i := 0
	for i < len(argv) {
		a := argv[i]
		if strings.HasPrefix(a, "--") {
			key := strings.ReplaceAll(strings.TrimPrefix(a, "--"), "-", "_")
			val := "true"
			if i+1 < len(argv) && !strings.HasPrefix(argv[i+1], "--") {
				val = argv[i+1]
				i++
			}
			switch {
			case val == "true":
				args[key] = true
			case val == "false":
				args[key] = false
			case intRe.MatchString(val):
				n, _ := strconv.ParseInt(val, 10, 64)
				args[key] = n
			default:
				args[key] = val
			}
		} else {
			path = append(path, a)
		}
		i++
	}
	return strings.Join(path, " "), args
}

func emit(data any, err error) {
	os.Stdout.Write(orbita.EncodeResponse(data, err))
	os.Stdout.Write([]byte("\n"))
	if err != nil {
		os.Exit(1)
	}
}

func serveLocal() bool {
	v := strings.ToLower(strings.TrimSpace(os.Getenv("ORBITA_SERVE_LOCAL")))
	return v == "1" || v == "true" || v == "yes"
}

func main() {
	cmd, args := parseCommandLine(os.Args[1:])
	cfg := orbita.LoadConfig()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Minute)
	defer cancel()
	if cmd == "migrate" || cmd == "reset" {
		st, err := orbita.Open(ctx, cfg)
		if err != nil {
			emit(nil, err)
			return
		}
		defer st.Close()
		if cmd == "migrate" {
			if err := st.Migrate(ctx); err != nil {
				emit(nil, err)
				return
			}
			emit(map[string]any{"migrated": true}, nil)
			return
		}
		if err := st.Reset(ctx); err != nil {
			emit(nil, err)
			return
		}
		emit(map[string]any{"reset": true}, nil)
		return
	}
	if cmd == "ping" && serveLocal() {
		st, err := orbita.Open(ctx, cfg)
		if err != nil {
			emit(nil, err)
			return
		}
		st.Close()
		svcs := map[string]string{}
		for _, s := range orbita.ServiceNames {
			svcs[s] = "ok"
		}
		emit(map[string]any{"services": svcs}, nil)
		return
	}
	spec, ok := commands[cmd]
	if !ok {
		emit(nil, orbita.Err("UNKNOWN_COMMAND", "unknown command: "+cmd))
		return
	}
	if serveLocal() {
		st, err := orbita.Open(ctx, cfg)
		if err != nil {
			emit(nil, err)
			return
		}
		defer st.Close()
		data, err := orbita.HandleRequest(ctx, st, spec.service, spec.op, args)
		emit(data, err)
		return
	}
	if cmd == "ping" {
		nc, err := nats.Connect(cfg.NATSURL, nats.Timeout(5*time.Second))
		if err != nil {
			emit(nil, orbita.Err("TRANSPORT", "nats connect failed: "+err.Error()))
			return
		}
		defer nc.Close()
		svcs := map[string]string{}
		var failures []string
		payload := []byte(`{"op":"ping","args":{}}`)
		for _, svc := range orbita.ServiceNames {
			subj := "orbita.rpc." + svc + ".ping"
			msg, err := nc.Request(subj, payload, 5*time.Second)
			if err != nil {
				svcs[svc] = "down"
				failures = append(failures, svc)
				continue
			}
			var env struct {
				OK bool `json:"ok"`
			}
			if err := json.Unmarshal(msg.Data, &env); err != nil || !env.OK {
				svcs[svc] = "bad"
				failures = append(failures, svc)
				continue
			}
			svcs[svc] = "ok"
		}
		if len(failures) > 0 {
			emit(map[string]any{"services": svcs}, orbita.Err("SERVICE_DOWN", "services not healthy: "+strings.Join(failures, ",")))
			return
		}
		emit(map[string]any{"services": svcs}, nil)
		return
	}
	nc, err := nats.Connect(cfg.NATSURL, nats.Timeout(5*time.Second))
	if err != nil {
		emit(nil, orbita.Err("TRANSPORT", "nats connect failed: "+err.Error()))
		return
	}
	defer nc.Close()
	payload, _ := json.Marshal(map[string]any{"op": spec.op, "args": args})
	subj := fmt.Sprintf("orbita.rpc.%s.%s", spec.service, spec.op)
	msg, err := nc.Request(subj, payload, 5*time.Minute)
	if err != nil {
		emit(nil, orbita.Err("TRANSPORT", "request failed: "+err.Error()))
		return
	}
	var env struct {
		OK    bool            `json:"ok"`
		Data  json.RawMessage `json:"data"`
		Error *orbita.AppError `json:"error"`
	}
	if err := json.Unmarshal(msg.Data, &env); err != nil {
		emit(nil, orbita.Err("TRANSPORT", "bad reply: "+err.Error()))
		return
	}
	if !env.OK {
		os.Stdout.Write(msg.Data)
		os.Stdout.Write([]byte("\n"))
		os.Exit(1)
	}
	os.Stdout.Write(msg.Data)
	os.Stdout.Write([]byte("\n"))
}
