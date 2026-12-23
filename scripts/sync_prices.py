#!/usr/bin/env python3
"""Daily menu check for xquizitesalon.com.

The master is the salon's own Master Service List (a Google Sheet in the salon Drive). Its public menu
columns are copied into data/services.json by the rebuild step on the Mac (build_from_canon.py).
This check compares two things with that master, every morning:

  1. The website: every price row carries the salon's service code (data-sid). Wrong price, a code
     that is not in the master, or a client-menu service missing from the website -> needs a person.
  2. Fresha: its public page (Fresha only publishes about 64 of the services there) is read and
     every service it does show is compared with the master price. A different price means someone
     changed Fresha directly: fix Fresha, or change the master sheet first and rebuild.
     Services Fresha leaves off its public page are NOT reported (that is Fresha's limit, not a gap).

It never changes the website: prices change only through the master sheet and the rebuild step.
Writes a Markdown report and prints `status=<ok|attention|stop>` for the GitHub workflow.
Only the Python standard library is used.
"""
import argparse
import html
import json
import os
import re
import sys
import urllib.request

FRESHA_URL = ("https://www.fresha.com/a/"
              "xquizite-salon-juffair-manama-shop-no-109-building-140-road-41-block-340-wh69oztf")
MIN_SERVICES = 40  # fewer than this read from Fresha: its page probably changed, skip the Fresha part
ROW_RE = re.compile(r'<li data-sid="([A-Z]\d{2}(?:-\d)?)"[^>]*><span class="n">([^<]+)</span>'
                    r'<span class="p">(<i>[^<]*</i>)?([^<]+)</span>')
TAG_RE = re.compile(r'<!--\$([A-Z]\d{2}(?:-\d)?)-->([^<]*?)<!--/\$-->')


