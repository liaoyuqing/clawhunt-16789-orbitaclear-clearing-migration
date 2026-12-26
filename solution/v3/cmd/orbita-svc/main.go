package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/nats-io/nats.go"

	"orbita/internal/orbita"
)

type rpcRequest struct {
	Op   string     `json:"op"`
	Args orbita.Args `json:"args"`
}

func main() {
	svc := flag.String("service", "", "service name (pricer, ingest, netting, ledger, gate)")
	flag.Parse()
	name := strings.TrimSpace(*svc)
	if name == "" {
		name = strings.TrimSpace(os.Getenv("ORBITA_SERVICE"))
	}
	valid := false
	for _, n := range orbita.ServiceNames {
		if n == name {
			valid = true
		}
	}
	if !valid {
		log.Fatalf("invalid --service %q", name)
	}
	cfg := orbita.LoadConfig()
	ctx := context.Background()
	var st *orbita.Store
	var err error
	for i := 0; i < 30; i++ {
		st, err = orbita.Open(ctx, cfg)
		if err == nil {
			break
		}
		log.Printf("service %s waiting for dependencies: %v", name, err)
		time.Sleep(2 * time.Second)
	}
	if err != nil {
		log.Fatalf("service %s cannot open store: %v", name, err)
	}
	defer st.Close()
	nc, err := nats.Connect(cfg.NATSURL, nats.MaxReconnects(-1), nats.ReconnectWait(2*time.Second), nats.Timeout(10*time.Second))
	if err != nil {
		log.Fatalf("service %s nats connect: %v", name, err)
	}
	defer nc.Close()
	subject := "orbita.rpc." + name + ".>"
	_, err = nc.Subscribe(subject, func(m *nats.Msg) {
		go func() {
			defer func() {
				if r := recover(); r != nil {
					log.Printf("service %s panic: %v", name, r)
					m.Respond(orbita.EncodeResponse(nil, orbita.Err("PANIC", fmt.Sprintf("%v", r))))
				}
			}()
			var req rpcRequest
			if err := json.Unmarshal(m.Data, &req); err != nil {
				m.Respond(orbita.EncodeResponse(nil, orbita.Err("BAD_REQUEST", err.Error())))
				return
			}
			timeout := 300 * time.Second
			if v := strings.TrimSpace(os.Getenv("ORBITA_RPC_TIMEOUT_SECONDS")); v != "" {
				if n, e := time.ParseDuration(v + "s"); e == nil && n > 0 {
					timeout = n
				}
			}
			rctx, cancel := context.WithTimeout(ctx, timeout)
			defer cancel()
			data, err := orbita.HandleRequest(rctx, st, name, req.Op, req.Args)
			if err != nil {
				log.Printf("service %s op %s error: %v", name, req.Op, err)
			}
			m.Respond(orbita.EncodeResponse(data, err))
		}()
	})
	if err != nil {
		log.Fatalf("service %s subscribe: %v", name, err)
	}
	_ = nc.Flush()
	log.Printf("service %s ready on %s", name, subject)
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGINT, syscall.SIGTERM)
	<-sig
	_ = nc.Drain()
}
