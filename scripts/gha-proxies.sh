#!/usr/bin/env bash
# GitHub Actions only: give the scraper a non-datacenter exit IP.
# GitHub-hosted runners (Microsoft IPs) get HTTP 403 from District (Akamai) and BookMyShow
# (Cloudflare). Verified 2026-12-11: Cloudflare WARP (free, proxy mode) passes both sites;
# Tor passes District only. Writes the working routes to SCRAPE_PROXIES in $GITHUB_ENV.
set -uo pipefail

WARP=socks5h://127.0.0.1:40000
TOR=socks5h://127.0.0.1:9050

check() {  # $1 = proxy URL; succeeds if Cloudflare's trace endpoint answers through it
  curl -s --max-time 15 -x "$1" https://www.cloudflare.com/cdn-cgi/trace 2>/dev/null | grep -E '^(ip|loc|warp)='
}

curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg \
  | sudo gpg --yes --dearmor --output /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ $(lsb_release -cs) main" \
  | sudo tee /etc/apt/sources.list.d/cloudflare-client.list >/dev/null
sudo apt-get update -qq >/dev/null
sudo apt-get install -y -qq cloudflare-warp tor >/dev/null 2>&1 || sudo apt-get install -y -qq tor >/dev/null 2>&1

routes=()
if command -v warp-cli >/dev/null; then
  for attempt in 1 2 3; do
    sleep 2
    warp-cli --accept-tos registration show >/dev/null 2>&1 || warp-cli --accept-tos registration new >/dev/null 2>&1
    warp-cli --accept-tos mode proxy >/dev/null 2>&1
    warp-cli --accept-tos connect >/dev/null 2>&1
    for _ in $(seq 1 20); do warp-cli --accept-tos status 2>/dev/null | grep -q Connected && break; sleep 1; done
    if check "$WARP" | grep -q 'warp=on'; then
      echo "WARP ready:"; check "$WARP" | sed 's/^/  /'; routes+=("$WARP"); break
    fi
    echo "WARP attempt $attempt failed"; warp-cli --accept-tos disconnect >/dev/null 2>&1
  done
else
  echo "WARP client not installed"
fi

for _ in $(seq 1 45); do
  if check "$TOR" >/dev/null; then echo "Tor ready (District fallback)"; routes+=("$TOR"); break; fi
  sleep 2
done

if [ ${#routes[@]} -eq 0 ]; then
  echo "::warning::No proxy route available; requests will go direct and are expected to be blocked"
fi
( IFS=,; echo "SCRAPE_PROXIES=${routes[*]:-}" ) >> "$GITHUB_ENV"
( IFS=,; echo "routes: ${routes[*]:-none}" )