def fetch(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; XQUIZITE-website-menu-check/2.0; +https://xquizitesalon.com)",
        "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def read_fresha(page):
    offers = {}
    for block in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        stack = [data]
        while stack:
            o = stack.pop()
            if isinstance(o, dict):
                if o.get("@type") in ("AggregateOffer", "Offer") and "itemOffered" in o and "offer-s:" in o.get("@id", ""):
                    fid = o["@id"].split("offer-s:")[-1]
                    name = html.unescape(o["itemOffered"].get("name", "")).split("| ")[-1].strip()
                    offers[fid] = {"name": name, "price": o.get("price"),
                                   "low": o.get("lowPrice"), "high": o.get("highPrice")}
                stack.extend(o.values())
            elif isinstance(o, list):
                stack.extend(o)
    return offers


def num(x):
    try:
        return None if x is None else float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None


def fmt(x):
    return str(int(x)) if float(x).is_integer() else ("%.3f" % float(x)).rstrip("0").rstrip(".")


def same(a, b):
    return a is not None and b is not None and abs(a - b) < 1e-9


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--html", default="index.html")
    ap.add_argument("--master", default="data/services.json")
    ap.add_argument("--report", default="sync-report.md")
    ap.add_argument("--fresha-file", help="read a saved Fresha page instead of downloading (testing)")
    ap.add_argument("--dry-run", action="store_true", help="kept for old commands; the check never writes")
    a = ap.parse_args()

    attention, notes = [], []
    status = "ok"
    try:
        master = json.load(open(a.master, encoding="utf-8"))
        by = {s["sid"]: s for s in master["services"]}
    except Exception as e:
        by, status = {}, "stop"
        notes.append(f"Could not read the master list {a.master}: {e}. Run the rebuild step on the Mac.")

    site = open(a.html, encoding="utf-8").read()
    rows = ROW_RE.findall(site)
    tags = TAG_RE.findall(site)

    if by:
        # 1. Website against the master
        on_site = set()
        for sid, name, prefix, price_txt in rows:
            on_site.add(sid)
            s = by.get(sid)
            if not s or s["status"] != "Active":
                attention.append(f"Website lists **{name}** ({sid}), which is not an active service in the "
                                 "master sheet. Remove it from the website or set it back to Active in the sheet.")
                continue
            if not same(num(price_txt), num(s["price"])):
                attention.append(f"Website shows **{name}** at BHD {price_txt.strip()}; the master sheet says "
                                 f"BHD {fmt(s['price'])}. Run the rebuild step.")
            if s["ptype"] == "From" and not (prefix and "from" in prefix):
                attention.append(f"**{name}**: the master sheet says 'from BHD {fmt(s['price'])}' but the website "
                                 "shows a fixed price.")
        for sid, val in tags:
            s = by.get(sid)
            if not s:
                attention.append(f"A sentence on the website uses code {sid}, which is not in the master sheet.")
            elif not same(num(val), num(s["price"])):
                attention.append(f"A sentence on the website says BHD {val} for **{s['en']}** ({sid}); the master "
                                 f"sheet says BHD {fmt(s['price'])}. Run the rebuild step.")
        skip = set(master.get("website_skip", []))
        for sid, s in by.items():
            if "-" in sid or s["status"] != "Active" or s["on_menu"] != "Yes" or sid in skip:
                continue
            if sid not in on_site:
                attention.append(f"**{s['en']}** ({sid}, BHD {fmt(s['price'])}) is on the master sheet's client "
                                 "menu but not on the website yet. Add it to the right section.")

        # 2. Fresha's public page against the master
        try:
            page = open(a.fresha_file, encoding="utf-8").read() if a.fresha_file else fetch(FRESHA_URL)
            offers = read_fresha(page)
        except Exception as e:
            offers = {}
            notes.append(f"Could not read Fresha's public page today ({e}). Only the website was checked.")
        for item in filter(None, os.environ.get("TEST_OVERRIDE", "").replace(" ", "").split(",")):
            fid, _, val = item.partition(":")  # test hook: pretend Fresha shows this price
            if fid in offers:
                offers[fid].update(price=val, low=None, high=None)
                notes.append(f"TEST MODE: pretending Fresha shows {offers[fid]['name']} at BHD {val}.")
        if offers and len(offers) < MIN_SERVICES:
            notes.append(f"Only {len(offers)} services were read from Fresha (usually about 64). Fresha may have "
                         "changed its page, so the Fresha part was skipped today.")
            offers = {}
        by_fid = {}
        for s in by.values():
            if s.get("fid") and "-" not in s["sid"]:
                by_fid[s["fid"]] = s
        for fid, o in offers.items():
            s = by_fid.get(fid)
            if not s:
                attention.append(f"Fresha shows **{o['name']}** (Fresha number {fid}), which is not in the master "
                                 "sheet. Add it to the sheet first, or archive it on Fresha.")
                continue
            p, lo, hi = num(o["price"]), num(o["low"]), num(o["high"])
            want = num(s["price"])
            if p is not None:
                got, label = p, f"BHD {fmt(p)}"
            elif lo is not None and hi is not None and (not s.get("options") or same(hi, want)):
                got, label = hi, f"BHD {fmt(hi)}"
                notes.append(f"{s['en']}: Fresha shows an online offer (BHD {fmt(lo)} instead of {fmt(hi)}). "
                             "The usual price is compared.")
            elif lo is not None:
                got, label = lo, f"from BHD {fmt(lo)}"
            else:
                attention.append(f"Fresha shows no price for **{o['name']}**.")
                continue
            if not same(got, want):
                attention.append(f"Fresha shows **{s['en']}** ({s['sid']}) at {label}; the master sheet says "
                                 f"BHD {fmt(want)}. Someone changed one of them: make them the same "
                                 "(the sheet first, then Fresha).")
        if offers:
            hidden = len([1 for f in by_fid if f not in offers and by_fid[f]["on_menu"] == "Yes"])
            notes.append(f"Fresha's public page showed {len(offers)} services; {hidden} other client services "
                         "are bookable on Fresha but not on that page (Fresha's limit, not a problem).")

    if status != "stop" and attention:
        status = "attention"
    lines = ["# Daily menu check: website and Fresha against the master sheet", "",
             f"Master sheet services: **{len([s for s in by if '-' not in s])}** · website price rows: "
             f"**{len(rows)}** · website sentences with prices: **{len(tags)}**", ""]
    if attention:
        lines += ["## Needs a person", ""] + [f"- {x}" for x in attention] + [""]
    if notes:
        lines += ["## Notes", ""] + [f"- {x}" for x in notes] + [""]
    if status == "ok":
        lines.append("Everything matches the master sheet. Nothing to do.")
    open(a.report, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print(f"status={status}")
    print("changes=0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
