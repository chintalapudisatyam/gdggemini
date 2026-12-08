"""Smart travel suggestions, geocoding lookup, and deterministic travel-time estimates."""

from __future__ import annotations

import json
import math
import time
from typing import Optional
import httpx

from app.config import GEMINI_API_KEY

_GEMINI_CACHE_TTL_SECONDS = 3600
_GEMINI_CACHE_MAX_ITEMS = 128
_gemini_cache: dict[str, tuple[float, dict]] = {}

CITY_KNOWLEDGE: dict[str, dict] = {
    "delhi": {
        "lat": 28.6139,
        "lon": 77.2090,
        "places": ["Red Fort & Chandni Chowk", "Qutub Minar", "Humayun's Tomb", "India Gate & Connaught Place"],
        "food": ["Paranthe Wali Gali parathas", "Chole Bhature at Paharganj", "Butter Chicken at Moti Mahal", "Daulat ki Chaat"],
        "tip": "Use the Delhi Metro to beat traffic; board early morning trains from New Delhi / Sarai Rohilla.",
    },
    "jaipur": {
        "lat": 26.9124,
        "lon": 75.7873,
        "places": ["Amber Fort", "Hawa Mahal", "City Palace & Jantar Mantar", "Nahargarh Fort Sunset"],
        "food": ["Pyaaz Kachori at Rawat", "Dal Baati Churma", "Ghewar", "Lassi at Lassiwala (MI Road)"],
        "tip": "Book a composite fort ticket and visit Amber Fort by 8:30 AM before afternoon heat.",
    },
    "ajmer": {
        "lat": 26.4499,
        "lon": 74.6399,
        "places": ["Ajmer Sharif Dargah", "Ana Sagar Lake", "Adhai Din Ka Jhonpra", "Taragarh Fort"],
        "food": ["Kadhi Kachori", "Sohan Halwa", "Mawa Kachori", "Dargah Bazaar street snacks"],
        "tip": "Ajmer is only ~30 mins from Pushkar via Nag Pahar ghat road — great as a stopover.",
    },
    "pushkar": {
        "lat": 26.4897,
        "lon": 74.5511,
        "places": ["Pushkar Lake & Ghats", "Brahma Temple", "Savitri Mata Temple Ropeway", "Pushkar Bazaar"],
        "food": ["Malpua with Rabri", "Laaffa & Falafel in café lanes", "Kachori & Masala Chai", "Rose Gulkand treats"],
        "tip": "Renting scooters makes exploring ghats and nearby viewpoints super flexible.",
    },
    "udaipur": {
        "lat": 24.5854,
        "lon": 73.7125,
        "places": ["City Palace & Lake Pichola Boat Ride", "Jag Mandir", "Sajjangarh Monsoon Palace", "Bagore Ki Haveli"],
        "food": ["Dal Baati Churma", "Mirchi Vada", "Ambrai Ghat lakeside dinner", "Mawa Mishri"],
        "tip": "Catch the evening cultural show at Bagore Ki Haveli and sunset views from Ambrai Ghat.",
    },
    "jodhpur": {
        "lat": 26.2389,
        "lon": 73.0243,
        "places": ["Mehrangarh Fort", "Jaswant Thada", "Clock Tower & Sardar Market", "Umaid Bhawan Palace"],
        "food": ["Mirchi Bada at Janata Sweet Home", "Makhaniya Lassi", "Pyaaz Kachori", "Gulab Jamun ki Sabzi"],
        "tip": "Walk the Blue City lanes from Mehrangarh Fort down toward the Clock Tower.",
    },
    "jaisalmer": {
        "lat": 26.9157,
        "lon": 70.9083,
        "places": ["Jaisalmer Sonar Fort", "Patwon Ki Haveli", "Gadisar Lake", "Sam Sand Dunes"],
        "food": ["Ker Sangri", "Ghotua Ladoo", "Bhang Lassi (licensed)", "Rajasthani Thali"],
        "tip": "Stay overnight at a desert camp near Sam or Khuri dunes for stargazing.",
    },
    "agra": {
        "lat": 27.1767,
        "lon": 78.0081,
        "places": ["Taj Mahal at Sunrise", "Agra Fort", "Mehtab Bagh", "Fatehpur Sikri"],
        "food": ["Petha (Panchi Petha)", "Bedai & Jalebi", "Mughlai Kebabs", "Dalmoth"],
        "tip": "Taj Mahal is closed on Fridays; book online sunrise tickets ahead.",
    },
    "goa": {
        "lat": 15.2993,
        "lon": 74.1240,
        "places": ["Baga & Anjuna Beaches", "Chapora Fort", "Fontainhas Latin Quarter", "Dudhsagar Falls"],
        "food": ["Goan Fish Curry & Rice", "Bebinca", "Pork Vindaloo / Poi", "Prawn Balchao"],
        "tip": "Rent two-wheelers in North Goa and keep cash for beach shacks.",
    },
    "manali": {
        "lat": 32.2432,
        "lon": 77.1892,
        "places": ["Solang Valley", "Atal Tunnel & Sissu", "Hadimba Devi Temple", "Old Manali"],
        "food": ["Siddu with Ghee", "Himalayan Trout", "Tibetan Thukpa & Momos", "Kullu Dham"],
        "tip": "Start early for Atal Tunnel / Rohtang to avoid mountain pass congestion.",
    },
    "mumbai": {
        "lat": 19.0760,
        "lon": 72.8777,
        "places": ["Gateway of India & Colaba", "Marine Drive", "Bandra-Worli Sea Link", "Elephanta Caves"],
        "food": ["Vada Pav", "Pav Bhaji at Juhu", "Irani Chai & Bun Maska", "Bombay Sandwich"],
        "tip": "Use suburban locals or Metro during peak office hours.",
    },
    "bengaluru": {
        "lat": 12.9716,
        "lon": 77.5946,
        "places": ["Lalbagh Botanical Garden", "Cubbon Park", "Bangalore Palace", "Church Street"],
        "food": ["Masala Dosa at Vidyarthi Bhavan / CTR", "Filter Coffee", "Bisi Bele Bath", "Craft Breweries in Indiranagar"],
        "tip": "Pair breakfast walks in Basavanagudi with Metro rides to Indiranagar.",
    },
    "varanasi": {
        "lat": 25.3176,
        "lon": 82.9739,
        "places": ["Dashashwamedh Ghat Ganga Aarti", "Sunrise Boat Ride", "Kashi Vishwanath Corridor", "Sarnath"],
        "food": ["Kachori Sabzi", "Malaiyo (winter)", "Tamatar Chaat", "Banarasi Paan & Thandai"],
        "tip": "Take a wooden rowboat at dawn from Assi Ghat to Manikarnika Ghat.",
    },
    "rishikesh": {
        "lat": 30.0869,
        "lon": 78.2676,
        "places": ["Laxman Jhula & Ram Jhula", "Triveni Ghat Aarti", "Beatles Ashram", "River Rafting (Shivpuri)"],
        "food": ["Aloo Puri at Chotiwala", "Garhwali Thali", "Riverside Café Bowls", "Kulhad Chai"],
        "tip": "Morning rafting batches have calmer crowds and cleaner river runs.",
    },
    "patna": {
        "lat": 25.5941,
        "lon": 85.1376,
        "places": ["Golghar", "Bihar Museum", "Takht Sri Patna Sahib", "Gandhi Ghat Riverfront"],
        "food": ["Litti Chokha", "Khaja", "Tilkut", "Sattu Paratha"],
        "tip": "Visit Bihar Museum in the afternoon and catch evening Ganga Aarti at Gandhi Ghat.",
    },
}

