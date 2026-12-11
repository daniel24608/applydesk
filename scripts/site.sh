#!/bin/sh
# Start ApplyDesk and its Cloudflare tunnel together; Ctrl-C stops both.
# Needs: APPLYDESK_PASSWORD in .env, and a tunnel named "applydesk" in ~/.cloudflared/config.yml.
cd "$(dirname "$0")/.." || exit 1

if ! grep -Eq '^[[:space:]]*APPLYDESK_PASSWORD=[^[:space:]]{12,}' .env 2>/dev/null; then
  echo "Set APPLYDESK_PASSWORD in .env first (at least 12 characters, no spaces)."
  echo "Without it the site would be open to anyone, so nothing was started."
  exit 1
fi
PORT="${APPLYDESK_PORT:-5055}"
if lsof -ti ":$PORT" >/dev/null 2>&1; then
  echo "Something is already running on port $PORT (probably ApplyDesk). Stop it first, then run this again."
  exit 1
fi

python run.py &
APP=$!
trap 'kill $APP $TUNNEL 2>/dev/null; exit 0' INT TERM
sleep 2
if ! kill -0 $APP 2>/dev/null; then
  echo "ApplyDesk did not start, so the tunnel was not opened."
  exit 1
fi
cloudflared tunnel run applydesk &
TUNNEL=$!
wait $APP
kill $TUNNEL 2>/dev/null
