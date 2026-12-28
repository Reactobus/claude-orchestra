#!/usr/bin/env bash
# Request ledger CLI (0.10.7, parts 0.10.71): bash scripts/ledger.sh list | split <id> "<thing>" "<thing>" ... |
#   close <id> (--task N [--agent NAME] | --answered | --declined "why") | close <id> --part "<words>" <resolution> ...
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$HERE/../hooks/run.sh" request_ledger.py "$@"