MODE_SPEED_KMH: dict[str, float] = {
    "car": 55.0,
    "bus": 45.0,
    "train": 70.0,
    "flight": 650.0,
    "bike": 42.0,
    "walking": 4.5,
}

MODE_OVERHEAD_MINUTES: dict[str, int] = {
    "car": 10,
    "bus": 20,
    "train": 30,
    "flight": 120,
    "bike": 5,
    "walking": 0,
}


def lookup_city_coords(name: str) -> tuple[Optional[float], Optional[float]]:
    """Lookup known coordinates for a stop name by substring match."""
    lower = name.strip().lower()
    if lower in CITY_KNOWLEDGE:
        entry = CITY_KNOWLEDGE[lower]
        return entry["lat"], entry["lon"]
    for key, entry in CITY_KNOWLEDGE.items():
        if key in lower or lower in key:
            return entry["lat"], entry["lon"]
    return None, None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def estimate_travel_minutes(
    lat1: Optional[float],
    lon1: Optional[float],
    lat2: Optional[float],
    lon2: Optional[float],
    travel_mode: str,
) -> Optional[int]:
    """Deterministically estimate leg travel time in minutes from coordinates and travel mode."""
    if None in (lat1, lon1, lat2, lon2):
        return None
    straight_km = haversine_km(float(lat1), float(lon1), float(lat2), float(lon2))
    # Road/rail detour factor vs air distance
    detour = 1.0 if travel_mode == "flight" else 1.25
    distance_km = straight_km * detour
    speed = MODE_SPEED_KMH.get(travel_mode, 50.0)
    overhead = MODE_OVERHEAD_MINUTES.get(travel_mode, 10)
    minutes = int(round((distance_km / speed) * 60 + overhead))
    return max(minutes, 5)


