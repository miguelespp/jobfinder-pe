"""Job compatibility scoring for JobRadar Perú."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
from typing import Any


@dataclass(frozen=True)
class MatchingProfile:
    technologies: tuple[str, ...] = (
        "Laravel", "PHP", "Vue.js", "React", "Node.js", "Python"
    )
    roles: tuple[str, ...] = (
        "Full Stack", "Backend", "Frontend", "Software Engineer"
    )
    preferred_country: str = "Perú"
    preferred_city: str = "Lima"
    weights: tuple[int, int, int, int, int] = (40, 25, 20, 10, 5)


DEFAULT_PROFILE = MatchingProfile()
WEIGHTS = {
    "technologies": 40,
    "role": 25,
    "experience": 20,
    "location_modality": 10,
    "recency": 5,
}
WEIGHT_KEYS = tuple(WEIGHTS)
MATCH_LABELS = (
    (85, "Excelente coincidencia", "#22c55e"),
    (70, "Buena coincidencia", "#84cc16"),
    (50, "Coincidencia moderada", "#f59e0b"),
    (0, "Baja coincidencia", "#ef4444"),
)


def profile_from_dict(data: Any) -> MatchingProfile:
    """Build a validated, extensible profile from saved JSON data."""
    if not isinstance(data, dict):
        return DEFAULT_PROFILE
    technologies = data.get("technologies", DEFAULT_PROFILE.technologies)
    roles = data.get("roles", DEFAULT_PROFILE.roles)
    if not isinstance(technologies, list) or not isinstance(roles, list):
        return DEFAULT_PROFILE
    technologies = tuple(dict.fromkeys(str(value).strip() for value in technologies if str(value).strip()))
    roles = tuple(dict.fromkeys(str(value).strip() for value in roles if str(value).strip()))
    if not technologies or not roles:
        return DEFAULT_PROFILE
    raw_weights = data.get("weights", {})
    if not isinstance(raw_weights, dict):
        return DEFAULT_PROFILE
    weights = tuple(raw_weights.get(key, default) for key, default in zip(WEIGHT_KEYS, DEFAULT_PROFILE.weights))
    if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > 100 for value in weights):
        return DEFAULT_PROFILE
    if sum(weights) != 100:
        return DEFAULT_PROFILE
    country = str(data.get("preferred_country", DEFAULT_PROFILE.preferred_country)).strip()
    city = str(data.get("preferred_city", DEFAULT_PROFILE.preferred_city)).strip()
    if not country or not city:
        return DEFAULT_PROFILE
    return MatchingProfile(technologies, roles, country, city, weights)


def profile_to_dict(profile: MatchingProfile) -> dict[str, Any]:
    return {
        "technologies": list(profile.technologies),
        "roles": list(profile.roles),
        "preferred_country": profile.preferred_country,
        "preferred_city": profile.preferred_city,
        "weights": dict(zip(WEIGHT_KEYS, profile.weights)),
    }


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _technology_set(value: Any) -> set[str]:
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            decoded = None
        values = decoded if isinstance(decoded, list) else re.split(r"[,;|]", value)
    elif isinstance(value, (list, tuple, set)):
        values = value
    else:
        values = []
    return {str(item).strip().casefold() for item in values if str(item).strip()}


# These names are commonly written with or without the "js" suffix.
_OPTIONAL_JS_SUFFIX = {"vue", "react", "node"}

_STANDARD_ROLES = (
    ("Full Stack", re.compile(r"\bfull[\s-]?stack\b", re.IGNORECASE)),
    ("Backend", re.compile(r"\bback[\s-]?end\b", re.IGNORECASE)),
    ("Frontend", re.compile(r"\bfront[\s-]?end\b", re.IGNORECASE)),
    ("Software Engineer", re.compile(r"\b(?:software engineer|ingenier[oa] de software)\b", re.IGNORECASE)),
)


@lru_cache(maxsize=512)
def _technology_pattern(name: str) -> re.Pattern[str]:
    name = name.strip().casefold()
    base = re.sub(r"[.\s]?js$", "", name)
    if base in _OPTIONAL_JS_SUFFIX:
        body = rf"{re.escape(base)}(?:[.\s]?js)?"
    elif base and base != name:
        body = rf"{re.escape(base)}[.\s]?js"
    else:
        body = r"\s+".join(re.escape(part) for part in name.split())
    # Whole names only: "Java" is not "JavaScript" and "C" is not "C++" or "C#".
    start = r"(?<!\w)" if re.match(r"\w", name) else ""
    return re.compile(rf"{start}{body}(?![\w+#])", re.IGNORECASE)


def detect_technologies(text: str, technologies: tuple[str, ...] = ()) -> list[str]:
    """Find the profile technologies, plus the default ones, mentioned in a text."""
    found: list[str] = []
    seen: set[str] = set()
    for name in (*technologies, *DEFAULT_PROFILE.technologies):
        pattern = _technology_pattern(name)
        if pattern.pattern not in seen and pattern.search(text):
            found.append(name)
        seen.add(pattern.pattern)
    return found


def canonical_role(role: str) -> str:
    """Map spellings such as "fullstack" to their standard name."""
    role = role.strip()
    for name, pattern in _STANDARD_ROLES:
        if pattern.fullmatch(role):
            return name
    return role


def _mentions_role(text: str, role: str) -> bool:
    words = r"\s+".join(re.escape(part) for part in role.split())
    # Accept gender and plural endings: desarrollador, desarrolladora, developers.
    return re.search(rf"(?<!\w){words}(?:a|s|as|es)?(?!\w)", text, re.IGNORECASE) is not None


def detect_role(title: str, description: str = "", roles: tuple[str, ...] = ()) -> str:
    """Classify an offer, preferring the person's own roles found in the title."""
    standard = {name for name, _ in _STANDARD_ROLES}
    custom = [role for role in roles if canonical_role(role) not in standard]
    text = f"{title} {description}"
    for role in custom:
        if _mentions_role(title, role):
            return role
    for name, pattern in _STANDARD_ROLES:
        if pattern.search(text):
            return name
    for role in custom:
        if _mentions_role(text, role):
            return role
    return "Software"


