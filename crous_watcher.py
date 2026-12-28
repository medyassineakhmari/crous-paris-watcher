import os
import re
import sys
import json
import time
import random
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

try:
    from zoneinfo import ZoneInfo

    PARIS_TZ = ZoneInfo("Europe/Paris")
except Exception:
    # Fallback si exécuté localement sous Windows sans tzdata
    PARIS_TZ = timezone.utc

BASE_URL = "https://trouverunlogement.lescrous.fr"
SEARCH_URL = os.environ.get(
    "CROUS_SEARCH_URL",
    "https://trouverunlogement.lescrous.fr/tools/48/search?bounds=2.249443524093198_48.91663357236046_2.4413609435267922_48.77927019301256&locationName=Paris",
)
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
STATE_FILE = Path(os.environ.get("STATE_FILE", "seen.json"))
HEARTBEAT_FILE = Path(os.environ.get("HEARTBEAT_FILE", "heartbeat.txt"))
HEARTBEAT_HOUR = int(os.environ.get("HEARTBEAT_HOUR", "8"))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9",
}


def send_telegram(text: str) -> None:
    resp = requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "disable_web_page_preview": False,
        },
        timeout=15,
    )
    resp.raise_for_status()


def load_seen() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    try:
        return set(json.loads(STATE_FILE.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, OSError):
        return set()


def save_seen(seen: set[str]) -> None:
    STATE_FILE.write_text(
        json.dumps(sorted(seen), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def maybe_send_heartbeat(status_text: str) -> None:
    now = datetime.now(PARIS_TZ)
    if now.hour < HEARTBEAT_HOUR:
        return

    today = now.strftime("%Y-%m-%d")
    last_sent = (
        HEARTBEAT_FILE.read_text(encoding="utf-8").strip()
        if HEARTBEAT_FILE.exists()
        else ""
    )
    if last_sent == today:
        return

    msg = (
        f"Heartbeat CROUS Paris ({now.strftime('%d/%m/%Y à %H:%M')})\n"
        f"{status_text}"
    )
    send_telegram(msg)
    HEARTBEAT_FILE.write_text(today, encoding="utf-8")


def fetch_listings(url: str) -> tuple[dict[str, str], bool]:
    """Retourne (annonces {url: resume}, page_valide)."""
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    page_text = soup.get_text(" ", strip=True)

    listings: dict[str, str] = {}
    for link in soup.find_all("a", href=True):
        href = link["href"]
        if not re.search(r"/accommodations/\d+", href):
            continue
        full_url = urljoin(BASE_URL, href).split("?")[0].split("#")[0]
        if full_url in listings:
            continue
        card = link.find_parent(["li", "article"]) or link.parent
        summary = " ".join(card.get_text(" | ", strip=True).split())
        listings[full_url] = summary[:280]

    # Sécurité : ne pas écraser l'état si la page ne correspond pas à une vraie recherche
    is_valid = (
        bool(listings)
        or ("aucun logement" in page_text.lower())
        or ("logements trouvés" in page_text.lower())
    )
    return listings, is_valid


def check_once() -> None:
    listings, is_valid = fetch_listings(SEARCH_URL)
    if not is_valid:
        print(
            "[WARN] Structure HTML inattendue (possible maintenance ou blocage), état conservé."
        )
        maybe_send_heartbeat(
            "Attention : le bot tourne, mais la structure HTML du site CROUS semble inattendue (maintenance ou blocage possible)."
        )
        return

    seen = load_seen()
    new_urls = [u for u in listings if u not in seen]

    print(
        f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {len(listings)} logement(s) affiché(s), {len(new_urls)} nouveau(x)."
    )

    for url in new_urls:
        msg = f"Logement CROUS disponible à Paris !\n\n{listings[url]}\n\nLien direct : {url}"
        send_telegram(msg)

    # On garde uniquement les annonces actives pour ré-alerter si une offre revient plus tard
    save_seen(set(listings.keys()))

    maybe_send_heartbeat(
        f"Le bot est actif — {len(listings)} logement(s) affiché(s), {len(new_urls)} nouveau(x)."
    )


if __name__ == "__main__":
    if "--test" in sys.argv:
        send_telegram("Test OK : la surveillance CROUS Paris est active.")
        sys.exit(0)

    if "--once" in sys.argv:
        check_once()
        sys.exit(0)

    base_interval = int(os.environ.get("POLL_INTERVAL_SECONDS", "180"))
    while True:
        try:
            check_once()
        except Exception as exc:
            print(f"[ERROR] {exc}")
        sleep_time = base_interval + random.randint(10, 45)
        time.sleep(sleep_time)