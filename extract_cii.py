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

# Mapping de secours Nom (FR/EN) -> Code ISO 2 lettres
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


def parse_countries_from_text(raw_text: str) -> list[dict]:
    """
    Extrait les entrées de type :
      Ukraine  81  ↑2
      U:0 C:0 S:32 I:23.5
    """
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    items = []
    seen_codes = set()

    subscore_re = re.compile(
        r"U:\s*(\d+(?:\.\d+)?)\s+C:\s*(\d+(?:\.\d+)?)\s+S:\s*(\d+(?:\.\d+)?)\s+I:\s*(\d+(?:\.\d+)?)",
        re.IGNORECASE,
    )
    # Ex: "Ukraine 81 ↑2" ou "Yémen 76 →" ou "Syrie 77 ↓1"
    header_re = re.compile(
        r"^([A-Za-zÀ-ÿ\s\(\)\-']{2,35}?)\s+(\d{1,3})(?:\s*([↑↓→▲▼\-+])?\s*(\d+)?)?$"
    )

    for idx, line in enumerate(lines):
        m_sub = subscore_re.search(line)
        if not m_sub:
            continue

        unrest, conflict, security, info = (float(m_sub.group(i)) for i in range(1, 5))

        # Cherche la ligne d'en-tête (nom + score + delta) dans les 1 à 4 lignes précédentes
        name = None
        score = None
        delta = 0

        for back in range(1, min(5, idx + 1)):
            candidate = lines[idx - back]
            m_head = header_re.match(candidate)
            if m_head:
                raw_name = m_head.group(1).strip()
                raw_score = int(m_head.group(2))
                arrow = m_head.group(3) or ""
                raw_delta = int(m_head.group(4)) if m_head.group(4) else 0
                if arrow in ("↓", "▼", "-"):
                    delta = -abs(raw_delta)
                elif arrow in ("↑", "▲", "+"):
                    delta = abs(raw_delta)
                else:
                    delta = 0

                if 0 <= raw_score <= 100:
                    name = raw_name
                    score = raw_score
                    break

        if not name or score is None:
            continue

        code = NAME_TO_ISO.get(name.lower(), "")
        dedup_key = code or name.lower()
        if dedup_key in seen_codes:
            continue
        seen_codes.add(dedup_key)

        items.append(
            {
                "code": code,
                "name": name,
                "score": score,
                "approximate24HourMovement": delta,
                "unrest": unrest,
                "conflict": conflict,
                "security": security,
                "info": info,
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

        # Attend que le texte "U:" et "C:" apparaisse (signe que le panneau CII est chargé)
        try:
            page.wait_for_function(
                "() => /U:\\s*\\d+\\s+C:\\s*\\d+/.test(document.body.innerText)",
                timeout=30000,
            )
            # Laisse 3s supplémentaires pour charger toutes les lignes
            page.wait_for_timeout(3000)
        except PlaywrightTimeoutError:
            print("Avertissement : sous-scores U:/C: non détectés dans le délai imparti.")

        body_text = page.evaluate("() => document.body.innerText")
        browser.close()

    countries = parse_countries_from_text(body_text)
    print(f"Pays extraits : {len(countries)}")

    if not countries:
        DEBUG_TEXT_FILE.write_text(body_text[:15000], encoding="utf-8")
        print(f"0 pays extrait. Extrait du DOM sauvegardé dans {DEBUG_TEXT_FILE}.")
        # Ne remplace pas un éventuel ancien cii.json valide si l'extraction échoue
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
