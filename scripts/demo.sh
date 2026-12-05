#!/usr/bin/env bash
# Upload -> chat selection -> answers -> provider summary and PDF, against the compose stack.
# Live LLM calls: each run costs money. API_TOKEN comes from the environment or .env.
set -euo pipefail
cd "$(dirname "$0")/.."

API_TOKEN=${API_TOKEN:-$(sed -n 's/^API_TOKEN=//p' .env 2>/dev/null | tail -1 | tr -d "\"'\r" || true)}
[[ -n $API_TOKEN ]] || { echo "Set API_TOKEN in .env (any long random string)." >&2; exit 1; }
export API_TOKEN
OUT=runs/demo
mkdir -p "$OUT" ~/.local/state/uptake-claude

# The override passes the token to both services; compose expands the variables, not this shell.
dc() {
  docker compose --project-directory . -f docker-compose.yml -f <(cat <<'YAML'
services:
  backend:
    environment:
      API_TOKEN: ${API_TOKEN}
  frontend:
    environment:
      NEXT_PUBLIC_API_TOKEN: ${API_TOKEN}
      NEXT_PUBLIC_API_URL: http://localhost:${BACKEND_PORT:-8100}
YAML
) "$@"
}

# call <output file> <path> [curl args...]
call() {
  local out=$1 path=$2 code
  shift 2
  # The header goes through a file descriptor so the token is not in the process list.
  code=$(curl -sS --max-time 900 -o "$out" -w '%{http_code}' \
    -H @<(printf 'Authorization: Bearer %s' "$API_TOKEN") "$@" "$API$path")
  echo "  $path -> $code"
  [[ $code == 200 ]] && return
  head -c 500 "$out"; echo
  [[ $code == 5* ]] && dc logs --no-log-prefix --tail 80 backend | grep -E '^[A-Za-z_.]*(Error|Exceeded):' | tail -3
  exit 1
}
# json <file> <python expression over d>
json() { python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(eval(sys.argv[2]))' "$1" "$2"; }

echo "Starting the stack"
dc up -d --build --wait
# Ask compose: it also reads port overrides from .env, which this shell does not.
port() { local addr; addr=$(dc port "$1" "$2"); echo "${addr##*:}"; }
API=http://localhost:$(port backend 8000)
WEB=http://localhost:$(port frontend 3000)

echo "Uploading the p01 ChatGPT export"
call "$OUT/upload.json" /sessions -F source=chatgpt -F file=@fixtures/patients/p01/chatgpt/conversations.json
SID=$(json "$OUT/upload.json" 'd["session_id"]')

echo "Selecting the health-related chats"
call "$OUT/chats.json" "/sessions/$SID/conversations"
json "$OUT/chats.json" 'json.dumps({"chat_ids": [c["chat_id"] for c in d["conversations"] if c["selected"]]})' > "$OUT/selection.json"
call "$OUT/status.json" "/sessions/$SID/selection" -H 'Content-Type: application/json' -d @"$OUT/selection.json"

# Batches are built in the background: poll until one is ready, answer it, repeat until rendered.
for _ in $(seq 300); do
  call "$OUT/questions.json" "/sessions/$SID/questions"
  STATE=$(json "$OUT/questions.json" 'd["state"]')
  [[ $STATE == QUESTIONING || $(json "$OUT/questions.json" 'd["working"]') == True ]] || break
  if [[ $STATE != QUESTIONING || $(json "$OUT/questions.json" 'len(d["questions"])') == 0 ]]; then
    sleep 2; continue
  fi
  echo "Answering $(json "$OUT/questions.json" 'len(d["questions"])') questions"
  python3 - "$OUT/questions.json" > "$OUT/answers.json" <<'PY'
import json, sys

canned = {"scale": 4, "yes_no": False, "date": "2026-11-01",
          "free_text": "It started a few weeks ago and itches more at night."}
questions = json.load(open(sys.argv[1]))["questions"]
print(json.dumps({"answers": [
    {"question_id": q["id"], "value": q["choices"][0]} if q["answer_type"] == "choice" and q["choices"]
    else {"question_id": q["id"], "value": canned[q["answer_type"]]} if q["answer_type"] in canned
    else {"question_id": q["id"], "terminal": "dont_know"}
    for q in questions
]}))
PY
  call "$OUT/status.json" "/sessions/$SID/answers" -H 'Content-Type: application/json' -d @"$OUT/answers.json"
done

[[ $STATE == RENDERED ]] || { echo "Intake ended in $STATE, no summary." >&2; exit 1; }

echo "Fetching the provider summary and PDF"
call "$OUT/provider.json" "/sessions/$SID/provider"
call "$OUT/summary.pdf" "/sessions/$SID/export/pdf"
json "$OUT/provider.json" '"  %d facts, %d subjective fields, %d open gaps" % (len(d["facts"]), len(d["summary"]["subjective"]), len(d["summary"]["open_gaps"]))'
echo "Provider view: $WEB/provider/$SID"
echo "PDF: $PWD/$OUT/summary.pdf"