def _role_category(job: dict[str, Any], profile_roles: tuple[str, ...]) -> str | None:
    text = " ".join((_text(job.get("title")), _text(job.get("role"))))
    # The person's own roles win over the standard categories.
    for role in profile_roles:
        if _mentions_role(text, role):
            return canonical_role(role).casefold()
    for name, pattern in _STANDARD_ROLES:
        if pattern.search(text):
            return name.casefold()
    # Keep a modest score for software development titles outside the target roles.
    if re.search(r"\b(developer|desarrollador|programador|software)\b", text, re.IGNORECASE):
        return "related software"
    return None


def _is_internship(heading: str, description: str) -> bool:
    if re.search(r"\b(practicantes?|interns?|internships?|trainees?)\b", f"{heading} {description}", re.IGNORECASE):
        return True
    # "Prácticas" alone is only reliable in the title: descriptions say "buenas prácticas".
    if re.search(r"(?<!buenas )(?<!mejores )\bpr[áa]cticas\b", heading, re.IGNORECASE):
        return True
    return re.search(r"\bpr[áa]cticas\s+(pre[\s-]?)?profesionales\b", description, re.IGNORECASE) is not None


def is_false_internship(title: str, description: str) -> bool:
    """Detect offers that earlier versions labelled Practicante by mistake."""
    old_match = re.search(r"practicante|intern(ship)?|trainee|prácticas", f"{title} {description}".casefold())
    return old_match is not None and not _is_internship(title, description)


