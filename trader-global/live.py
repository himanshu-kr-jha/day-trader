#!/usr/bin/env python3
"""A live view of both paper bots, served on this machine only.

    python3 live.py                 # http://127.0.0.1:8765
    python3 live.py --port 9000

It reads the bots' own files (trader/global/ and trader/auto/) and marks open positions to the
latest price: Bitcoin from Binance's public ticker, gold from Yahoo's GC=F quote, cached for 10
seconds. It changes nothing: no file is written, no order exists. Standard library only.
"""

import argparse
import datetime
import http.server
import json
import os
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gbot as B  # noqa: E402
import gengine as G  # noqa: E402

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
_cache = {}
_lock = threading.Lock()


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": B.UA, "Accept": "application/json"})
    with B._opener()(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


def price(asset):
    with _lock:
        hit = _cache.get(asset)
        if hit and time.time() - hit[1] < 10:
            return hit[0]
    p, t = None, None
    try:
        if asset == "BTC":
            p = float(_get("https://data-api.binance.vision/api/v3/ticker/price?symbol=BTCUSDT")["price"])
            t = int(time.time())
        else:
            m = _get("https://query2.finance.yahoo.com/v8/finance/chart/GC%3DF?range=1d&interval=5m")["chart"]["result"][0]["meta"]
            p, t = float(m["regularMarketPrice"]), int(m.get("regularMarketTime") or 0)
    except Exception:  # noqa: BLE001 - the page shows the last known price instead
        pass
    val = {"price": p, "time": t}
    with _lock:
        if p is not None:
            _cache[asset] = (val, time.time())
        else:
            val = (_cache.get(asset) or ({"price": None, "time": None}, 0))[0]
    return val


def read(p, default=None):
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def state():
    cfg = read(B.path("config.json"), {}) or {}
    reg = read(B.path("registry.json"), {"assets": {}}) or {"assets": {}}
    out = {"now": datetime.datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"), "global": [], "paper": True}
    total = 0.0
    for asset in B.ASSETS:
        sl = read(B.path("sleeves", asset + ".json"))
        a = reg["assets"].get(asset) or {}
        q = price(asset)
        row = {"asset": asset, "champion": G.from_id(a["champion"]).describe() if a.get("champion") else None,
               "since": a.get("since"), "price": q["price"], "price_time": q["time"], "started": None,
               "equity": None, "mark": None, "pos": None, "pending": None, "trades": [], "events": [],
               "start": cfg.get("start_capital")}
        if sl:
            row.update({"equity": sl["equity"], "started": sl.get("started"), "pending": sl.get("pending"),
                        "trades": sl.get("trades", [])[-12:][::-1], "events": sl.get("events", [])[-15:][::-1]})
            mark = sl["equity"]
            p = sl.get("pos")
            if p:
                upnl = None
                if q["price"]:
                    upnl = p["side"] * (q["price"] - p["entry"]) * p["units"]
                    mark += upnl
                row["pos"] = {"side": "long" if p["side"] > 0 else "short", "units": p["units"], "entry": p["entry"],
                              "stop": p["stop"], "risk": p["risk"], "t": p["t"], "upnl": upnl,
                              "notional": p["units"] * (q["price"] or p["entry"]),
                              "to_stop_pct": (100 * abs(q["price"] - p["stop"]) / q["price"]) if q["price"] else None}
            row["mark"] = mark
            total += mark
        out["global"].append(row)
    out["total"] = total if any(r["mark"] is not None for r in out["global"]) else None
    out["start_total"] = cfg.get("account_total") or (cfg.get("start_capital", 0) * len(B.ASSETS))
    # the NSE bot
    nse = {"account": read("trader/auto/account.json"), "registry": read("trader/auto/registry.json"), "today": None}
    today = datetime.datetime.now(IST).date().isoformat()
    led = read("trader/auto/ledger/%s.json" % today)
    if led:
        nse["today"] = {"trades": led.get("trades", []), "events": [e["event"] for e in led.get("events", [])][-10:][::-1]}
    if nse["registry"]:
        try:
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "trader-auto"))
            import engine as E  # noqa: E402
            nse["champion"] = E.from_id(nse["registry"]["champion"]).describe()
        except Exception:  # noqa: BLE001
            nse["champion"] = nse["registry"]["champion"]
    out["nse"] = nse
    return out


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Paper Bots Live</title>
<style>
:root { --bg:#f5f7f6; --panel:#fff; --fg:#16201d; --muted:#5d6965; --line:#dce3e0; --accent:#0f6b5c; --soft:#e3f1ed;
  --up:#127a3e; --down:#b3261e; --mono: ui-monospace, "JetBrains Mono", Menlo, monospace; color-scheme: light; }
@media (prefers-color-scheme: dark) { :root { --bg:#0f1514; --panel:#161e1c; --fg:#e5ece9; --muted:#98a6a1;
  --line:#26312e; --accent:#4fc2ab; --soft:#15302b; --up:#4cc47e; --down:#ff8a80; color-scheme: dark; } }
body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.5 system-ui, "Segoe UI", sans-serif; }
.wrap { max-width:1080px; margin:0 auto; padding:20px 16px 48px; display:grid; gap:18px; }
h1 { margin:0; font-size:26px; } h2 { margin:0 0 8px; font-size:17px; }
.muted { color:var(--muted); } .num { font-family:var(--mono); font-variant-numeric:tabular-nums; }
.up { color:var(--up); } .down { color:var(--down); }
.top { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:baseline; gap:8px; }
.live { display:inline-flex; align-items:center; gap:6px; font:600 12px var(--mono); color:var(--accent); }
.dot { width:8px; height:8px; border-radius:50%; background:var(--accent); animation:pulse 2s infinite; }
@keyframes pulse { 50% { opacity:.25 } } @media (prefers-reduced-motion: reduce) { .dot { animation:none } }
.cards { display:grid; grid-template-columns:repeat(3, minmax(0,1fr)); gap:12px; }
.card, .panel { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:14px 16px; min-width:0; }
.card b { display:block; font:600 22px/1.2 var(--mono); }
.card span { font-size:13px; color:var(--muted); }
.two { display:grid; grid-template-columns:repeat(2, minmax(0,1fr)); gap:12px; }
.pos { border-left:4px solid var(--accent); background:var(--soft); border-radius:0 8px 8px 0; padding:10px 12px; margin:8px 0; }
table { border-collapse:collapse; width:100%; font-size:13px; }
td, th { text-align:left; padding:6px 8px; border-bottom:1px solid var(--line); white-space:nowrap; }
th { font:600 11px var(--mono); text-transform:uppercase; color:var(--muted); }
td.r { text-align:right; font-family:var(--mono); }
.tw { overflow-x:auto; } ul.ev { margin:6px 0 0; padding-left:18px; font-size:13px; } ul.ev li { margin:3px 0; }
@media (max-width:760px) { .cards, .two { grid-template-columns:minmax(0,1fr); } }
</style></head><body><div class="wrap">
<div class="top"><h1>Paper bots, live</h1><span class="live"><span class="dot"></span><span id="now">loading</span></span></div>
<p class="muted" style="margin:0">Paper money only. Prices refresh every 15 seconds; the bots themselves act once an hour (gold and Bitcoin) and every 5 minutes in NSE hours.</p>
<div class="cards" id="cards"></div>
<div class="two" id="sleeves"></div>
<div class="panel" id="nse"><span class="muted">Loading the bots' accounts and live prices...</span></div>
</div>
<script>
function usd(x, d) { if (x == null) return "-"; return (x < 0 ? "-$" : "$") + Math.abs(x).toLocaleString("en-US", {minimumFractionDigits: d == null ? 2 : d, maximumFractionDigits: d == null ? 2 : d}); }
function inr(x) { if (x == null) return "-"; return "₹" + x.toLocaleString("en-IN", {minimumFractionDigits: 2, maximumFractionDigits: 2}); }
function cls(x) { return x > 0 ? "up" : x < 0 ? "down" : ""; }
function ts(t) { if (!t) return "-"; return new Date(t * 1000).toLocaleString("en-IN", {timeZone: "Asia/Kolkata", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit"}) + " IST"; }
function esc(s) { return String(s).replace(/[&<>]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;"}[c]; }); }
function render(s) {
  document.getElementById("now").textContent = "LIVE · " + s.now;
  var pl = s.total == null ? null : s.total - s.start_total;
  var c = "<div class='card'><span>Gold + Bitcoin paper account</span><b class='num'>" + usd(s.total) + "</b><span class='" + cls(pl) + "'>" + (pl == null ? "" : (pl >= 0 ? "+" : "") + usd(pl) + " since start (" + usd(s.start_total, 0) + ")") + "</span></div>";
  s.global.forEach(function (g) {
    var stale = g.price_time && (Date.now() / 1000 - g.price_time) > 1800;
    c += "<div class='card'><span>" + g.asset + " price</span><b class='num'>" + usd(g.price) + "</b><span>" + (stale ? "Market closed · last trade " : "") + ts(g.price_time) + "</span></div>";
  });
  document.getElementById("cards").innerHTML = c;
  var h = "";
  s.global.forEach(function (g) {
    var x = "<div class='panel'><h2>" + g.asset + " sleeve</h2><div class='muted' style='font-size:13px'>" + esc(g.champion || "no champion yet") + "</div>";
    x += "<div style='margin-top:8px'><span class='num' style='font-size:20px;font-weight:600'>" + usd(g.mark) + "</span> <span class='muted'>marked to market · cash " + usd(g.equity) + "</span></div>";
    if (g.pos) {
      var p = g.pos;
      x += "<div class='pos'><b>" + p.side.toUpperCase() + "</b> " + p.units + " " + (g.asset === "BTC" ? "BTC" : "oz") + " at " + usd(p.entry) + " (since " + ts(p.t) + ")<br>" +
        "Stop " + usd(p.stop) + (p.to_stop_pct != null ? " · " + p.to_stop_pct.toFixed(2) + "% away" : "") + " · worth " + usd(p.notional, 0) + " · risk " + usd(p.risk) + "<br>" +
        "Open P&amp;L <b class='num " + cls(p.upnl) + "'>" + (p.upnl == null ? "-" : (p.upnl >= 0 ? "+" : "") + usd(p.upnl)) + "</b></div>";
    } else if (g.pending) {
      x += "<div class='pos'>Waiting to go <b>" + ({"1": "LONG", "-1": "SHORT", "0": "FLAT"})[g.pending.want] + "</b> at the next hourly bar's open" + (g.asset === "GOLD" ? " (gold reopens Monday 04:30 IST)" : "") + ".</div>";
    } else { x += "<div class='pos'>Flat, waiting for a signal.</div>"; }
    if (g.trades.length) {
      x += "<div class='tw'><table><thead><tr><th>Side</th><th>Entry</th><th>Exit</th><th>Why</th><th class='r'>Net</th></tr></thead><tbody>";
      g.trades.forEach(function (t) { x += "<tr><td>" + t.side + "</td><td class='r'>" + usd(t.entry) + "</td><td class='r'>" + usd(t.exit) + "</td><td>" + t.why + "</td><td class='r " + cls(t.net) + "'>" + usd(t.net) + "</td></tr>"; });
      x += "</tbody></table></div>";
    }
    x += "<ul class='ev'>" + g.events.map(function (e) { return "<li>" + esc(e) + "</li>"; }).join("") + "</ul></div>";
    h += x;
  });
  document.getElementById("sleeves").innerHTML = h;
  var n = s.nse, y = "<h2>NSE paper bot</h2>";
  if (n.account) {
    y += "<div class='muted' style='font-size:13px'>" + esc(n.champion || "") + "</div><div style='margin-top:6px'><span class='num' style='font-size:18px;font-weight:600'>" + inr(n.account.cash) + "</span> <span class='muted'>trades 09:30 to 15:10 IST on NSE trading days</span></div>";
    if (n.today && n.today.events.length) { y += "<ul class='ev'>" + n.today.events.map(function (e) { return "<li>" + esc(e) + "</li>"; }).join("") + "</ul>"; }
    else { y += "<p class='muted' style='margin:6px 0 0'>No NSE trades today.</p>"; }
  } else { y += "<p class='muted'>Not started.</p>"; }
  document.getElementById("nse").innerHTML = y;
}
function tick() { fetch("/api/state").then(function (r) { return r.json(); }).then(render).catch(function () { document.getElementById("now").textContent = "reconnecting"; }); }
tick(); setInterval(tick, 15000);
</script></body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api/state"):
            body = json.dumps(state()).encode("utf-8")
            ctype = "application/json"
        elif self.path in ("/", "/index.html"):
            body = PAGE.encode("utf-8")
            ctype = "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="Live view of the paper bots (this machine only)")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args(argv)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print("Paper bots live at http://127.0.0.1:%d (Ctrl+C to stop)" % a.port, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