async def get_stop_suggestions(
    stop_name: str,
    prev_stop_name: Optional[str] = None,
    travel_mode: str = "car",
) -> dict:
    """
    Return suggested places to visit, local food, travel tip, and estimated travel time.
    Uses GEMINI_API_KEY if configured and reachable, with instant curated/fallback output.
    """
    lower = stop_name.strip().lower()
    matched = None
    for key, entry in CITY_KNOWLEDGE.items():
        if key == lower or key in lower:
            matched = entry
            break

    est_minutes: Optional[int] = None
    if prev_stop_name:
        lat1, lon1 = lookup_city_coords(prev_stop_name)
        lat2, lon2 = lookup_city_coords(stop_name)
        est_minutes = estimate_travel_minutes(lat1, lon1, lat2, lon2, travel_mode)

    if matched:
        return {
            "stop_name": stop_name,
            "source": "curated_travel_guide",
            "places_to_visit": matched["places"],
            "local_food": matched["food"],
            "travel_tip": matched["tip"],
            "estimated_travel_minutes_from_prev": est_minutes,
        }

    # Optional Gemini API enrichment (advisory only; never touches money logic)
    if GEMINI_API_KEY:
        cache_key = lower
        now = time.monotonic()
        cached = _gemini_cache.get(cache_key)
        if cached and (now - cached[0]) < _GEMINI_CACHE_TTL_SECONDS:
            return {
                **cached[1],
                "stop_name": stop_name,
                "estimated_travel_minutes_from_prev": est_minutes,
            }
        prompt = (
            f"Give concise travel suggestions for {stop_name} in JSON with keys: "
            'places_to_visit (array of 4 strings), local_food (array of 4 strings), travel_tip (1 sentence string).'
        )
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.post(
                    "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent",
                    params={"key": GEMINI_API_KEY},
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json"},
                    },
                )
                if resp.status_code == 200:
                    data = resp.json()
                    text = data["candidates"][0]["content"]["parts"][0]["text"]
                    parsed = json.loads(text)
                    result = {
                        "stop_name": stop_name,
                        "source": "gemini_ai",
                        "places_to_visit": parsed.get("places_to_visit", [])[:4],
                        "local_food": parsed.get("local_food", [])[:4],
                        "travel_tip": parsed.get("travel_tip", ""),
                        "estimated_travel_minutes_from_prev": est_minutes,
                    }
                    if len(_gemini_cache) >= _GEMINI_CACHE_MAX_ITEMS:
                        oldest_key = min(_gemini_cache, key=lambda k: _gemini_cache[k][0])
                        _gemini_cache.pop(oldest_key, None)
                    _gemini_cache[cache_key] = (now, result)
                    return result
        except Exception:
            pass

    return {
        "stop_name": stop_name,
        "source": "smart_fallback",
        "places_to_visit": [
            f"{stop_name} Old Town / Heritage Walk",
            f"Central Market & Local Bazaar in {stop_name}",
            f"Scenic Viewpoint / Sunset Point near {stop_name}",
            f"Local Museum or Cultural Landmark",
        ],
        "local_food": [
            f"{stop_name} regional thali / signature platter",
            "Popular local street food & chai stalls",
            "Traditional local sweets & bakery items",
            "Top-rated family-style dinner spot near stay",
        ],
        "travel_tip": f"Confirm departure buffer and shared group pickup spot before leaving for {stop_name}.",
        "estimated_travel_minutes_from_prev": est_minutes,
    }
