"""Restaurant and place lookup tool powered by Google Places API (New)."""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from typing import Any

import httpx
from livekit.agents import function_tool

from driving_assistant.audio_acks import ToolAckPlayer, maybe_track_tool
from driving_assistant.config import Settings

logger = logging.getLogger(__name__)

PLACES_TEXT_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACES_FIELD_MASK = ",".join(
    [
        "places.displayName",
        "places.formattedAddress",
        "places.shortFormattedAddress",
        "places.addressComponents",
        "places.location",
        "places.rating",
        "places.userRatingCount",
        "places.priceLevel",
        "places.primaryTypeDisplayName",
        "places.nationalPhoneNumber",
        "places.websiteUri",
        "places.googleMapsUri",
    ]
)

PRICE_LEVEL_LABELS: dict[str, str] = {
    "PRICE_LEVEL_FREE": "free",
    "PRICE_LEVEL_INEXPENSIVE": "inexpensive",
    "PRICE_LEVEL_MODERATE": "moderate",
    "PRICE_LEVEL_EXPENSIVE": "expensive",
    "PRICE_LEVEL_VERY_EXPENSIVE": "very expensive",
}

MIN_CUISINE_RATING = 4.3
MIN_CUISINE_REVIEWS = 100
PLACES_CACHE_TTL_SECONDS = 300.0
_PLACES_CACHE: dict[tuple[str, bool], tuple[float, list[dict[str, Any]]]] = {}

_NEAR_ME_RE = re.compile(
    r"\b(near\s+me|nearby|around\s+here|close\s+by|down\s+the\s+street)\b",
    re.IGNORECASE,
)


def normalize_places_query(search: str, default_location: str) -> tuple[str, bool]:
    """Rewrite vague 'near me' queries to the user's default area.

    Returns (normalized_query, use_default_location_bias).
    """
    cleaned = search.strip()
    if not cleaned:
        return "", False

    had_near_me = bool(_NEAR_ME_RE.search(cleaned))
    if had_near_me and default_location.strip():
        cleaned = _NEAR_ME_RE.sub(f"in {default_location.strip()}", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
        return cleaned, True

    lower = cleaned.lower()
    city_part = default_location.split(",", 1)[0].strip().lower()
    zip_matches = re.findall(r"\b\d{5}\b", default_location)
    default_markers = [m for m in [city_part, *zip_matches] if len(m) >= 3]
    mentions_default = any(tok in lower for tok in default_markers)
    has_explicit_area = " in " in lower or " near " in lower or "," in lower
    use_bias = bool(default_location.strip()) and (
        mentions_default or not has_explicit_area
    )
    if default_location.strip() and not has_explicit_area and not mentions_default:
        cleaned = f"{cleaned} in {default_location.strip()}"
    return cleaned, use_bias


def format_price_level(price_level: str | None) -> str:
    """Convert Google Places priceLevel enum into plain spoken words."""
    if not price_level:
        return "price not listed"
    return PRICE_LEVEL_LABELS.get(price_level, "price not listed")


def extract_neighborhood(place: dict[str, Any]) -> str:
    """Extract the most useful neighborhood or city name for spoken output."""
    components = place.get("addressComponents") or []
    preferred_types = ("neighborhood", "sublocality_level_1", "sublocality", "locality")
    for target_type in preferred_types:
        for comp in components:
            types = comp.get("types") or []
            if target_type in types:
                text = comp.get("longText") or comp.get("shortText")
                if text:
                    return str(text)

    short_addr = place.get("shortFormattedAddress") or place.get("formattedAddress") or ""
    parts = [p.strip() for p in short_addr.split(",") if p.strip()]
    if len(parts) >= 2:
        return parts[1]
    return "area not listed"


_ZIP_RE = re.compile(r"\b(\d{5})\b")
_GENERIC_QUERY_WORDS = frozenset(
    {
        "restaurant",
        "restaurants",
        "food",
        "place",
        "places",
        "best",
        "good",
        "great",
        "chinese",
        "italian",
        "mexican",
        "japanese",
        "thai",
        "indian",
        "american",
        "sushi",
        "pizza",
        "tacos",
        "burgers",
        "coffee",
        "breakfast",
        "lunch",
        "dinner",
        "brunch",
        "near",
        "street",
        "road",
        "boulevard",
        "blvd",
        "avenue",
        "drive",
        "north",
        "south",
        "east",
        "west",
    }
)


def _strip_accents(text: str) -> str:
    import unicodedata

    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    )


