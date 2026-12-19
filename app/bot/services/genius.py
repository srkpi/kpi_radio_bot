import logging
import requests
from typing import Optional
from urllib.parse import quote_plus

LANGUAGE_FLAGS = {
    "en": "🇬🇧",  # English (UK flag)
    "us": "🇺🇸",  # United States (US flag for English)
    "de": "🇩🇪",  # German
    "uk": "🇺🇦",  # Ukrainian
    "ru": "🇷🇺",  # Russian
    "fr": "🇫🇷",  # French
    "es": "🇪🇸",  # Spanish
    "it": "🇮🇹",  # Italian
    "ja": "🇯🇵",  # Japanese
    "cn": "🇨🇳",  # Chinese
    "ko": "🇰🇷",  # Korean
    "in": "🇮🇳",  # Hindi (Indian flag)
    "br": "🇧🇷",  # Portuguese (Brazil flag)
    "ar": "🇸🇦",  # Arabic (Saudi Arabia flag)
    "pt": "🇵🇹",  # Portuguese (Portugal flag)
    "nl": "🇳🇱",  # Dutch
    "pl": "🇵🇱",  # Polish
    "tr": "🇹🇷",  # Turkish
    "sv": "🇸🇪",  # Swedish
    "no": "🇳🇴",  # Norwegian
    "fi": "🇫🇮",  # Finnish
    "dk": "🇩🇰",  # Danish
    "gr": "🇬🇷",  # Greek
    "cz": "🇨🇿",  # Czech
    "hu": "🇭🇺",  # Hungarian
    "ro": "🇷🇴",  # Romanian
    "bg": "🇧🇬",  # Bulgarian
    "sk": "🇸🇰",  # Slovak
    "si": "🇸🇮",  # Slovenian
    "hr": "🇭🇷",  # Croatian
    "lt": "🇱🇹",  # Lithuanian
    "lv": "🇱🇻",  # Latvian
    "ee": "🇪🇪",  # Estonian
    "il": "🇮🇱",  # Hebrew (Israel flag)
    "th": "🇹🇭",  # Thai
    "vn": "🇻🇳",  # Vietnamese
    "ph": "🇵🇭",  # Filipino (Philippines flag)
    "romanization": "🇯🇵",  # Assume that romanized lyrics are Japanese
}


GENIUS_TIMEOUT_SECONDS = 10


def get_song_language(name: str) -> Optional[str]:
    url = "https://genius-song-language-api.vercel.app/search?q=" + quote_plus(name)
    try:
        res = requests.get(url, timeout=GENIUS_TIMEOUT_SECONDS)
    except requests.RequestException as e:
        # The language is optional: a slow or unreachable API must not block or
        # break the order
        logging.error(f"GENIUS | Song: {name}. Request failed: {e}")
        return None

    if res.status_code != 200:
        if res.status_code == 404:
            return logging.info(f"GENIUS | Song: {name}. 404 Not Found")

        try:
            res_formatted = res.json()
        except Exception:
            res_formatted = res.text

        return logging.error(
            f"GENIUS | Song: {name}. Error: {res.status_code}. Response: {res_formatted}"
        )

    try:
        language: Optional[str] = res.json().get("language")
    except ValueError:
        logging.error(f"GENIUS | Song: {name}. Invalid JSON: {res.text[:200]}")
        return None

    logging.info(
        f"GENIUS | Song: {name}. Language: {language if language else 'not specified'}"
    )

    return language


def get_language_flag(language: str) -> str:
    return LANGUAGE_FLAGS.get(language, f"[{language}]")
