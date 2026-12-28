"""Rebuilds data.js (table + remaining fixtures) from Walla Sport.

Writes nothing unless the numbers add up, so a broken or half-updated source
page leaves the site as it was.
  exit 0: updated, unchanged, or a match is being played right now
  exit 1: the source could not be read or does not add up
"""
import html, json, re, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SEASON = "2026-27"
LAST_ROUND = 26
FIRST_ROUND = 15                                   # earlier rounds are complete
BASE = "https://sports.walla.co.il"
TABLE_URL = f"{BASE}/league/2913?r=1"
round_url = lambda n: f"{BASE}/leagueround/{25763 + n}"
OUT = Path(__file__).with_name("data.js")
TEAMS = {
    'בית"ר ירושלים', "בני סכנין", "הפועל באר שבע", "הפועל חיפה", "הפועל ירושלים",
    "הפועל פתח תקוה", "הפועל רמת גן", "הפועל תל אביב", "מכבי חיפה", "מכבי נתניה",
    "מכבי פתח תקוה", "מכבי תל אביב", "עירוני טבריה", "עירוני קרית שמונה",
}
LIVE = timedelta(minutes=150)                         # kickoff until the result has settled


class Bad(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Bad(why)


def fetch(url):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                page = r.read().decode("utf-8")
            return re.sub(r"<(style|script).*?</\1>", "", page, flags=re.S)
        except OSError as e:
            err = e
            time.sleep(2 * (attempt + 1))
    raise Bad(f"{url}: {err}")


def text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse_table(page):
    body = re.search(r"<tbody>.*?</tbody>", page, flags=re.S)
    need(body, "no table")
    table = []
    for tr in re.findall(r"<tr.*?</tr>", body.group(0), flags=re.S):
        c = [text(x) for x in re.findall(r"<td.*?</td>", tr, flags=re.S)]
        need(len(c) == 8, f"table row: {c}")
        name = c[1].rstrip(" *")
        p, w, d, l, pts = (int(c[i]) for i in (2, 3, 4, 5, 7))
        ga, gf = map(int, c[6].split("-"))         # the source writes conceded-scored
        ded = 3 * w + d - pts
        need(p == w + d + l and ded >= 0, f"row does not add up: {c}")
        need((ded > 0) == c[1].endswith("*"), f"unexplained points: {c}")
        table.append(dict(name=name, p=p, w=w, d=d, l=l, gf=gf, ga=ga, ded=ded))
    need(len(table) == 14 and {t["name"] for t in table} == TEAMS, "team names changed")
    for a, b in (("w", "l"), ("gf", "ga")):
        need(sum(t[a] for t in table) == sum(t[b] for t in table), f"{a}/{b} totals differ")
    return table


def parse_round(n, page):
    matches = []
    for art in re.findall(r"<article.*?</article>", page, flags=re.S):
        if '<section class="game">' not in art:
            continue
        need(re.search(rf'class="round">מחזור {n}<', art), f"round {n}: wrong page")
        names = [text(x) for x in re.findall(r'<span class="team">(.*?)</span>', art, flags=re.S)]
        when = re.search(r'dateTime="(\d{4}-\d\d-\d\d \d\d:\d\d)', art)
        need(len(names) == 2 and when, f"round {n}: unreadable match {names}")
        matches.append(dict(home=names[0], away=names[1],
                            when=datetime.strptime(when.group(1), "%Y-%m-%d %H:%M"),
                            played=bool(re.search(r"\d+\s*:\s*\d+", text(
                                re.search(r'<span class="score">(.*?)</span>\s*<span class="team">',
                                          art, flags=re.S).group(1))))))
    need({t for m in matches for t in (m["home"], m["away"])} == TEAMS and len(matches) == 7,
         f"round {n}: expected 7 matches")
    return matches


def build(table, rounds):
    left = dict.fromkeys(TEAMS, 0)
    out = []
    for n, matches in rounds.items():
        todo = [m for m in matches if not m["played"]]
        for m in todo:
            left[m["home"]] += 1
            left[m["away"]] += 1
        if todo:
            days = sorted({m["when"].date() for m in todo})
            label = f"{days[-1]:%d/%m/%Y}" if len(days) == 1 else f"{days[0]:%d/%m}–{days[-1]:%d/%m/%Y}"
            out.append(dict(round=n, date=label,
                            matches=[dict(home=m["home"], away=m["away"]) for m in todo]))
    for t in table:
        need(t["p"] + left[t["name"]] == LAST_ROUND,
             f'{t["name"]}: {t["p"]} played + {left[t["name"]]} left is not {LAST_ROUND}')

    last = max(m["when"] for ms in rounds.values() for m in ms if m["played"])
    done = {t["p"] for t in table}
    upto = f"לסיום מחזור {done.pop()} ({last:%d/%m/%Y})" if len(done) == 1 else f"ל־{last:%d/%m/%Y}"
    asof = [f"עונת {SEASON[:4]}/{SEASON[-2:]}", f"הטבלה נכונה {upto}", "מקור: וואלה ספורט"]
    asof += [f'ל{t["name"]} הופחתו {t["ded"]} נקודות' for t in table if t["ded"]]
    return dict(season=SEASON, asof=" · ".join(asof), table=table, rounds=out)


def main():
    if OUT.exists() and '"rounds": []' in OUT.read_text("utf-8"):
        print("the regular season is over")
        return
    numbers = range(FIRST_ROUND, LAST_ROUND + 1)
    with ThreadPoolExecutor(4) as pool:
        page, *pages = pool.map(fetch, [TABLE_URL, *map(round_url, numbers)])
    rounds = {n: parse_round(n, p) for n, p in zip(numbers, pages)}

    now = datetime.now(ZoneInfo("Asia/Jerusalem")).replace(tzinfo=None)
    if any(timedelta(0) <= now - m["when"] < LIVE for ms in rounds.values() for m in ms):
        print("a match is being played, trying again on the next run")
        return
    data = build(parse_table(page), rounds)
    new = "const DATA = " + json.dumps(data, ensure_ascii=False, indent=1) + ";\n"
    if OUT.exists() and OUT.read_text("utf-8") == new:
        print("no change")
        return
    OUT.write_text(new, "utf-8")
    print("updated:", data["asof"])


if __name__ == "__main__":
    try:
        main()
    except (Bad, ValueError, AttributeError) as e:
        sys.exit(f"not updated: {e!r}")