def _haversine_miles(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in miles between two coordinates."""
    r_miles = 3958.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * r_miles * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _locality_adjustment(
    place: dict[str, Any],
    *,
    search: str,
    center: tuple[float, float] | None,
) -> float:
    """Adjust score using real-world distance, street match, and cuisine alignment."""
    address = place.get("formattedAddress") or ""
    addr_norm = _strip_accents(address).lower()
    search_norm = _strip_accents(search).lower()
    adjustment = 0.0

    # Smooth distance penalty in miles so nearby spots (even across adjacent ZIPs)
    # naturally outrank places 5+ miles away.
    loc = place.get("location") or {}
    if center is not None and "latitude" in loc and "longitude" in loc:
        dist_miles = _haversine_miles(
            center[0], center[1], float(loc["latitude"]), float(loc["longitude"])
        )
        adjustment -= 0.16 * dist_miles
    elif address and search:
        zips = _ZIP_RE.findall(search_norm)
        if zips and any(z in addr_norm for z in zips):
            adjustment += 0.6

    # Street / corridor token match (e.g. "linda", "ventura", "hayden", "90th", "shea")
    if address and search:
        addr_tokens = set(re.findall(r"[a-z0-9]+", addr_norm))
        street_tokens = [
            tok
            for tok in re.findall(r"[a-z0-9]+", search_norm)
            if tok not in _GENERIC_QUERY_WORDS
            and not _ZIP_RE.fullmatch(tok)
            and (len(tok) >= 4 or any(c.isdigit() for c in tok))
        ]
        if any(tok in addr_tokens for tok in street_tokens):
            adjustment += 0.9

    # Mild boost when primary type directly matches a requested cuisine
    primary_type = ((place.get("primaryTypeDisplayName") or {}).get("text") or "").lower()
    if "chinese" in search_norm and "fusion" in primary_type:
        adjustment -= 0.35

    return adjustment


def score_place(rating: float, review_count: int) -> float:
    """Combine star rating and review volume into a single ranking score."""
    return rating + 0.25 * math.log10(max(review_count, 1))


def rank_and_filter_places(
    places: list[dict[str, Any]],
    *,
    named_place: bool = False,
    search: str = "",
    center: tuple[float, float] | None = None,
    max_results: int = 5,
) -> list[dict[str, Any]]:
    """Filter and rank places according to the driving assistant rules.

    - For food/cuisine searches (named_place=False): skip places under 4.3 stars
      or under 100 reviews, balance rating, review count, real-world distance, and
      street matches, and return up to max_results (clamped 1..10, default 5).
    - For a named place (named_place=True): do not apply the cutoff, return up to max_results.
    """
    limit = max(1, min(max_results, 10))
    if named_place:
        return places[:limit]

    qualified: list[tuple[float, dict[str, Any]]] = []
    for place in places:
        rating = place.get("rating")
        reviews = place.get("userRatingCount")
        if rating is None or reviews is None:
            continue
        if float(rating) < MIN_CUISINE_RATING or int(reviews) < MIN_CUISINE_REVIEWS:
            continue
        total_score = score_place(float(rating), int(reviews)) + _locality_adjustment(
            place, search=search, center=center
        )
        qualified.append((total_score, place))

    qualified.sort(key=lambda item: item[0], reverse=True)
    return [place for _, place in qualified[:limit]]


def format_places_response(
    places: list[dict[str, Any]],
    *,
    search: str,
    named_place: bool,
) -> str:
    """Render verified Google Places data in a structured format for the LLM."""
    if not places:
        if named_place:
            return f"No places matched '{search}'."
        return (
            f"No places matched '{search}' meeting the minimum 4.3 stars and "
            "100 reviews cutoff."
        )

    lines = [
        f"Verified Google Places results for '{search}' "
        f"({'named place lookup' if named_place else 'ranked top options, >= 4.3 stars and >= 100 reviews'}):"
    ]
    for idx, place in enumerate(places, start=1):
        name = (place.get("displayName") or {}).get("text") or "Unknown name"
        place_type = (place.get("primaryTypeDisplayName") or {}).get("text") or "Restaurant"
        neighborhood = extract_neighborhood(place)
        rating = place.get("rating")
        rating_str = f"{float(rating):.1f} stars" if rating is not None else "not listed"
        reviews = place.get("userRatingCount")
        reviews_str = f"{int(reviews)} reviews" if reviews is not None else "not listed"
        price_str = format_price_level(place.get("priceLevel"))
        address = place.get("formattedAddress") or "Address not listed"
        phone = place.get("nationalPhoneNumber") or "none"
        website = place.get("websiteUri") or "none"
        maps_url = place.get("googleMapsUri") or "none"

        lines.append(
            f"{idx}. Name: {name} | Type: {place_type} | Neighborhood: {neighborhood} | "
            f"Rating: {rating_str} | Reviews: {reviews_str} | Price: {price_str} | "
            f"Address: {address} | Phone: {phone} | Website: {website} | Google Maps: {maps_url}"
        )
    return "\n".join(lines)


async def search_google_places(
    search: str,
    settings: Settings,
    *,
    named_place: bool = False,
    max_results: int = 5,
) -> str:
    """Query Google Places Text Search (New) and return formatted results."""
    if not settings.google_places_api_key:
        return "find_places failed because GOOGLE_PLACES_API_KEY is not configured."

    cleaned, use_bias = normalize_places_query(search, settings.default_location_text)
    if not cleaned:
        return "find_places failed because the search query was empty."

    cache_key = (cleaned.lower(), named_place)
    now = time.monotonic()
    cached = _PLACES_CACHE.get(cache_key)
    if cached is not None and (now - cached[0]) < PLACES_CACHE_TTL_SECONDS:
        raw_places = cached[1]
    else:
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": settings.google_places_api_key,
            "X-Goog-FieldMask": PLACES_FIELD_MASK,
        }
        payload: dict[str, Any] = {
            "textQuery": cleaned,
            "maxResultCount": 20 if not named_place else 10,
            "languageCode": "en",
        }
        has_coords = settings.default_lat != 0.0 or settings.default_lng != 0.0
        if use_bias and has_coords:
            payload["locationBias"] = {
                "circle": {
                    "center": {
                        "latitude": settings.default_lat,
                        "longitude": settings.default_lng,
                    },
                    "radius": settings.default_radius_meters,
                }
            }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    PLACES_TEXT_SEARCH_URL, headers=headers, json=payload
                )
                if resp.status_code == 429:
                    await asyncio.sleep(1.0)
                    resp = await client.post(
                        PLACES_TEXT_SEARCH_URL, headers=headers, json=payload
                    )
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            logger.exception("find_places request failed for search=%r", cleaned)
            return f"find_places failed: {exc}"

        raw_places = data.get("places") or []
        _PLACES_CACHE[cache_key] = (now, raw_places)

    has_coords = settings.default_lat != 0.0 or settings.default_lng != 0.0
    center = (settings.default_lat, settings.default_lng) if (use_bias and has_coords) else None
    filtered = rank_and_filter_places(
        raw_places,
        named_place=named_place,
        search=cleaned,
        center=center,
        max_results=max_results,
    )
    return format_places_response(filtered, search=cleaned, named_place=named_place)


def make_find_places_tool(
    settings: Settings, ack_player: ToolAckPlayer | None = None
):
    """Create the LiveKit function_tool for find_places."""

    @function_tool(
        name="find_places",
        description=(
            "Search Google Places for restaurants, types of food, or a specific named place. "
            "Always include the cuisine or place name plus the area (using the user's configured default location if unspecified). "
            "Set named_place=true when looking up a specific restaurant by name so no rating cutoff is applied. "
            "Set max_results (1-10, default 5) when the user asks for a specific number of places."
        ),
    )
    async def find_places(
        search: str,
        named_place: bool = False,
        max_results: int = 5,
    ) -> str:
        """Find restaurants or places with verified ratings, review counts, prices, addresses, and links.

        Args:
            search: Cuisine or place name plus area, e.g. 'Chinese restaurants in Austin Texas 78701'.
            named_place: True when looking up a specific named place (skips the 4.3-star/100-review cutoff).
            max_results: Number of ranked places to return (1 to 10, default 5).
        """
        async with maybe_track_tool(ack_player, "places", "find_places"):
            return await search_google_places(
                search,
                settings,
                named_place=named_place,
                max_results=max_results,
            )

    return find_places
