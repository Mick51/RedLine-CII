import json
import re
from datetime import datetime, timezone
from pathlib import Path
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

DASHBOARD_URL = (
    "https://www.worldmonitor.app/dashboard"
    "?lat=89.9097&lon=-69.5153&zoom=1.66&view=mena&timeRange=7d"
    "&layers=hotspots%2Cconflicts%2Cweather%2Coutages%2Cnatural%2Csanctions"
)
OUTPUT_FILE = Path("cii.json")
DEBUG_TEXT_FILE = Path("debug_text.txt")

NAME_TO_ISO = {
    "yemen": "YE", "yémen": "YE",
    "ukraine": "UA",
    "syria": "SY", "syrie": "SY",
    "israel": "IL", "israël": "IL",
    "pakistan": "PK",
    "mexico": "MX", "mexique": "MX",
    "iran": "IR",
    "afghanistan": "AF",
    "russia": "RU", "russie": "RU",
    "iraq": "IQ", "irak": "IQ",
    "lebanon": "LB", "liban": "LB",
    "myanmar": "MM", "myanmar (birmanie)": "MM", "birmanie": "MM",
    "north korea": "KP", "corée du nord": "KP",
    "saudi arabia": "SA", "arabie saoudite": "SA",
    "venezuela": "VE",
    "sudan": "SD", "soudan": "SD",
    "taiwan": "TW", "taïwan": "TW",
    "china": "CN", "chine": "CN",
    "turkey": "TR", "turquie": "TR",
    "egypt": "EG", "égypte": "EG",
    "india": "IN", "inde": "IN",
    "brazil": "BR", "brésil": "BR",
    "cuba": "CU",
    "qatar": "QA",
    "united arab emirates": "AE", "émirats arabes unis": "AE",
    "japan": "JP", "japon": "JP",
    "south korea": "KR", "corée du sud": "KR",
    "united kingdom": "GB", "royaume-uni": "GB",
    "france": "FR",
    "germany": "DE", "allemagne": "DE",
    "united states": "US", "états-unis": "US",
    "poland": "PL", "pologne": "PL",
}


def parse_delta(token: str) -> int:
    token = token.strip()
    if token in ("→", "=", "-", ""):
        return 0
    m = re.match(r"^([↑↓▲▼+-])\s*(\d+)$", token)
    if not m:
        return 0
    sign = -1 if m.group(1) in ("↓", "▼", "-") else 1
    return sign * int(m.group(2))


def parse_countries_from_text(raw_text: str) -> list[dict]:
    """
    Parse le bloc ligne par ligne généré par innerText :
      Ukraine
      81
      →
      U:0
      C:0
      S:35
      I:26.5
    """
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    items = []
    seen = set()

    # Restreint la recherche après l'en-tête "INSTABILITÉ PAYS" si présent
    start_idx = 0
    for i, line in enumerate(lines):
        if "INSTABILITÉ PAYS" in line.upper() or "COUNTRY INSTABILITY" in line.upper():
            start_idx = i + 1
            break

    re_u = re.compile(r"^U:\s*(\d+(?:\.\d+)?)$", re.IGNORECASE)
    re_c = re.compile(r"^C:\s*(\d+(?:\.\d+)?)$", re.IGNORECASE)
    re_s = re.compile(r"^S:\s*(\d+(?:\.\d+)?)$", re.IGNORECASE)
    re_i = re.compile(r"^I:\s*(\d+(?:\.\d+)?)$", re.IGNORECASE)
    re_score = re.compile(r"^(\d{1,3})$")

    for i in range(start_idx, len(lines) - 6):
        name = lines[i]
        score_m = re_score.match(lines[i + 1])
        delta_line = lines[i + 2]
        u_m = re_u.match(lines[i + 3])
        c_m = re_c.match(lines[i + 4])
        s_m = re_s.match(lines[i + 5])
        i_m = re_i.match(lines[i + 6])

        if not (score_m and u_m and c_m and s_m and i_m):
            continue

        score = int(score_m.group(1))
        if not (0 <= score <= 100):
            continue

        code = NAME_TO_ISO.get(name.lower(), "")
        dedup_key = code or name.lower()
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        items.append(
            {
                "code": code,
                "name": name,
                "score": score,
                "approximate24HourMovement": parse_delta(delta_line),
                "unrest": float(u_m.group(1)),
                "conflict": float(c_m.group(1)),
                "security": float(s_m.group(1)),
                "info": float(i_m.group(1)),
            }
        )

    items.sort(key=lambda x: (-x["score"], -x["approximate24HourMovement"]))
    return items


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            locale="fr-FR",
            viewport={"width": 1440, "height": 1200},
        )
        page = context.new_page()

        print(f"Ouverture de {DASHBOARD_URL} ...")
        page.goto(DASHBOARD_URL, wait_until="domcontentloaded", timeout=45000)

        try:
            page.wait_for_function(
                "() => /U:\\s*\\d+/.test(document.body.innerText) && /C:\\s*\\d+/.test(document.body.innerText)",
                timeout=30000,
            )
            page.wait_for_timeout(3000)
        except PlaywrightTimeoutError:
            print("Avertissement : sous-scores U:/C: non détectés dans le délai imparti.")

        body_text = page.evaluate("() => document.body.innerText")
        browser.close()

    countries = parse_countries_from_text(body_text)
    print(f"Pays extraits : {len(countries)}")

    if not countries:
        DEBUG_TEXT_FILE.write_text(body_text[:15000], encoding="utf-8")
        print(f"0 pays extrait. Extrait sauvegardé dans {DEBUG_TEXT_FILE}.")
        return

    payload = {
        "dataset": "country-instability-index",
        "source": "worldmonitor-dashboard-playwright",
        "capturedAt": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "observedAt": datetime.now(timezone.utc).isoformat(),
        "countries": countries,
    }

    OUTPUT_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Fichier {OUTPUT_FILE} écrit avec succès ({len(countries)} pays).")


if __name__ == "__main__":
    main()