def infer_experience(job: dict[str, Any]) -> str:
    explicit = " ".join(
        _text(job.get(key))
        for key in ("experience_level", "experience", "seniority")
    ).casefold()
    text = " ".join((explicit, _text(job.get("title")), _text(job.get("description")))).casefold()
    if re.search(r"semi[\s-]?senior|semi[\s-]?sr|mid[\s-]?level|intermedio", text):
        return "Semi Senior"
    if re.search(r"\bsenior\b|\bsr\.?\b|\blead\b", text):
        return "Senior"
    if re.search(r"junior|\bjr\.?\b|entry[\s-]?level|principiante", text):
        return "Junior"
    if _is_internship(f"{explicit} {_text(job.get('title'))}", _text(job.get("description"))):
        return "Practicante"
    return "No indicado"


def _experience_points(level: str, maximum: int) -> int:
    factor = {
        "Junior": 1.0,
        "Semi Senior": 1.0,
        "Practicante": 0.6,
        "Senior": 0.35,
        "No indicado": 0.5,
    }.get(level, 0.5)
    return round(maximum * factor)


def _location_modality_points(job: dict[str, Any], profile: MatchingProfile, maximum: int) -> int:
    location = _text(job.get("location")).casefold()
    modality = _text(job.get("remote_type")).casefold()
    country_terms = {profile.preferred_country.casefold()}
    if country_terms & {"peru", "perú"}:
        country_terms.update({"peru", "perú"})
    in_peru = any(term in location for term in (*country_terms, "lima", "arequipa", "cusco"))
    in_preferred_city = profile.preferred_city.casefold() in location
    remote = any(term in modality for term in ("remoto", "remote"))
    hybrid = any(term in modality for term in ("híbrido", "hibrido", "hybrid"))
    onsite = any(term in modality for term in ("presencial", "onsite", "on-site"))

    if in_preferred_city:
        return maximum
    if in_peru and (remote or hybrid or onsite):
        return maximum if remote else round(maximum * 0.8)
    if in_peru:
        return round(maximum * 0.7)
    if remote:
        return round(maximum * 0.8)
    if location and (hybrid or onsite):
        return round(maximum * 0.2)
    # Unknown location or mode is neutral rather than a rejection.
    return round(maximum * 0.5)


def _parse_date(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    elif isinstance(value, str) and value.strip():
        raw = value.strip()
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _recency_points(value: Any, now: datetime | None, maximum: int) -> int:
    posted = _parse_date(value)
    if posted is None:
        return round(maximum * 0.6)
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    age_days = max(0, (reference.astimezone(timezone.utc) - posted).total_seconds() / 86400)
    if age_days < 7:
        return maximum
    if age_days <= 14:
        return round(maximum * 0.6)
    return round(maximum * 0.2)


def classify_score(score: int) -> tuple[str, str]:
    for threshold, label, color in MATCH_LABELS:
        if score >= threshold:
            return label, color
    return MATCH_LABELS[-1][1], MATCH_LABELS[-1][2]


def score_offer(
    job: dict[str, Any],
    profile: MatchingProfile = DEFAULT_PROFILE,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return component scores, overall score, label, and inferred experience."""
    technology_weight, role_weight, experience_weight, location_weight, recency_weight = profile.weights
    profile_technologies = {tech.casefold() for tech in profile.technologies}
    matched = _technology_set(job.get("technologies")) & profile_technologies
    technology_points = round(technology_weight * len(matched) / max(1, len(profile_technologies)))

    category = _role_category(job, profile.roles)
    target_roles = {canonical_role(role).casefold() for role in profile.roles}
    role_points = role_weight if category and category in target_roles else round(role_weight * 0.32) if category == "related software" else 0

    experience = infer_experience(job)
    experience_points = _experience_points(experience, experience_weight)
    location_points = _location_modality_points(job, profile, location_weight)
    recency_points = _recency_points(job.get("posted_at"), now, recency_weight)
    score = min(100, max(0, technology_points + role_points + experience_points + location_points + recency_points))
    label, color = classify_score(score)
    return {
        "match_score": score,
        "match_label": label,
        "match_color": color,
        "experience_level": experience,
        "score_breakdown": {
            "technologies": technology_points,
            "role": role_points,
            "experience": experience_points,
            "location_modality": location_points,
            "recency": recency_points,
        },
    }
